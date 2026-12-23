"""Admission for two tasks that would write the same Git repository.

The two named defects have a test each, because both were reproduced against
the previous single-mutable-field design and neither is prevented by the shape
of the code alone:

- F6: a read-only or dry run erasing an outstanding review obligation;
- F7: a no-op run turning into a repository-wide false blocker.
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock


def _load(name: str):
    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    sys.path.insert(0, str(scripts_dir))
    spec = importlib.util.spec_from_file_location(f"{name}_module", scripts_dir / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


write_admission = _load("write_admission")
task_phases = _load("task_phases")


def make_repository(root: Path) -> Path:
    repository = root / "repo"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    subprocess.run(["git", "-C", str(repository), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repository), "config", "user.name", "Test"], check=True)
    (repository / "source.txt").write_text("first\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repository), "add", "source.txt"], check=True)
    subprocess.run(["git", "-C", str(repository), "commit", "-qm", "first"], check=True)
    return repository


def make_task(
    tasks_root: Path, name: str, *, completed: bool = False, status: str | None = None
) -> Path:
    task_dir = tasks_root / name
    (task_dir / ".runner").mkdir(parents=True)
    (task_dir / "plan.md").write_text("# Plan\n", encoding="utf-8")
    (task_dir / "task_contract.json").write_text(
        json.dumps({"version": 1, "source": "test"}), encoding="utf-8"
    )
    set_task_status(task_dir, status or ("completed" if completed else "in_progress"))
    return task_dir


def set_task_status(task_dir: Path, status: str) -> None:
    """Write the canonical frontmatter status the metadata owner reads."""
    (task_dir / "task.md").write_text(
        f'---\nid: 1\nslug: "{task_dir.name}"\ntitle: "t"\ndate: 2026-08-10\n'
        f'status: "{status}"\n---\n# t\n',
        encoding="utf-8",
    )


def record_terminal_projection(
    task_dir: Path,
    *,
    attempt_id: str = "attempt-accepted",
    candidate_head: str | None = None,
) -> None:
    (task_dir / "status.json").write_text(
        json.dumps(
            {
                "state": "completed",
                "dev_pipeline": {"attempt_id": attempt_id},
            }
        ),
        encoding="utf-8",
    )
    task_phases.record_phase(task_dir, task_phases.COMPLETED)
    event_dir = task_dir / "dev-pipeline" / "accepted"
    event_dir.mkdir(parents=True, exist_ok=True)
    events = [
        {"attempt_id": attempt_id, "kind": "attempt_completed", "payload": {}}
    ]
    (event_dir / "events.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
    )
    if candidate_head:
        review_dir = task_dir / "dev-pipeline" / "contract-review"
        review_dir.mkdir(parents=True, exist_ok=True)
        (review_dir / "completion-review-subject.json").write_text(
            json.dumps({"delivered_candidate": {"head": candidate_head}}),
            encoding="utf-8",
        )


def completion_only_at_recorded_candidate(*_args, **kwargs):
    historical = bool(kwargs.get("allow_historical_candidate"))
    return historical, "" if historical else "completion review subject is stale"


class WriteScopeTests(unittest.TestCase):
    def test_exact_repository_set_uses_one_run_identity_per_repository(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            tasks = root / "tasks"
            tasks.mkdir()
            first_root = root / "first"
            second_root = root / "second"
            first_root.mkdir()
            second_root.mkdir()
            repositories = [make_repository(first_root), make_repository(second_root)]
            task = make_task(tasks, "0001-writer")
            claims, blockers = write_admission.claim_write_scopes(
                tasks_root=tasks,
                task_dir=task,
                repositories=repositories,
                run_id="run-set",
                is_live=lambda _task: False,
            )
            self.assertEqual(blockers, [])
            self.assertEqual(
                [claim["before"]["repository"] for claim in claims],
                [str(path.resolve()) for path in repositories],
            )
            for repository in repositories:
                self.assertIsNotNone(
                    write_admission.close_write_scope(
                        task, "run-set", repository=repository
                    )
                )
            self.assertEqual(write_admission.unclosed_scopes(task), [])

    def test_blocked_repository_set_opens_no_partial_scope(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            tasks = root / "tasks"
            tasks.mkdir()
            first_root = root / "first"
            second_root = root / "second"
            first_root.mkdir()
            second_root.mkdir()
            repositories = [make_repository(first_root), make_repository(second_root)]
            requester = make_task(tasks, "0001-requester")
            holder = make_task(tasks, "0002-holder")
            write_admission.open_write_scope(
                holder, repositories[1], "held", claimant_pid=os.getpid()
            )
            claims, blockers = write_admission.claim_write_scopes(
                tasks_root=tasks,
                task_dir=requester,
                repositories=repositories,
                run_id="run-set",
                is_live=lambda task: task == holder,
            )
            self.assertEqual(claims, [])
            self.assertTrue(blockers)
            self.assertEqual(write_admission.unclosed_scopes(requester), [])

    def test_a_scope_that_changed_the_repository_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            task = make_task(root, "0001-writer")
            write_admission.open_write_scope(task, repository, "run-1")
            (repository / "source.txt").write_text("second\n", encoding="utf-8")
            result = write_admission.close_write_scope(task, "run-1")
            self.assertTrue(result["changed"])

    def test_a_scope_that_changed_nothing_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            task = make_task(root, "0001-writer")
            write_admission.open_write_scope(task, repository, "run-1")
            self.assertFalse(write_admission.close_write_scope(task, "run-1")["changed"])

    def test_new_untracked_source_is_part_of_the_scope(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            task = make_task(root, "0001-writer")
            write_admission.open_write_scope(task, repository, "run-1")
            (repository / "new_source.py").write_text("answer = 42\n", encoding="utf-8")
            self.assertTrue(write_admission.close_write_scope(task, "run-1")["changed"])

    def test_staged_bytes_are_part_of_the_scope(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            task = make_task(root, "0001-writer")
            write_admission.open_write_scope(task, repository, "run-1")
            (repository / "source.txt").write_text("staged\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "source.txt"], check=True)
            self.assertTrue(write_admission.close_write_scope(task, "run-1")["changed"])

    def test_ignored_runtime_content_is_not_part_of_the_scope(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            (repository / ".gitignore").write_text("runtime.log\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", ".gitignore"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "ignore runtime"], check=True)
            task = make_task(root, "0001-writer")
            write_admission.open_write_scope(task, repository, "run-1")
            (repository / "runtime.log").write_text("noise\n", encoding="utf-8")
            self.assertFalse(write_admission.close_write_scope(task, "run-1")["changed"])

    def test_closing_a_scope_that_was_never_opened_invents_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            make_repository(root)
            task = make_task(root, "0001-writer")
            self.assertIsNone(write_admission.close_write_scope(task, "run-1"))

    def test_a_truncated_final_record_does_not_lose_the_records_before_it(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            task = make_task(root, "0001-writer")
            write_admission.open_write_scope(task, repository, "run-1")
            with write_admission.ledger_path(task).open("a", encoding="utf-8") as handle:
                handle.write('{"record": "clos')
            self.assertEqual(len(write_admission.read_ledger(task)), 1)


class ErasedObligationTests(unittest.TestCase):
    """F6: a read-only or dry run must not erase an outstanding obligation."""

    def test_a_later_no_change_run_does_not_erase_an_earlier_change(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            task = make_task(root, "0001-writer")

            write_admission.open_write_scope(task, repository, "run-1")
            (repository / "source.txt").write_text("second\n", encoding="utf-8")
            write_admission.close_write_scope(task, "run-1")

            # A second run that touches nothing. Under the previous design this
            # overwrote the one field that carried the obligation.
            write_admission.open_write_scope(task, repository, "run-2")
            write_admission.close_write_scope(task, "run-2")

            outstanding = write_admission.outstanding_write_results(task)
            self.assertEqual(len(outstanding), 1)
            self.assertTrue(outstanding[0]["changed"])

    def test_an_obligation_closes_when_the_task_own_gates_pass(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            task = make_task(root, "0001-writer", completed=True)
            write_admission.open_write_scope(task, repository, "run-1")
            (repository / "source.txt").write_text("second\n", encoding="utf-8")
            write_admission.close_write_scope(task, "run-1")
            self.assertEqual(write_admission.outstanding_write_results(task), [])


class FalseBlockerTests(unittest.TestCase):
    """F7: a no-op run must not become a repository-wide blocker."""

    def test_an_abandoned_no_op_scope_blocks_nobody(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            abandoned = make_task(tasks_root, "0001-abandoned")
            requesting = make_task(tasks_root, "0002-next")

            # Opened and never closed, having changed nothing.
            write_admission.open_write_scope(abandoned, repository, "run-1")

            blockers = write_admission.admission_blockers(
                tasks_root=tasks_root,
                repository=repository,
                requesting_task=requesting,
                is_live=lambda task: False,
            )
            self.assertEqual(blockers, [])

    def test_abandoned_no_op_is_durably_settled_before_later_writer(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            abandoned = make_task(tasks_root, "0001-abandoned")
            writer = make_task(tasks_root, "0002-writer", completed=True)
            requesting = make_task(tasks_root, "0003-next")
            write_admission.open_write_scope(abandoned, repository, "run-a")

            claim, blockers = write_admission.claim_write_scope(
                tasks_root=tasks_root,
                task_dir=writer,
                repository=repository,
                run_id="run-b",
                is_live=lambda task: False,
            )
            self.assertIsNotNone(claim)
            self.assertEqual(blockers, [])
            settled = write_admission.read_ledger(abandoned)[-1]
            self.assertEqual(settled["record"], "closed")
            self.assertFalse(settled["changed"])

            (repository / "source.txt").write_text("later writer\n", encoding="utf-8")
            write_admission.close_write_scope(writer, "run-b")
            self.assertFalse(write_admission.write_results(abandoned)[-1]["changed"])
            self.assertEqual(
                write_admission.admission_blockers(
                    tasks_root=tasks_root,
                    repository=repository,
                    requesting_task=requesting,
                    is_live=lambda task: False,
                ),
                [],
            )

    def test_real_close_after_synthetic_settlement_is_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            original = make_task(tasks_root, "0001-original")
            successor = make_task(tasks_root, "0002-successor")
            write_admission.open_write_scope(original, repository, "run-a")

            claim, blockers = write_admission.claim_write_scope(
                tasks_root=tasks_root,
                task_dir=successor,
                repository=repository,
                run_id="run-b",
                is_live=lambda task: False,
            )
            self.assertIsNotNone(claim)
            self.assertEqual(blockers, [])
            self.assertEqual(
                write_admission.read_ledger(original)[-1]["resolution"],
                "measured_after_abandonment",
            )

            (repository / "new_feature.py").write_text("value = 1\n", encoding="utf-8")
            real_close = write_admission.close_write_scope(original, "run-a")
            self.assertIsNotNone(real_close)
            self.assertTrue(real_close["changed"])
            self.assertNotIn("resolution", real_close)

    def test_real_close_supersedes_legacy_owner_adoption_record(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            task = make_task(root, "0001-original")
            opened = write_admission.open_write_scope(task, repository, "run-a")
            write_admission._append(
                task,
                {
                    "schema_version": 1,
                    "record": "closed",
                    "run_id": "run-a",
                    "closed_at": "2026-08-10T00:00:00+00:00",
                    "changed": True,
                    "before": opened["before"],
                    "after": write_admission.git_write_state(repository),
                    "resolution": "adopted_by_owner_rework",
                },
            )
            (repository / "new_feature.py").write_text("value = 1\n", encoding="utf-8")
            real_close = write_admission.close_write_scope(task, "run-a")
            self.assertIsNotNone(real_close)
            self.assertTrue(real_close["changed"])
            self.assertNotIn("resolution", real_close)

    def test_divergent_abandoned_scope_blocks_others_until_reverted(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            abandoned = make_task(tasks_root, "0001-abandoned")
            successor = make_task(tasks_root, "0002-successor", completed=True)
            requesting = make_task(tasks_root, "0003-next")
            write_admission.open_write_scope(abandoned, repository, "run-a")
            (repository / "source.txt").write_text("unrelated edit\n", encoding="utf-8")

            claim, blockers = write_admission.claim_write_scope(
                tasks_root=tasks_root,
                task_dir=successor,
                repository=repository,
                run_id="run-b",
                is_live=lambda task: False,
            )
            self.assertIsNone(claim)
            self.assertEqual(
                [item["reason"] for item in blockers],
                ["unreviewed_overlapping_write"],
            )
            self.assertEqual(
                [record["record"] for record in write_admission.read_ledger(abandoned)],
                ["opened"],
            )

            (repository / "source.txt").write_text("first\n", encoding="utf-8")
            self.assertEqual(
                write_admission.admission_blockers(
                    tasks_root=tasks_root,
                    repository=repository,
                    requesting_task=requesting,
                    is_live=lambda task: False,
                ),
                [],
            )
            own = write_admission.admission_blockers(
                tasks_root=tasks_root,
                repository=repository,
                requesting_task=abandoned,
                is_live=lambda task: False,
            )
            self.assertEqual([item["reason"] for item in own], [])

    def test_abandoned_change_clears_for_others_when_owner_gates_pass(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            owner = make_task(tasks_root, "0001-owner", completed=True)
            other = make_task(tasks_root, "0002-other")
            write_admission.open_write_scope(owner, repository, "run-a")
            (repository / "new_feature.py").write_text("value = 1\n", encoding="utf-8")
            self.assertEqual(
                write_admission.admission_blockers(
                    tasks_root=tasks_root,
                    repository=repository,
                    requesting_task=other,
                    is_live=lambda task: False,
                ),
                [],
            )

    def test_owner_enters_rework_without_freezing_ambiguous_attribution(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            owner = make_task(tasks_root, "0001-owner")
            write_admission.open_write_scope(owner, repository, "run-a")
            (repository / "new_feature.py").write_text("value = 1\n", encoding="utf-8")

            claim, blockers = write_admission.claim_write_scope(
                tasks_root=tasks_root,
                task_dir=owner,
                repository=repository,
                run_id="run-rework",
                is_live=lambda task: False,
            )
            self.assertIsNotNone(claim)
            self.assertEqual(blockers, [])
            self.assertEqual(
                [record["record"] for record in write_admission.read_ledger(owner)],
                ["opened", "opened"],
            )
            self.assertFalse(
                write_admission.close_write_scope(owner, "run-rework")["changed"]
            )

            other = make_task(tasks_root, "0002-other")
            self.assertEqual(
                [
                    item["reason"]
                    for item in write_admission.admission_blockers(
                        tasks_root=tasks_root,
                        repository=repository,
                        requesting_task=other,
                        is_live=lambda task: False,
                    )
                ],
                ["unreviewed_overlapping_write"],
            )
            (repository / "new_feature.py").unlink()
            self.assertEqual(
                write_admission.admission_blockers(
                    tasks_root=tasks_root,
                    repository=repository,
                    requesting_task=other,
                    is_live=lambda task: False,
                ),
                [],
            )

    def test_owner_cannot_rework_over_a_still_live_older_claimant(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            owner = make_task(tasks_root, "0001-owner")
            write_admission.open_write_scope(
                owner, repository, "run-a", claimant_pid=os.getpid()
            )
            (repository / "new_feature.py").write_text("value = 1\n", encoding="utf-8")

            claim, blockers = write_admission.claim_write_scope(
                tasks_root=tasks_root,
                task_dir=owner,
                repository=repository,
                run_id="run-rework",
                is_live=lambda task: True,
            )
            self.assertIsNone(claim)
            self.assertEqual(
                [item["reason"] for item in blockers],
                ["unresolved_own_write_scope"],
            )
            self.assertEqual(len(write_admission.read_ledger(owner)), 1)

    def test_a_dry_run_leaves_no_record_at_all(self) -> None:
        """A dry run never opens a scope, so it has nothing to overwrite."""
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            make_repository(root)
            task = make_task(root, "0001-dry")
            self.assertEqual(write_admission.read_ledger(task), [])
            self.assertEqual(write_admission.outstanding_write_results(task), [])

    def test_an_unresolvable_own_scope_constrains_only_its_own_task(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            owner = make_task(tasks_root, "0001-owner")
            other = make_task(tasks_root, "0002-other")
            write_admission.open_write_scope(owner, repository, "run-1")
            # Point the recorded scope at a repository that no longer exists.
            records = write_admission.ledger_path(owner).read_text(encoding="utf-8")
            record = json.loads(records)
            record["before"]["repository"] = str(root / "gone")
            write_admission.ledger_path(owner).write_text(
                json.dumps(record) + "\n", encoding="utf-8"
            )

            self.assertEqual(
                write_admission.admission_blockers(
                    tasks_root=tasks_root,
                    repository=repository,
                    requesting_task=other,
                    is_live=lambda task: False,
                ),
                [],
            )
            own = write_admission.admission_blockers(
                tasks_root=tasks_root,
                repository=repository,
                requesting_task=owner,
                is_live=lambda task: False,
            )
            self.assertEqual([item["reason"] for item in own], ["unresolved_own_write_scope"])


class ConcurrentWriteTests(unittest.TestCase):
    def test_weak_legacy_backfill_receipt_is_revalidated(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            task = make_task(Path(raw), "0001-legacy", completed=True)
            write_admission._append(
                task,
                {
                    "schema_version": 1,
                    "record": "completion_accepted",
                    "source": "terminal_completion_backfill",
                    "accepted_run_ids": ["run-a"],
                },
            )
            self.assertEqual(write_admission.accepted_write_run_ids(task), set())

    def test_reused_pid_does_not_keep_an_abandoned_claim_alive(self) -> None:
        self.assertFalse(
            write_admission._claimant_liveness(
                {
                    "claimant_pid": os.getpid(),
                    "claimant_process_marker": "a-different-process-birth",
                }
            )
        )

    def test_foreign_pid_namespace_is_unknown_and_is_not_settled(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            writer = make_task(tasks_root, "0001-writer")
            successor = make_task(tasks_root, "0002-successor")
            write_admission.open_write_scope(
                writer, repository, "run-a", claimant_pid=os.getpid()
            )
            records = write_admission.read_ledger(writer)
            records[0]["claimant_pid_namespace"] = "pid:[foreign]"
            write_admission.ledger_path(writer).write_text(
                json.dumps(records[0]) + "\n", encoding="utf-8"
            )

            claim, blockers = write_admission.claim_write_scope(
                tasks_root=tasks_root,
                task_dir=successor,
                repository=repository,
                run_id="run-b",
                is_live=lambda task: None if task == writer.resolve() else False,
            )
            self.assertIsNone(claim)
            self.assertEqual(
                [item["reason"] for item in blockers],
                ["live_overlapping_write"],
            )
            self.assertEqual(len(write_admission.read_ledger(writer)), 1)

            (repository / "new_feature.py").write_text("value = 1\n", encoding="utf-8")
            close = write_admission.close_write_scope(writer, "run-a")
            self.assertIsNotNone(close)
            self.assertTrue(close["changed"])

    def test_matching_terminal_runner_record_recovers_foreign_namespace_scope(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            writer = make_task(tasks_root, "0001-writer")
            successor = make_task(tasks_root, "0002-successor")
            write_admission.open_write_scope(
                writer, repository, "run-a", claimant_pid=os.getpid()
            )
            record = write_admission.read_ledger(writer)[0]
            record["claimant_pid_namespace"] = "pid:[foreign]"
            write_admission.ledger_path(writer).write_text(
                json.dumps(record) + "\n", encoding="utf-8"
            )
            (writer / ".runner" / "runner.json").write_text(
                json.dumps(
                    {
                        "write_scope_run_id": "run-a",
                        "finished_at": "2026-08-10T00:00:00+00:00",
                        "outcome": "failed",
                    }
                ),
                encoding="utf-8",
            )

            claim, blockers = write_admission.claim_write_scope(
                tasks_root=tasks_root,
                task_dir=successor,
                repository=repository,
                run_id="run-b",
                is_live=lambda task: None if task == writer.resolve() else False,
            )
            self.assertIsNotNone(claim)
            self.assertEqual(blockers, [])
            self.assertEqual(
                write_admission.read_ledger(writer)[-1]["resolution"],
                "measured_after_abandonment",
            )

    def test_terminal_evidence_survives_runner_metadata_replacement_for_owner(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            writer = make_task(tasks_root, "0001-writer")
            write_admission.open_write_scope(
                writer, repository, "run-a", claimant_pid=os.getpid()
            )
            opened = write_admission.read_ledger(writer)[0]
            opened["claimant_pid_namespace"] = "pid:[foreign]"
            write_admission.ledger_path(writer).write_text(
                json.dumps(opened) + "\n", encoding="utf-8"
            )

            evidence = write_admission.preserve_terminal_scope_evidence(
                writer,
                {
                    "write_scope_run_id": "run-a",
                    "finished_at": "2026-08-10T00:00:00+00:00",
                    "outcome": "failed",
                },
            )
            self.assertIsNotNone(evidence)
            (writer / ".runner" / "runner.json").write_text(
                json.dumps({"started_at": "later-run"}), encoding="utf-8"
            )

            claim, blockers = write_admission.claim_write_scope(
                tasks_root=tasks_root,
                task_dir=writer,
                repository=repository,
                run_id="run-b",
                is_live=lambda task: None,
            )
            self.assertIsNotNone(claim)
            self.assertEqual(blockers, [])
            self.assertEqual(
                [record["record"] for record in write_admission.read_ledger(writer)],
                ["opened", "claimant_terminal", "closed", "opened"],
            )

    def test_terminal_metadata_cannot_be_transferred_to_another_runs_scope(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            task = make_task(root, "0001-writer")
            write_admission.open_write_scope(task, repository, "run-a")
            self.assertIsNone(
                write_admission.preserve_terminal_scope_evidence(
                    task,
                    {
                        "write_scope_run_id": "run-b",
                        "finished_at": "2026-08-10T00:00:00+00:00",
                        "outcome": "failed",
                    },
                )
            )
            self.assertEqual(len(write_admission.read_ledger(task)), 1)

    def test_terminal_record_for_another_run_does_not_settle_foreign_namespace(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            writer = make_task(tasks_root, "0001-writer")
            successor = make_task(tasks_root, "0002-successor")
            write_admission.open_write_scope(
                writer, repository, "run-a", claimant_pid=os.getpid()
            )
            record = write_admission.read_ledger(writer)[0]
            record["claimant_pid_namespace"] = "pid:[foreign]"
            write_admission.ledger_path(writer).write_text(
                json.dumps(record) + "\n", encoding="utf-8"
            )
            (writer / ".runner" / "runner.json").write_text(
                json.dumps(
                    {
                        "write_scope_run_id": "newer-run",
                        "finished_at": "2026-08-10T00:00:00+00:00",
                        "outcome": "succeeded",
                    }
                ),
                encoding="utf-8",
            )

            claim, blockers = write_admission.claim_write_scope(
                tasks_root=tasks_root,
                task_dir=successor,
                repository=repository,
                run_id="run-b",
                is_live=lambda task: None if task == writer.resolve() else False,
            )
            self.assertIsNone(claim)
            self.assertEqual(
                [item["reason"] for item in blockers],
                ["live_overlapping_write"],
            )
            self.assertEqual(len(write_admission.read_ledger(writer)), 1)

    def test_two_contenders_cannot_both_claim_the_repository(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            contenders = [
                make_task(tasks_root, "0001-first"),
                make_task(tasks_root, "0002-second"),
            ]

            def claim(index: int):
                return write_admission.claim_write_scope(
                    tasks_root=tasks_root,
                    task_dir=contenders[index],
                    repository=repository,
                    run_id=f"run-{index}",
                    is_live=lambda task: False,
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(claim, range(2)))
            self.assertEqual(sum(record is not None for record, _ in outcomes), 1)
            refused = [blockers for record, blockers in outcomes if record is None]
            self.assertEqual(
                [item["reason"] for item in refused[0]],
                ["live_overlapping_write"],
            )

    def test_a_live_writer_blocks_another_task_in_the_same_repository(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            live = make_task(tasks_root, "0001-live")
            requesting = make_task(tasks_root, "0002-next")
            write_admission.open_write_scope(live, repository, "run-1")

            blockers = write_admission.admission_blockers(
                tasks_root=tasks_root,
                repository=repository,
                requesting_task=requesting,
                is_live=lambda task: task.name == "0001-live",
            )
            self.assertEqual([item["reason"] for item in blockers], ["live_overlapping_write"])

    def test_a_live_writer_in_a_different_repository_blocks_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            other_root = root / "elsewhere"
            other_root.mkdir()
            other_repository = make_repository(other_root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            live = make_task(tasks_root, "0001-live")
            requesting = make_task(tasks_root, "0002-next")
            write_admission.open_write_scope(live, other_repository, "run-1")

            self.assertEqual(
                write_admission.admission_blockers(
                    tasks_root=tasks_root,
                    repository=repository,
                    requesting_task=requesting,
                    is_live=lambda task: True,
                ),
                [],
            )

    def test_an_unreviewed_change_blocks_a_different_task(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            writer = make_task(tasks_root, "0001-writer")
            requesting = make_task(tasks_root, "0002-next")
            write_admission.open_write_scope(writer, repository, "run-1")
            (repository / "source.txt").write_text("second\n", encoding="utf-8")
            write_admission.close_write_scope(writer, "run-1")

            blockers = write_admission.admission_blockers(
                tasks_root=tasks_root,
                repository=repository,
                requesting_task=requesting,
                is_live=lambda task: False,
            )
            self.assertEqual(
                [item["reason"] for item in blockers], ["unreviewed_overlapping_write"]
            )

    def test_completion_receipt_survives_a_later_repository_commit(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            task = make_task(root, "0001-reviewed", completed=True)
            write_admission.open_write_scope(task, repository, "run-a")
            (repository / "source.txt").write_text("accepted A\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "source.txt"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "task A"], check=True)
            write_admission.close_write_scope(task, "run-a")

            with mock.patch.object(write_admission, "completion_ready", return_value=(True, "")):
                self.assertEqual(write_admission.outstanding_write_results(task), [])
            receipt = write_admission.read_ledger(task)[-1]
            self.assertEqual(receipt["record"], "completion_accepted")
            self.assertEqual(receipt["accepted_run_ids"], ["run-a"])

            (repository / "source.txt").write_text("legitimate B\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "source.txt"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "task B"], check=True)
            with mock.patch.object(
                write_admission,
                "completion_ready",
                side_effect=completion_only_at_recorded_candidate,
            ):
                self.assertEqual(write_admission.outstanding_write_results(task), [])

            write_admission.open_write_scope(task, repository, "run-b")
            (repository / "source.txt").write_text("rework C\n", encoding="utf-8")
            write_admission.close_write_scope(task, "run-b")
            with mock.patch.object(
                write_admission, "completion_ready", return_value=(False, "rework open")
            ):
                outstanding = write_admission.outstanding_write_results(task)
            self.assertEqual([result["run_id"] for result in outstanding], ["run-b"])

    def test_completed_reviewed_task_a_does_not_block_legitimate_task_b(self) -> None:
        """A pre-receipt completed task keeps its historical accepted state."""
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            reviewed = make_task(tasks_root, "0001-reviewed", completed=True)
            successor = make_task(tasks_root, "0002-successor")
            write_admission.open_write_scope(reviewed, repository, "run-a")
            (repository / "source.txt").write_text("accepted A\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "source.txt"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "task A"], check=True)
            write_admission.close_write_scope(reviewed, "run-a")
            record_terminal_projection(
                reviewed,
                candidate_head=subprocess.check_output(
                    ["git", "-C", str(repository), "rev-parse", "HEAD"], text=True
                ).strip(),
            )

            (repository / "source.txt").write_text("legitimate B\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "source.txt"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "task B"], check=True)
            with mock.patch.object(
                write_admission,
                "completion_ready",
                side_effect=completion_only_at_recorded_candidate,
            ):
                blockers = write_admission.admission_blockers(
                    tasks_root=tasks_root,
                    repository=repository,
                    requesting_task=successor,
                    is_live=lambda task: False,
                )
            self.assertEqual(blockers, [])
            self.assertEqual(
                write_admission.read_ledger(reviewed)[-1]["source"],
                "historical_completion_ready",
            )
            receipt = write_admission.read_ledger(reviewed)[-1]
            self.assertNotEqual(
                receipt["candidate_head"],
                subprocess.check_output(
                    ["git", "-C", str(repository), "rev-parse", "HEAD"], text=True
                ).strip(),
            )

            write_admission.open_write_scope(reviewed, repository, "run-after-review")
            (repository / "source.txt").write_text("later rework\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "source.txt"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "later rework"], check=True)
            write_admission.close_write_scope(reviewed, "run-after-review")
            with mock.patch.object(
                write_admission,
                "completion_ready",
                side_effect=completion_only_at_recorded_candidate,
            ):
                outstanding = write_admission.outstanding_write_results(reviewed)
            self.assertEqual(
                [result["run_id"] for result in outstanding], ["run-after-review"]
            )

    def test_completed_frontmatter_alone_does_not_clear_a_write(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            task = make_task(root, "0001-metadata-only", completed=True)
            write_admission.open_write_scope(task, repository, "run-a")
            (repository / "source.txt").write_text("unreviewed\n", encoding="utf-8")
            write_admission.close_write_scope(task, "run-a")
            with mock.patch.object(
                write_admission, "completion_ready", return_value=(False, "not ready")
            ):
                self.assertEqual(len(write_admission.outstanding_write_results(task)), 1)

    def test_terminal_markers_without_controller_completion_do_not_clear_a_write(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            task = make_task(root, "0001-markers-only", completed=True)
            write_admission.open_write_scope(task, repository, "run-a")
            (repository / "source.txt").write_text("unreviewed\n", encoding="utf-8")
            write_admission.close_write_scope(task, "run-a")
            (task / "status.json").write_text(
                json.dumps(
                    {
                        "state": "completed",
                        "dev_pipeline": {"attempt_id": "attempt-never-completed"},
                    }
                ),
                encoding="utf-8",
            )
            task_phases.record_phase(task, task_phases.COMPLETED)

            with mock.patch.object(
                write_admission, "completion_ready", return_value=(False, "not ready")
            ):
                self.assertEqual(len(write_admission.outstanding_write_results(task)), 1)

    def test_prior_ungated_completion_cannot_satisfy_a_later_review_gate(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            task = make_task(root, "0001-later-gated", completed=True)
            write_admission.open_write_scope(task, repository, "run-a")
            (repository / "source.txt").write_text("ungated\n", encoding="utf-8")
            write_admission.close_write_scope(task, "run-a")
            record_terminal_projection(task)
            (task / "task_contract.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "review_gates": ["Independent review is mandatory."],
                        "source": "test",
                    }
                ),
                encoding="utf-8",
            )

            with mock.patch.object(
                write_admission, "completion_ready", return_value=(False, "review absent")
            ):
                self.assertEqual(len(write_admission.outstanding_write_results(task)), 1)

    def test_completed_frontmatter_alone_does_not_clear_an_ambiguous_scope(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            task = make_task(tasks_root, "0001-metadata-only", completed=True)
            successor = make_task(tasks_root, "0002-successor")
            write_admission.open_write_scope(task, repository, "run-a")
            (repository / "source.txt").write_text("unreviewed\n", encoding="utf-8")

            with mock.patch.object(
                write_admission, "completion_ready", return_value=(False, "not ready")
            ):
                blockers = write_admission.admission_blockers(
                    tasks_root=tasks_root,
                    repository=repository,
                    requesting_task=successor,
                    is_live=lambda task: False,
                )

            self.assertEqual(
                [item["reason"] for item in blockers],
                ["unreviewed_overlapping_write"],
            )
            self.assertEqual(
                [record["record"] for record in write_admission.read_ledger(task)],
                ["opened"],
            )

    def test_completed_reviewed_task_clears_a_terminal_ambiguous_scope(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            reviewed = make_task(tasks_root, "0001-reviewed", completed=True)
            successor = make_task(tasks_root, "0002-successor")
            write_admission.open_write_scope(reviewed, repository, "run-a")
            (repository / "source.txt").write_text("accepted A\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "source.txt"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "task A"], check=True)
            record_terminal_projection(
                reviewed,
                candidate_head=subprocess.check_output(
                    ["git", "-C", str(repository), "rev-parse", "HEAD"], text=True
                ).strip(),
            )
            (repository / "source.txt").write_text("legitimate B\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "source.txt"], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "task B"], check=True)

            with mock.patch.object(
                write_admission,
                "completion_ready",
                side_effect=completion_only_at_recorded_candidate,
            ):
                blockers = write_admission.admission_blockers(
                    tasks_root=tasks_root,
                    repository=repository,
                    requesting_task=successor,
                    is_live=lambda task: False,
                )
            self.assertEqual(blockers, [])
            receipt = write_admission.read_ledger(reviewed)[-1]
            self.assertEqual(receipt["record"], "completion_accepted")
            self.assertEqual(receipt["accepted_run_ids"], ["run-a"])
            evidence = receipt["additional_scope_evidence"]
            self.assertEqual([item["run_id"] for item in evidence], ["run-a"])
            self.assertRegex(evidence[0]["completion_evidence_digest"], r"^sha256:[0-9a-f]{64}$")

    def test_a_task_own_unreviewed_change_does_not_lock_it_out_of_rework(self) -> None:
        """Repairing your own reviewed change is the rework phase, not a collision."""
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            writer = make_task(tasks_root, "0001-writer")
            write_admission.open_write_scope(writer, repository, "run-1")
            (repository / "source.txt").write_text("second\n", encoding="utf-8")
            write_admission.close_write_scope(writer, "run-1")

            self.assertEqual(
                write_admission.admission_blockers(
                    tasks_root=tasks_root,
                    repository=repository,
                    requesting_task=writer,
                    is_live=lambda task: False,
                ),
                [],
            )


class CancelledOwnerTests(unittest.TestCase):
    """A withdrawn task must stop holding the repository, and say that it did.

    Its gates will never be asked again, so the obligation to review its change
    cannot be discharged; without a release it blocks every later task forever.
    """

    def _unreviewed_writer(self, tasks_root: Path, repository: Path) -> Path:
        writer = make_task(tasks_root, "0001-writer")
        write_admission.open_write_scope(writer, repository, "run-1")
        (repository / "source.txt").write_text("writer change\n", encoding="utf-8")
        write_admission.close_write_scope(writer, "run-1")
        return writer

    def test_cancelling_the_owner_releases_its_unreviewed_change(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            writer = self._unreviewed_writer(tasks_root, repository)
            requesting = make_task(tasks_root, "0002-next")
            before = write_admission.admission_blockers(
                tasks_root=tasks_root,
                repository=repository,
                requesting_task=requesting,
                is_live=lambda task: False,
            )
            self.assertEqual(
                [item["reason"] for item in before], ["unreviewed_overlapping_write"]
            )

            set_task_status(writer, "cancelled")
            claim, blockers = write_admission.claim_write_scope(
                tasks_root=tasks_root,
                task_dir=requesting,
                repository=repository,
                run_id="run-2",
                is_live=lambda task: False,
            )
            self.assertEqual(blockers, [])
            self.assertIsNotNone(claim)

    def test_the_release_is_a_ledger_record_naming_its_reason(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            writer = self._unreviewed_writer(tasks_root, repository)
            outstanding = write_admission.outstanding_write_results(writer)
            released_digest = write_admission.state_digest(outstanding[0]["after"])

            set_task_status(writer, "cancelled")
            self.assertEqual(write_admission.outstanding_write_results(writer), [])

            record = write_admission.read_ledger(writer)[-1]
            self.assertEqual(record["record"], "scope_released")
            self.assertEqual(record["reason"], "owning_task_cancelled")
            self.assertEqual(record["owner_status"], "cancelled")
            self.assertEqual(record["released_run_ids"], ["run-1"])
            self.assertEqual(
                record["released_obligations"],
                [
                    {
                        "run_id": "run-1",
                        "repository": str(repository.resolve()),
                        "kind": "write_result",
                        "write_result_digest": released_digest,
                    }
                ],
            )

    def test_the_release_neither_rewrites_nor_repeats_the_earlier_records(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            writer = self._unreviewed_writer(tasks_root, repository)
            requesting = make_task(tasks_root, "0002-next")
            evidence = write_admission.read_ledger(writer)

            set_task_status(writer, "cancelled")
            for _ in range(3):
                write_admission.admission_blockers(
                    tasks_root=tasks_root,
                    repository=repository,
                    requesting_task=requesting,
                    is_live=lambda task: False,
                )
            ledger = write_admission.read_ledger(writer)
            self.assertEqual(ledger[: len(evidence)], evidence)
            self.assertEqual(
                [record["record"] for record in ledger[len(evidence) :]],
                ["scope_released"],
            )

    def test_a_live_task_still_holds_the_repository(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            cancelled = self._unreviewed_writer(tasks_root, repository)
            set_task_status(cancelled, "cancelled")
            live = make_task(tasks_root, "0002-live")
            write_admission.open_write_scope(
                live, repository, "run-live", claimant_pid=os.getpid()
            )
            requesting = make_task(tasks_root, "0003-next")

            blockers = write_admission.admission_blockers(
                tasks_root=tasks_root,
                repository=repository,
                requesting_task=requesting,
                is_live=lambda task: task == live,
            )
            self.assertEqual(
                [(Path(item["task"]).name, item["reason"]) for item in blockers],
                [("0002-live", "live_overlapping_write")],
            )

    def test_a_cancelled_task_whose_writer_is_still_live_keeps_the_repository(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            cancelled = make_task(tasks_root, "0001-cancelled", status="cancelled")
            write_admission.open_write_scope(
                cancelled, repository, "run-1", claimant_pid=os.getpid()
            )
            (repository / "source.txt").write_text("still writing\n", encoding="utf-8")
            requesting = make_task(tasks_root, "0002-next")

            blockers = write_admission.admission_blockers(
                tasks_root=tasks_root,
                repository=repository,
                requesting_task=requesting,
                is_live=lambda task: True if task == cancelled else False,
            )
            self.assertEqual(
                [item["reason"] for item in blockers], ["live_overlapping_write"]
            )
            self.assertEqual(
                [record["record"] for record in write_admission.read_ledger(cancelled)],
                ["opened"],
            )

    def test_cancelling_releases_a_dead_divergent_abandoned_scope(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            abandoned = make_task(tasks_root, "0001-abandoned")
            requesting = make_task(tasks_root, "0002-next")
            write_admission.open_write_scope(abandoned, repository, "run-a")
            (repository / "source.txt").write_text("abandoned edit\n", encoding="utf-8")
            self.assertEqual(
                [
                    item["reason"]
                    for item in write_admission.admission_blockers(
                        tasks_root=tasks_root,
                        repository=repository,
                        requesting_task=requesting,
                        is_live=lambda task: False,
                    )
                ],
                ["unreviewed_overlapping_write"],
            )

            set_task_status(abandoned, "cancelled")
            self.assertEqual(
                write_admission.admission_blockers(
                    tasks_root=tasks_root,
                    repository=repository,
                    requesting_task=requesting,
                    is_live=lambda task: False,
                ),
                [],
            )
            record = write_admission.read_ledger(abandoned)[-1]
            self.assertEqual(record["record"], "scope_released")
            self.assertEqual(record["reason"], "owning_task_cancelled")
            self.assertEqual(
                [item["kind"] for item in record["released_obligations"]],
                ["abandoned_scope"],
            )

    def test_cancelling_records_every_repository_of_an_abandoned_exact_set(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            first_root = root / "first"
            second_root = root / "second"
            first_root.mkdir()
            second_root.mkdir()
            repositories = [make_repository(first_root), make_repository(second_root)]
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            abandoned = make_task(tasks_root, "0001-abandoned")
            requesting = make_task(tasks_root, "0002-next")
            # One run holds the whole exact set under a single run id, and dies
            # having diverged both repositories.
            for repository in repositories:
                write_admission.open_write_scope(abandoned, repository, "run-set")
                (repository / "source.txt").write_text(
                    "abandoned edit\n", encoding="utf-8"
                )

            set_task_status(abandoned, "cancelled")
            for repository in repositories:
                self.assertEqual(
                    write_admission.admission_blockers(
                        tasks_root=tasks_root,
                        repository=repository,
                        requesting_task=requesting,
                        is_live=lambda task: False,
                    ),
                    [],
                )

            released = [
                obligation
                for record in write_admission.read_ledger(abandoned)
                if record["record"] == "scope_released"
                for obligation in record["released_obligations"]
            ]
            self.assertEqual(
                [
                    (item["run_id"], item["repository"], item["kind"])
                    for item in released
                ],
                [
                    ("run-set", str(repository.resolve()), "abandoned_scope")
                    for repository in repositories
                ],
            )
            self.assertEqual(
                len({item["write_result_digest"] for item in released}),
                len(repositories),
            )

    def test_a_released_obligation_is_not_recorded_twice(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            first_root = root / "first"
            second_root = root / "second"
            first_root.mkdir()
            second_root.mkdir()
            repositories = [make_repository(first_root), make_repository(second_root)]
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            abandoned = make_task(tasks_root, "0001-abandoned")
            requesting = make_task(tasks_root, "0002-next")
            for repository in repositories:
                write_admission.open_write_scope(abandoned, repository, "run-set")
                (repository / "source.txt").write_text(
                    "abandoned edit\n", encoding="utf-8"
                )

            set_task_status(abandoned, "cancelled")
            for _ in range(3):
                for repository in repositories:
                    write_admission.admission_blockers(
                        tasks_root=tasks_root,
                        repository=repository,
                        requesting_task=requesting,
                        is_live=lambda task: False,
                    )
            self.assertEqual(
                [
                    record["record"]
                    for record in write_admission.read_ledger(abandoned)
                ],
                ["opened", "opened", "scope_released", "scope_released"],
            )

    def test_a_task_taken_back_out_of_cancelled_owes_its_review_again(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repository = make_repository(root)
            tasks_root = root / "tasks"
            tasks_root.mkdir()
            writer = self._unreviewed_writer(tasks_root, repository)
            requesting = make_task(tasks_root, "0002-next")
            set_task_status(writer, "cancelled")
            self.assertEqual(
                write_admission.admission_blockers(
                    tasks_root=tasks_root,
                    repository=repository,
                    requesting_task=requesting,
                    is_live=lambda task: False,
                ),
                [],
            )

            set_task_status(writer, "in_progress")
            self.assertEqual(
                [
                    item["reason"]
                    for item in write_admission.admission_blockers(
                        tasks_root=tasks_root,
                        repository=repository,
                        requesting_task=requesting,
                        is_live=lambda task: False,
                    )
                ],
                ["unreviewed_overlapping_write"],
            )


if __name__ == "__main__":
    unittest.main()


class ClosedTaskReleasesRepositoryTests(unittest.TestCase):
    """A task closed with its bound review approved holds nothing afterwards.

    The finish check requires a task's own worktree to be removed before the
    close, so the next writer's admission must not need that tree to see that
    the task closed (task 2046 → 2047 on the installation, 22.12.2026).
    """

    def _closed_writer(self, root: Path, *, status: str = "completed"):
        repository = make_repository(root)
        worktree = root / "wt-first"
        subprocess.run(
            ["git", "-C", str(repository), "worktree", "add", "-q", "-b", "rework/first",
             str(worktree)],
            check=True,
        )
        tasks_root = root / "tasks"
        tasks_root.mkdir()
        first = make_task(tasks_root, "0001-first", status=status)
        second = make_task(tasks_root, "0002-second")
        write_admission.open_write_scope(first, worktree, "run-a")
        (worktree / "source.txt").write_text("reviewed\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(worktree), "commit", "-qam", "first"], check=True)
        write_admission.close_write_scope(first, "run-a", repository=worktree)
        subprocess.run(
            ["git", "-C", str(repository), "worktree", "remove", str(worktree)], check=True
        )
        # Somebody else's unpublished branch in the same Git directory.
        subprocess.run(["git", "-C", str(repository), "branch", "rework/other"], check=True)
        return repository, tasks_root, first, second

    def _blockers(self, repository, tasks_root, second, review):
        with mock.patch.object(
            write_admission.review_admission, "independent_review_status",
            return_value=review,
        ), mock.patch.object(
            write_admission, "completion_ready",
            side_effect=AssertionError("a bound task's tree must not be asked"),
        ):
            return write_admission.admission_blockers(
                tasks_root=tasks_root,
                repository=repository,
                requesting_task=second,
                is_live=lambda task: False,
            )

    def test_closed_task_with_removed_worktree_admits_the_next_writer(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            repository, tasks_root, first, second = self._closed_writer(Path(raw))
            blockers = self._blockers(
                repository, tasks_root, second, {"required": True, "satisfied": True}
            )
            self.assertEqual(blockers, [])
            receipt = write_admission.read_ledger(first)[-1]
            self.assertEqual(receipt["record"], "completion_accepted")
            self.assertEqual(receipt["source"], write_admission.CLOSED_ACCEPTANCE_SOURCE)
            self.assertEqual(receipt["accepted_run_ids"], ["run-a"])

    def test_a_returned_review_still_refuses_the_next_writer(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            repository, tasks_root, _first, second = self._closed_writer(Path(raw))
            blockers = self._blockers(
                repository, tasks_root, second, {"required": True, "satisfied": False}
            )
            self.assertEqual(
                [blocker["reason"] for blocker in blockers],
                [write_admission.UNREVIEWED_OVERLAPPING_WRITE],
            )

    def test_an_approved_but_unclosed_task_still_refuses_the_next_writer(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            repository, tasks_root, _first, second = self._closed_writer(
                Path(raw), status="blocked"
            )
            blockers = self._blockers(
                repository, tasks_root, second, {"required": True, "satisfied": True}
            )
            self.assertEqual(
                [blocker["reason"] for blocker in blockers],
                [write_admission.UNREVIEWED_OVERLAPPING_WRITE],
            )

    def test_the_close_itself_records_the_acceptance(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            _repository, _tasks_root, first, _second = self._closed_writer(Path(raw))
            with mock.patch.object(
                write_admission.review_admission, "independent_review_status",
                return_value={"required": True, "satisfied": False},
            ):
                self.assertIsNone(write_admission.accept_closed_task(first))
            with mock.patch.object(
                write_admission.review_admission, "independent_review_status",
                return_value={"required": True, "satisfied": True},
            ):
                receipt = write_admission.accept_closed_task(first)
            self.assertEqual(receipt["accepted_run_ids"], ["run-a"])
            self.assertEqual(write_admission.outstanding_write_results(first), [])
