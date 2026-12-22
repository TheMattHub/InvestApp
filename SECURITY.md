# Security Policy

InvestApp is a personal-use investment monitoring tool, currently v1.0.0. 
It has a single-user login, but it is not hardened for multi-tenant use, and a private
network (such as Tailscale) is safer than a public address. See "Run on an always-on
host" in [docs/guide.md](docs/guide.md) before exposing an instance beyond your local network.

## Supported versions

Only the latest commit on `main` is supported. There are no maintained
release branches yet.

## Reporting a vulnerability

Please report security issues privately via
[GitHub Security Advisories](../../security/advisories/new) for this
repository rather than opening a public issue. This lets us assess and fix
the issue before it's publicly disclosed.

Please include:

- A description of the vulnerability and its potential impact
- Steps to reproduce (or a proof of concept)
- Any suggested fix, if you have one

There's no fixed SLA — this is a solo/personal project maintained on a
best-effort basis — but reports will be acknowledged and addressed as soon
as reasonably possible.
