"""The examples in the docs run, and say what they print."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from fancy_cowork import DEFAULT_CONFIG, Cowork

ROOT = Path(__file__).resolve().parent.parent


def python_blocks(name: str) -> list[str]:
    return re.findall(r"```python\n(.*?)```", (ROOT / name).read_text(encoding="utf-8"), re.DOTALL)


def test_the_readme_example_prints_what_it_says(capsys: pytest.CaptureFixture[str]) -> None:
    [block] = python_blocks("README.md")
    exec(compile(block, "README.md", "exec"), {})
    assert capsys.readouterr().out.split() == re.findall(r"print\(.*  # (\S+)", block)


def test_the_agents_example_builds_an_app_with_everything_bound() -> None:
    [block] = python_blocks("AGENTS.md")
    names: dict[str, Any] = {}
    exec(compile(block, "AGENTS.md", "exec"), names)
    policy = SimpleNamespace(may_be_in=lambda *_: True, may_do=lambda *_: True)
    app = names["build"]({"app_id": "1", "key": "k", "secret": "s"}, lambda request: None, policy)
    assert isinstance(app, Cowork)
    assert app.doctor().ok


def test_the_agents_guide_names_every_setting_and_handler() -> None:
    guide = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    settings = [*DEFAULT_CONFIG, *DEFAULT_CONFIG["rate"], *DEFAULT_CONFIG["size"], *DEFAULT_CONFIG["limits"]]
    assert [name for name in settings if f"`{name}`" not in guide] == []
    handlers = [
        "create",
        "sync",
        "join",
        "activate",
        "follow",
        "leave",
        "end",
        "consent",
        "heartbeat",
        "intent",
        "auth",
    ]
    assert [name for name in handlers if f"`{name}" not in guide] == []
