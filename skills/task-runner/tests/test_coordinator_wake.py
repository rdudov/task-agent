"""The end of a run wakes the session that launched it, once, with a sweep behind it."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import coordinator_wake  # noqa: E402
import task_runner  # noqa: E402

TARGET = {"kind": "tmux", "socket": "/tmp/tmux-1/default", "pane": "%7", "pane_pid": "42"}


def make_task(root: Path, name: str = "12-demo", *, finished: bool = True) -> Path:
    task = root / name
    (task / ".runner").mkdir(parents=True)
    meta = {"runner": "claude", "child_started_at": "2026-12-22T10:00:00+00:00"}
    if finished:
        meta["finished_at"] = "2026-12-22T10:30:00+00:00"
    (task / ".runner" / "runner.json").write_text(json.dumps(meta))
    (task / "status.json").write_text(json.dumps({"state": "blocked", "current_step": "handed to review"}))
    (task / "report.md").write_text("summary")
    coordinator_wake.remember_target(task, TARGET)
    return task


class Recorder:
    def __init__(self, outcome="delivered"):
        self.calls = []
        self.outcome = outcome

    def __call__(self, target, text):
        self.calls.append((target["pane"], text))
        return self.outcome, "ok"


class WakeTests(unittest.TestCase):
    def test_run_end_wakes_once_with_task_state_and_summary_path(self):
        with tempfile.TemporaryDirectory() as raw:
            task = make_task(Path(raw))
            send = Recorder()
            meta = json.loads((task / ".runner" / "runner.json").read_text())
            first = coordinator_wake.wake(task, meta, source="watcher", send=send)
            again = coordinator_wake.wake(task, meta, source="sweep", send=send)
        self.assertEqual(first["outcome"], "delivered")
        self.assertIsNone(again)
        self.assertEqual(len(send.calls), 1)
        text = send.calls[0][1]
        self.assertIn("12-demo", text)
        self.assertIn("`blocked`", text)
        self.assertIn("report.md", text)

    def test_no_target_means_nobody_to_wake(self):
        with tempfile.TemporaryDirectory() as raw:
            task = make_task(Path(raw))
            (task / coordinator_wake.TARGET_RECORD).unlink()
            self.assertIsNone(coordinator_wake.wake(task, {"child_started_at": "x"}, source="watcher", send=Recorder()))

    def test_sweep_wakes_a_lost_event_and_skips_live_or_settled_runs(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            lost = make_task(root, "1-lost", finished=False)
            live = make_task(root, "2-live", finished=False)
            done = make_task(root, "3-done")
            send = Recorder()
            coordinator_wake.wake(done, json.loads((done / ".runner/runner.json").read_text()),
                                  source="watcher", send=send)
            results = coordinator_wake.sweep(
                root, live=lambda task: ["child"] if task == live else [], send=send
            )
        self.assertEqual([entry["task"] for entry in results], ["1-lost"])
        self.assertIn("watcher did not report the end", send.calls[-1][1])

    def test_failed_delivery_is_retried_by_the_next_sweep(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            make_task(root)
            coordinator_wake.sweep(root, live=lambda _: [], send=Recorder("failed"))
            retried = coordinator_wake.sweep(root, live=lambda _: [], send=Recorder())
        self.assertEqual(retried[0]["outcome"], "delivered")

    def test_detect_target_takes_the_launching_pane_and_checks_it_exists(self):
        env = {"TMUX": "/tmp/tmux-1/default,99,0", "TMUX_PANE": "%7"}
        with mock.patch.object(coordinator_wake, "_pane_pid", return_value="42"):
            target = coordinator_wake.detect_target(env)
        self.assertEqual(target["pane"], "%7")
        self.assertEqual(target["socket"], "/tmp/tmux-1/default")
        with mock.patch.object(coordinator_wake, "_pane_pid", return_value=None):
            self.assertIsNone(coordinator_wake.detect_target(env))
        self.assertIsNone(coordinator_wake.detect_target({}))
        with self.assertRaises(ValueError):
            coordinator_wake.detect_target({"TASK_AGENT_WAKE": "mail:x"})

    def test_deliver_refuses_a_recycled_pane(self):
        with mock.patch.object(coordinator_wake, "_pane_pid", return_value="77"):
            outcome, _ = coordinator_wake.deliver(TARGET, "hi")
        self.assertEqual(outcome, "target_gone")

    def test_children_do_not_inherit_the_coordinator_pane(self):
        with mock.patch.dict(task_runner.os.environ, {"TMUX": "s,1,0", "TMUX_PANE": "%7"}):
            env = task_runner.child_environment("codex")
        self.assertNotIn("TMUX_PANE", env)
        self.assertNotIn("TMUX", env)



class WakeTimingTests(unittest.TestCase):
    def test_wake_waits_for_the_supervising_process_to_leave(self):
        """An installation may keep the watcher alive after the engine returns."""
        with mock.patch.object(task_runner.atexit, "register") as register, \
                mock.patch.object(task_runner, "notify_coordinator") as notify:
            task_runner.wake_coordinator_at_exit(Path("/tmp/12-demo"))
        notify.assert_not_called()
        register.assert_called_once_with(notify, Path("/tmp/12-demo"))


if __name__ == "__main__":
    unittest.main()
