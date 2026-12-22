"""Mutation sweep: break one rule at a time and require the suite to notice.

A mutation that SURVIVES (the suite still passes) is a gap in the suite. Many
of these are what the PHP or Node twin does, or what plain Python does, which is
where a port drifts when nobody is looking.

    python tests/sabotage.py

Each file is restored in a `finally`. The suite's output goes to a file and the
verdict is read from the exit code, never through a pipe.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "fancy_cowork"

# (name, file, find, replace). `find` must occur exactly once.
MUTATIONS = [
    ("identity not required", "engine.py", "    if not host.identity:", "    if False:"),
    (
        "config not required",
        "engine.py",
        "    if host.config is None:\n        return",
        "    if False:\n        return",
    ),
    (
        "sender ref unchecked",
        "engine.py",
        "    if not is_ref(sender):\n        return refuse(Reasons.UNIDENTIFIED, 401)\n    return None",
        "    return None",
    ),
    ("a truthy members answer admits", "engine.py", "host.members(ref) is True else", "host.members(ref) else"),
    ("a truthy members answer admits an intent", "pipeline.py", "members(ref) is not True:", "not members(ref):"),
    (
        "a truthy authorize answer allows",
        "pipeline.py",
        "    if answer is True:\n        return allow()",
        "    if answer:\n        return allow()",
    ),
    ("a truthy allow in a dict allows", "pipeline.py", 'if answer.get("allow") is True:', 'if answer.get("allow"):'),
    ("the view ability is not asked", "pipeline.py", '        abilities.append(f"view:{ctx.view}")\n', ""),
    ("drive is not asked", "pipeline.py", "if ctx.view != ctx.sender:", "if False:"),
    (
        "nonsense from a middleware allows",
        "pipeline.py",
        "    return refuse(Reasons.MIDDLEWARE, 403)",
        "    return allow()",
    ),
    (
        "an unknown middleware is skipped",
        "pipeline.py",
        "            if entry not in _DEFAULTS:\n                raise",
        "            if entry not in _DEFAULTS:\n                continue\n                raise",
    ),
    ("recipients need not be members", "pipeline.py", '    refs.extend(ctx.envelope.get("to", ()))\n', ""),
    ("a grant target need not be a member", "pipeline.py", '        refs.append(intent["target"])\n', "        pass\n"),
    (
        "a second identity sends",
        "pipeline.py",
        '    if not same_identity(participants[ctx.sender].get("actingFor"), ctx.acting_for):',
        "    if False:",
    ),
    ("a second identity is a second tab", "pipeline.py", "    return joined == presented", "    return True"),
    (
        "a second identity leaves for someone",
        "engine.py",
        "    if refusal := identity_gate(state, sender, acting_for):\n        return Result(refusal, state)\n    after = copy.deepcopy(state)\n    events",
        "    after = copy.deepcopy(state)\n    events",
    ),
    (
        "a second identity ends the session",
        "engine.py",
        '        or identity_gate(state, sender, acting_for)\n        or _able(host, sender, "end")',
        '        or _able(host, sender, "end")',
    ),
    (
        "a second identity follows",
        "engine.py",
        "    refusal = refusal or identity_gate(state, sender, acting_for)\n    if target is not None:\n        refusal = refusal or _able",
        "    if target is not None:\n        refusal = refusal or _able",
    ),
    (
        "a second identity gets the channel",
        "server.py",
        "        if refusal := identity_gate(state, who.ref, who.acting_for):\n            return _refusal(refusal)\n",
        "",
    ),
    (
        "a second identity keeps a ref alive",
        "presence.py",
        'joined is None or not same_identity(joined.get("actingFor"), acting_for) or',
        "joined is None or",
    ),
    (
        "the sender comes from the body",
        "server.py",
        '            envelope["from"] = who.ref',
        '            envelope["from"] = given.get("from", who.ref)',
    ),
    (
        "the time comes from the body",
        "server.py",
        '            envelope["at"] = now',
        '            envelope["at"] = given.get("at", now)',
    ),
    (
        "reserved refs accepted",
        "wire.py",
        "return is_handle(value) and value not in RESERVED_REFS",
        "return is_handle(value)",
    ),
    (
        "a trailing newline passes a session id",
        "wire.py",
        "_SESSION_ID.fullmatch(value) is not None",
        're.match(r"[A-Za-z0-9_-]{1,64}$", value) is not None',
    ),
    (
        "a trailing newline passes a socket id",
        "wire.py",
        "_SOCKET_ID.fullmatch(value) is not None",
        're.match(_SOCKET_ID.pattern + "$", value) is not None',
    ),
    ("any digits pass a socket id", "wire.py", 'r"[0-9]{1,32}\\.[0-9]{1,32}"', 'r"\\d{1,32}\\.\\d{1,32}"'),
    ("nesting is unbounded", "wire.py", "    if depth <= 0:\n        return False\n", ""),
    ("NaN is a value", "wire.py", "        return is_number(value)\n    if depth", "        return True\n    if depth"),
    ("a body keeps NaN", "wire.py", ", parse_constant=_no_constant", ""),
    (
        "true is a number",
        "wire.py",
        "if isinstance(value, bool) or not isinstance(value, (int, float)):",
        "if not isinstance(value, (int, float)):",
    ),
    (
        "a relayed revision is anything",
        "wire.py",
        "    return revision is None or is_revision(revision)",
        "    return True",
    ),
    (
        "what sits beside a payload is free",
        "pipeline.py",
        'return json_bytes(intent["payload"]), json_bytes(',
        'return json_bytes(intent["payload"]), 0 * json_bytes(',
    ),
    (
        "the intent size is off by one",
        "pipeline.py",
        'rest > size["intentBytes"]',
        'rest > size["intentBytes"] + 1',
    ),
    (
        "a host middleware can change what the server keeps",
        "engine.py",
        "PreparedIntent(True, copy.deepcopy(intent), ",
        "PreparedIntent(True, intent, ",
    ),
    ("a stored route is unbounded", "engine.py", "and len(route) <= MAX_ROUTE and", "and"),
    ("a glob is a prefix match", "wire.py", " or not value.endswith(last)", ""),
    ("a backslash is a path", "wire.py", ' or "\\\\" in url', ""),
    (
        "a visit goes anywhere",
        "pipeline.py",
        'if intent["kind"] == "visit" and not is_same_origin_path(intent["url"]):',
        "if False:",
    ),
    ("a config typo is ignored", "config.py", "        if key not in keys:", "        if False:"),
    ("None is not the default", "config.py", " if item is not None}", "}"),
    ("an unknown kind is ignored", "config.py", "        if kind not in INTENT_KINDS:", "        if False:"),
    (
        "a subject may be anything",
        "config.py",
        "    if subject is not None and (not isinstance(subject, str) or not subject):",
        "    if False:",
    ),
    (
        "an empty subject passes",
        "config.py",
        "(not isinstance(subject, str) or not subject)",
        "not isinstance(subject, str)",
    ),
    ("rates unchecked", "config.py", '            number_setting(f"{group}.{name}", value)', "            pass"),
    (
        "maxParticipants unchecked",
        "config.py",
        '    number_setting("maxParticipants", config["maxParticipants"])\n',
        "",
    ),
    ("idleMs unchecked", "config.py", '        number_setting("control.idleMs", control["idleMs"])', "        pass"),
    ("a negative number passes", "wire.py", "if not is_number(value) or value < 0:", "if not is_number(value):"),
    ("presence idle_ms unchecked", "presence.py", '        number_setting("presence.idle_ms", self.idle_ms)\n', ""),
    ("presence empty_ms unchecked", "presence.py", '        number_setting("presence.empty_ms", self.empty_ms)\n', ""),
    ("publisher numbers unchecked", "publisher.py", "            number_setting(name, number)", "            pass"),
    ("body limit unchecked", "wire.py", '    number_setting("max_bytes", max_bytes)\n', ""),
    (
        "an intent is read under the lock",
        "server.py",
        "            if state is not None:\n                read =",
        "            if False:\n                read =",
    ),
    (
        "a non-member's intent is copied",
        "engine.py",
        'return sender in state["participants"] or not (middleware is None or list(middleware[:1]) == ["membership"])',
        "return True",
    ),
    (
        "a stack without membership shows the original",
        "engine.py",
        'return sender in state["participants"] or not (middleware is None or list(middleware[:1]) == ["membership"])',
        'return sender in state["participants"]',
    ),
    (
        "an unknown mode is free control",
        "config.py",
        '    _one_of(control["mode"], "control.mode", ("free", "ranked", "baton"))\n',
        "",
    ),
    (
        "an undefined predicate fails open",
        "pipeline.py",
        "            return is_deny",
        "            return not is_deny",
    ),
    (
        "deny rules are ignored",
        "pipeline.py",
        '    if any(_rule_matches(rule, ctx, intent, True) is True for rule in covering(limits["deny"])):',
        "    if False:",
    ),
    ("mask is ignored", "pipeline.py", 'if kind == "field" and any_glob(', "if False and any_glob("),
    (
        "a stale revision passes",
        "pipeline.py",
        'if owner is not None and ctx.envelope["revision"] < owner["revision"]:',
        "if False:",
    ),
    ("anyone grants the baton", "pipeline.py", 'if op in ("grant", "release") and', 'if op == "release" and'),
    ("anyone revokes the baton", "pipeline.py", 'if op == "revoke" and sender != view:', "if False:"),
    (
        "a lower rank blocks a higher one",
        "pipeline.py",
        "rank_of(ctx.config, ref) > mine",
        "rank_of(ctx.config, ref) != mine",
    ),
    ("a rank hands back late", "pipeline.py", "ctx.now - at < idle_ms and", "ctx.now - at <= idle_ms and"),
    (
        "a boolean is a rank",
        "pipeline.py",
        "    if not is_number(value):\n        return 0",
        '    if not isinstance(value, (int, float)) or value in (float("inf"), 10**400):\n        return 0',
    ),
    (
        "cursors spend the intent budget",
        "engine.py",
        '    if kind == "cursor":\n        mine["cursor"]',
        '    if kind == "cursor":\n        mine["all"] = [*mine["all"], now]\n        mine["cursor"]',
    ),
    (
        "leaving resets the rate",
        "engine.py",
        '    del after["participants"][sender]\n',
        '    del after["participants"][sender]\n    after["rate"].pop(sender, None)\n',
    ),
    ("a leaver keeps the baton", "engine.py", '            control["holder"] = view\n', ""),
    ("consent is never pending", "engine.py", 'if config["consent"] == "accept" and', "if False and"),
    ("anyone consents", "engine.py", "if sender != _subject(state, host.config):", "if False:"),
    ("audit names the view's owner", "pipeline.py", '"ref": ctx.sender}', '"ref": ctx.view or ctx.sender}'),
    (
        "expiry is a millisecond late",
        "presence.py",
        "if now - last_seen(p) >= policy.idle_ms]",
        "if now - last_seen(p) > policy.idle_ms]",
    ),
    ("the starter's leaving ends nothing", "presence.py", "if policy.end_when_starter_leaves and", "if False and"),
    (
        "a refused sweep is lost",
        "server.py",
        "                if state is not stored:\n                    self._store.write(state)\n            self._emit(events)\n            if not",
        "                if result.allowed:\n                    self._store.write(state)\n            self._emit(events)\n            if not",
    ),
    (
        "members() is not asked for a channel",
        "server.py",
        "            self._admit(state, who)\n        except",
        "            pass\n        except",
    ),
    (
        "a refused request counts as being seen",
        "server.py",
        "                    kept = expire(stored, now, self._presence)",
        "                    kept = swept",
    ),
    (
        "a refused channel counts as being seen",
        "server.py",
        "            if answer.status != 200:\n                swept",
        "            if False:\n                swept",
    ),
    (
        "a channel does not count as being seen",
        "server.py",
        "            if answer.status != 200:\n                swept",
        "            if True:\n                swept",
    ),
    (
        "any participant channel is admitted",
        "server.py",
        "        if channel == own:",
        "        if channel.startswith(_PARTICIPANT_PREFIX):",
    ),
    (
        "an ended session's channel is admitted",
        "server.py",
        '        if state["state"] == "ended":\n            return _no(410, Reasons.ENDED)\n',
        "",
    ),
    (
        "a host error leaks as success",
        "server.py",
        "return _no(500, Reasons.HOST_ERROR)",
        "return _no(200, Reasons.HOST_ERROR)",
    ),
    (
        "a failed broadcast is a 500",
        "server.py",
        '            logger.warning("fancy-cowork: `%s` on',
        '            raise\n            logger.warning("fancy-cowork: `%s` on',
    ),
    (
        "a failure quotes the exception",
        "server.py",
        "str(error) if isinstance(error, PublishError) else type(error).__name__",
        "str(error)",
    ),
    (
        "starts are counted without a lock",
        "store.py",
        "            self._starts.append((at, ref))\n            return True",
        "            return True",
    ),
    (
        "the store hands out its own state",
        "store.py",
        "return copy.deepcopy(self._sessions.get(session_id))",
        "return self._sessions.get(session_id)",
    ),
    (
        "a sent request is sent again",
        "publisher.py",
        "            except (OSError, http.client.HTTPException) as error:\n                raise PublishError(",
        "            except (OSError, http.client.HTTPException) as error:\n                return None, None\n                raise PublishError(",
    ),
    ("the wait budget is ignored", "publisher.py", " or waited + wait > self._budget_ms", ""),
    ("a 401 is retried", "publisher.py", "retryable = status is None or status in _RETRYABLE", "retryable = True"),
    ("the event size is unchecked", "publisher.py", "if size > MAX_DATA_BYTES:", "if False:"),
    ("a malformed socket id is signed", "pusher.py", "    if not is_socket_id(socket_id):", "    if False:"),
    ("any channel may hold a colon", "pusher.py", "    if _CHANNEL.fullmatch(channel) is None:", "    if False:"),
    (
        "a host middleware can change what is kept",
        "engine.py",
        "shown = copy.deepcopy(intent) if read else intent",
        "shown = intent",
    ),
    (
        "a participant channel may hold a colon",
        "pusher.py",
        r"participant\.[A-Za-z0-9_=@,.;-]+|",
        r"participant\.[A-Za-z0-9_=@,.;:-]+|",
    ),
    ("channel names collide", "pusher.py", 'rb"[^A-Za-z0-9_@,.;-]"', 'rb"[^A-Za-z0-9_=@,.;-]"'),
    (
        "the old channel name is not explained",
        "server.py",
        '{"reason": Reasons.CHANNEL, "channel": own}',
        '{"reason": Reasons.CHANNEL}',
    ),
    ("dot segments open", "wire.py", " or has_dot_segment(url):", ":"),
    ("encoded dots are missed", "wire.py", 're.sub("%2e", ".", route_of(url), flags=re.IGNORECASE)', "route_of(url)"),
    ("encoded separators are missed", "wire.py", "|%2f|%5c", ""),
    ("a path parameter hides a dot segment", "wire.py", 'part.split(";", 1)[0] in', "part in"),
    ("a rule compares the raw route", "pipeline.py", "canonical_route(route)):", "route):"),
    ("a rule compares its raw glob", "pipeline.py", "canonical_route(glob, rule=True)", "glob"),
    ("a double slash tells routes apart", "wire.py", 'rb"/{2,}"', 'rb"/{9,}"'),
    (
        "an unreadable route misses a deny rule",
        "pipeline.py",
        "        if has_dot_segment(route):",
        "        if False:",
    ),
    ("rules never cover a kind without a view", "pipeline.py", ' or kind in rule.get("kinds", ())]', "]"),
    ("rules cover every kind", "pipeline.py", 'if is_view_kind(kind) or kind in rule.get("kinds", ())]', "]"),
    (
        "a cursor rule reads the sender's route",
        "pipeline.py",
        '    if intent["kind"] == "cursor":\n        return route_of',
        "    if False:\n        return route_of",
    ),
    ("leave needs a valid config", "server.py", "            if needed:\n                raise", "            raise"),
    ("join goes on without a valid config", "server.py", "            if needed:\n                raise\n", ""),
    ("doctor ignores the config", "server.py", 'not unbound and config in ("ok", "not checked")', "not unbound"),
]


def run_suite() -> int:
    with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as log:
        path = log.name
    with open(path, "w", encoding="utf-8") as out:
        code = subprocess.call(
            [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"],
            cwd=ROOT,
            stdout=out,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"},
        )
    os.unlink(path)
    return code


def main() -> int:
    if run_suite() != 0:
        print("The unmutated suite fails; fix that before reading any mutation result.")
        return 1
    survived = []
    for name, file, find, replace in MUTATIONS:
        target = SRC / file
        original = target.read_bytes()
        source = original.decode("utf-8")
        if source.count(find) != 1:
            print(f"STALE  {name}: the text to mutate occurs {source.count(find)} times in {file}")
            survived.append(name)
            continue
        try:
            target.write_bytes(source.replace(find, replace).encode("utf-8"))
            code = run_suite()
        finally:
            target.write_bytes(original)
        # 1 is "tests failed". Anything else (a collection error) proves nothing.
        caught = code == 1
        print(f"{'caught' if caught else f'SURVIVED ({code})':8} {name}")
        if not caught:
            survived.append(name)
    print(f"\n{len(MUTATIONS) - len(survived)} of {len(MUTATIONS)} mutations caught")
    return 1 if survived else 0


if __name__ == "__main__":
    raise SystemExit(main())
