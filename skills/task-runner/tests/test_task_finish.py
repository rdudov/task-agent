"""The finish check, and the repeat of the workspace cleanup after a late push."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import git_publication
import task_finish
import task_workspace

TASKS_INDEX = Path(__file__).resolve().parents[2] / "task-creator" / "scripts" / "tasks_index.py"


def git(repository: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(repository: Path, name: str) -> str:
    git(repository, "config", "user.email", "tests@example.invalid")
    git(repository, "config", "user.name", "Task Agent Tests")
    (repository / name).write_text(name, encoding="utf-8")
    git(repository, "add", name)
    git(repository, "commit", "-m", name)
    return git(repository, "rev-parse", "HEAD")


class Workspace(unittest.TestCase):
    """A workspace with `tasks/`, one hosted-looking origin and one task clone."""

    def setUp(self) -> None:
        patch = unittest.mock.patch.object(
            git_publication, "_same_machine_directory", return_value=None
        )
        patch.start()
        self.addCleanup(patch.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.origin = self.root / "hosted" / "owner" / "product.git"
        self.origin.parent.mkdir(parents=True)
        git(self.root, "init", "--bare", "-b", "main", str(self.origin))
        seed = self.root / "seed"
        git(self.root, "clone", str(self.origin), str(seed))
        commit(seed, "seed.txt")
        git(seed, "push", "-u", "origin", "main")
        self.installed = self.root / "installed"
        git(self.root, "clone", str(self.origin), str(self.installed))

        self.tasks = self.root / "tasks"
        self.task = self.tasks / "700-example"
        (self.task / ".runner").mkdir(parents=True)
        (self.task / "task.md").write_text(
            '---\nid: 700\nslug: "700-example"\ntitle: "x"\ndate: 2026-12-21\n'
            'status: "blocked"\n---\n# x\n',
            encoding="utf-8",
        )
        (self.task / "plan.md").write_text("# Plan\n", encoding="utf-8")
        self.clone = self.root / "product-700"
        git(self.root, "clone", str(self.origin), str(self.clone))
        self.grant(self.clone, grants_write=True)

    def grant(self, repository: Path, *, grants_write: bool) -> None:
        (self.task / ".runner" / "runner.json").write_text(
            json.dumps(
                {
                    "finished_at": "2026-12-21T10:00:00+00:00",
                    "access_grant": {
                        "granted_directories": [str(repository)],
                        "grants_write": grants_write,
                    },
                }
            ),
            encoding="utf-8",
        )

    def finish_record(self, **record: object) -> None:
        (self.task / "finish.json").write_text(
            json.dumps({"schema_version": 1, **record}), encoding="utf-8"
        )

    def product_table(self, **product: object) -> None:
        (self.root / "products.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "hosts": {},
                    "products": [
                        {
                            "name": "product",
                            "repository": "owner/product",
                            "branch": "main",
                            "path": str(self.installed),
                            "services": [],
                            **product,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )


class ReadOnlySourcesTests(Workspace):
    def test_a_repository_the_task_could_only_read_is_not_its_work(self) -> None:
        commit(self.clone, "someone-elses.txt")
        self.grant(self.clone, grants_write=False)

        self.assertEqual(git_publication.publication_problems(self.task), [])

    def test_the_same_commit_in_a_written_repository_is_refused(self) -> None:
        commit(self.clone, "mine.txt")

        problems = git_publication.publication_problems(self.task)

        self.assertEqual(len(problems), 1)
        self.assertIn("1 commit on branch main", problems[0])


class HeldBranchTests(Workspace):
    def test_a_held_branch_does_not_hold_back_the_others(self) -> None:
        git(self.clone, "checkout", "-q", "-b", "held")
        commit(self.clone, "held.txt")
        git(self.clone, "checkout", "-q", "main")
        commit(self.clone, "ready.txt")
        (self.task / "publication.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "deferred": [
                        {
                            "repository": str(self.clone),
                            "branch": "held",
                            "reason": "waits for the owner",
                            "owner": "product",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        problems = git_publication.publication_problems(self.task)
        self.assertEqual(len(problems), 1)
        self.assertIn("branch main", problems[0])
        self.assertNotIn("held", problems[0])

        git(self.clone, "push", "-q", "origin", "main")
        self.assertEqual(git_publication.publication_problems(self.task), [])
        waits = task_finish.finish_report(self.task)["waits"]
        self.assertTrue(any("branch held" in wait for wait in waits), waits)


class TemporaryInventoryTests(Workspace):
    def test_an_inventoried_directory_that_still_exists_keeps_the_task_open(self) -> None:
        scratch = self.root / "scratch"
        scratch.mkdir()
        self.finish_record(temporary=[{"path": str(scratch), "purpose": "test run"}])

        report = task_finish.finish_report(self.task)
        self.assertFalse(report["finished"])
        self.assertIn(f"path {scratch}", report["problems"][0])

        scratch.rmdir()
        self.assertTrue(task_finish.finish_report(self.task)["finished"])

    def test_a_kept_item_and_a_remainder_are_waits_not_problems(self) -> None:
        scratch = self.root / "scratch"
        scratch.mkdir()
        self.finish_record(
            temporary=[
                {
                    "path": str(scratch),
                    "keep": {"owner": "stage 12", "return_event": "cleanup stage"},
                }
            ],
            remainder=[{"what": "measure the window", "owner": "coordinator",
                        "return_event": "2026-12-28"}],
        )

        report = task_finish.finish_report(self.task)

        self.assertTrue(report["finished"], report)
        self.assertEqual(len(report["waits"]), 2)

    def test_a_record_without_a_version_line_is_read_as_version_one(self) -> None:
        scratch = self.root / "scratch"
        scratch.mkdir()
        (self.task / "finish.json").write_text(
            json.dumps({"temporary": [{"path": str(scratch)}]}), encoding="utf-8"
        )

        report = task_finish.finish_report(self.task)

        self.assertEqual(len(report["problems"]), 1)
        self.assertIn("is still there", report["problems"][0])

    def test_a_remainder_without_an_owner_is_a_problem(self) -> None:
        self.finish_record(remainder=[{"what": "something", "return_event": "later"}])

        report = task_finish.finish_report(self.task)

        self.assertFalse(report["finished"])
        self.assertIn("`owner`", report["problems"][0])


class RemoteTemporaryInventoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.run = subprocess.run
        self.table = {"hosts": {"Worker": {"inventory_command": ["configured-probe"]}}}

    def run_probe(self, command, **kwargs):
        return self.run([sys.executable, "-"], **kwargs)

    def test_batch_keeps_row_identity_case_aliases_and_dangling_links(self):
        with tempfile.TemporaryDirectory() as root:
            missing = Path(root) / "missing ' $ ; \n name"
            link = Path(root) / "link"
            link.symlink_to(missing)
            items = [
                {"host": "worker", "path": str(missing)},
                {"host": "WORKER", "path": str(link),
                 "keep": {"owner": "operator", "return_event": "release"}},
                {"host": "Worker", "pid": str(os.getpid())},
            ]
            with unittest.mock.patch.object(subprocess, "run", side_effect=self.run_probe) as send:
                problems, waits, inventory = task_finish._temporary({"temporary": items}, self.table)

        send.assert_called_once()
        self.assertEqual(send.call_args.args[0], ["configured-probe"])
        self.assertEqual(len(problems), 1)
        self.assertIn(f"pid {os.getpid()}", problems[0])
        self.assertIn("operator, removed on: release", waits[0])
        self.assertEqual([r["state"] for r in inventory], ["absent", "kept", "present"])
        self.assertEqual({r["host"] for r in inventory}, {"Worker"})
        self.assertEqual(len({r["request_id"] for r in inventory}), 1)

    def test_unconfigured_hosts_still_use_direct_ssh(self):
        items = [{"host": "direct", "path": "/dev/null"}]
        table = {"hosts": {"direct": {"ssh": "configured-alias"}}}
        with unittest.mock.patch.object(subprocess, "run", side_effect=self.run_probe) as send:
            problems, _, inventory = task_finish._temporary({"temporary": items}, table)

        self.assertIn("still there", problems[0])
        self.assertEqual(inventory[0]["state"], "present")
        self.assertEqual(send.call_args.args[0][-3:], ["--", "configured-alias", "python3 -"])

    def test_invalid_inventory_cannot_dispatch_a_probe(self):
        items = [
            {"host": "-oProxyCommand", "path": "/tmp/path"},
            {"host": "worker", "pid": "-1"},
            {"host": "worker", "pid": True},
            {"host": "worker", "pid": 2**31},
            {"host": "worker", "path": "nul\0path"},
            {"host": "worker", "path": "/tmp/path", "pid": 0},
        ]
        with unittest.mock.patch.object(subprocess, "run") as send:
            problems, _, inventory = task_finish._temporary({"temporary": items}, self.table)

        send.assert_not_called()
        self.assertEqual(len(problems), len(items))
        self.assertEqual({r["state"] for r in inventory}, {"unknown"})

    def test_unusable_receipts_leave_the_entire_batch_unknown(self):
        items = [{"host": "Worker", "path": "/dev/null"}] * 2
        record = {"temporary": items}
        first_receipt = None

        def transport(command, **kwargs):
            nonlocal first_receipt
            response = self.run_probe(command, **kwargs)
            data = json.loads(response.stdout)
            if variant == "baseline":
                first_receipt = response.stdout
            elif variant == "replay":
                response.stdout = first_receipt
            elif variant == "other host":
                data[1] = "other"
            elif variant == "partial":
                data[2].pop()
            elif variant == "duplicate":
                data[2][1] = data[2][0]
            elif variant == "timeout":
                raise subprocess.TimeoutExpired(command, kwargs["timeout"], output=response.stdout)
            elif variant == "disconnect":
                response.returncode = 255
            if variant in ("other host", "partial", "duplicate"):
                response.stdout = json.dumps(data)
            return response

        variants = ("baseline", "replay", "other host", "partial", "duplicate", "timeout",
                    "disconnect")
        for variant in variants:
            with self.subTest(variant=variant), unittest.mock.patch.object(
                subprocess, "run", side_effect=transport
            ):
                problems, waits, inventory = task_finish._temporary(record, self.table)
                self.assertEqual(len(problems), 2)
                self.assertEqual(waits, [])
                self.assertEqual({r["state"] for r in inventory},
                                 {"present" if variant == "baseline" else "unknown"})

    def test_permission_errors_in_a_valid_receipt_are_unknown(self):
        items = [
            {"host": "worker", "path": "/private/path",
             "keep": {"owner": "operator", "return_event": "release"}},
            {"host": "worker", "pid": 42},
        ]

        def denied(command, **kwargs):
            setup = """
