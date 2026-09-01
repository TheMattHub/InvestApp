# Contributing to InvestApp

InvestApp is a personal investment monitoring tool, pre-1.0 and evolving.
Contributions, bug reports, and ideas are welcome.

## Development setup

```
python -m venv .venv
.venv/Scripts/activate   # .venv/bin/activate on macOS/Linux
pip install -e ".[dev]"
```

Copy `.env.example` to `.env` if you need to override infrastructure settings
(port, database path, Basic Auth) — everything else can be configured from the
in-app Config page.

## Before opening a PR

```
ruff check src/
.venv/Scripts/python.exe -m pytest tests/ -q
```

The test suite (157 tests) should pass. Tests marked `integration` hit live
external APIs (Yahoo, Stooq, FRED, RSS) and are excluded by default; run them
with `pytest -m integration` only if you're validating an upstream data
contract, not as part of routine PR checks.

## Guidelines

- Match the existing code style (see `CLAUDE.md` for architecture notes and
  conventions) rather than introducing a new pattern.
- Keep changes focused — small, reviewable PRs over large ones.
- Add or update tests for behavior changes.
- Open an issue first for anything beyond a small fix, so we can align on
  approach before you invest the time.

## Reporting bugs / requesting features

Use the issue templates. For anything security-related, see
[SECURITY.md](SECURITY.md) instead of a public issue.
