# Repository Guidelines

## Project Structure & Module Organization

- `main.py` is the CLI entry point. `app/` contains the FastAPI service, routes (`app/api/`), services, Jinja templates, JavaScript, and CSS.
- `workflow/` contains task declarations, job execution, and pipeline-status orchestration. It may depend on `lite_rag`, but `lite_rag` must not depend on `workflow`.
- `lite_rag/` contains ingestion, schema, storage, search, and answer logic. `common/` holds project configuration and shared LLM utilities; `scripts/` contains corpus download, extraction, and splitting tools.
- `tests/` contains `unittest` suites. Declarative configuration lives in `config.yaml`, `schema.yaml`, and `tasks.yaml`.
- `corpus/`, `data/`, `models/`, and `.env` are local or generated assets and should not be committed.

## Build, Test, and Development Commands

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m unittest discover -s tests -v  # Run all tests
python -m app --reload                   # Serve on 127.0.0.1:8100
python main.py serve --reload            # Equivalent server entry point
```

There is no compiled build step. Use `python main.py schema check` and `python main.py ingest-split --check` to inspect changes safely; `schema apply`, `ingest-split`, and `reembed` mutate local stores.

## Coding Style & Naming Conventions

Use 4-space indentation, PEP 8, `from __future__ import annotations`, type hints, and short docstrings. Name modules and functions with `snake_case`, classes with `PascalCase`, and constants with `UPPER_SNAKE_CASE`. Keep configuration keys lowercase with underscores. No formatter, linter, or coverage threshold is configured; keep changes consistent with surrounding code.

Prefer extending `schema.yaml` and `tasks.yaml` over hard-coding corpus or task behavior. Task commands must remain argument lists and scripts must live under `scripts/` or `tools/`.

Reusable processing tasks should expose `--input <file>` and `--output <directory>`. Workflow expands file-vs-directory inputs, runs the script once per file, and computes progress/results. Scripts must not import workflow code, recurse the selected directory, or print a custom progress protocol; see `scripts/task_template.py`.

## Testing Guidelines

Tests use the standard-library `unittest` framework. Name files `tests/test_<area>.py`, classes `<Area>Tests`, and methods `test_<behavior>`. Mock external LLM and model calls, isolate filesystem writes, and add regression tests for schema, task, API, and UI behavior changes.

Run one suite with `python -m unittest tests.test_schema -v`, and run the full suite before submitting changes.

## Commit & Pull Request Guidelines

Recent history uses Conventional Commit prefixes such as `feat:`, `fix:`, and `refactor:`, followed by a concise description; keep each commit focused. Pull requests should explain the behavior change, list verification commands, link related issues, and include screenshots for UI updates. Call out schema or configuration changes and any data migration or reset requirements.

## Security & Configuration

Keep secrets in `.env`. Do not commit API keys, generated indexes, uploaded documents, or models. The management UI has no authentication and binds to loopback by default; do not expose it publicly without an access-control layer.
