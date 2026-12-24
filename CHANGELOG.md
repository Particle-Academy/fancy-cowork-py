# Changelog

All notable changes to `fancy-cowork` (the Python twin) are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

> **Pre-1.0: breaking changes land in MINOR releases.** Read this file before
> upgrading a minor.

## [Unreleased]

### Changed

- **Docs:** the README and `AGENTS.md` say this package is on the Fancy MCP catalog
  server, which it now is. No code changed; nothing to do.

## [0.1.0] - 2026-12-23

First release, as 0.1.0.

### Added

**What it does**

- **`Cowork`**, the handlers for a co-working session: `create`, `start`, `request`,
  `activate`, `join`, `consent`, `leave`, `end`, `follow`, `intent`, `heartbeat`, `sync`,
  `authorize_channel`, `auth`, `prune` and `doctor`. No web framework is assumed.
- **The engine** as pure functions (`evaluate_intent`, `evaluate_join` and the rest), with
  ten default middleware: baton, ranked and free control, consent, limits, masking, rates,
  sizes and audit events.
- **`CoworkStore`**, the storage port, with `MemoryStore` for one process.
- **`Presence`**: idle people are removed and abandoned sessions end.
- **`PusherPublisher`, `sign_channel` and `participant_channel`**, for any Pusher-protocol
  server.
- **`read_body`**, a bounded and strict JSON reader for request bodies.
- **`doctor()`**, which lists the contracts you have not bound and tries your `config` on a
  sample session.

**Security behaviour**

- Nothing is allowed until you say so: an unbound contract refuses with its name, and only
  `True` or `{"allow": True}` allows.
- The server stamps the sender. A second identity on someone's ref is refused.
- A setting that is not what it must be raises: a misspelt name or value, a `subject` that
  is not text, a limit that is not a finite number of 0 or more. `leave` and `heartbeat` work
  whatever the config says.
- Visits stay on your origin and have no `.` or `..` part. Route rules cover every spelling
  of a path, and globs are matched in linear time.
- A participant's own channel has a name no other ref can share, and only channel names the
  Pusher protocol allows are signed.
- A long intent is checked, copied and measured before its session is locked.
- Someone `members` stops admitting is refused at once, and leaves the list when idle.
- No event, log line or error holds a value, a payload or a secret.

**Defaults**

- Control is `baton`, consent is `notify`, routing is through the server, and a session holds
  at most 16 people.
- Per person: 10 intents, 1 visit and 10 cursors a second, 30 `app` intents and 5 session
  starts a minute.
- An intent is at most 8 KB, an `app` payload 16 KB, and a body read by `read_body` 128 KB.
- Someone unseen for 2 minutes is removed. A session ends with its starter, or after 10
  minutes with nobody in it.

**Next to the PHP and Node packages**

- The wire format, reasons and decisions are the same as in `particle-academy/fancy-cowork`
  0.6.0 and `@particle-academy/fancy-cowork` 0.4.0. The suite runs their shared tables and
  2,400 operations recorded from the PHP engine.
- An unknown key at the top of a config or in `control` raises here, and is ignored there.
- A refused request does not count as being seen, as in Node. In PHP 0.6.0 it does.
- PHP's guest tokens, Laravel routes, tables, commands and audit table are not here.
- The rest is in [CONTRIBUTING.md](https://github.com/Particle-Academy/fancy-cowork-py/blob/main/CONTRIBUTING.md).

**Dependencies**

- None at run time. `pytest`, `ruff` and `mypy` for development.
