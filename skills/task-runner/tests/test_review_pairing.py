"""Installation review pairing: preferred reviewer, allowed fallback, real probe."""

import argparse
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import review_admission  # noqa: E402
import review_pairing  # noqa: E402
import task_runner  # noqa: E402

PAIRING = {
    "schema_version": 1,
    "providers": {
        "codex": {"executable": "codex", "review_model": "codex-review-model"},
        "claude": {"executable": "claude"},
    },
    "pairs": {
        "codex": {"preferred_reviewer": "claude", "fallback": "isolated_same_provider"},
        "claude": {"preferred_reviewer": "codex", "fallback": "isolated_same_provider"},
    },
}
WRITE_GRANT = {"sandbox_mode": "danger-full-access", "granted_directories": ["/srv/r"], "grants_write": True}
READ_ONLY = {"sandbox_mode": "read-only", "granted_directories": ["/srv/r"], "grants_write": False}
BOTH = lambda name: f"/usr/bin/{name}"  # noqa: E731


def reachable(*providers):
    return lambda provider, executable: {
        "provider": provider,
        "available": provider in providers,
        "detail": "answered a launch probe" if provider in providers else "launch probe exited 1: limit",
    }


def admit_author(task_dir: Path, author: str, check) -> dict:
    assurance, selection = review_pairing.select(PAIRING, author, check=check)
    selection["pairing"] = PAIRING
    record = review_admission.admit_launch(
        task_dir, workflow="standard", author_runner=author, access_grant=WRITE_GRANT,
        contract={}, assurance=assurance, review_pairing=selection, configured_resolver=BOTH,
    )
    review_admission.commit_admission(task_dir, record)
    review_admission.confirm_admission(task_dir)
    return record


def admit_review(task_dir: Path, author: str, check, grant=READ_ONLY) -> dict:
    _, selection = review_pairing.select(PAIRING, author, check=check)
    reviewer = review_admission.PROVIDER_TO_RUNNER[selection["reviewer"]]
    return review_admission.evaluate(
        task_dir, workflow="standard", author_runner=reviewer, access_grant=grant,
        contract={}, review_launch=True, review_pairing=selection,
    )


class SelectionTests(unittest.TestCase):
    def test_preferred_reviewer_is_the_other_provider_when_it_answers(self):
        assurance, selection = review_pairing.select(PAIRING, "claude", check=reachable("codex"))
        self.assertEqual(assurance["strategy"], "cross_provider")
        self.assertEqual(assurance["review_provider"], "codex")
        self.assertEqual(selection["reviewer"], "codex")
        # The document is a plain dev-pipeline assurance: no pairing-only fields.
        self.assertEqual(set(assurance["providers"]["codex"]), {"executable"})

    def test_unreachable_preferred_selects_isolated_same_provider_with_reason(self):
        assurance, selection = review_pairing.select(PAIRING, "codex", check=reachable())
        self.assertEqual(assurance["strategy"], "isolated_same_provider")
        self.assertEqual(selection["reviewer"], "codex")
        self.assertIn("`claude` is unavailable", selection["reason"])
        self.assertIn("limit", selection["reason"])

    def test_without_fallback_an_unreachable_preferred_still_binds_and_refuses(self):
        pairing = {**PAIRING, "pairs": {"claude": {"preferred_reviewer": "codex"}}}
        assurance, selection = review_pairing.select(pairing, "claude", check=reachable())
        self.assertEqual(assurance["review_provider"], "codex")
        pair = review_admission.resolve_pair(
            author_runner="claude", assurance=assurance, configured_resolver=lambda _: None
        )
        self.assertFalse(pair["bound"])

    def test_validation_refuses_a_self_review_preference_and_unknown_fallback(self):
        for pairs in (
            {"codex": {"preferred_reviewer": "codex"}},
            {"codex": {"preferred_reviewer": "claude", "fallback": "live_acceptance_only"}},
        ):
            with self.assertRaises(review_pairing.ReviewPairingError):
                review_pairing.validate({**PAIRING, "pairs": pairs})

    def test_probe_is_a_real_launch_and_reports_failure(self):
        completed = mock.Mock(returncode=1, stdout="", stderr="429 usage limit reached")
        with mock.patch.object(review_pairing.subprocess, "run", return_value=completed) as run:
            result = review_pairing.probe("claude", "claude")
        self.assertFalse(result["available"])
        self.assertIn("usage limit", result["detail"])
        command = run.call_args.args[0]
        self.assertIn("--print", command)
        # The prompt must follow `--`, or Claude reads it as a `--tools` value.
        self.assertEqual(command[-2:], ["--", review_pairing.PROBE_PROMPT])
        with mock.patch.object(review_pairing.subprocess, "run", side_effect=FileNotFoundError):
            self.assertFalse(review_pairing.probe("codex", "codex")["available"])


