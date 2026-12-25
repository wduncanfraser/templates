# Drift check

Some files must be the same in every template: the API contract, the migrations, the authorization model, and more. Each template keeps its own copy, so a change made in one and forgotten in another goes unnoticed until something breaks. The drift check compares the copies and reports any that differ.

## What it compares

[`drift.toml`](../drift.toml) lists the templates and the checks. Each check lists paths (files or directories) and the templates to compare. Without a list, it compares the three backends. For a directory, it compares the files git tracks there, so build output and `node_modules` don't count.

The first template listed, ktor-koin-template, is the reference: a copy that differs is shown as a diff against Kotlin's.

Most files must match byte for byte. A few may differ in known ways, and the check's options allow for that. Why each difference is allowed is in [backends.md](backends.md).

| Option | What it does | Used for |
|---|---|---|
| `replace_spec` | replaces the template's own spec path with `{spec}` before comparing | `contracts/build.sh` and `e2e/README.md`, which name it |
| `ignore_lines` | leaves out lines that match a regular expression | the version header of `db/schema.sql`, comments in `.mergify.yml`, the `COPIES` line of `scripts/check-image-pins.sh`, the ignore list in `.yamllint.yml` |
| `compare = "compose"` | compares only the names of the top-level services, the set of `image:` values and the names of the top-level networks | the backends' `compose.yaml` |
| `compare = "networks"` | compares only the names of the top-level networks | svelte-template's `compose.yaml` against Kotlin's: the frontend must join the network the backends create |
| `repos` | limits the check to some templates, or adds svelte-template | the spec, the compose network, `.yamlfmt.yaml` and `.mergify.yml`, which svelte-template shares; `dependabot-fixups.yml`, which differs in Kotlin |

A path written as `{spec}` is each template's copy of the bundled OpenAPI spec, wherever that template keeps it.

## Running it

It needs Python 3.11 or later, and git. Nothing to install.

```bash
python3 scripts/check_drift.py              # clone each template's default branch and compare
python3 scripts/check_drift.py --local ..   # compare checkouts next to this one, uncommitted changes and new files included
```

`--local DIR` looks for each template in `DIR`, under its GitHub repository name (`../ktor-koin-template`, and so on). Use it to see whether the copies still match before you push a change.

It prints a Markdown report: each check with something wrong, and under it each file that differs, with a diff. It exits with:

- `0` when every copy matches;
- `1` when something differs;
- `2` when it can't run: a clone failed, the manifest is wrong, a path is in none of the templates, or anything else went wrong.

A file that's in some templates but not others counts as drift.

## In CI

The [Drift workflow](../.github/workflows/drift.yml) runs it every day, and when started by hand (Actions → Drift → Run workflow). It keeps one open issue, labelled `drift`, while any shared file differs:

- When a run finds drift and no issue is open, it opens one with the report.
- When the report changes, it updates the issue and comments with a link to the run.
- When a run finds no drift, it closes the issue.

The run fails whenever it finds drift, so GitHub's failed-run notifications also apply.

Every pull request to this repository runs the check too, in CI's `drift-check` job. It fails only when the check can't run, such as a broken manifest; drift goes in the job's summary instead, because it's in the templates, not in the pull request. It doesn't touch the issue. The check never runs in the templates' own CI, so drift never blocks their pull requests.

## Fixing drift

Decide which copy is right, then update the others to match, one pull request per template. If the difference is intended, add it to the manifest, and say why in a comment and in `docs/backends.md`.

## Adding a template or a shared file

- A new template: add it under `[repos]` with its GitHub name and spec path, and list it in the checks that apply.
- A new shared file: add its path to a check with the same options, or add a check.

Run `python3 scripts/check_drift.py --local ..` to see the result before opening a pull request.
