# fancy-cowork

**Co-working sessions**: several people, and agents, share one live UI. One person
drives another's screen, a team fills in one form, or a support rep takes over a
visitor's request. Every action is an **intent** (visit, scroll, type, click, cursor)
that your server checks before anyone else sees it. Nothing is allowed until you say so.

Python twin of `particle-academy/fancy-cowork` (PHP) and
`@particle-academy/fancy-cowork` (Node), with the same wire format. Standard library
only, fully typed, no web framework. The browser side is in
`@particle-academy/agent-integrations`.

```python
from fancy_cowork import Cowork, Participant

ranks = {"rep": 10, "visitor": 1}
cowork = Cowork(
    # Who is this request? Your own sign-in decides. None means nobody.
    identify=lambda request: Participant(request["user"]) if request.get("user") else None,
    # May they be in this session?
    members=lambda session, who: who.ref in ranks,
    # May they do this? Abilities: start, join, drive, intent:visit, view:visitor, ...
    authorize=lambda who, ability, session, intent: True,
    # The rep outranks the visitor.
    config=lambda session: {"control": {"mode": "ranked", "rank": ranks}},
)

visitor, rep = {"user": "visitor"}, {"user": "rep"}
session = cowork.start(visitor, {"route": "/pricing"}).body["session"]
cowork.join(rep, session["id"])

visit = {"intent": {"kind": "visit", "url": "/checkout"}, "view": "visitor", "revision": 0}
print(cowork.intent(rep, session["id"], visit).status)  # 202

scroll = {"intent": {"kind": "scroll", "y": 40}, "view": "visitor", "revision": 1}
print(cowork.intent(visitor, session["id"], scroll).body["reason"])  # cowork.denied.control
```

<!-- fancy-agents-note:start -->
> **For agents.** This package is not listed on the Fancy MCP catalog server
> yet. The server, `https://ui.particle.academy/mcp` (streamable HTTP, no API key; MCP id
> `fancy-ui`), lists the released Fancy packages with install commands and
> docs. How an agent installs and uses this package is in [AGENTS.md](https://github.com/Particle-Academy/fancy-cowork-py/blob/main/AGENTS.md).
<!-- fancy-agents-note:end -->

## Install

```bash
pip install fancy-cowork
```

Python 3.11 or newer. No dependencies.

## What your app provides

| You provide | Why |
|---|---|
| **Authentication**: `identify(request)` | The package has no users, logins or guests. It believes the ref you return and nothing the client says about itself. |
| **Policy**: `members`, `authorize`, `config` | Any of them left out refuses with its name, such as `cowork.unconfigured.members`. `doctor()` lists what is missing and checks `config`. |
| **Persistence**: `store` | The default `MemoryStore` is one process and forgets everything on restart. For anything more, implement `CoworkStore` with a lock that holds across processes. |
| **Routes** | Call a handler, send back its `status`, `body` and `headers`. Limit the size of a request body before you read it. |
| **A WebSocket server** | Any Pusher-protocol server, such as Reverb or Sockudo. `PusherPublisher` publishes to it, or pass your own `broadcast`. |

## Who may drive

| `control.mode` | Rule |
|---|---|
| `baton` (default) | Only the holder acts on a view. Its owner holds it first and can always take it back. Others ask for it. |
| `ranked` | Anyone may act, but after a higher rank acts, lower ranks wait `idleMs` (3000). `scope: "session"` makes that count on every view. |
| `free` | Anyone your policy allows. The last one wins. |

Ranks come only from your `config`. Nothing a client sends changes one.

## Presence

Someone unseen for two minutes is removed, so have clients call `heartbeat` every 30
seconds. Only an accepted request counts as being seen. When the starter leaves, the session ends, unless you pass
`presence=Presence(end_when_starter_leaves=False)`. Call `prune()` from a scheduler to
end sessions that nobody touches any more.

## Safety

- **The sender is stamped by the server.** A ref someone holds under one account
  (`acting_for`) refuses everyone who presents it under another.
- **Everything has a limit**: intents, app payloads, routes, recipients, nesting,
  rates, session starts, participants. The ones a host may want to move are in `config`.
- **Visits stay on your origin.** Off-limits routes and masked fields are globs you
  list, matched in linear time.
- **Audit events never hold a value or a payload.**

What it cannot do for you: `app` payloads are the sender's own data, so validate and
escape them. `to` names who an intent is meant for, but everyone on the session's
channel receives it. In `direct` routing browsers talk to each other, and this server
only decides who may join the channel.

## Parity

The suite runs all 46 cases of the table the PHP and Node packages share, byte for
byte, and replays 2,400 operations recorded from the engine of the PHP package 0.6.0. The differences are
listed in [CONTRIBUTING.md](https://github.com/Particle-Academy/fancy-cowork-py/blob/main/CONTRIBUTING.md).
PHP's Laravel routes, tables, commands and guest tokens are not in this package.

MIT.
