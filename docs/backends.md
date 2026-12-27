# Backend templates

The three backends, [ktor-koin-template](https://github.com/wduncanfraser/ktor-koin-template) (Kotlin), [go-service-template](https://github.com/wduncanfraser/go-service-template) (Go) and [rust-service-template](https://github.com/wduncanfraser/rust-service-template) (Rust), serve the **same API on the same database schema**. So a frontend, load test or database built against one works with the others. This lists what they share, where they differ, and where each piece lives.

## Shared files

These are identical in all three. A change to one belongs in the others in the same release. The [drift check](drift-check.md) compares them every day.

| What | Path |
|---|---|
| OpenAPI contracts | `contracts/` |
| Bundled spec | `src/main/resources/openapi/todo.yaml` in Kotlin, `api/openapi/todo.yaml` in Go and Rust |
| Migrations | `db/migrations/` |
| Migrations image | `db/Dockerfile`, `db/.dockerignore` |
| Dev database setup | `db/dev/init-db.sh` |
| Authorization model and provisioner | `fga/` |
| k6 load test and generated client | `e2e/` |
| Contract lint, YAML format and Codecov config | `redocly.yaml`, `.yamlfmt.yaml`, `codecov.yml` |
| Compose credentials template | `.env.example` |
| Image pin check | `scripts/check-image-pins.sh` |
| Merge queue | `.mergify.yml` |
| Dependabot fixups | `.github/workflows/dependabot-fixups.yml`, identical in Go and Rust. Kotlin's also regenerates `gradle.lockfile` |

Some differences are expected, and the drift check allows them:

- `contracts/build.sh` and `e2e/README.md` name each template's own bundled spec path.
- `scripts/check-image-pins.sh` lists where each template keeps its copies of the image tags (its `COPIES` line).
- `.mergify.yml` has a comment on why the queue isn't batched. The reason is each language's lockfile.
- `.yamllint.yml` ignores each language's generated and build directories.
- `db/schema.sql` is shared, but its `Dumped from` and `Dumped by` header lines name whichever Postgres last ran the migrations.
- `compose.yaml` has the same services and images, on the same `todo` network.
- Rust's `compose.yaml` publishes OpenFGA's gRPC port (8081) instead of its HTTP port, because its OpenFGA client uses gRPC. Its `OPENFGA_APIURL` points there too.

## Shared at runtime

These are the same in all three, though the code differs.

- **Environment variables:** the same names and defaults (`SERVER_PORT`, `SERVER_MANAGEMENT_PORT`, `LOG_LEVEL`, `DATABASE_*`, `REDIS_*`, `OPENFGA_*`, `AUTHENTICATION_*`, `CORS_ALLOWEDORIGINS`, `JOBS_*`, `IDEMPOTENCY_TTL`). The exceptions:
  - Kotlin's `DATABASE_URL` default is an R2DBC URL (`r2dbc:postgresql://localhost:5432/todo`).
  - The shutdown settings and `DATABASE_ACQUIRETIMEOUT` differ (see [Implementation](#implementation)).
- **Logs:** one JSON object per line on stdout, with the request id and trace id on lines written during a request. Other field names follow each library: logstash-logback-encoder in Kotlin, `slog` in Go, `tracing` in Rust.
- **Background jobs:** the `job` table and its semantics. `JOBS_WORKERS`, `JOBS_RETENTION` (`336h`) and `JOBS_POLL_INTERVAL` (`1s`) are the same.
  - Claims use `FOR UPDATE SKIP LOCKED`, with a lease of the longest handler timeout plus a minute.
  - Each kind has a timeout (default 4 minutes) and a maximum number of attempts (default 20, stored in the row).
  - Backoff is 2^attempts seconds, at most an hour, with 50–100% jitter.
  - A worker loop whose claim fails (Postgres is down) waits twice as long each time, from the poll interval up to 30 seconds, and starts over after a successful claim.
  - Recurring rows are keyed by kind, and `jobs.purge_dead` runs hourly.
  - The kinds, their settings and their payloads are shared, so any template's workers run the others' jobs. They are `authorization.delete_tuples` (100 attempts) with `{"type":"<type>","id":...}`, and the hourly `idempotency.purge_expired`. The type is named as in the authorization model (`todo_list`, `todo`).
  - The metrics are `jobs_runs_total{kind,outcome}` and the gauges `jobs_due`, `jobs_dead` and `jobs_lag_seconds`, by `kind` and sampled every 15 seconds.
- **Idempotency keys:** the `idempotency_key` table and its semantics. `IDEMPOTENCY_TTL` (`24h`) is the same.
  - Keys are scoped to the user.
  - The fingerprint is the hex SHA-256 of `METHOD path\nbody`, with the path in lower case, so any template replays the others' keys.
  - The claim, in the create's transaction, waits for a concurrent request with the same key.
  - A key reused for a different request is a 422 `idempotency-key-reused` with a `header` item.
  - How a replay encodes the stored body differs (see [API behavior](#api-behavior)).
- **Sessions in Redis:** `session:<id>` and the `user:<userId>:sessions` sorted set.
- **Database pool:** at most `DATABASE_POOLSIZE` connections. Kotlin and Go keep that many open; Rust opens them as needed. `statement_timeout` is set to `DATABASE_STATEMENTTIMEOUT` (`30s`) on every connection.
- **Request ids:** a generated `X-Request-Id` is 32 hex characters.

## API behavior

All three check each request against the bundled spec before a handler runs, and answer the same way, except for the differences below.

### Differences

| Behavior | Kotlin | Go | Rust | Status |
|---|---|---|---|---|
| An empty `description` | item `INVALID_SIZE` | same as Kotlin | item `GENERIC_VALIDATION_ERROR` (`Is invalid.`) | Until openapi-to-rust reports which part of a nullable field failed ([openapi-to-rust#142](https://github.com/gpu-cli/openapi-to-rust/issues/142)) |
| An unparsable query parameter | its error item names it (`parameter: pageSize`) | same as Kotlin | the item has code `INVALID_FORMAT` and no source | Deliberate: Rust's generated router parses the query string as a whole |
| How an idempotent replay sends the stored body | as stored | as stored | parsed and encoded again, because Rust's handlers return generated types | Deliberate. When Rust replays a key first used on Kotlin or Go, it sends its own encoding of the body, whose member order can differ |
| The session cookie, `<id>/<hex HMAC-SHA256>` signed with `AUTHENTICATION_SESSIONSIGNINGKEY` | encodes the `/` as `%2F`, and accepts either form | sends and accepts only the plain `/` | same as Kotlin | Deliberate. A Go session works in Kotlin and Rust, but not the reverse |
| The 413's `title` | `Payload Too Large` | `Request Entity Too Large` | `Payload Too Large` | Deliberate: each framework's status text |
| How `Allow` lists methods | `GET, POST` | `GET, POST` | `GET,HEAD,POST` | Deliberate: each framework's format |
| A CORS request from an origin that isn't allowed | no CORS headers | no CORS headers | no `Access-Control-Allow-Origin`, but `Access-Control-Allow-Credentials: true`, which a browser ignores on its own | Deliberate: tower-http's behavior |

### The same in all three

- **Errors:**
  - Problem Details have the same `type` URIs, titles and details (the 401, 403, 404, 422, 500 and 502 messages), and `instance` is `urn:request:<X-Request-Id>`.
  - `errors` holds the contract's error items, with the same codes, pointers and details.
  - A 400's `detail` is `The request doesn't match the API specification`, and its items' details are fixed per code. A 422's items carry the rule's message.
  - A lock timeout is a 500.
- **Requests:**
  - A path id must be a hyphenated UUID, in any case. Anything else is a 404.
  - `pageSize` outside 1–100, or `page` below 1, is a 400. Paging defaults are the same.
  - Listings are ordered by creation time, then by id. A page past the last is empty, however large its number.
  - `name` lengths are counted in characters, and unset optional fields are left out of responses.
  - A body that isn't JSON is a 415 Problem. One over `SERVER_MAX_BODY_BYTES` (1 MiB by default) is a 413 Problem, with or without a Content-Length.
  - An incoming `X-Request-Id` is kept if it's 1–128 of `A-Z a-z 0-9 . _ + / = -`.
  - A wrong method is a 405 Problem with an `Allow` header, and an unknown path a 404 Problem. A known path with a trailing slash is an unknown path.
  - `If-Match` matches only a tag the service issued, character for character (`"01"` isn't version 1's `"1"`), and a weak tag never matches.
- **CORS:**
  - Each origin in `CORS_ALLOWEDORIGINS` is allowed, with credentials. An entry that isn't a scheme, a host and an optional port, such as a wildcard or a path, is refused at startup.
  - A preflight may ask for `Content-Type`, `Authorization`, `If-Match`, `Idempotency-Key` and `X-Request-Id`, and scripts may read `ETag` and `X-Request-Id`.
- **Sign-in:**
  - The OAuth `state` is bound to the browser by an `oauth_state` cookie, and checked before the token exchange.
  - `/callback` clears that cookie, whatever the outcome.
  - A sign-in always gets a new session id, never the one the browser already had.
  - A callback without a `code`, with a mismatched state, or with a code Discord rejects is a 401 Problem.
  - A Discord outage or server error is a 502.
- **Sessions:**
  - Any `/api/v1` or `/sessions` request without a session is a 401 Problem, checked before routing.
  - If Redis can't be reached to read or save the session, the request is a 500 Problem, not a 401.
  - `GET /sessions` returns `{userId, expiration}` per session, never tokens.
  - A session is refreshed within a day of its expiry. If Discord refuses the refresh, the request is a 401. If Discord can't be reached, the request goes ahead with the current session, and the next one tries again.
  - The session cookie expires with the session, and is sent again with the new expiry after a refresh.
- **Dependency time limits:** a call to OpenFGA or Discord waits at most 10 s, and connecting to either at most 5 s. Redis differs by client: in Kotlin, a command waits at most 2 s and fails at once while the connection is down; in Go and Rust, a session lookup or write gives up after 3 s in all, reconnecting within that time if the connection dropped. These are constants in code, not settings.
- **OpenFGA:** without `OPENFGA_STOREID`, the store is looked up by `OPENFGA_STORENAME`. The lookup fails if no store, or more than one, has the name.
- **Startup:**
  - A backend won't start without the OAuth client id and secret, or without a session signing key of at least 32 bytes.
  - It does start while Postgres, Redis or OpenFGA is down. `/health/ready` reports unready until all three answer, while `/health/live` answers 200.
  - The OpenFGA store and model are resolved on first use, and kept.
- **Management port:** `/health/live`, `/health/ready` and `/metrics` are served only on `SERVER_MANAGEMENT_PORT` (9090), apart from the API on `SERVER_PORT`, with none of the API's middleware. The API port doesn't serve them.

## Implementation

These differences don't change the API.

- **Shutdown settings.** Go and Rust have `SERVER_SHUTDOWN_TIMEOUT` (`15s`): how long in-flight requests and running jobs get to finish. Kotlin keeps Ktor's own two settings, in milliseconds: `KTOR_SHUTDOWN_GRACE_PERIOD` (5000), which running jobs get while requests drain, and `KTOR_SHUTDOWN_TIMEOUT` (15000). In all three, a job still running at the limit is stopped and runs again once its lease passes. This is deliberate.
- **Management server.** Kotlin's is a second Ktor server, which also serves Cohort's `/cohort/logging` (log levels). On SIGTERM, Ktor's shutdown hooks stop it alongside the API, while Go and Rust close it after the API has drained.
- **Open files.** All three raise their soft open-files limit to the hard limit, so a container's default soft limit of 1024 doesn't cap them at about 1,000 connections. Go's runtime and the JVM do it on their own; Rust calls the `rlimit` crate at startup and logs the result (`open files limit`).
- **Runtime log levels.** All three change their log level on the management port without a restart. Kotlin uses Cohort's `GET` and `PUT /cohort/logging/{name}/{level}`, with a level per logger. Go and Rust serve `GET /logging` and `PUT /logging` with `{"level": "..."}`, which accepts what `LOG_LEVEL` does: one level for the process in Go (slog has no named loggers), and `tracing` directives per target in Rust.
- **No `DATABASE_ACQUIRETIMEOUT` in Go.** Kotlin and Rust stop waiting for a pool connection after that setting (`5s`), and the request fails. Go leaves the wait to the request's context, which ends when the client goes away or a job's timeout passes; `statement_timeout` frees a stalled query's connection. So Go may wait longer, but never forever.
- **Authorization and transactions.** All three check access before the database transaction opens, and write OpenFGA relationships (tuples) inside it, so a failed write rolls the change back. In Rust a failed write returns early with `?`, which drops the uncommitted transaction.
- **Queries.** Kotlin generates jOOQ classes from a live database. Go generates from `db/queries/*.sql` with sqlc, and builds the filtered todo listing with squirrel. Rust's sqlx macros check every query against `.sqlx/` at compile time, and map rows straight into domain types; its filtered listing is one static query with a nullable filter. All three check in CI that a migration is committed with its `db/schema.sql` dump; Kotlin's check also regenerates jOOQ, and Rust's checks `.sqlx/`.
- **Generated handlers.** The generated interfaces are grouped by the spec's tags, so the operations on a list's todos belong to the todo-list interface. Kotlin's `TodoListController` and Rust's `todo_list::api` pass them to the todo code. Go combines its handlers by embedding, so its `todo` package serves them directly. Rust's handlers get only the parsed parameters, not the request, so the user and request id reach them through task-locals (`tokio::task_local!`).
- **`ProblemDetails` in Rust.** openapi-to-rust generates from a copy of the spec with `ProblemDetails` renamed to `ApiProblem`, because the generator's own validation type has that name ([openapi-to-rust#140](https://github.com/gpu-cli/openapi-to-rust/issues/140)). The JSON is the same. Don't rename the shared schema to avoid this: it would change the generated code in the other templates and in `e2e/`.
- **Service errors.** Kotlin uses `kotlin-result` with sealed error types. Go returns one sealed error interface per feature, matched with a type switch that a linter checks lists every case. Rust returns one error enum per module. The cases are the same.
- **OpenFGA client.** Kotlin and Go use the official SDKs, over HTTP. Rust uses openfga-client, over gRPC.
- **OAuth client.** Kotlin uses Ktor's OAuth plugin, and Go `golang.org/x/oauth2`. Rust calls Discord's token and identity endpoints with reqwest directly, because the `oauth2` crate pins an older reqwest.
- **Tests:**
  - All three test the sign-in callback and session refresh against a stand-in for Discord: a mock-engine `HttpClient` in Kotlin, and a local server in Go and Rust.
  - HTTP tests: Kotlin uses Ktor's `testApplication`, Go an `httptest.Server`, and Rust sends requests through the router in process (`tower::ServiceExt::oneshot`).
  - Isolation: Kotlin and Go share one database, and truncate it between tests. Each Rust test gets its own database, cloned from a migrated template, and tests run in parallel.
  - Migrations: Kotlin and Rust build and run the migrations image. Go applies `db/migrations` with the dbmate Go library.
  - OpenFGA: Kotlin and Go create the store and write the model with the SDK. Rust provisions with the `fga/provision` image.
  - Responses: Kotlin and Go check every `/api/v1` response in the integration tests against the bundled spec (status, content type, body, declared headers), with undocumented members rejected. Rust checks only requests: it has no schema validator to reuse.
- **Dependency checks.** Kotlin submits its Gradle dependency graph, so Dependabot alerts cover it. Go runs govulncheck. Rust runs cargo-deny (advisories, licences, banned crates, sources); GitHub reads `Cargo.lock` directly, so Rust needs no graph submission.
- **Test results in Codecov.** Kotlin and Go upload JUnit results, for flaky-test tracking. Rust uploads coverage only: stable libtest can't write JUnit.

## Observability

These differences are deliberate. They don't change the API, but they change what an operator sees. "Semconv" is OpenTelemetry's semantic conventions, its standard names for metrics and labels.

| What | Kotlin | Go | Rust |
|---|---|---|---|
| Metrics library | Micrometer → Prometheus | OpenTelemetry metrics → Prometheus | OpenTelemetry metrics → Prometheus (`/metrics`) or OTLP, by `OTEL_METRICS_EXPORTER` |
| HTTP metric | `ktor_http_server_requests_seconds` | `http_server_request_duration_seconds`, semconv labels | same as Go |
| Database metrics | R2DBC pool gauges | `db_client_operation_duration_seconds` (otelpgx), `pgxpool_*` | `db_client_operation_duration_seconds` from the repository spans; pool `db_client_connection_count`/`_max` |
| Runtime metrics | JVM binders | Go runtime and Prometheus process collectors | semconv `process_*` (Linux only) and `tokio_*`, from third-party OpenTelemetry instrumentation crates |
| Postgres spans | one per query (R2DBC) | one per query (otelpgx) | one per repository function (`SELECT todo_list`), hand-instrumented: sqlx has no OpenTelemetry instrumentation |
| Redis spans | one per command (Lettuce) | one per command (redisotel) | one per session-store method, named for its command (`GET`, `SET`, `DEL`, `ZRANGE`) |
| Log correlation | `trace_id` through the MDC appender | top-level `request_id`, `trace_id`, `span_id` | `request_id` and `trace_id` on the server span, inside each line's `spans` list |
| `/health/ready` | Cohort: Postgres, Redis, OpenFGA; Cohort's body | Postgres, Redis and OpenFGA, cached 1 s; the health library's body | same checks and cache as Go; `{"status","details":{"postgres","redis","openfga"}}` |
| `/health/live` | Cohort: thread deadlocks | the health library's body, no checks | `{"status":"up"}`, no checks |
| OTLP protocols | autoconfigure: both | autoexport: both | `http/protobuf` (default) and plaintext `grpc` |

The same in all three: `OTEL_TRACES_EXPORTER` defaults to `none`; requests to OpenFGA carry the trace context (`traceparent`) while requests to Discord don't; and consecutive requests get separate traces, which each template tests.

## Counterparts

Where a piece of one template lives in the others.

| Kotlin | Go | Rust |
|---|---|---|
| Koin modules (`config/Koin.kt`) | explicit construction in `internal/app/app.go` | explicit construction in `src/app.rs` |
| StatusPages (`config/StatusPages.kt`) | `api.ErrorWriter` (`internal/core/api/problem.go`) | `http::problem` (`src/http/problem.rs`) |
| `resultTransactionCoroutine` | `database.InTx`: a returned error rolls back | an explicit `begin()` and `commit()`; an early return drops the transaction, which rolls it back |
| konform rules (`core/validation/CommonFieldRules.kt`) | plain rule functions in `internal/core/validation` | rule functions in `core::validation` |
| `config/detekt.yml` (5 function parameters) | `.golangci.yml` (`ctx` plus 5) | clippy, pedantic (`too_many_arguments` at its default, 7) |