class AdmissionTests(unittest.TestCase):
    def test_review_probes_again_and_prefers_a_provider_that_came_back(self):
        with tempfile.TemporaryDirectory() as raw:
            task = Path(raw)
            author = admit_author(task, "claude", reachable())  # codex down at start
            self.assertEqual(author["pair"]["reviewer_runner"], "claude")
            review = admit_review(task, "claude", reachable("codex"))  # back at review
        self.assertEqual(review["decision"], "admitted_review")
        self.assertEqual(review["pair"]["reviewer_runner"], "codex")
        self.assertEqual(review["pair"]["assurance_strategy"], "cross_provider")

    def test_fallback_review_is_admitted_only_read_only_and_names_the_reason(self):
        with tempfile.TemporaryDirectory() as raw:
            task = Path(raw)
            admit_author(task, "codex", reachable("claude"))
            review = admit_review(task, "codex", reachable())
            writable = admit_review(task, "codex", reachable(), grant=WRITE_GRANT)
        self.assertEqual(review["decision"], "admitted_review")
        self.assertEqual(review["pair"]["assurance_strategy"], "isolated_same_provider")
        self.assertIn("`claude` is unavailable", review["pair"]["detail"])
        self.assertEqual(writable["decision"], "refused")

    def test_same_provider_review_without_a_failed_probe_is_refused(self):
        with tempfile.TemporaryDirectory() as raw:
            task = Path(raw)
            admit_author(task, "codex", reachable("claude"))
            review = review_admission.evaluate(
                task, workflow="standard", author_runner="codex", access_grant=READ_ONLY,
                contract={}, review_launch=True,
                review_pairing={"reviewer": "codex", "probe": {"available": True}},
            )
        self.assertEqual(review["decision"], "refused")

    def test_acceptance_takes_preferred_or_recorded_fallback_rounds_only(self):
        with tempfile.TemporaryDirectory() as raw:
            task = Path(raw)
            admit_author(task, "codex", reachable("claude"))
            review_admission.record_review_round(
                task, event_id="r1", decision={"decision": "approved", "findings": []},
                review_provider="codex",
            )
            unrecorded = review_admission.independent_review_status(task)
            _, selection = review_pairing.select(PAIRING, "codex", check=reachable())
            review_admission.record_review_round(
                task, event_id="r2", decision={"decision": "approved", "findings": []},
                review_provider="codex", review_selection=selection,
            )
            fallback = review_admission.independent_review_status(task)
            review_admission.record_review_round(
                task, event_id="r3", decision={"decision": "approved", "findings": []},
                review_provider="claude",
            )
            preferred = review_admission.independent_review_status(task)
        self.assertFalse(unrecorded["satisfied"])
        self.assertTrue(fallback["satisfied"])
        self.assertIn("read-only session", fallback["reason"])
        self.assertTrue(preferred["satisfied"])


class LauncherTests(unittest.TestCase):
    def test_without_a_pairing_the_launch_keeps_its_configured_assurance(self):
        args = argparse.Namespace(review_pairing=None, assurance_config=None, runner="claude")
        self.assertEqual(task_runner.launch_assurance(args, False), (None, None))

    def test_pairing_and_assurance_config_together_are_refused(self):
        args = argparse.Namespace(review_pairing="p.json", assurance_config="a.json", runner="claude")
        with self.assertRaises(SystemExit):
            task_runner.launch_assurance(args, False)

    def test_pairing_file_selects_the_assurance_for_the_author(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "pairing.json"
            path.write_text(__import__("json").dumps(PAIRING))
            args = argparse.Namespace(review_pairing=str(path), assurance_config=None, runner="claude")
            with mock.patch.object(review_pairing, "probe", reachable("codex")):
                assurance, selection = task_runner.launch_assurance(args, False)
        self.assertEqual(assurance["strategy"], "cross_provider")
        self.assertEqual(selection["pairing"], PAIRING)


if __name__ == "__main__":
    unittest.main()
