"""Real filesystem/runner regressions for standard review convergence."""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import review_admission as review
import review_progress
import task_phases
import task_runner


def put(task, path, value):
    p = task / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(value) if not isinstance(value, str) else value)


def setup_task(tmp_path, waiting=False):
    task = tmp_path / "tasks" / "001-result"
    task.mkdir(parents=True)
    put(task, "task.md", '---\nid: 1\nstatus: blocked\nstatus_detail: '
        + ('missing_user_input' if waiting else 'review_pending') + '\n---\n# Result\n')
    put(task, "plan.md", "# Plan\n")
    put(task, "status.json", {"state": "blocked", "blocker": "missing_user_input" if waiting else None})
    put(task, "task_contract.json", {"version": 1})
    put(task, "task_lifecycle.json", {"run_generation": 1})
    put(task, "deliverables/manifest.json", {"deliverables": ["result.png"]})
    put(task, "deliverables/result.png", "image bytes")
    put(task, "completion-answer.txt", "Please choose the margins.")
    # Binding is real; no provider is called to validate filesystem decisions.
    record = review.admit_launch(task, workflow="standard", author_runner="claude",
        access_grant={"sandbox_mode": "workspace-write", "grants_write": False,
                      "granted_directories": [], "target_repositories": []},
        contract={"gate_status": "gated"}, which=lambda _: "/test/provider")
    review.commit_admission(task, record)
    review.confirm_admission(task)
    return task


def begin_review(task, attempt="attempt-1"):
    candidate = review_progress.snapshot(task, [], include_evidence=True)
    candidate["attempt"] = attempt
    task_phases.record_phase(task, "review", cause={"review_candidate": candidate})
    put(task, ".runner/review-admission.json", {"admission_id": attempt, "classification": {"work_class": "review"}})
    return candidate


def publication(task, findings=None):
    value = {"schema_version": 1, "round": len(review.review_rounds(task)) + 1,
             "decision": "rework", "findings": findings if findings is not None else [{"id": "F1", "summary": "Missing proof"}]}
    put(task, "findings.md", "# Findings\nVerdict: rework\n")
    put(task, "review-findings.json", value)
    return value


@pytest.mark.parametrize("payload", [None, [], {"schema_version": 2}, {"round": 0}, {"decision": "approved"}, {"findings": []},
    {"findings": ["not object"]}, {"findings": [{"id": "", "summary": "problem"}]},
    {"findings": [{"id": str(i), "summary": "problem"} for i in range(21)]}])
def test_invalid_rework_never_appends_and_never_returns_author(tmp_path, payload):
    task = setup_task(tmp_path, waiting=True)
    begin_review(task)
    value = publication(task)
    if payload is None:
        (task / "review-findings.json").unlink()
    else:
        put(task, "review-findings.json", {**value, **payload} if isinstance(payload, dict) else payload)
    entry = task_runner.record_standard_review_round(task, "codex")
    assert entry is None
    assert review.review_rounds(task) == []
    action = review.standard_review_action(task)
    assert action["action"] == "stop_review_infrastructure"
    assert action["waiting_for_user"] is True
    assert len(review.infrastructure_obligations(task)) == 1
    task_runner.record_standard_review_round(task, "codex")
    assert len(review.infrastructure_obligations(task)) == 1


@pytest.mark.parametrize("finding", [
    {"id": "F-" + "long-reviewer-identity" * 3, "summary": "Missing proof"},
    {"id": "F1", "summary": "A real problem described at length. " * 20},
    {"id": "F1", "summary": "Missing proof", "evidence": ["verification.md"]},
    {"id": "F1", "summary": "Missing proof", "evidence": ["../outside.json", "/etc/hosts"]},
    {"id": "F1", "summary": "Missing proof", "evidence": "evidence/proof.json"},
])
def test_finding_form_never_refuses_the_review(tmp_path, finding):
    task = setup_task(tmp_path)
    begin_review(task)
    put(task, "verification.md", "# Verification\n")
    publication(task, [finding])
    entry = task_runner.record_standard_review_round(task, "codex")
    assert entry is not None and entry["decision"] == "rework"
    assert entry["findings"] == [finding]  # full text reaches the author
    assert review.infrastructure_obligations(task) == []
    assert entry["finding_evidence"] == {finding["id"]: {}}  # unusable binding ignored
    assert review.standard_review_action(task)["action"] == "rework"


