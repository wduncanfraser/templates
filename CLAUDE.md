# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

The front page for these templates. It has the foundations every service template shares, the list of templates (ktor-koin-template, go-service-template, rust-service-template, svelte-template), the backends' shared behavior and differences, and the drift check that keeps their shared files the same. The templates are for the owner's own use, public so others can borrow from them. This repository holds no template code: the templates are separate repositories, usually checked out next to this one.

## Commands

```bash
python3 scripts/check_drift.py --local ..   # compare the checkouts next to this one (uncommitted changes included)
python3 scripts/check_drift.py              # compare each template's default branch (shallow clones)
python3 -m unittest discover -s tests       # the drift check's tests
```

The script uses only the Python standard library (3.11+, for `tomllib`) and git. Keep it that way: CI runs it with the runner's Python, with nothing installed.

## Layout

- `README.md`: the front page. In order: the purpose, the foundations, the backend templates, the frontend templates, how they fit together, and keeping them in sync. The purpose is the only place first person is used. There's no doc table: the last section's paragraphs link the two docs. Each foundation links the topic doc that explains it, in the Kotlin template (the doc names are the same in every template). A new foundation belongs in every backend template first.
- `docs/backends.md`: what the backends share, where they differ, and where each piece lives. It's the only place the templates are compared: their own READMEs, docs and code comments describe each template on its own.
- `docs/drift-check.md`: what the check compares, running it, and the drift issue.
- `drift.toml`: the manifest. Each allowed difference has a comment saying why, and a matching line in `docs/backends.md`.
- `scripts/check_drift.py`, `tests/test_check_drift.py`: the check and its tests.
- `.github/workflows/drift.yml`: the daily run, which opens, updates or closes the one `drift` issue. `ci.yml` lints YAML and workflows and runs the tests.

## Keeping it current

- A change to behavior or files listed in `docs/backends.md` belongs in every template, and the doc changes with it. When a difference is resolved in every template, remove its row.
- A new shared file goes in `drift.toml` (and its Shared files table).
- An allowed difference goes in `drift.toml`, with a comment, and in `docs/backends.md`'s list of expected differences.

## Style

- Docs are plain English: short sentences (none over 40 words), terms defined, the reader's question answered first. Markdown lines are not wrapped.
- Python: standard library only; type hints; functions short enough to read at a glance.
- Workflows pin actions by commit SHA, with the version in a comment, as in the templates.
