#!/usr/bin/env python3
"""Wake the session that launched a task when one of its runs ends.

A coordinator that launches executors should wait for an event rather than poll
them. The event is the end of a run, and the supervising watcher is the process
that sees it, so the watcher sends one short message into the coordinator's own
session: which task, which run, how it ended, and where the summary lives. The
coordinator then reads the summary file, not the run log.

The session is the terminal pane the launch command was typed from. An
interactive Codex or Claude session runs inside tmux, and every command it
runs inherits `TMUX` and `TMUX_PANE`, so the launch records that pane without
the caller naming it. `TASK_AGENT_WAKE=tmux:<pane>` names one explicitly; a
launch from no pane at all (a background tick, a cron job) keeps the target an
earlier launch of the same task recorded, or has none.

Delivery is idempotent per run, and the watcher is not the only way it can
happen. A watcher can die, or tmux can be unreachable at that instant, and then
the event is lost. `sweep` is the model-free safety net: run on a timer, it finds
every task whose latest run is over -- no live child or watcher under the
recorded kernel identity -- and whose coordinator was not told yet, and tells it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

TARGET_RECORD = ".runner/wake-target.json"
WAKE_LEDGER = ".runner/wake.jsonl"
DELIVERED = "delivered"
TARGET_GONE = "target_gone"
FAILED = "failed"
SUMMARY_FILES = ("report.md", "status.json")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _tmux(socket: str | None, *arguments: str) -> subprocess.CompletedProcess[str]:
    executable = shutil.which("tmux") or "tmux"
    command = [executable, *(["-S", socket] if socket else []), *arguments]
    return subprocess.run(command, capture_output=True, text=True, timeout=15)


def _pane_pid(socket: str | None, pane: str) -> str | None:
    try:
        shown = _tmux(socket, "display-message", "-p", "-t", pane, "#{pane_id} #{pane_pid}")
    except (OSError, subprocess.SubprocessError):
        return None
    parts = shown.stdout.split()
    if shown.returncode != 0 or len(parts) != 2 or parts[0] != pane:
        return None
    return parts[1]


def detect_target(env: dict[str, str] | None = None) -> dict[str, Any] | None:
    """The coordinator session this launch was typed from, if there is one."""
    env = dict(os.environ if env is None else env)
    explicit = env.get("TASK_AGENT_WAKE", "").strip()
    socket = env.get("TMUX", "").split(",")[0] or None
    pane = env.get("TMUX_PANE", "").strip()
    if explicit:
        kind, _, value = explicit.partition(":")
        if kind != "tmux" or not value:
            raise ValueError(f"TASK_AGENT_WAKE must be tmux:<pane>, got {explicit!r}")
        pane = value
    if not pane:
        return None
    pane_pid = _pane_pid(socket, pane)
    if pane_pid is None:
        return None
    # The pane's own process id tells a recycled pane id (after a tmux server
    # restart) from the session that actually launched this task.
    return {"kind": "tmux", "socket": socket, "pane": pane, "pane_pid": pane_pid}


def remember_target(task_dir: Path, target: dict[str, Any] | None) -> None:
    """Keep the latest launching session; a launch from no session keeps the old one."""
    if not target:
        return
    path = task_dir / TARGET_RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**target, "recorded_at": _now()}, indent=2) + "\n", encoding="utf-8")


def _ledger(task_dir: Path) -> list[dict[str, Any]]:
    try:
        lines = (task_dir / WAKE_LEDGER).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    entries = []
    for line in lines:
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            entries.append(value)
    return entries


def _append(task_dir: Path, entry: dict[str, Any]) -> None:
    with (task_dir / WAKE_LEDGER).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")


def run_key(meta: dict[str, Any]) -> str | None:
    value = meta.get("child_started_at") or meta.get("started_at")
    return str(value) if value else None


def settled(task_dir: Path, key: str) -> bool:
    return any(
        entry.get("run") == key and entry.get("outcome") in {DELIVERED, TARGET_GONE}
        for entry in _ledger(task_dir)
    )


def message(task_dir: Path, meta: dict[str, Any], *, lost: bool = False) -> str:
    status = _read_json(task_dir / "status.json")
    role = meta.get("review_kind") and "review" or "author"
    state = status.get("state") or "unknown"
    step = " ".join(str(status.get("current_step") or "").split())[:300]
    summary = next(
        (str(task_dir / name) for name in SUMMARY_FILES if (task_dir / name).is_file()),
        str(task_dir / "status.json"),
    )
    how = (
        "its processes are gone and the watcher did not report the end"
        if lost
        else f"it ended as `{state}`"
    )
    return (
        f"[task-runner] Task {task_dir.name}: the {meta.get('runner') or ''} {role} run "
        f"that started {meta.get('child_started_at') or 'earlier'} is over; {how}. "
        f"Status: {step or state}. Summary: {summary}. Read the summary, not the run log, "
        "then continue the program from your state file."
    )


def deliver(target: dict[str, Any], text: str) -> tuple[str, str]:
    """Type one message into the coordinator's pane and submit it."""
    socket, pane = target.get("socket"), str(target.get("pane") or "")
    current = _pane_pid(socket, pane)
    if current is None:
        return TARGET_GONE, f"tmux pane {pane} no longer exists"
    if target.get("pane_pid") and current != str(target["pane_pid"]):
        return TARGET_GONE, f"tmux pane {pane} now belongs to another process"
    try:
        typed = _tmux(socket, "send-keys", "-t", pane, "-l", text)
        # A terminal UI that takes fast input as a paste turns an immediate Enter
        # into a newline; a short pause makes it the submit key again.
        time.sleep(1.0)
        submitted = _tmux(socket, "send-keys", "-t", pane, "Enter")
    except (OSError, subprocess.SubprocessError) as exc:
        return FAILED, f"tmux could not deliver: {exc}"
    if typed.returncode or submitted.returncode:
        return FAILED, (typed.stderr or submitted.stderr or "tmux send-keys failed").strip()
    return DELIVERED, f"message typed into tmux pane {pane}"