def test_symlinked_evidence_is_dropped_not_refused(tmp_path):
    task = setup_task(tmp_path)
    begin_review(task)
    (task / "evidence").mkdir()
    (task / "evidence/proof.json").symlink_to(task / "task.md")
    put(task, "evidence/real.json", "{}")
    publication(task, [{"id": "F1", "summary": "Missing proof",
                        "evidence": ["evidence/proof.json", "evidence/real.json"]}])
    entry = task_runner.record_standard_review_round(task, "codex")
    assert list(entry["finding_evidence"]["F1"]) == ["evidence/real.json"]
    assert review.infrastructure_obligations(task) == []


def test_missing_verdict_still_files_an_infrastructure_defect(tmp_path):
    task = setup_task(tmp_path)
    begin_review(task)
    publication(task)
    put(task, "findings.md", "# Findings\nno verdict line\n")
    assert task_runner.record_standard_review_round(task, "codex") is None
    assert len(review.infrastructure_obligations(task)) == 1
    assert review.standard_review_action(task)["action"] == "stop_review_infrastructure"


def test_wait_survives_reviewer_status_and_process_restart(tmp_path):
    task = setup_task(tmp_path, waiting=True)
    begin_review(task)
    publication(task)
    task_runner.record_standard_review_round(task, "codex")
    put(task, "status.json", {"state": "completed", "current_step": "Reviewer done"})
    assert review.standard_review_action(task)["action"] == "wait_user"
    assert len(review.review_rounds(task)) == 1
    # The answer is read again entirely from durable files, no cached controller.
    import subprocess
    code = 'import json,sys;from pathlib import Path;import review_admission;print(json.dumps(review_admission.standard_review_action(Path(sys.argv[1]))))'
    output = subprocess.check_output([sys.executable, "-c", code, str(task)],
        env={**os.environ, "PYTHONPATH": str(Path(review.__file__).parent)}, text=True)
    assert json.loads(output)["action"] == "wait_user"


def test_same_candidate_no_prose_or_timestamp_basis_and_new_user_continues(tmp_path):
    task = setup_task(tmp_path)
    begin_review(task)
    publication(task)
    task_runner.record_standard_review_round(task, "codex")
    assert review.standard_review_action(task)["action"] == "rework"
    task_phases.record_phase(task, "rework")
    for path in ("findings.md", "verification.md", "trace.md", "completion-answer.txt"):
        put(task, path, "New prose: please review again, yesterday's issue is fixed.")
    os.utime(task / "deliverables/result.png", None)
    put(task, "deliverables/manifest.json", '{ "deliverables" : ["result.png"] }')
    assert review.standard_review_action(task)["action"] == "stop_no_progress"
    put(task, "task_lifecycle.json", {"run_generation": 2})
    assert review.standard_review_action(task)["action"] == "review"
    assert task.name == "001-result"


@pytest.mark.parametrize("path", ["requirements.md", "task_contract.json", "deliverables/result.png"])
def test_observable_changes_allow_review(tmp_path, path):
    task = setup_task(tmp_path)
    begin_review(task)
    publication(task)
    task_runner.record_standard_review_round(task, "codex")
    task_phases.record_phase(task, "rework")
    put(task, path, '{"changed":true}')
    assert review.standard_review_action(task)["action"] == "review"


def test_evidence_bytes_must_change_and_be_tied_to_prior_finding(tmp_path):
    task = setup_task(tmp_path)
    put(task, "live-evidence/proof.json", "old")
    begin_review(task)
    publication(task, [{"id": "F1", "summary": "Need proof", "evidence": ["live-evidence/proof.json"]}])
    task_runner.record_standard_review_round(task, "codex")
    task_phases.record_phase(task, "rework")
    put(task, "live-evidence/unrelated.json", "new unrelated proof")
    assert review.standard_review_action(task)["action"] == "stop_no_progress"
    os.utime(task / "live-evidence/proof.json", None)
    assert review.standard_review_action(task)["action"] == "stop_no_progress"
    put(task, "live-evidence/proof.json", "new actual proof")
    action = review.standard_review_action(task)
    assert action["action"] == "review"
    assert "finding:F1:live-evidence/proof.json" in action["changed_basis"]


