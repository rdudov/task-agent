"""Keep test launches from waking a real coordinator session.

A launch records the tmux pane it was typed from (`TMUX_PANE`, or an explicit
`TASK_AGENT_WAKE`) and types its ending into that pane. Tests that run a real
foreground launch would otherwise inherit the pane of whoever runs the suite and
send that coordinator a `[task-runner]` message about a fixture task. Tests
that exercise the wake set these variables themselves.
"""

import pytest

WAKE_VARIABLES = ("TMUX", "TMUX_PANE", "TASK_AGENT_WAKE")


@pytest.fixture(autouse=True)
def no_inherited_wake_target(monkeypatch):
    for name in WAKE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