def wake(
    task_dir: Path,
    meta: dict[str, Any],
    *,
    source: str,
    lost: bool = False,
    send: Callable[[dict[str, Any], str], tuple[str, str]] = deliver,
) -> dict[str, Any] | None:
    """Tell the coordinator about this run once; `None` when there is nobody to tell."""
    target = _read_json(task_dir / TARGET_RECORD)
    key = run_key(meta)
    if not target or not key or settled(task_dir, key):
        return None
    outcome, detail = send(target, message(task_dir, meta, lost=lost))
    entry = {
        "run": key,
        "at": _now(),
        "source": source,
        "outcome": outcome,
        "detail": detail,
        "pane": target.get("pane"),
    }
    _append(task_dir, entry)
    return entry


def sweep(
    tasks_root: Path,
    *,
    live: Callable[[Path], Iterable[Any]],
    hours: float = 72.0,
    send: Callable[[dict[str, Any], str], tuple[str, str]] = deliver,
) -> list[dict[str, Any]]:
    """Wake coordinators whose run ended without the watcher telling them."""
    horizon = time.time() - timedelta(hours=hours).total_seconds()
    results = []
    for target_path in sorted(tasks_root.glob("*/" + TARGET_RECORD)):
        task_dir = target_path.parent.parent
        meta_path = task_dir / ".runner" / "runner.json"
        try:
            if meta_path.stat().st_mtime < horizon:
                continue
        except OSError:
            continue
        meta = _read_json(meta_path)
        key = run_key(meta)
        if not key or settled(task_dir, key) or list(live(task_dir)):
            continue
        entry = wake(
            task_dir, meta, source="sweep", lost=not meta.get("finished_at"), send=send
        )
        if entry:
            results.append({"task": task_dir.name, **entry})
    return results