def test_real_useful_rework_has_no_round_budget(tmp_path):
    task = setup_task(tmp_path)
    for index in range(25):
        begin_review(task, f"review-{index}")
        publication(task)
        assert task_runner.record_standard_review_round(task, "codex")["round"] == index + 1
        assert review.standard_review_action(task)["action"] == "rework"
        task_phases.record_phase(task, "rework")
        put(task, "deliverables/result.png", f"useful revision {index}")
        assert review.standard_review_action(task)["action"] == "review"


@pytest.mark.parametrize("unsafe", ["missing", "symlink", "directory", "malformed"])
def test_invalid_candidate_is_never_equal(tmp_path, unsafe):
    task = setup_task(tmp_path)
    begin_review(task)
    if unsafe == "missing":
        (task / "deliverables/result.png").unlink()
    elif unsafe == "symlink":
        (task / "deliverables/result.png").unlink()
        (task / "deliverables/result.png").symlink_to(task / "task.md")
    elif unsafe == "directory":
        (task / "deliverables/result.png").unlink()
        (task / "deliverables/result.png").mkdir()
    else:
        put(task, "deliverables/manifest.json", "[")
    assert review.standard_review_action(task)["action"] == "stop_invalid_candidate"


def test_generic_dev_pipeline_decision_keeps_its_own_finding_shape(tmp_path):
    task = setup_task(tmp_path)
    decision = {"decision": "rework_required", "findings": [{"id": f"F{i}", "severity": "critical"} for i in range(25)]}
    assert len(review.record_review_round(task, event_id="pipeline", decision=decision)["finding_ids"]) == 25


def test_new_user_input_after_protocol_failure_can_obtain_new_review(tmp_path):
    task = setup_task(tmp_path, waiting=True)
    begin_review(task)
    publication(task, [])
    assert task_runner.record_standard_review_round(task, "codex") is None
    task_phases.record_phase(task, "rework")
    put(task, "task_lifecycle.json", {"run_generation": 2})
    assert review.standard_review_action(task)["action"] == "review"


def test_approval_of_available_work_does_not_complete_a_user_wait(tmp_path):
    import task_completion
    task = setup_task(tmp_path, waiting=True)
    begin_review(task)
    put(task, "findings.md", "# Available work\nVerdict: approved\n")
    put(task, "review-findings.json", {"schema_version": 1, "round": 1, "decision": "approved", "findings": []})
    assert task_runner.record_standard_review_round(task, "codex")["decision"] == "approved"
    assert review.standard_review_action(task)["action"] == "wait_user"
    ready, reason = task_completion.completion_ready(task, defer_task_status=True)
    assert ready is False
    assert reason.gate == "missing_user_input"
    assert task_completion.independent_review_blocker(task) is None  # approved available part


def test_blocked_without_missing_user_input_is_not_a_user_wait(tmp_path):
    task = setup_task(tmp_path)
    begin_review(task)
    publication(task)
    task_runner.record_standard_review_round(task, "codex")
    assert review.standard_review_action(task)["waiting_for_user"] is False
    assert review.standard_review_action(task)["action"] == "rework"


def test_added_and_unregistered_files_change_only_registered_identity(tmp_path):
    task = setup_task(tmp_path)
    before = begin_review(task)
    put(task, "deliverables/extra.txt", "extra")
    assert review_progress.snapshot(task, [])["files"] == before["files"]
    put(task, "deliverables/manifest.json", {"deliverables": ["extra.txt", "result.png"]})
    assert review_progress.snapshot(task, [])["files"] != before["files"]
    put(task, "deliverables/manifest.json", {"deliverables": []})
    assert review_progress.snapshot(task, [])["files"] == {}


def test_code_candidate_uses_existing_git_identity_with_empty_manifest(tmp_path):
    import subprocess
    task = setup_task(tmp_path)
    repository = tmp_path / "repo"
    repository.mkdir()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repository), *args], stderr=subprocess.STDOUT)
    git("init", "-b", "main")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    (repository / "source.py").write_text("version = 1\n")
    git("add", "source.py")
    git("commit", "-m", "Fixture")
    put(task, "deliverables/manifest.json", {"deliverables": []})
    before = review_progress.snapshot(task, [str(repository)])
    (repository / "source.py").write_text("version = 2\n")
    after = review_progress.snapshot(task, [str(repository)])
    assert "repositories" in review_progress.changes(task, before, after, {})


