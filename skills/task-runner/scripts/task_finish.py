#!/usr/bin/env python3
"""Whether a task is finished in fact, not only reviewed: the finish check.

`task_completion` owns the completion decision and calls this as one gate; the
task metadata owner (`tasks_index.py set-status ... completed`) calls it before
it writes `completed`, so every entry point that closes a task -- the task
runner, a product session, a direct session, a session on another machine --
meets the same check at the one command that closes a task.

Five questions are asked, each from an owner that already exists:

1. delivered -- the task's registered deliverables pass `deliverables.py`.
   Only files registered in the task are asked about: whether a letter or a
   message reached the person has no owner that answers before the close (the
   delivery receipts are written by the completion notice, after it), so it is
   not asked here;
2. released -- the task's Git work passes `git_publication`, and every product
   from the installation's product table whose repository this task wrote has
   that work installed where the table says, with its services started after it;
3. preserved -- the task directory and each installation lie under a backup
   root the table declares for their machine;
4. cleaned up -- the task has its inventory of temporary things
   (`finish.json` `temporary`, written empty by the task creator) and nothing in
   it is still there. A missing inventory is refused only for tasks numbered
   from the table's `finish_record_required_from_task` on -- the first number
   allocated after the installation began writing it -- so tasks that predate
   the inventory close as before;
5. remainder -- whatever is left on purpose is written down with what it is,
   who owns it and the event that brings it back (`finish.json` `remainder`).

What is left on purpose is reported separately as a wait, never as a problem:
the person reading the refusal must see what was forgotten apart from what is
being waited for. A remainder that names a product excuses that product's
release; a temporary item with `keep` is a wait instead of a problem.

The product table is installation data. It is read from
`TASK_AGENT_PRODUCTS_FILE`, else `products.json` at the root of the workspace
that holds `tasks/`. Without one, the release and preservation questions have
nothing to compare against and are not asked; the other three still are.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import socket
import subprocess
import uuid
from pathlib import Path
from typing import Any

try:
    from . import deliverables, git_publication, temporary_probe
except ImportError:  # Standalone source-module execution in repository tests.
    import deliverables  # type: ignore[no-redef]
    import git_publication  # type: ignore[no-redef]
    import temporary_probe  # type: ignore[no-redef]


FINISH_RECORD_NAME = "finish.json"
PRODUCTS_FILE_ENV = "TASK_AGENT_PRODUCTS_FILE"
PRODUCTS_FILE_NAME = "products.json"
REMOTE_TIMEOUT_SECONDS = 20
TEMPORARY_KINDS = ("path", "tmux", "unit", "pid")
REMAINDER_FIELDS = ("what", "owner", "return_event")
REQUIRED_FROM_FIELD = "finish_record_required_from_task"


class _Host:
    """Run a command on the machine a record names, here or over ssh."""

    def __init__(self, name: str | None, table: dict[str, Any]):
        hosts = table.get("hosts") if isinstance(table.get("hosts"), dict) else {}
        this_machine = next(
            (
                host_name
                for host_name, config in hosts.items()
                if isinstance(config, dict)
                and socket.gethostname() in config.get("hostnames", [])
            ),
            None,
        )
        # Prefer exact names, and otherwise resolve case variants in the table.
        if name is not None and name not in hosts:
            name = next((key for key in hosts if key.casefold() == name.casefold()), name)
        # No name means the machine this check runs on.
        self.name = name or this_machine or "local"
        self.local = self.name in {this_machine, "local", "localhost", socket.gethostname()}
        config = hosts.get(self.name, {})
        self.config = config if isinstance(config, dict) else {}

    def ssh(self, argv: list[str]) -> list[str]:
        return [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            f"ConnectTimeout={REMOTE_TIMEOUT_SECONDS // 2}",
            "--",
            str(self.config.get("ssh") or self.name),
            shlex.join(argv),
        ]

    def run(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        command = argv if self.local else self.ssh(argv)
        try:
            return subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                timeout=REMOTE_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return subprocess.CompletedProcess(command, 255, "", str(exc))

    def unreachable(self, result: subprocess.CompletedProcess[str]) -> bool:
        return not self.local and result.returncode == 255


def _read_json(path: Path) -> tuple[dict[str, Any], str | None]:
    if not path.is_file():
        return {}, None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {}, f"{path} cannot be read: {exc}"
    # A record without `schema_version` is read as version 1: refusing a close
    # over a missing version line would stop ordinary work for a formality.
    if not isinstance(value, dict) or value.get("schema_version", 1) != 1:
        return {}, f"{path} is not a version 1 record"
    return value, None


def _missing_record_problem(task_dir: Path, table: dict[str, Any]) -> str | None:
    """A task created after the inventory became mandatory has to carry one."""
    first = table.get(REQUIRED_FROM_FIELD)
    if not isinstance(first, int) or (task_dir / FINISH_RECORD_NAME).exists():
        return None
    number = re.match(r"(\d+)-", task_dir.name)
    if number is None or int(number.group(1)) < first:
        return None
    return (
        f"{FINISH_RECORD_NAME} is missing: task {int(number.group(1))} was created after "
        "every new task began keeping its inventory of temporary things there. "
        "Write what this task created and on which machine under `temporary` (an "
        "empty list when it created nothing), and what is left on purpose under "
        "`remainder`"
    )


def products_path(task_dir: Path) -> Path:
    configured = os.environ.get(PRODUCTS_FILE_ENV)
    if configured:
        return Path(configured).expanduser()
    return task_dir.resolve().parents[1] / PRODUCTS_FILE_NAME


def _repository_slug(url: str) -> str | None:
    """`owner/name` of a hosted remote, from any of its URL spellings."""
    match = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?/?$", url.strip())
    return match.group(1).lower() if match else None


def _git(repository: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )


def _remainder(record: dict[str, Any]) -> tuple[list[str], list[str], set[str]]:
    """Validated remainder: (problems, waits, products whose release is excused)."""
    problems: list[str] = []
    waits: list[str] = []
    excused: set[str] = set()
    entries = record.get("remainder", [])
    if not isinstance(entries, list):
        return [f"{FINISH_RECORD_NAME} `remainder` is not a list"], [], set()
    for entry in entries:
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(field), str) and entry[field].strip()
            for field in REMAINDER_FIELDS
        ):
            problems.append(
                f"{FINISH_RECORD_NAME} has a remainder entry without a non-empty "
                "`what`, `owner` and `return_event`: "
                + json.dumps(entry, ensure_ascii=False)[:200]
            )
            continue
        waits.append(
            f"{entry['what']} — {entry['owner']}, returns on: {entry['return_event']}"
        )
        if isinstance(entry.get("product"), str):
            excused.add(entry["product"])
    return problems, waits, excused


def _remote_receipt(
    host: _Host, request_id: str, rows: list[tuple[int, str, str | int]],
) -> list:
    if "inventory_command" in host.config:
        command = host.config["inventory_command"]
        if not isinstance(command, list) or not command or not all(
            isinstance(arg, str) and arg and "\0" not in arg for arg in command
        ):
            raise ValueError("invalid inventory_command in the product table")
    else:
        command = host.ssh(["python3", "-"])
    try:
        source = Path(temporary_probe.__file__).read_text(encoding="utf-8")
        source += f"\nreply(*{ascii((request_id, host.name, rows))})\n"
        result = subprocess.run(
            command, input=source, capture_output=True, encoding="utf-8",
            timeout=REMOTE_TIMEOUT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("inventory probe timed out") from exc
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"inventory probe failed: {exc}") from exc
    if result.returncode:
        diagnostic = " ".join(result.stderr.split())[:240]
        raise ValueError(
            f"inventory probe exited {result.returncode}" + (f": {diagnostic}" if diagnostic else "")
        )
    try:
        receipt = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("missing or unreadable inventory receipt") from exc
    if not isinstance(receipt, list) or len(receipt) != 3 or receipt[:2] != [request_id, host.name]:
        raise ValueError("inventory receipt does not match this host and request")
    results = receipt[2]
    if not isinstance(results, list) or len(results) != len(rows):
        raise ValueError("incomplete or oversized inventory receipt")
    for result_row, (index, _, _) in zip(results, rows):
        if not isinstance(result_row, list) or len(result_row) != 3:
            raise ValueError("malformed inventory receipt row")
        received_index, state, reason = result_row
        if type(received_index) is not int or received_index != index:
            raise ValueError("unexpected, repeated or out-of-order inventory receipt row")
        if state == "unknown" and isinstance(reason, str) and reason:
            continue
        if state not in ("present", "absent") or reason is not None:
            raise ValueError("invalid state in inventory receipt")
    return results


def _pid(value: Any) -> int:
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        digits = value.lstrip("0")
        value = int(digits) if 0 < len(digits) <= 10 else 0
    if type(value) is not int or not 0 < value <= 2**31 - 1:
        raise ValueError("expected a positive PID")
    return value


def _session_or_unit(host: _Host, kind: str, value: str) -> tuple[str, str | None]:
    if kind == "tmux":
        result = host.run(["tmux", "has-session", "-t", f"={value}"])
        present = result.returncode == 0
    else:
        result = host.run(["systemctl", "show", "-p", "LoadState", "--value", "--", value])
        present = result.returncode == 0 and result.stdout.strip() != "not-found"
    if host.unreachable(result):
        return "unknown", "the machine did not answer"
    return ("present" if present else "absent"), None


def _temporary(
    record: dict[str, Any], table: dict[str, Any],
) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    """Collect fresh observations and apply keep and closure rules to each row."""
    problems: list[str] = []
    waits: list[str] = []
    items = record.get("temporary", [])
    if not isinstance(items, list):
        return [f"{FINISH_RECORD_NAME} `temporary` is not a list"], [], []
    inventory: list[dict[str, Any]] = []
    batches: dict[str, tuple[_Host, list[tuple[int, str, str | int]]]] = {}
    for index, item in enumerate(items):
        entry: dict[str, Any] = {"index": index}
        inventory.append(entry)
        kinds = [kind for kind in TEMPORARY_KINDS if isinstance(item, dict) and kind in item]
        try:
            if len(kinds) != 1:
                raise ValueError(f"expected exactly one of {', '.join(TEMPORARY_KINDS)}")
            kind = kinds[0]
            entry["kind"] = kind
            name = item.get("host")
            if name is not None and (
                not isinstance(name, str) or not name or name.startswith("-") or "\0" in name
            ):
                raise ValueError("invalid host name")
            host = _Host(name, table)
            value = item[kind]
            if kind == "pid":
                value = _pid(value)
            elif not isinstance(value, str) or not value or "\0" in value:
                raise ValueError(f"invalid {kind} name")
        except ValueError as exc:
            entry.update(state="unknown", reason=str(exc))
            continue
        entry["host"] = host.name
        if kind in ("path", "pid") and not host.local:
            _, rows = batches.setdefault(host.name, (host, []))
            rows.append((index, kind, value))
        else:
            state, reason = (
                temporary_probe.probe(kind, value) if kind in ("path", "pid")
                else _session_or_unit(host, kind, value)
            )
            entry.update(state=state, reason=reason)

    for host, rows in batches.values():
        request_id = uuid.uuid4().hex
        try:
            results = _remote_receipt(host, request_id, rows)
        except ValueError as exc:
            results = [(index, "unknown", str(exc)) for index, _, _ in rows]
        for index, state, reason in results:
            inventory[index].update(state=state, reason=reason, request_id=request_id)

    for entry, item in zip(inventory, items):
        if entry["state"] == "absent":
            continue
        where = f"{FINISH_RECORD_NAME} temporary row {entry['index'] + 1}"
        if "host" in entry and "kind" in entry:
            kind = entry["kind"]
            where += f" ({kind} {item[kind]} on {entry['host']})"
        if entry["state"] == "unknown":
            problems.append(f"{where}: whether it is gone is unknown ({entry['reason']})")
            continue
        keep = item.get("keep")
        if isinstance(keep, dict) and all(
            isinstance(keep.get(field), str) and keep[field].strip()
            for field in ("owner", "return_event")
        ):
            entry["state"] = "kept"
            waits.append(
                f"{where} is kept — {keep['owner']}, removed on: {keep['return_event']}"
            )
        else:
            problems.append(f"{where} is still there; reconcile this item before closing")
    return problems, waits, inventory


def _under(path: str, roots: list[Any]) -> bool:
    candidate = Path(path)
    return any(
        isinstance(root, str) and (candidate == Path(root) or Path(root) in candidate.parents)
        for root in roots
    )


def _backup_problem(host: _Host, path: str) -> str | None:
    roots = host.config.get("backup_roots")
    if not isinstance(roots, list):
        return None
    if _under(path, roots):
        return None
    return f"{path} on {host.name} is not under a backup root of that machine ({', '.join(map(str, roots))})"


def _installed_commit(product: dict[str, Any], host: _Host) -> tuple[str | None, str | None]:
    command = product.get("installed_commit")
    if isinstance(command, str) and command.strip():
        result = host.run(["sh", "-c", command])
    else:
        result = host.run(["git", "-C", str(product["path"]), "rev-parse", "HEAD"])
    if host.unreachable(result):
        return None, "the machine did not answer"
    commit = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    if result.returncode or not re.fullmatch(r"[0-9a-f]{40}", commit):
        return None, (result.stderr.strip() or "no installed commit reported")[:200]
    return commit, None


def _contains(repository: Path, installed: str, work: str) -> bool | None:
    """Whether `installed` contains `work`; None when this clone cannot tell."""
    if _git(repository, "cat-file", "-e", f"{installed}^{{commit}}").returncode:
        _git(repository, "fetch", "--quiet", "origin")
        if _git(repository, "cat-file", "-e", f"{installed}^{{commit}}").returncode:
            return None
    return not _git(repository, "merge-base", "--is-ancestor", work, installed).returncode


def _service_problems(product: dict[str, Any], host: _Host, since: int) -> list[str]:
    problems = []
    for service in product.get("services", []) or []:
        result = host.run(
            ["systemctl", "show", "--timestamp=unix", "-p", "ActiveState",
             "-p", "ActiveEnterTimestamp", str(service)]
        )
        if host.unreachable(result):
            problems.append(f"service {service} on {host.name}: the machine did not answer")
            continue
        fields = dict(
            line.split("=", 1) for line in result.stdout.splitlines() if "=" in line
        )
        if fields.get("ActiveState") != "active":
            problems.append(
                f"service {service} on {host.name} is {fields.get('ActiveState') or 'unknown'}, not active"
            )
            continue
        started = fields.get("ActiveEnterTimestamp", "").lstrip("@")
        if not started.isdigit() or int(started) < since:
            problems.append(
                f"service {service} on {host.name} was started before the work it "
                "should be running was committed; restart it and check it"
            )
    return problems


def _releases(
    task_dir: Path, runner_meta: dict[str, Any], table: dict[str, Any], excused: set[str]
) -> tuple[list[str], list[str]]:
    """Installed and running where the product table says, for products this task wrote."""
    products = table.get("products")
    if not isinstance(products, list):
        return [], []
    by_slug: dict[str, dict[str, Any]] = {}
    for product in products:
        if isinstance(product, dict) and isinstance(product.get("repository"), str):
            by_slug[product["repository"].lower()] = product
    problems: list[str] = []
    waits: list[str] = []
    seen: set[str] = set()
    repositories, _unknown = git_publication.task_repositories(task_dir, runner_meta)
    for repository in repositories:
        url = _git(repository, "remote", "get-url", "origin").stdout.strip()
        product = by_slug.get(_repository_slug(url) or "")
        if product is None or not product.get("path"):
            continue
        name = str(product.get("name") or product["repository"])
        if name in excused:
            if name not in seen:
                waits.append(f"release of {name} is left in the remainder")
            seen.add(name)
            continue
        work = _git(repository, "rev-parse", "HEAD").stdout.strip()
        if not work:
            continue
        host = _Host(product.get("host"), table)
        where = f"{name} at {host.name}:{product['path']}"
        installed, error = _installed_commit(product, host)
        if installed is None:
            problems.append(f"{where}: the installed version cannot be read ({error})")
            continue
        contained = _contains(repository, installed, work)
        if contained is None:
            problems.append(
                f"{where} runs {installed[:12]}, which no remote of {repository} has; "
                "the installation is not published"
            )
            continue
        if not contained:
            problems.append(
                f"{where} runs {installed[:12]}, which does not contain this task's "
                f"{work[:12]} from {repository}; install it (product table: "
                f"branch {product.get('branch', '?')})"
            )
            continue
        committed = _git(repository, "log", "-1", "--format=%ct", work).stdout.strip()
        problems.extend(
            _service_problems(product, host, int(committed) if committed.isdigit() else 0)
        )
        backup = _backup_problem(host, str(product["path"]))
        if backup:
            problems.append(backup)
    return problems, waits


def finish_report(task_dir: Path, runner_meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """Problems that keep this task open, and the waits it carries on purpose."""
    if runner_meta is None:
        try:
            runner_meta = json.loads(
                (task_dir / ".runner" / "runner.json").read_text(encoding="utf-8")
            )
        except (OSError, UnicodeError, json.JSONDecodeError):
            runner_meta = {}
    if not isinstance(runner_meta, dict):
        runner_meta = {}
    problems: list[str] = []
    waits: list[str] = []

    record, error = _read_json(task_dir / FINISH_RECORD_NAME)
    if error:
        problems.append(error)
    table_file = products_path(task_dir)
    table, table_error = _read_json(table_file)
    if table_error:
        problems.append(table_error)
    missing_record = _missing_record_problem(task_dir, table)
    if missing_record:
        problems.append(missing_record)

    # 1. delivered
    delivered = deliverables.check_deliverables(task_dir)
    problems.extend(f"deliverables: {item}" for item in delivered.get("errors", []))

    # 5. remainder (read first: it excuses releases)
    remainder_problems, remainder_waits, excused = _remainder(record)

    # 2. released
    publication = git_publication.publication_problems(task_dir, runner_meta)
    if publication:
        problems.append(
            "Git work is not saved and published: " + "; ".join(publication)
            + f". Push it, or record in {task_dir / git_publication.PUBLICATION_RECORD_NAME} "
            "why it stays here and who will send it (name `branch` to hold back one branch only)"
        )
    deferred, _malformed = git_publication.deferrals(task_dir)
    for repository, branches in deferred.items():
        waits.append(
            f"publication of {repository}"
            + (f" branch {', '.join(sorted(branches))}" if branches else "")
            + f" is deferred in {git_publication.PUBLICATION_RECORD_NAME}"
        )
    release_problems, release_waits = _releases(task_dir, runner_meta, table, excused)
    problems.extend(release_problems)
    waits.extend(release_waits)

    # 3. preserved
    backup = _backup_problem(_Host(None, table), str(task_dir.resolve()))
    if backup:
        problems.append(backup)

    # 4. cleaned up
    temporary_problems, temporary_waits, inventory = _temporary(record, table)
    problems.extend(temporary_problems)
    waits.extend(temporary_waits)

    problems.extend(remainder_problems)
    waits.extend(remainder_waits)
    return {
        "schema_version": 1,
        "task_dir": str(task_dir),
        "finished": not problems,
        "problems": problems,
        "waits": waits,
        "inventory": inventory,
        "products_file": str(table_file) if table else None,
    }


def refusal_text(report: dict[str, Any]) -> str:
    """The list handed back to whoever tried to close the task."""
    lines = ["the finish check found work that is not done:"]
    lines.extend(f"- {problem}" for problem in report["problems"])
    if report["waits"]:
        lines.append("Left on purpose (not a reason for this refusal):")
        lines.extend(f"- {wait}" for wait in report["waits"])
    return "\n".join(lines)