import errno, os
def denied_path(path):
    raise PermissionError(errno.EACCES, 'access denied')
def denied_pid(pid, signal):
    assert pid == 42 and signal == 0
    raise PermissionError(errno.EPERM, 'operation not permitted')
os.lstat = denied_path
os.kill = denied_pid
"""
            kwargs["input"] = setup + kwargs["input"]
            return self.run_probe(command, **kwargs)

        with unittest.mock.patch.object(subprocess, "run", side_effect=denied):
            problems, waits, inventory = task_finish._temporary({"temporary": items}, self.table)

        self.assertEqual(len(problems), 2)
        self.assertEqual(waits, [])
        self.assertEqual([(r["state"], r["reason"]) for r in inventory],
                         [("unknown", "EACCES"), ("unknown", "EPERM")])


class MissingInventoryTests(Workspace):
    """A task created after the inventory became mandatory has to carry one."""

    def require_from(self, number: int) -> None:
        (self.root / "products.json").write_text(
            json.dumps({"schema_version": 1, "finish_record_required_from_task": number,
                        "hosts": {}, "products": []}),
            encoding="utf-8",
        )

    def test_a_new_task_without_an_inventory_is_refused(self) -> None:
        self.require_from(700)

        report = task_finish.finish_report(self.task)

        self.assertFalse(report["finished"])
        self.assertIn("finish.json is missing", report["problems"][0])

    def test_an_empty_inventory_closes_at_the_first_attempt(self) -> None:
        self.require_from(700)
        self.finish_record(temporary=[], remainder=[])

        self.assertTrue(task_finish.finish_report(self.task)["finished"])

    def test_a_task_created_before_the_rule_closes_as_before(self) -> None:
        self.require_from(701)

        self.assertTrue(task_finish.finish_report(self.task)["finished"])

    def test_without_the_date_a_missing_inventory_is_not_asked(self) -> None:
        self.assertTrue(task_finish.finish_report(self.task)["finished"])

    def test_the_task_creator_writes_an_empty_inventory(self) -> None:
        created = subprocess.run(
            [sys.executable, str(TASKS_INDEX), "add", "New task", "summary", "--json"],
            capture_output=True,
            text=True,
            env={**os.environ, "TASKS_INDEX_ROOT": str(self.root)},
        )
        self.assertEqual(created.returncode, 0, created.stderr)
        task_dir = self.root / json.loads(created.stdout)["path"]
        self.assertEqual(
            json.loads((task_dir / "finish.json").read_text(encoding="utf-8")),
            {"schema_version": 1, "temporary": [], "remainder": []},
        )


class ReleaseTests(Workspace):
    def setUp(self) -> None:
        super().setUp()
        self.work = commit(self.clone, "feature.txt")
        git(self.clone, "push", "-q", "origin", "main")

    def test_work_not_installed_where_the_table_says_keeps_the_task_open(self) -> None:
        self.product_table()

        report = task_finish.finish_report(self.task)

        self.assertFalse(report["finished"])
        self.assertIn("does not contain this task's", report["problems"][0])

    def test_installing_it_closes_the_gap(self) -> None:
        self.product_table()
        git(self.installed, "pull", "-q", "--ff-only")

        self.assertTrue(task_finish.finish_report(self.task)["finished"])

    def test_a_release_left_in_the_remainder_is_a_wait(self) -> None:
        self.product_table()
        self.finish_record(remainder=[{"what": "install after the signal", "owner": "product",
                                       "return_event": "ED signal", "product": "product"}])

        report = task_finish.finish_report(self.task)

        self.assertTrue(report["finished"], report)
        self.assertIn("release of product is left in the remainder", report["waits"])

    def test_a_service_started_before_the_work_must_be_restarted(self) -> None:
        self.product_table(services=["product.service"])
        git(self.installed, "pull", "-q", "--ff-only")
        stale = subprocess.CompletedProcess([], 0, "ActiveState=active\nActiveEnterTimestamp=@1\n", "")
        fresh = subprocess.CompletedProcess([], 0, "ActiveState=active\nActiveEnterTimestamp=@9999999999\n", "")
        real_run = task_finish._Host.run

        def run(host, argv):
            return stale if argv[0] == "systemctl" else real_run(host, argv)

        with unittest.mock.patch.object(task_finish._Host, "run", run):
            report = task_finish.finish_report(self.task)
        self.assertIn("restart it", report["problems"][0])

        def run(host, argv):  # noqa: F811 - the restarted service
            return fresh if argv[0] == "systemctl" else real_run(host, argv)

        with unittest.mock.patch.object(task_finish._Host, "run", run):
            self.assertTrue(task_finish.finish_report(self.task)["finished"])

    def test_the_task_directory_outside_every_backup_root_is_a_problem(self) -> None:
        self.product_table()
        git(self.installed, "pull", "-q", "--ff-only")
        table = json.loads((self.root / "products.json").read_text(encoding="utf-8"))
        table["hosts"] = {"here": {"hostnames": [os.uname().nodename], "backup_roots": ["/nowhere"]}}
        (self.root / "products.json").write_text(json.dumps(table), encoding="utf-8")

        report = task_finish.finish_report(self.task)

        self.assertFalse(report["finished"])
        self.assertTrue(any("not under a backup root" in p for p in report["problems"]))


class CloseCommandTests(Workspace):
    """`set-status completed` is where every entry point meets the check."""

    def setUp(self) -> None:
        super().setUp()
        # The command runs in its own process, where the stub that lets the
        # local origin count as off-site does not reach; this test is about
        # the temporary inventory, so the clone is only read here.
        self.grant(self.clone, grants_write=False)

    def set_status(self, status: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(TASKS_INDEX), "set-status", "700", status],
            capture_output=True,
            text=True,
            env={**os.environ, "TASKS_INDEX_ROOT": str(self.root)},
        )

    def test_closing_is_refused_with_the_list_and_accepted_after_the_fix(self) -> None:
        scratch = self.root / "scratch"
        scratch.mkdir()
        self.finish_record(temporary=[{"path": str(scratch), "purpose": "probe"}])

        refused = self.set_status("completed")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("is not closed", refused.stderr)
        self.assertIn(str(scratch), refused.stderr)

        self.assertIn("Finish check refused", (self.task / "trace.md").read_text())

        scratch.rmdir()
        accepted = self.set_status("completed")
        self.assertEqual(accepted.returncode, 0, accepted.stderr)

    def test_cancelling_is_not_a_close_and_is_not_checked(self) -> None:
        scratch = self.root / "scratch"
        scratch.mkdir()
        self.finish_record(temporary=[{"path": str(scratch)}])

        self.assertEqual(self.set_status("cancelled").returncode, 0)


class RepeatedCleanupTests(Workspace):
    """The case of task 1949: kept at close because unpushed, pushed later."""

    def test_a_workspace_kept_as_unpublished_is_removed_once_it_is_pushed(self) -> None:
        commit(self.clone, "late.txt")
        meta_path = self.task / ".runner" / "runner.json"
        first = task_workspace.record_completed_workspace_cleanup(
            self.task, require_finished_run=True
        )
        self.assertEqual(first["reason"], "head_unreachable")
        self.assertTrue(self.clone.exists())

        git(self.clone, "push", "-q", "origin", "main")
        results = task_workspace.retry_retained_cleanups(
            self.tasks,
            is_closed=lambda task: True,
            now=dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc),
        )

        self.assertEqual(results, [{"task": "700-example", "outcome": "removed", "reason": "safe"}])
        self.assertFalse(self.clone.exists())
        self.assertEqual(json.loads(meta_path.read_text())["workspace_cleanup"]["outcome"], "removed")
        self.assertIn("Repeated workspace cleanup: removed", (self.task / "trace.md").read_text())

    def test_a_copy_inside_the_task_directory_waits_fourteen_days(self) -> None:
        inside = self.task / "product"
        git(self.root, "clone", "-q", str(self.origin), str(inside))
        self.grant(inside, grants_write=True)
        commit(inside, "late.txt")
        task_workspace.record_completed_workspace_cleanup(self.task, require_finished_run=True)
        git(inside, "push", "-q", "origin", "main")
        finished = dt.datetime(2026, 12, 21, 10, tzinfo=dt.timezone.utc)

        early = task_workspace.retry_retained_cleanups(
            self.tasks, is_closed=lambda task: True, now=finished + dt.timedelta(days=2)
        )
        self.assertEqual(early, [])
        self.assertTrue(inside.exists())

        late = task_workspace.retry_retained_cleanups(
            self.tasks, is_closed=lambda task: True, now=finished + dt.timedelta(days=15)
        )
        self.assertEqual(late[0]["outcome"], "removed")
        self.assertFalse(inside.exists())

    def test_an_open_task_or_an_old_one_is_not_repeated(self) -> None:
        commit(self.clone, "late.txt")
        task_workspace.record_completed_workspace_cleanup(self.task, require_finished_run=True)
        git(self.clone, "push", "-q", "origin", "main")
        now = dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc)

        self.assertEqual(
            task_workspace.retry_retained_cleanups(self.tasks, is_closed=lambda task: False, now=now), []
        )
        self.assertEqual(
            task_workspace.retry_retained_cleanups(
                self.tasks, is_closed=lambda task: True, now=now + dt.timedelta(days=60)
            ),
            [],
        )
        self.assertTrue(self.clone.exists())

    def test_an_unchanged_answer_is_not_recorded_again(self) -> None:
        commit(self.clone, "late.txt")
        task_workspace.record_completed_workspace_cleanup(self.task, require_finished_run=True)
        trace = (self.task / "trace.md").read_text()
        now = dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc)

        results = task_workspace.retry_retained_cleanups(self.tasks, is_closed=lambda task: True, now=now)

        self.assertEqual(results[0]["reason"], "head_unreachable")
        self.assertEqual((self.task / "trace.md").read_text(), trace)

    def test_a_task_whose_kept_copies_are_all_gone_is_not_repeated(self) -> None:
        commit(self.clone, "late.txt")
        task_workspace.record_completed_workspace_cleanup(self.task, require_finished_run=True)
        subprocess.run(["rm", "-rf", str(self.clone)], check=True)
        now = dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc)

        self.assertEqual(
            task_workspace.retry_retained_cleanups(self.tasks, is_closed=lambda task: True, now=now), []
        )

    def test_the_repeat_runs_at_most_once_an_hour(self) -> None:
        calls = []
        with unittest.mock.patch.object(
            task_workspace, "retry_retained_cleanups", lambda *a, **k: calls.append(1) or []
        ):
            self.assertEqual(task_workspace.retry_retained_cleanups_if_due(self.tasks, is_closed=bool), [])
            self.assertIsNone(task_workspace.retry_retained_cleanups_if_due(self.tasks, is_closed=bool))
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