def test_wait_protocol_failure_never_persists_an_author_handoff(tmp_path):
    import task_completion
    task = setup_task(tmp_path, waiting=True)
    begin_review(task)
    publication(task, [])
    task_runner.record_standard_review_round(task, "codex")
    blocker = task_completion.independent_review_blocker(task)
    assert "phase_transition" not in blocker
    assert blocker["next_action"]["action"] == "stop_review_infrastructure"


def test_invalid_later_attempt_cannot_borrow_earlier_approval(tmp_path):
    import task_completion
    task = setup_task(tmp_path)
    begin_review(task)
    put(task, "findings.md", "Verdict: approved\n")
    assert task_runner.record_standard_review_round(task, "codex")["decision"] == "approved"
    task_phases.record_phase(task, "rework")
    put(task, "deliverables/result.png", "new candidate")
    begin_review(task, "attempt-2")
    publication(task, [])
    assert task_runner.record_standard_review_round(task, "codex") is None
    assert review.independent_review_status(task)["satisfied"] is False
    assert review.standard_review_action(task)["action"] == "stop_review_infrastructure"
    assert "phase_transition" not in task_completion.independent_review_blocker(task)


def test_author_can_name_changed_proof_for_prior_id_without_reviewer_preselection(tmp_path):
    task = setup_task(tmp_path)
    put(task, "live-evidence/proof.json", "old unchanged proof")
    begin_review(task)
    publication(task)  # reviewer did not preselect a proof path
    task_runner.record_standard_review_round(task, "codex")
    task_phases.record_phase(task, "rework")
    publication(task, [{"id": "F1", "summary": "Closed by proof", "evidence": ["live-evidence/proof.json"]}])
    assert review.standard_review_action(task)["action"] == "stop_no_progress"  # mapping alone
    put(task, "live-evidence/proof.json", "new proof actually measured")
    assert review.standard_review_action(task)["action"] == "review"


def test_new_proof_must_name_a_real_previous_finding(tmp_path):
    task = setup_task(tmp_path)
    begin_review(task)
    publication(task)
    task_runner.record_standard_review_round(task, "codex")
    task_phases.record_phase(task, "rework")
    put(task, "live-evidence/new.json", "newly measured proof")
    publication(task, [{"id": "invented", "summary": "Proof", "evidence": ["live-evidence/new.json"]}])
    assert review.standard_review_action(task)["action"] == "stop_no_progress"
    publication(task, [{"id": "F1", "summary": "Proof", "evidence": ["live-evidence/new.json"]}])
    assert review.standard_review_action(task)["action"] == "review"


def test_failed_review_cannot_reuse_already_admitted_nonstructured_proof(tmp_path):
    task = setup_task(tmp_path)
    put(task, "live-evidence/proof.png", "old image")
    begin_review(task)
    publication(task, [{"id": "F1", "summary": "Proof", "evidence": ["live-evidence/proof.png"]}])
    task_runner.record_standard_review_round(task, "codex")
    task_phases.record_phase(task, "rework")
    put(task, "live-evidence/proof.png", "changed image")
    assert review.standard_review_action(task)["action"] == "review"
    begin_review(task, "attempt-2")
    # Old round JSON remains/reappears; it is refused and its proof change has
    # already been consumed by attempt-2, even though that review failed.
    assert task_runner.record_standard_review_round(task, "codex") is None
    assert len(review.review_rounds(task)) == 1
    assert review.standard_review_action(task)["action"] == "stop_review_infrastructure"


def test_nonwaiting_approved_review_retains_normal_completion(tmp_path):
    import task_completion
    task = setup_task(tmp_path)
    begin_review(task)
    put(task, "findings.md", "Verdict: approved\n")
    assert task_runner.record_standard_review_round(task, "codex")["decision"] == "approved"
    assert review.standard_review_action(task)["action"] == "none"
    ready, reason = task_completion.completion_ready(task, defer_task_status=True)
    assert ready is True, reason


