# Contributing to fancy-cowork (Python)

Notes for anyone, human or agent, working ON this package's code. How to USE the
package is in [AGENTS.md](./AGENTS.md); what it is, is in [README.md](./README.md).
`CLAUDE.md` is a symlink to this file, so Claude Code reads these notes when it
works in this repo.

The Python twin of `particle-academy/fancy-cowork` (PHP, the reference) and
`@particle-academy/fancy-cowork` (Node). Process rules live in the envelope's
`RULES.md` and are not repeated here.

## Where things are

- `wire.py`: what a valid intent, ref, route and glob are, and how sizes are
  measured. Everything here reads untrusted input.
- `engine.py`: one pure function per operation. State in, `Result` out.
- `pipeline.py`: the ten default middleware, `EngineHost` and control.
- `presence.py`: who is still here, and when a session is abandoned. Pure.
- `config.py`, `reasons.py`, `types.py`: the defaults, the refusals, the shapes.
- `server.py`: `Cowork`, which calls your contracts, holds the lock, writes, and only
  then emits and broadcasts. `store.py` is the storage port and `MemoryStore`.
- `pusher.py` signs, `publisher.py` sends.
- `scripts/generate_fixtures.php` writes `tests/fixtures/php-reference.json`.

## Invariants a change must keep

- **The shared table decides.** `conformance/cowork-v1.json` is byte for byte the PHP
  and Node packages' file, and each suite asserts the same SHA-256. Change it in all of
  them or in none. It is not in fancy-conformance. The same goes for
  `conformance/cowork-limits-v1.json`: urls, route rules, which kinds a rule covers,
  channel names, and what a config becomes or why it is refused.
- **PHP is the reference** where the table is silent. Never write an answer into the
  fixture by hand. Add the input to the generator, run it, and commit both files:

  ```bash
  php scripts/generate_fixtures.php ../fancy-cowork-php
  ```

  The file records the PHP commit it came from. Use a released one: it is `v0.6.0` now.
- **Every unbound contract refuses with its name**, and only `True` or
  `{"allow": True}` allows.
- **Nothing in a body names the sender, the time, a rank or an account.**
- **A refusal returns the state it was given**, and no events.
- **No work in proportion to a body is done while the session's lock is held.**
  `prepare_intent` checks, copies and measures an intent before it, and only for someone
  whose intent will be read.
- **Nothing is emitted or broadcast while the session's lock is held.** A failure after
  the write is reported and never becomes a 500: the change is already kept.
- **No event, log line or error holds a value, a payload or a secret.**
- **No regular expression that can backtrack, and no recursion without a limit.**
- **Keys on the wire and in the store are camelCase**, as in the twins. Only the Python
  API is snake_case.
- **Zero runtime dependencies**, proven by a CI job.

## Where this port leaves PHP, on purpose

The three packages agree on who may act on a ref, on what the size limits cover, on
globs, routes, revisions, socket ids and control modes. What is stricter here:

- **A key nobody knows at the top of a config or in `control` raises.** PHP and Node ignore
  one there; in `limits`, `rate`, `size` and a rule all of them raise.
- **A `heartbeat` without `members` is refused**, as in Node. PHP answers 204.
- **Spent rate times of people who left are dropped** after a minute.
- **A refused request does not count as being seen**, as in Node. In PHP 0.6.0 it does; PHP
  changes in its next release. The recorded fixture covers the engine, which has no
  presence, so nothing in it differs.
- **Being let into the session's channel counts as being seen.** In PHP and Node it does not.

Also different, because the languages are:

- PHP casts numeric strings in a config, for `env()`. Here and in Node they raise.
- Numbers are measured as JavaScript writes them (`1e+25`), as in Node.
- Counting and recording a start is one call to the store (`claim_start`). PHP locks a row
  and Node takes the store's start lock, if it has one.

Not ported: PHP's guest tokens, Laravel routes, tables, commands and audit table.

## Where PHP and Node disagree

This port does what PHP does:

- Lengths count characters here, UTF-16 units in Node.
- U+0085 and U+180E are refused in a url here, allowed in Node.
- Reading a session (`sync`) counts as being seen. In Node it does not.
- A caller who returns after `idle_ms` is seen first and swept second, so they stay.
  Node removes them first.
- When a baton holder expires, `PeerLeft` comes before `ControlChanged`. Node reverses it.
- Joining twice broadcasts nothing. Node broadcasts again.
- `activate` also broadcasts `cowork.session`. Node sends only `cowork.activated`.
- The publisher retries 5xx and unopened connections, not only a 429.
- The starter's `attributes` are kept. Node drops them.

## Testing

```bash
python -m venv .venv && .venv/Scripts/python -m pip install -e . --group dev
pytest
python tests/sabotage.py    # every mutation must be caught
ruff check . && ruff format --check . && mypy
```

The suite needs nothing but this repo. A missing, empty or changed shared table fails it.

## Changelog

Update `CHANGELOG.md` in the same commit as the change.
