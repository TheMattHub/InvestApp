# Contributing to InvestApp

InvestApp is a personal investment monitoring tool, v1.0 and evolving.
Contributions, bug reports, and ideas are welcome.

## Development setup

```
python -m venv .venv
.venv/Scripts/activate   # .venv/bin/activate on macOS/Linux
pip install -e ".[dev]"
```

Copy `.env.example` to `.env` if you need to override infrastructure settings
(port, database path, Basic Auth) — everything else can be configured from the
in-app Settings page.

## Before opening a PR

```
ruff check src/
.venv/Scripts/python.exe -m pytest tests/ -q
```

The test suite should pass. Tests marked `integration` hit live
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

## Licence and contributor agreement

InvestApp is under the [AGPL-3.0](LICENSE), and its owner also offers commercial licences. For both to
stay possible, every outside contributor accepts the [contributor agreement](CLA.md) once. You
keep the copyright to your work.

- With your first pull request, post the sentence at the end of [CLA.md](CLA.md) as a comment. A
  pull request is not merged before that.
- If you copy code from another project, name it and its licence in the pull request. MIT, BSD, ISC
  and Apache-2.0 code is fine with its notice added to
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). GPL and AGPL code from others is not, because it
  could not be part of a commercial licence.

## Reporting bugs / requesting features

Use the issue templates. For anything security-related, see
[SECURITY.md](SECURITY.md) instead of a public issue.