def test_candidate_comparison_does_not_inherit_checker_cli_delivery_caps(tmp_path):
    from deliverables import check_deliverables
    task = setup_task(tmp_path)
    names = [f"part-{i}.txt" for i in range(21)]
    for name in names:
        put(task, "deliverables/" + name, "useful result")
    put(task, "deliverables/manifest.json", {"deliverables": names})
    assert check_deliverables(task)["ok"] is False  # CLI policy stays unchanged
    assert len(review_progress.snapshot(task, [])["files"]) == 21


@pytest.mark.parametrize("author_selected", [False, True])
@pytest.mark.parametrize("output", ["approved", "missing", "partial", "stale", "crashed"])
def test_evidence_only_review_through_real_launcher(tmp_path, author_selected, output):
    """Preparation retains proof links; spawn retires both old publications."""
    import subprocess

    task = setup_task(tmp_path)
    put(task, "live-evidence/proof.json", {"result": "before"})
    begin_review(task)
    finding = {"id": "F1", "summary": "Proof required", "evidence": ["live-evidence/proof.json"]}
    prior_publication = publication(task, None if author_selected else [finding])
    task_runner.record_standard_review_round(task, "codex")
    task_phases.record_phase(task, "rework")
    if author_selected:
        put(task, "review-findings.json", {**prior_publication, "findings": [finding]})
    publication_path = task / "review-findings.json"
    prior_bytes = publication_path.read_bytes()
    binary = tmp_path / "bin" / "codex"
    binary.parent.mkdir()
    binary.write_text("#!" + sys.executable + "\n" + '''
import os
from pathlib import Path
task = Path(os.environ["REVIEW_TEST_TASK"])
assert not (task / "review-findings.json").exists(), "old JSON reached new reviewer"
assert "Verdict:" not in (task / "findings.md").read_text(), "old verdict reached new reviewer"
(task / "reviewer-started").write_text("yes")
mode = os.environ["REVIEW_TEST_OUTPUT"]
if mode == "crashed":
    raise SystemExit(7)
(task / "findings.md").write_text("Verdict: " + ("approved" if mode == "approved" else "rework") + "\\n")
if mode == "partial":
    (task / "review-findings.json").write_text('{"schema_version":1,')
elif mode == "stale":
    (task / "review-findings.json").write_bytes((task / "prior-publication").read_bytes())
(task / "status.json").write_text('{"state":"completed","current_step":"Reviewer done"}')
''')
    binary.chmod(0o755)
    env = {**os.environ, "PATH": str(binary.parent) + os.pathsep + os.environ["PATH"],
           "TASK_AGENT_ROOT": str(tmp_path), "TASKS_INDEX_ROOT": str(tmp_path),
           "REVIEW_TEST_TASK": str(task), "REVIEW_TEST_OUTPUT": output}
    command = [sys.executable, str(Path(task_runner.__file__)), "review", str(task),
               "--foreground", "--memory-limit", "none"]
    # A new reference to unchanged bytes is still not progress at real preparation.
    refused = subprocess.run(command + ["--dry-run"], env=env, capture_output=True, text=True)
    assert refused.returncode != 0
    assert "stop_no_progress" in refused.stdout + refused.stderr
    assert publication_path.read_bytes() == prior_bytes
    put(task, "live-evidence/proof.json", {"result": "changed proof"})
    prepared = subprocess.run(command + ["--dry-run"], env=env, capture_output=True, text=True)
    assert prepared.returncode == 0, prepared.stdout + prepared.stderr
    assert publication_path.read_bytes() == prior_bytes
    assert not (task / "reviewer-started").exists()
    put(task, "prior-publication", prior_bytes.decode())
    launched = subprocess.run(command, env=env, capture_output=True, text=True)
    assert (task / "reviewer-started").exists(), launched.stdout + launched.stderr
    if output == "approved":
        assert len(review.review_rounds(task)) == 2
        assert review.review_rounds(task)[-1]["decision"] == "approved"
    else:
        assert review.standard_review_action(task)["action"] == "stop_review_infrastructure"
    assert len(review.review_rounds(task)) == (2 if output == "approved" else 1)


def recovery_fixture(tmp_path, failed=True):
    task = setup_task(tmp_path)
    task_runner.require_review_verdict_contract(task)
    if failed:
        begin_review(task)
        put(task, ".runner/runner.json", {
            "workflow": "standard", "review_kind": "technical", "outcome": "failed",
            "finished_at": "2026-11-08T02:18:04Z", "exit_code": 78,
            "review_admission": {"admission_id": "attempt-1"}})
    infrastructure = tmp_path / "tasks" / "002-review-infrastructure"
    infrastructure.mkdir()
    put(infrastructure, "task.md", "# Restore pre-model review launch")
    proof = {"schema_version": 1, "attempt": "attempt-1", "exit_code": 78,
             "infrastructure_task": str(infrastructure), "operator": "test operator",
             "review_session_started": False, "model_call_evidence": "wrapper refused before exec",
             "recovery_probe": {"command": "codex login status", "exit_code": 0}}
    path = infrastructure / "recovery.json"
    put(infrastructure, "recovery.json", proof)
    return task, path, proof


def test_pre_model_recovery_preserves_candidate_and_is_attempt_bound(tmp_path):
    task, path, proof = recovery_fixture(tmp_path)
    before = {str(p.relative_to(task)): p.read_bytes() for p in task.rglob("*") if p.is_file()}
    assert review.standard_review_action(task)["action"] == "stop_review_infrastructure"
    recovery = review.pre_model_review_recovery(task, path)
    assert recovery["failed_attempt"] == "attempt-1"
    assert review.review_rounds(task) == []
    assert before == {str(p.relative_to(task)): p.read_bytes() for p in task.rglob("*") if p.is_file()}
    begin_review(task, "attempt-2")
    with pytest.raises(ValueError, match="current failed attempt"):
        review.pre_model_review_recovery(task, path)


@pytest.mark.parametrize("change", ["candidate", "round", "protocol", "exit", "attempt", "running",
                                      "model", "probe", "infrastructure", "operator"])
def test_pre_model_recovery_refuses_unsafe_basis(tmp_path, change):
    task, path, proof = recovery_fixture(tmp_path)
    if change == "candidate":
        put(task, "deliverables/result.png", "changed")
    elif change == "round":
        publication(task)
        task_runner.record_standard_review_round(task, "codex")
    elif change == "protocol":
        publication(task, [])
        task_runner.record_standard_review_round(task, "codex")
    elif change == "running":
        meta = json.loads((task / ".runner/runner.json").read_text())
        meta.pop("finished_at")
        put(task, ".runner/runner.json", meta)
    else:
        key, value = {"exit": ("exit_code", 0), "attempt": ("attempt", "wrong"),
                      "model": ("review_session_started", True),
                      "probe": ("recovery_probe", {"command": "probe", "exit_code": 1}),
                      "infrastructure": ("infrastructure_task", str(task)),
                      "operator": ("operator", "")}[change]
        proof[key] = value
        path.write_text(json.dumps(proof))
    with pytest.raises(ValueError):
        review.pre_model_review_recovery(task, path)


def test_pre_model_recovery_real_review_command(tmp_path):
    """Real CLI and process launch; synthetic preflight/model, no live provider call."""
    import subprocess
    task, path, proof = recovery_fixture(tmp_path, failed=False)
    binary = tmp_path / "bin" / "codex"
    binary.parent.mkdir()
    binary.write_text("#!" + sys.executable + "\n" + '''
import os,json,sys
from pathlib import Path
task = Path(os.environ["REVIEW_TEST_TASK"])
assert "--model" in sys.argv and "gpt-6-astra" in sys.argv
assert "--sandbox" in sys.argv
if not (task / "preflight-restored").exists():
    raise SystemExit(78)
(task / "reviewer-started").write_text("fresh process")
(task / "findings.md").write_text("Verdict: approved\\n")
(task / "status.json").write_text('{"state":"completed"}')
''')
    binary.chmod(0o755)
    env = {**os.environ, "PATH": str(binary.parent) + os.pathsep + os.environ["PATH"],
           "TASK_AGENT_ROOT": str(tmp_path), "TASKS_INDEX_ROOT": str(tmp_path),
           "REVIEW_TEST_TASK": str(task)}
    command = [sys.executable, str(Path(task_runner.__file__)), "review", str(task),
               "--foreground", "--memory-limit", "none", "--model", "gpt-6-astra"]
    first = subprocess.run(command, env=env, capture_output=True, text=True)
    meta = json.loads((task / ".runner/runner.json").read_text())
    assert meta["exit_code"] == 78, first.stdout + first.stderr
    assert not (task / "reviewer-started").exists()
    assert review.review_rounds(task) == []
    proof["attempt"] = meta["review_admission"]["admission_id"]
    path.write_text(json.dumps(proof))
    put(task, "preflight-restored", "operator restored preflight")
    refused = subprocess.run(command + ["--dry-run"], env=env, capture_output=True, text=True)
    assert refused.returncode != 0
    assert "stop_review_infrastructure" in refused.stdout + refused.stderr
    before = (task / "phases.json").read_bytes()
    recovered = command + ["--recover-pre-model-failure", str(path)]
    dry = subprocess.run(recovered + ["--dry-run"], env=env, capture_output=True, text=True)
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert (task / "phases.json").read_bytes() == before
    assert not (task / "reviewer-started").exists()
    launched = subprocess.run(recovered, env=env, capture_output=True, text=True)
    assert (task / "reviewer-started").exists(), launched.stdout + launched.stderr
    candidate = review_progress.latest_snapshot(task)
    assert candidate["pre_model_recovery"]["proof"] == proof
    assert len(review.review_rounds(task)) == 1
    assert review.review_rounds(task)[0]["decision"] == "approved"
    assert candidate["pre_model_recovery"]["failed_attempt"] == proof["attempt"]
    assert json.loads((task / ".runner/runner.json").read_text())["access_grant"]["sandbox_mode"] == "read-only"


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux process identities")
@pytest.mark.parametrize("verdict", ["approved", "rework"])
def test_lost_review_recovery_real_launcher(tmp_path, verdict):
    """Lose two real launcher-owned processes after publication, then retry once."""
    import signal
    import subprocess
    import time

    import run_facts
    import task_contract

    task = setup_task(tmp_path, waiting=verdict == "approved")
    task_runner.require_review_verdict_contract(task)
    contract_path = task / "task_contract.json"
    contract = json.loads(contract_path.read_text())
    contract["required_live_evidence"] = [{"id": "installed-check", "description": "Check the installed path"}]
    put(task, "task_contract.json", contract)
    put(task, "live-evidence/author.json", {"result": "original"})
    begin_review(task, "previous-reviewed-attempt")
    publication(task)
    previous_round = task_runner.record_standard_review_round(task, "codex")
    assert previous_round is not None
    task_phases.record_phase(task, "rework")
    put(task, "deliverables/result.png", "candidate after rework")
    binary = tmp_path / "bin" / "codex"
    binary.parent.mkdir()
    binary.write_text("#!" + sys.executable + "\n" + '''
import json, os, sys, time
from pathlib import Path
task = Path(os.environ["REVIEW_TEST_TASK"])
assert Path(sys.argv[sys.argv.index("-C") + 1]) == task
verdict = os.environ.get("REVIEW_TEST_OUTPUT")
if verdict is None:
    (task / "findings.md").write_text("Lost reviewer notes\\nVerdict: approved\\n")
    (task / "review-findings.json").write_text('{"schema_version":1,"round":2,"decision":"approved","findings":[]}')
    (task / "published").touch()
    time.sleep(30)
else:
    assert not (task / "review-findings.json").exists()
    assert "Verdict:" not in (task / "findings.md").read_text()
    findings = [{"id": "F1", "summary": "Missing proof"}] if verdict == "rework" else []
    (task / "review-findings.json").write_text(json.dumps(
        {"schema_version": 1, "round": 2, "decision": verdict, "findings": findings}))
    with (task / "findings.md").open("a") as out:
        out.write("Verdict: " + verdict + "\\n")
    (task / "status.json").write_text('{"state":"completed"}')
''')
    binary.chmod(0o755)
    env = {**os.environ, "PATH": str(binary.parent), "TASK_AGENT_ROOT": str(tmp_path),
           "TASKS_INDEX_ROOT": str(tmp_path), "REVIEW_TEST_TASK": str(task)}
    for key in ("TMUX", "TMUX_PANE", "TASK_AGENT_WAKE", "REVIEW_TEST_OUTPUT"):
        env.pop(key, None)
    command = [sys.executable, str(Path(task_runner.__file__)), "review", str(task),
               "--memory-limit", "none"]
    meta_path = task / ".runner/runner.json"

    def cli(*args, output=None):
        run_env = {**env, "REVIEW_TEST_OUTPUT": output} if output is not None else env
        return subprocess.run(command + list(args), env=run_env, capture_output=True, text=True, timeout=15)

    def wait_for(condition):
        deadline = time.monotonic() + 8
        while not condition():
            assert time.monotonic() < deadline, "timed out waiting for fixture"
            time.sleep(0.02)

    def refuse(message, *args):
        result = cli(*args, "--dry-run")
        assert result.returncode != 0 and message in result.stderr, result.stdout + result.stderr

    first = cli()
    assert first.returncode == 0, first.stdout + first.stderr
    meta = json.loads(meta_path.read_text())
    old_attempt = meta["review_admission"]["admission_id"]
    old_candidate = review_progress.latest_snapshot(task)
    recover = ("--recover-lost-review", meta["run_id"])
    process_keys = (("watcher_pid", "watcher_process_identity"), ("pid", "process_identity"))
    try:
        wait_for((task / "published").exists)
        assert review.review_rounds(task) == [previous_round]
        refuse("still running under the recorded kernel identity", *recover)
    finally:
        for pid_key, identity_key in process_keys:
            if task_runner.process_is_live(meta[pid_key], meta[identity_key]):
                os.kill(meta[pid_key], signal.SIGKILL)

    def lost_fact():
        return run_facts.current_fact(task, meta)

    wait_for(lost_fact)
    loss = lost_fact()
    assert loss["kind"] == "run_supervision_lost"
    assert loss["exit_code"] is None and loss["finished_at"] is None
    assert loss["published_verdict"] == "approved"
    refuse("stop_review_infrastructure")
    refuse("does not name the current run", recover[0], "stale-run")
    put(task, ".runner/runner.json", {**meta, "pid_namespace": "pid:[foreign]"})
    refuse("different PID namespace", *recover)
    put(task, ".runner/runner.json", {**meta, "watcher_process_identity": None})
    refuse("loss of both recorded", *recover)
    put(task, ".runner/runner.json", meta)
    for relative, content in (
        ("deliverables/result.png", "changed delivery"),
        ("live-evidence/author.json", '{"result":"changed proof"}'),
        ("task_lifecycle.json", '{"run_generation":2}'),
    ):
        path = task / relative
        original = path.read_bytes()
        path.write_text(content)
        refuse("Lost review recovery refused", *recover)
        path.write_bytes(original)
    before = {path: path.read_bytes() for path in task.rglob("*") if path.is_file()}
    prepared = cli(*recover, "--dry-run")
    assert prepared.returncode == 0, prepared.stdout + prepared.stderr
    assert before == {path: path.read_bytes() for path in task.rglob("*") if path.is_file()}
    assert review.review_rounds(task) == [previous_round]
    result = cli(*recover, "--foreground", output=verdict)
    current = json.loads(meta_path.read_text())
    assert current["run_id"] != meta["run_id"] and current["exit_code"] == 0, result.stdout + result.stderr
    assert current["access_grant"]["sandbox_mode"] == "read-only"
    assert current["runner"] == meta["runner"] == "codex"
    candidate = review_progress.latest_snapshot(task)
    assert candidate["attempt"] != old_attempt
    assert candidate["lost_review_recovery"] == {"event_id": loss["event_id"], "lost_attempt": old_attempt}
    assert candidate["author"] == old_candidate["author"]
    assert (task / "completion-answer.txt").read_bytes() == before[task / "completion-answer.txt"]
    assert (task / "task_contract.json").read_bytes() == before[task / "task_contract.json"]
    archive = [json.loads(line) for line in (task / run_facts.TERMINALS).read_text().splitlines()]
    assert [row for row in archive if row["run_id"] == meta["run_id"]] == [loss]
    rounds = review.review_rounds(task)
    assert rounds[0] == previous_round
    assert [(row["review_attempt"], row["decision"]) for row in rounds[1:]] == [(candidate["attempt"], verdict)]
    assert review.independent_review_status(task)["satisfied"] is (verdict == "approved")
    assert review.standard_review_action(task)["action"] == ("wait_user" if verdict == "approved" else "rework")
    assert task_contract.unsatisfied_live_evidence_items(contract, "") == [
        (contract["required_live_evidence"][0], None)
    ]
    refuse("does not name the current run", *recover)
