#!/usr/bin/env python3
"""Review admission: who checks this work, decided before the author starts.

Independent review used to be something a launch could simply not have. The
runner would start an author, the author would finish, and only then would
anyone notice that no second family was ever going to look at the result -- or
that the work had quietly been treated as too small to review because a human
called it trivial in prose. Both failures cost the whole attempt.

This module answers two questions at launch time, from observable inputs:

1. Does this launch do something a review has to cover? The answer comes from
   what the launch is actually granted and gated on -- a writable repository,
   a delivery workflow, a gated contract, registered deliverables -- never from
   an adjective in prose. The narrow read-only exception exists, but it has to
   be declared in the structured contract *and* survive those observations; a
   declaration contradicted by a write grant is not an exception, it is a
   mislabel, and the launch stays reviewable.

2. Which assurance strategy did the installation select, and can it be bound?
   Without configuration the strict historical default still requires another
   installed provider family. Explicit `isolated_same_provider` instead binds a
   new read-only session of the same provider, while `live_acceptance_only`
   binds named live evidence and deliberately claims no model verdict.

Material work whose selected strategy cannot be satisfied refuses before the
author starts, which is the only moment where refusing is still cheap. A missing
configured provider never selects a weaker strategy.

Binding a reviewer at launch is worth nothing on its own, so the binding is
carried through to the two places that can still let the work out unreviewed:

- the admitted pair governs the run. A dev-pipeline launch has to hand the same
  reviewer to the assurance the core will actually run (`assurance_binding`),
  and a review launch into this number has to be the family that was bound
  (`evaluate(review_launch=True)`).
- the admitted pair governs acceptance. `independent_review_status` answers, from
  this task's own append-only ledgers, whether the work as it now stands has an
  approval from that family; the shared completion owner refuses a standard
  completion that does not.

Deciding the pair and binding it to the number are deliberately separate acts.
`admit_launch` decides and refuses; `commit_admission` binds, and the launcher
calls it where the author actually starts, after every preparation that can
still refuse; `confirm_admission` records that the author did start, and until
it does the commitment is outstanding and binds nothing. A refusal that arrives
later still `annul_admission`s the binding, and the commitment it withdraws is
durable rather than held by the launching process, because the failures that end
such a launch routinely outlive that process. The rule all of this expresses is
one sentence: only a launch that started an author says who authored this
number's work. A launch that ran nothing -- a dry run, an application policy that
refused, a watcher that never spawned, a parent that died before it spawned one
-- would otherwise be found as the latest author, which reverses which family may
review the work and lets the author's own family in as its reviewer.

What this module deliberately does not have is a limit. Review and rework are
phases of one task (`task_phases`), and `record_review_round` counts rounds
without ever capping them: the round number is for telling the user that the
same demonstrated finding came back, not for deciding when to stop fixing it.
A validated rework permits a correction, but another review needs observable
progress. A user wait or unchanged candidate ends automatic cycling without
introducing a numeric budget; neither outcome claims approval.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from dev_pipeline.assurance import resolve_executable, validate_assurance_config


SCHEMA_VERSION = 1

ADMISSION_RECORD = ".runner/review-admission.json"
ROUNDS_LEDGER = "reviews/rounds.jsonl"

# Every admission this task number ever made, oldest first. The single-record
# file above is the current launch; a review launch overwrites it, and the
# author binding it replaced is exactly what acceptance has to check against.
ADMISSIONS_LEDGER = "reviews/admissions.jsonl"

# The ledger is append-only, so a binding is withdrawn by appending the fact
# that it was withdrawn rather than by editing history. This entry says that the
# launch it names never started an author, so the pair it recorded never became
# this number's binding and the pair before it still is.
ANNULLED_ADMISSION = "annulled_admission"

# A binding that has been committed and whose author has not been observed to
# start yet. It is a file rather than a variable in the launching process
# because the processes that can end such a launch outlive that process: the
# detached watcher fails before its child long after the parent that committed
# the binding is gone, and a parent killed between the commit and the spawn
# leaves nobody at all. It carries the exact preceding record, so a withdrawal
# restores what was there rather than approximating it, and the launch token, so
# only the launch that made the commitment can settle it.
ADMISSION_COMMITMENT = ".runner/review-admission-commitment.json"

# Provider families. Two runners of the same family are the same reviewer for
# admission purposes: independence is about the provider that judges the work,
# not about which process invoked it.
RUNNER_FAMILIES = {
    "codex": "Codex",
    "claude": "Claude",
    "agent": "Cursor",
    "cursor": "Cursor",  # provider name used by dev-pipeline ledgers/config
}
RUNNER_TO_PROVIDER = {"codex": "codex", "claude": "claude", "agent": "cursor"}
PROVIDER_TO_RUNNER = {provider: runner for runner, provider in RUNNER_TO_PROVIDER.items()}

# What has to be on PATH for a family to be a reviewer we can actually bind.
RUNNER_EXECUTABLES = {"codex": "codex", "claude": "claude", "agent": "cursor-agent"}

# Task Agent's reviewer policy is intentionally narrower than the provider-neutral
# public assurance contract: Cursor can author work, but never review it.
REVIEW_RUNNERS = ("codex", "claude")
CROSS_PROVIDER_DEFAULT_REVIEWERS = ("codex", "claude")

# Preference order when nobody named a reviewer. Deterministic so the recorded
# decision is reproducible from the same host.
REVIEWER_PREFERENCE = CROSS_PROVIDER_DEFAULT_REVIEWERS

CROSS_PROVIDER = "cross_provider"
ISOLATED_SAME_PROVIDER = "isolated_same_provider"
LIVE_ACCEPTANCE_ONLY = "live_acceptance_only"

MATERIAL = "material"
READ_ONLY_LOOKUP = "read_only_lookup"

# A launch that is itself the review of this number's work. It is not a third
# kind of exception: it is the other half of the pair, and what it is checked
# for is being the family that was bound rather than having a reviewer of its
# own.
REVIEW = "review"

# What a reviewer's decision has to say for the work to be accepted, and what it
# says when it does not. Both vocabularies exist because the decision reaches
# this module from two directions: a dev-pipeline decision artifact and a
# `Verdict:` line in a reviewer-authored `findings.md`.
APPROVED_DECISIONS = frozenset({"approved", "approve", "accept", "accepted"})
REWORK_DECISIONS = frozenset(
    {"rework", "rework_required", "changes_requested", "rejected"}
)

OBLIGATIONS_LEDGER = "reviews/infrastructure-obligations.jsonl"

# Pairing outcomes that say the review machinery is missing rather than that the
# caller asked for something incoherent. A host with no second provider family
# installed, or a named reviewer that is not there, is a defect in the review
# infrastructure; a caller naming the author's own family as reviewer is not.
INFRASTRUCTURE_OUTCOMES = frozenset(
    {"reviewer_unavailable", "no_independent_runner_installed"}
)

# What a caller can do about a refusal. It is the closing sentence of the
# refusal message and the requested action of the refusal notification, so the
# two cannot drift into different instructions.
REFUSAL_ACTION = (
    "Install a reviewer from another provider family, name one in the task "
    "contract's `review_policy.reviewer_runner`, or declare an observably "
    "read-only launch that grants no write access and delivers nothing."
)


class ReviewAdmissionError(RuntimeError):
    """A material launch whose selected assurance cannot be bound."""

    def __init__(self, record: dict[str, Any]) -> None:
        super().__init__(record["message"])
        self.record = record


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.name == "review-admission.json" and "source_review_index" not in payload:
        prior = _read_json(path).get("source_review_index")
        if prior:
            payload = {**payload, "source_review_index": prior}
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Every object an append-only ledger holds, oldest first.

    A malformed line is skipped rather than fatal: these ledgers are the record
    a refusal is explained from, and losing the readable entries because one
    line was truncated would hide the decisions that were made.
    """
    if not path.exists():
        return []
    entries: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    for line in lines:
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            entries.append(value)
    return entries


def _append_jsonl(path: Path, entry: dict[str, Any]) -> None:
    try:
        from .review_sources import fingerprint
    except ImportError:
        from review_sources import fingerprint
    origin = fingerprint(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())

    if path.name in {"admissions.jsonl", "rounds.jsonl"}:
        update_source_index(path.parent.parent, log_origin=(path.stem, origin))


def family_of(runner: str | None) -> str:
    return RUNNER_FAMILIES.get(str(runner or ""), "unknown")


def declared_review_policy(contract: dict[str, Any]) -> dict[str, Any]:
    """Read the structured review declaration, ignoring anything unstructured.

    Only two fields mean anything here, and both are exact values rather than
    free text: `work_class` selects the narrow exception, `reviewer_runner`
    names the family that must review. A `justification` string may travel with
    them for the record, but it never decides anything.
    """
    declaration = contract.get("review_policy")
    if not isinstance(declaration, dict):
        return {}
    policy: dict[str, Any] = {}
    work_class = str(declaration.get("work_class", "")).strip()
    if work_class in {MATERIAL, READ_ONLY_LOOKUP}:
        policy["work_class"] = work_class
    reviewer = str(declaration.get("reviewer_runner", "")).strip()
    if reviewer:
        policy["reviewer_runner"] = reviewer
    justification = str(declaration.get("justification", "")).strip()
    if justification:
        policy["justification"] = justification
    return policy


def observed_material_effects(
    task_dir: Path,
    *,
    workflow: str,
    access_grant: dict[str, Any] | None,
    contract: dict[str, Any],
) -> list[str]:
    """List the launch's own observable reasons to require a review.

    Each entry names something the runner can see for itself before the child
    exists: a grant it issued, a workflow it selected, a contract it loaded, a
    manifest already on disk. Nothing here reads prose.
    """
    effects: list[str] = []
    grant = access_grant if isinstance(access_grant, dict) else {}
    if grant.get("grants_write"):
        granted = ", ".join(str(item) for item in grant.get("granted_directories", []))
        effects.append(f"write access granted to {granted or 'a target repository'}")
    mode = grant.get("sandbox_mode")
    if mode and mode not in {"read-only"} and not grant.get("grants_write"):
        effects.append(f"child sandbox `{mode}` can change state outside a read-only run")
    if workflow != "standard":
        effects.append(f"`{workflow}` workflow delivers a product candidate")
    if str(contract.get("gate_status", "")) == "gated":
        effects.append("task contract gates the result on enforceable policy")
    if isinstance(contract.get("review_gates"), list) and contract["review_gates"]:
        effects.append("task declares review gates")
    if (task_dir / "deliverables" / "manifest.json").exists():
        effects.append("task registers user-facing deliverables")
    return effects


def classify_work(
    task_dir: Path,
    *,
    workflow: str,
    access_grant: dict[str, Any] | None,
    contract: dict[str, Any],
    review_launch: bool = False,
) -> dict[str, Any]:
    """Decide whether this launch is material work, a review, or the exception."""
    effects = observed_material_effects(
        task_dir, workflow=workflow, access_grant=access_grant, contract=contract
    )
    declaration = declared_review_policy(contract)
    declared_class = declaration.get("work_class")
    classification: dict[str, Any] = {
        "work_class": MATERIAL,
        "material_effects": effects,
        "declared": declaration,
    }
    if review_launch:
        # The launch was asked for a reviewer verdict, so it is the review, not
        # work that needs one. Saying so is what keeps the requirement from
        # regressing into a review of the review of the review.
        classification["work_class"] = REVIEW
        classification["classified_by"] = "declared_review_launch"
        return classification
    if declared_class == READ_ONLY_LOOKUP and not effects:
        classification["work_class"] = READ_ONLY_LOOKUP
        classification["classified_by"] = "declared_read_only_lookup_with_no_observed_effects"
        return classification
    if declared_class == READ_ONLY_LOOKUP and effects:
        classification["classified_by"] = "declared_read_only_lookup_contradicted_by_observation"
        return classification
    classification["classified_by"] = (
        "observed_material_effects" if effects else "undeclared_launch_defaults_to_material"
    )
    return classification


def reviewer_available(runner: str, which: Callable[[str], str | None] = shutil.which) -> bool:
    executable = RUNNER_EXECUTABLES.get(runner)
    return bool(executable) and which(executable) is not None


def configured_provider_available(
    assurance: dict[str, Any],
    provider: str,
    resolver: Callable[[str], str | None] = resolve_executable,
) -> bool:
    """Use the accepted contract's executable resolver for configured providers."""
    providers = assurance.get("providers")
    installation = providers.get(provider) if isinstance(providers, dict) else None
    executable = installation.get("executable") if isinstance(installation, dict) else None
    if not isinstance(executable, str) or not executable.strip():
        return False
    return resolver(executable) is not None


def resolve_pair(
    *,
    author_runner: str,
    declared_reviewer: str | None = None,
    assurance: dict[str, Any] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    configured_resolver: Callable[[str], str | None] = resolve_executable,
) -> dict[str, Any]:
    """Bind the reviewer required by installation assurance, or the strict default."""
    author_family = family_of(author_runner)
    pair: dict[str, Any] = {
        "author_runner": author_runner,
        "author_family": author_family,
        "reviewer_runner": None,
        "reviewer_family": None,
        "reviewer_source": None,
        "bound": False,
        "assurance_strategy": CROSS_PROVIDER,
        "assurance_source": "default_cross_provider",
    }
    if assurance:
        pair["assurance_source"] = "installation_config"
        try:
            validate_assurance_config(assurance)
        except ValueError as exc:
            pair.update(
                {
                    "outcome": "invalid_assurance_configuration",
                    "detail": f"the installation assurance configuration is invalid: {exc}",
                }
            )
            return pair
        strategy = str(assurance["strategy"])
        owner = str(assurance["owner_provider"])
        pair["assurance_strategy"] = strategy
        if owner != RUNNER_TO_PROVIDER.get(author_runner):
            pair.update(
                {
                    "outcome": "assurance_owner_mismatch",
                    "detail": (
                        f"assurance strategy `{strategy}` names `{owner}` as owner, "
                        f"but this launch selected `{author_runner}`"
                    ),
                }
            )
            return pair
        if not configured_provider_available(assurance, owner, configured_resolver):
            pair.update(
                {
                    "outcome": "configured_owner_unavailable",
                    "detail": (
                        f"assurance strategy `{strategy}` requires owner `{owner}`, "
                        "whose configured executable is unavailable"
                    ),
                }
            )
            return pair
        reviewer_provider = assurance.get("review_provider")
        reviewer = (
            PROVIDER_TO_RUNNER.get(str(reviewer_provider))
            if reviewer_provider is not None
            else None
        )
        if reviewer not in REVIEW_RUNNERS and reviewer is not None:
            pair.update(
                {
                    "reviewer_source": "installation_assurance",
                    "outcome": "reviewer_not_supported",
                    "detail": (
                        f"assurance strategy `{strategy}` selects `{reviewer_provider}`, "
                        "but Cursor is an author compatibility runtime and never a reviewer"
                    ),
                }
            )
            return pair
        if declared_reviewer and declared_reviewer != reviewer:
            pair.update(
                {
                    "outcome": "declared_reviewer_conflicts_with_assurance",
                    "detail": (
                        f"assurance strategy `{strategy}` selects reviewer runner "
                        f"`{reviewer}`, but the launch declared `{declared_reviewer}`"
                    ),
                }
            )
            return pair
        if strategy == LIVE_ACCEPTANCE_ONLY:
            pair.update(
                {
                    "reviewer_source": "installation_assurance",
                    "bound": True,
                    "outcome": LIVE_ACCEPTANCE_ONLY,
                    "detail": (
                        "assurance strategy `live_acceptance_only` requires the "
                        "configured live scenarios and intentionally names no model reviewer"
                    ),
                    "live_scenarios": list(assurance.get("live_scenarios", [])),
                }
            )
            return pair
        assert isinstance(reviewer_provider, str)  # validated by dev-pipeline
        assert isinstance(reviewer, str)
        pair["reviewer_source"] = "installation_assurance"
        if not configured_provider_available(
            assurance, reviewer_provider, configured_resolver
        ):
            pair.update(
                {
                    "outcome": "configured_reviewer_unavailable",
                    "detail": (
                        f"assurance strategy `{strategy}` requires reviewer "
                        f"`{reviewer_provider}`, whose configured executable is unavailable"
                    ),
                }
            )
            return pair
        pair.update(
            {
                "reviewer_runner": reviewer,
                "reviewer_family": family_of(reviewer),
                "bound": True,
                "outcome": "bound",
                "detail": (
                    f"assurance strategy `{strategy}` binds `{reviewer_provider}` in a fresh "
                    "read-only session"
                ),
            }
        )
        return pair
    if declared_reviewer:
        pair["reviewer_source"] = "declared"
        if declared_reviewer not in RUNNER_FAMILIES:
            pair["outcome"] = "unknown_reviewer_runner"
            pair["detail"] = (
                f"the declared reviewer `{declared_reviewer}` is not a runner this launcher knows"
            )
            return pair
        if declared_reviewer not in CROSS_PROVIDER_DEFAULT_REVIEWERS:
            pair["outcome"] = "reviewer_not_supported"
            pair["detail"] = (
                "Cursor is an author compatibility runtime and never a reviewer"
            )
            return pair
        if family_of(declared_reviewer) == author_family:
            pair["outcome"] = "reviewer_is_author_family"
            pair["detail"] = (
                f"the declared reviewer `{declared_reviewer}` is the author's own "
                f"{author_family} family, so it would be the author reviewing itself"
            )
            return pair
        if not reviewer_available(declared_reviewer, which):
            pair["outcome"] = "reviewer_unavailable"
            pair["detail"] = (
                f"the declared reviewer `{declared_reviewer}` is not installed here "
                f"(`{RUNNER_EXECUTABLES[declared_reviewer]}` is not on PATH)"
            )
            return pair
        pair.update(
            {
                "reviewer_runner": declared_reviewer,
                "reviewer_family": family_of(declared_reviewer),
                "bound": True,
                "outcome": "bound",
                "detail": f"declared reviewer `{declared_reviewer}` is installed and independent",
            }
        )
        return pair

    candidates = [
        runner
        for runner in REVIEWER_PREFERENCE
        if family_of(runner) != author_family and family_of(runner) != "unknown"
    ]
    for candidate in candidates:
        if reviewer_available(candidate, which):
            pair.update(
                {
                    "reviewer_runner": candidate,
                    "reviewer_family": family_of(candidate),
                    "reviewer_source": "resolved_independent_family",
                    "bound": True,
                    "outcome": "bound",
                    "detail": (
                        f"`{candidate}` is installed here and is an independent "
                        f"family from the {author_family} author"
                    ),
                }
            )
            return pair
    pair["reviewer_source"] = "resolved_independent_family"
    if author_family == "unknown":
        pair["outcome"] = "unknown_author_runner"
        pair["detail"] = f"the author runner `{author_runner}` has no known provider family"
        return pair
    pair["outcome"] = "no_independent_runner_installed"
    pair["detail"] = (
        "no runner from a family other than "
        f"{author_family} is installed here (looked for "
        + ", ".join(f"`{RUNNER_EXECUTABLES[runner]}`" for runner in candidates)
        + ")"
    )
    return pair


def admissions(task_dir: Path) -> list[dict[str, Any]]:
    """Every admission decision this task number has recorded, oldest first."""
    return _read_jsonl(task_dir / ADMISSIONS_LEDGER)


def bound_author_admission(task_dir: Path) -> dict[str, Any] | None:
    """The admission that bound a reviewer to this number's material work.

    A number can hold several launches -- the author, the review, the rework,
    another review -- and only the author ones carry the binding acceptance has
    to honour. The ledger is consulted rather than the current-launch record,
    because by the time the reviewer is running, that record describes the
    reviewer.

    A task whose ledger predates this ledger falls back to its single current
    record, so an admission made before the ledger existed still binds.

    A withdrawn admission is skipped: its launch was refused before it started
    an author, so the pair it named never governed any work in this number.

    An admission whose commitment is still outstanding is skipped for the same
    reason before anybody withdraws it. Withdrawal needs a process to perform it,
    and the launches that most need withdrawing are the ones whose processes are
    gone -- a parent killed between committing and spawning the watcher leaves no
    one to call anything. Reading the commitment instead means the binding of a
    launch that started no author is never the answer here, whether or not
    anything survived to say so.
    """
    entries = admissions(task_dir)
    withdrawn = {
        entry.get("annuls")
        for entry in entries
        if entry.get("kind") == ANNULLED_ADMISSION and entry.get("annuls")
    }
    outstanding = admission_commitment(task_dir)
    if outstanding:
        withdrawn.add(outstanding.get("admission_id"))
    for entry in reversed(entries):
        if entry.get("kind") == ANNULLED_ADMISSION:
            continue
        if entry.get("admission_id") in withdrawn:
            continue
        classification = entry.get("classification")
        work_class = (
            classification.get("work_class") if isinstance(classification, dict) else None
        )
        if work_class == MATERIAL and entry.get("decision") == "admitted":
            return entry
    current = recorded_admission(task_dir)
    if current.get("admission_id") in withdrawn:
        return None
    classification = current.get("classification")
    work_class = (
        classification.get("work_class") if isinstance(classification, dict) else None
    )
    if work_class == MATERIAL and current.get("decision") == "admitted":
        return current
    return None


def author_target_repositories(task_dir: Path, *, include_reviewed: bool = False) -> list[str]:
    """Current grants and unresolved source, projected by the existing writers.

    Source review never releases workspace publication/cleanup ownership.
    """
    try:
        from . import review_sources, write_admission
    except ImportError:
        import review_sources
        import write_admission
    index = review_sources.read(task_dir)
    author = index.get("author", {})
    current = author.get("access_profile", {}).get("target_repositories", [])
    targets = []
    ordered_sources = sorted(index["sources"].items(), key=lambda item:
                             (0, item[1]["first_grant"]) if "first_grant" in item[1]
                             else (1, item[1].get("first_snapshot", [0, 0])))
    for repository, source in ordered_sources:
        if "grant" not in source and "candidate" not in source:
            continue
        if include_reviewed or repository in current:
            targets.append(repository)
            continue
        candidate = source.get("candidate", {})
        attempt = candidate.get("attempt")
        admission, decision = index["reviews"].get(attempt, {}), index["rounds"].get(attempt, {})
        profile, pair = admission.get("access_profile", {}), admission.get("pair", {})
        state = candidate.get("state", {})
        baseline = state.get("preexisting_tracked_dirty_baseline", {})
        basis = candidate.get("basis")
        if isinstance(basis, dict):
            reviewed = basis.get("sources", {}).get(repository, {})
            ordered = (basis.get("version") == 2
                       and decision.get("record_identity") in author.get("source_review_decisions", [])
                       and all(source.get(key) and source[key] == reviewed.get(key)
                               for key in ("grant_identity", "scope_identity")))
        else:
            # Older records lack captured cross-ledger positions. Only strict,
            # unambiguous old evidence is usable; clock ties retain the source.
            ordered = (str(decision.get("recorded_at", "")) < str(author.get("evaluated_at", ""))
                       and source.get("grant", 0) <= admission.get("ledger_end", -1)
                       and source.get("grant_time")
                       and str(source.get("grant_time") or "") < str(candidate.get("entered_at", ""))
                       and source.get("latest_close_time", "") < str(candidate.get("entered_at", "")))
        accepted = (ordered and source.get("grant") and source.get("scope_end")
                    and not source.get("unclosed") and source.get("closed_at")
                    and round_decision(decision) == "approved"
                    and profile.get("role") == "reviewer" and profile.get("grants_write") is False
                    and profile.get("sandbox_mode") == "read-only" and pair.get("outcome") == "bound"
                    and pair.get("reviewer_family") == decision.get("reviewer_family")
                    and repository in profile.get("target_repositories", [])
                    and source.get("after") == state
                    and baseline.get("entries") == [] and baseline.get("staged_paths") == []
                    and baseline.get("visibility_flags") == []
                    and state.get("untracked_entries_digest") == write_admission.state_digest({"entries": []}))
        if not accepted:
            targets.append(repository)
    return targets


def update_source_index(task_dir: Path, *, phases: dict | None = None,
                        phase_origin: list[int] | None = None,
                        log_origin: tuple[str, list[int] | None] | None = None) -> None:
    """Advance the admission owner's rebuildable projection at a real write."""
    if not (task_dir / ADMISSION_RECORD).exists():
        return
    try:
        from . import review_sources
    except ImportError:
        import review_sources
    review_sources.read(task_dir, persist=True, phases=phases, phase_origin=phase_origin,
                        log_origin=log_origin)


def resolve_review_launch_pair(
    task_dir: Path,
    *,
    reviewer_runner: str,
    access_grant: dict[str, Any] | None = None,
    expected_author_runner: str | None = None,
    assurance: dict[str, Any] | None = None,
    review_selection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Check that this review is the one the number was promised.

    The binding made before the author started named a strategy and provider. A
    same-family review is valid only for explicit session isolation; under the
    default or cross-provider strategy it remains forbidden. A third provider is
    never the one that was bound.

    A number with no author binding of its own is not refused: a review task
    whose subject is another number is paired by the installation that owns
    cross-task pairing, and this launcher has nothing to contradict.
    """
    reviewer_family = family_of(reviewer_runner)
    pair: dict[str, Any] = {
        "reviewer_runner": reviewer_runner,
        "reviewer_family": reviewer_family,
        "author_runner": None,
        "author_family": None,
        "reviewer_source": "review_launch",
        "bound": False,
    }
    if reviewer_runner not in REVIEW_RUNNERS:
        pair.update(
            {
                "outcome": "reviewer_not_supported",
                "detail": "Cursor is an author compatibility runtime and never a reviewer",
            }
        )
        return pair
    binding = bound_author_admission(task_dir)
    if binding is None:
        if expected_author_runner:
            expected = resolve_pair(
                author_runner=expected_author_runner, assurance=assurance
            )
            if (
                expected.get("outcome") != "bound"
                or expected.get("reviewer_runner") != reviewer_runner
            ):
                pair.update(
                    {
                        "outcome": "review_by_unbound_family",
                        "detail": (
                            f"`{reviewer_runner}` is not the independent reviewer "
                            f"resolved for the expected {family_of(expected_author_runner)} "
                            "statement author"
                        ),
                    }
                )
                return pair
            grant = access_grant if isinstance(access_grant, dict) else {}
            if (expected.get("assurance_strategy") == ISOLATED_SAME_PROVIDER
                    and (grant.get("sandbox_mode") != "read-only" or grant.get("grants_write"))):
                pair.update({
                    "outcome": "same_provider_review_not_read_only",
                    "detail": "isolated pre-author statement review requires read-only access",
                })
                return pair
            pair.update(expected)
            pair.update(
                {
                    "bound": True,
                    "outcome": "bound",
                    "reviewer_source": "pre_author_statement_review",
                    "detail": (
                        f"`{reviewer_runner}` is the {expected['reviewer_family']} "
                        f"reviewer independently resolved before the expected "
                        f"{expected['author_family']} statement author starts"
                    ),
                }
            )
            return pair
        pair.update(
            {
                "bound": True,
                "outcome": "no_bound_author_in_this_task",
                "detail": (
                    "this task number recorded no material author launch, so the "
                    "review is paired by whoever owns its subject rather than here"
                ),
            }
        )
        return pair
    bound_pair = binding.get("pair") if isinstance(binding.get("pair"), dict) else {}
    author_runner = bound_pair.get("author_runner")
    author_family = bound_pair.get("author_family") or family_of(author_runner)
    bound_reviewer = bound_pair.get("reviewer_runner")
    bound_family = bound_pair.get("reviewer_family") or family_of(bound_reviewer)
    strategy = bound_pair.get("assurance_strategy", CROSS_PROVIDER)
    grant = access_grant if isinstance(access_grant, dict) else {}
    pair["assurance_strategy"] = strategy
    pair.update({"author_runner": author_runner, "author_family": author_family})
    if strategy == LIVE_ACCEPTANCE_ONLY:
        pair.update(
            {
                "outcome": "model_review_not_selected",
                "detail": (
                    "assurance strategy `live_acceptance_only` intentionally has no "
                    "model reviewer; its configured live evidence decides acceptance"
                ),
            }
        )
        return pair
    pairing = binding.get("review_pairing")
    if isinstance(pairing, dict) and pairing.get("configured"):
        return _paired_review_launch(
            pair, pairing, review_selection, reviewer_runner, author_runner, grant
        )
    if reviewer_family == author_family and strategy != ISOLATED_SAME_PROVIDER:
        pair.update(
            {
                "outcome": "review_by_author_family",
                "detail": (
                    f"`{reviewer_runner}` is the {author_family} family that authored "
                    "this task's work, and an author does not review itself"
                ),
            }
        )
        return pair
    if (
        reviewer_family == author_family
        and strategy == ISOLATED_SAME_PROVIDER
        and (grant.get("sandbox_mode") != "read-only" or bool(grant.get("grants_write")))
    ):
        pair.update(
            {
                "outcome": "same_provider_review_not_read_only",
                "detail": (
                    f"assurance strategy `{ISOLATED_SAME_PROVIDER}` requires a fresh "
                    "read-only review session, but this launch observed sandbox "
                    f"mode `{grant.get('sandbox_mode') or 'unknown'}` and grants_write "
                    f"`{bool(grant.get('grants_write'))}`"
                ),
            }
        )
        return pair
    if bound_family and reviewer_family != bound_family:
        pair.update(
            {
                "outcome": "review_by_unbound_family",
                "detail": (
                    f"{bound_family} was bound as this task's independent reviewer "
                    f"before the author started, and `{reviewer_runner}` is "
                    f"{reviewer_family}"
                ),
            }
        )
        return pair
    pair.update(
        {
            "bound": True,
            "outcome": "bound",
            "detail": (
                f"`{reviewer_runner}` is the {reviewer_family} reviewer bound under "
                f"assurance strategy `{strategy}` before its {author_family} author started"
            ),
        }
    )
    return pair


def _is_recorded_fallback(
    pairing: dict[str, Any], selection: dict[str, Any], same_family: bool
) -> bool:
    """Whether the author's own provider may review under an installation pairing.

    Only as the configured same-provider fallback, and only when the selection
    on record holds a failed probe of the preferred reviewer. Launch admission
    and the acceptance gate both ask this one question.
    """
    return (
        pairing.get("fallback") == ISOLATED_SAME_PROVIDER
        and same_family
        and not (selection.get("probe") or {}).get("available", True)
    )


def _paired_review_launch(
    pair: dict[str, Any],
    pairing: dict[str, Any],
    selection: dict[str, Any] | None,
    reviewer_runner: str,
    author_runner: str | None,
    grant: dict[str, Any],
) -> dict[str, Any]:
    """Admit the reviewer an installation pairing allows at this moment.

    The preferred provider may always review. The author's own provider may
    review only as the configured fallback, only when this launch's own probe
    found the preferred one unreachable, and only read-only. Either way the
    pair records which provider reviews and why.
    """
    preferred = PROVIDER_TO_RUNNER.get(str(pairing.get("preferred_reviewer")))
    selected = selection if isinstance(selection, dict) else {}
    pair["review_selection"] = selected or None
    reason = selected.get("reason") or "no review-time probe was recorded"
    if reviewer_runner == preferred:
        pair.update(
            {
                "assurance_strategy": CROSS_PROVIDER,
                "bound": True,
                "outcome": "bound",
                "detail": f"`{reviewer_runner}` is the preferred reviewer: {reason}",
            }
        )
        return pair
    fallback_now = (
        _is_recorded_fallback(pairing, selected, reviewer_runner == author_runner)
        and selected.get("reviewer") == RUNNER_TO_PROVIDER.get(author_runner)
    )
    if not fallback_now:
        pair.update(
            {
                "outcome": "review_by_unbound_family",
                "detail": (
                    f"`{reviewer_runner}` is neither the preferred reviewer `{preferred}` "
                    "nor an allowed fallback after a failed probe of it"
                ),
            }
        )
        return pair
    if grant.get("sandbox_mode") != "read-only" or bool(grant.get("grants_write")):
        pair.update(
            {
                "outcome": "same_provider_review_not_read_only",
                "detail": (
                    "the same-provider fallback review must be read-only, but this launch "
                    f"observed sandbox mode `{grant.get('sandbox_mode') or 'unknown'}`"
                ),
            }
        )
        return pair
    pair.update(
        {
            "assurance_strategy": ISOLATED_SAME_PROVIDER,
            "bound": True,
            "outcome": "bound",
            "detail": f"fallback reviewer `{reviewer_runner}` in a fresh read-only session: {reason}",
        }
    )
    return pair


def _review_refusal_reason(pair: dict[str, Any]) -> str:
    return (
        "task-runner refuses to start this review: it would not be the "
        f"independent review this task was admitted with -- {pair.get('detail')}."
    )


REVIEW_REFUSAL_ACTION = (
    "Run the review with the family bound to this task number, or -- if that "
    "family is unavailable -- leave the work waiting for it. The author's own "
    "family cannot stand in for it."
)


def _review_refusal_action(pair: dict[str, Any]) -> str:
    if pair.get("outcome") == "same_provider_review_not_read_only":
        return (
            "Run the bound reviewer through `task_runner.py review`, which creates "
            "the required read-only session."
        )
    return REVIEW_REFUSAL_ACTION


def _refusal_reason(classification: dict[str, Any], pair: dict[str, Any]) -> str:
    effects = classification.get("material_effects") or []
    because = effects[0] if effects else "it is not declared as an observably read-only lookup"
    if pair.get("assurance_source") == "installation_config":
        return (
            "task-runner refuses to start the author: this launch needs assurance "
            f"strategy `{pair.get('assurance_strategy')}` because {because}, but that "
            f"strategy cannot be admitted -- {pair.get('detail')}. The configured "
            "assurance level is not silently downgraded."
        )
    return (
        "task-runner refuses to start the author: this launch needs an independent "
        f"reviewer because {because}, and none can be bound -- {pair.get('detail')}. "
        f"The {pair.get('author_family')} author will not review its own work."
    )


def _refusal_message(classification: dict[str, Any], pair: dict[str, Any]) -> str:
    return f"{_refusal_reason(classification, pair)} {_refusal_action(pair)}"


def _refusal_action(pair: dict[str, Any]) -> str:
    if pair.get("assurance_source") == "installation_config":
        if pair.get("outcome") == "reviewer_not_supported":
            return (
                "Choose Codex or Claude as the reviewer in the installation's "
                "assurance configuration before retrying."
            )
        return (
            "Restore the provider required by that installation configuration, or "
            "change the installation's assurance strategy explicitly before retrying."
        )
    return REFUSAL_ACTION


def refusal_notification(record: dict[str, Any]) -> dict[str, str]:
    """Say a refusal in the two parts a notification needs.

    A refusal that exists only in the task's own files is invisible to whoever
    asked for the launch, and being heard before an author runs is this gate's
    whole value. The wording is the record's own, so the notification cannot
    describe a different decision from the one that was made.
    """
    message = str(record.get("message", "")).strip()
    return {
        "summary": str(record.get("refusal_reason") or message).strip(),
        "requested_action": str(record.get("refusal_action") or REFUSAL_ACTION).strip(),
    }


def evaluate(
    task_dir: Path,
    *,
    workflow: str,
    author_runner: str,
    access_grant: dict[str, Any] | None,
    contract: dict[str, Any],
    declared_reviewer: str | None = None,
    review_launch: bool = False,
    expected_author_runner: str | None = None,
    assurance: dict[str, Any] | None = None,
    review_pairing: dict[str, Any] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    configured_resolver: Callable[[str], str | None] = resolve_executable,
) -> dict[str, Any]:
    """Produce the full admission record without writing or refusing anything.

    `review_pairing` is the selection an installation pairing made for this
    launch (`review_pairing.select`): for an author it is stored with the
    binding so the review can probe again; for a review it is the probe that
    decided which reviewer this is.
    """
    classification = classify_work(
        task_dir,
        workflow=workflow,
        access_grant=access_grant,
        contract=contract,
        review_launch=review_launch,
    )
    declared = declared_reviewer or classification["declared"].get("reviewer_runner")
    if classification["work_class"] == REVIEW:
        pair = resolve_review_launch_pair(
            task_dir,
            reviewer_runner=author_runner,
            access_grant=access_grant,
            expected_author_runner=expected_author_runner,
            assurance=assurance,
            review_selection=review_pairing,
        )
    else:
        pair = resolve_pair(
            author_runner=author_runner,
            declared_reviewer=declared,
            assurance=assurance,
            which=which,
            configured_resolver=configured_resolver,
        )
    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        # Names this evaluation for as long as the ledger keeps it. Two launches
        # can be evaluated inside the same second, so a withdrawal has to point
        # at an identity rather than at a timestamp.
        "admission_id": uuid.uuid4().hex,
        "evaluated_at": utc_now(),
        "workflow": workflow,
        "task_dir": str(task_dir),
        "classification": classification,
        "pair": pair,
        "assurance_strategy": pair.get("assurance_strategy", CROSS_PROVIDER),
        "assurance_source": pair.get("assurance_source", "bound_author_admission"),
        "rework_rounds": "unlimited",
    }
    if review_pairing and classification["work_class"] != REVIEW:
        record["review_pairing"] = review_pairing
        if review_pairing.get("configured"):
            pair["detail"] = f"{pair.get('detail')}; {review_pairing.get('reason')}"
    grant = access_grant if isinstance(access_grant, dict) else {}
    record["access_profile"] = {
        "role": "reviewer" if classification["work_class"] == REVIEW else "author",
        "sandbox_mode": grant.get("sandbox_mode"),
        "target_repositories": [
            str(value) for value in grant.get("granted_directories", [])
        ],
        "grants_write": bool(grant.get("grants_write")),
    }
    if classification["work_class"] == REVIEW:
        if pair["bound"]:
            record["decision"] = "admitted_review"
            record["message"] = (
                f"task-runner admitted this launch as the review of task "
                f"{task_dir.name}: {pair['detail']}. Its verdict decides whether the "
                "task is accepted, and a verdict of rework returns the same number to "
                "its author with no limit on further rounds."
            )
            return record
        record["decision"] = "refused"
        record["refusal_reason"] = _review_refusal_reason(pair)
        record["refusal_action"] = _review_refusal_action(pair)
        record["message"] = f"{record['refusal_reason']} {record['refusal_action']}"
        record["infrastructure_defect"] = False
        return record
    if classification["work_class"] == READ_ONLY_LOOKUP:
        record["decision"] = "exempt"
        record["message"] = (
            "task-runner admitted an observably read-only launch without an "
            "independent reviewer: it was declared `read_only_lookup` and the "
            "launcher observed no write grant, no delivery workflow, no gated "
            "contract and no registered deliverable."
        )
        return record
    if pair["bound"]:
        record["decision"] = "admitted"
        if pair.get("assurance_strategy") == LIVE_ACCEPTANCE_ONLY:
            record["message"] = (
                "task-runner admitted this author under assurance strategy "
                f"`live_acceptance_only`: {pair['detail']}. No model verdict is "
                "claimed; completion is gated by the named live scenarios."
            )
        else:
            independence = (
                "isolated same-provider reviewer"
                if pair.get("assurance_strategy") == ISOLATED_SAME_PROVIDER
                else "independent cross-provider reviewer"
            )
            record["message"] = (
                f"task-runner bound {pair['reviewer_family']} as the {independence} "
                f"for this {pair['author_family']} author under assurance strategy "
                f"`{pair.get('assurance_strategy')}` before starting it: {pair['detail']}. "
                "Review and rework stay phases of this task number, with no limit on rounds."
            )
        if workflow != "standard":
            # A dev-pipeline run is reviewed by the core, using the assurance the
            # installation hands it. If that assurance reviews with somebody else
            # -- or with nobody -- then the pair bound above is a note in a file
            # and the launch would run unreviewed.
            binding = assurance_binding(record, assurance)
            record["assurance_binding"] = binding
            if not binding["bound"]:
                refusal = assurance_refusal(binding)
                record["decision"] = "refused"
                record["refusal_reason"] = refusal["summary"]
                record["refusal_action"] = refusal["requested_action"]
                record["message"] = f"{refusal['summary']} {refusal['requested_action']}"
                record["infrastructure_defect"] = False
        return record
    record["decision"] = "refused"
    record["refusal_reason"] = _refusal_reason(classification, pair)
    record["refusal_action"] = _refusal_action(pair)
    record["message"] = _refusal_message(classification, pair)
    record["infrastructure_defect"] = pair.get("outcome") in (
        INFRASTRUCTURE_OUTCOMES
        | {"configured_owner_unavailable", "configured_reviewer_unavailable"}
    )
    return record


def infrastructure_obligation(
    *, source: str, reason: str, reference: str | None = None
) -> dict[str, Any]:
    """Name a review-machinery defect as work that belongs to another number.

    The task that ran into it keeps its own scope: its work is preserved as it
    stands and waits for a reviewer that can be bound, rather than growing a
    second subject or being accepted unreviewed. The number itself is allocated
    by `task-creator`, which owns task identity -- this record is the durable
    obligation to allocate it, not a second allocator hidden in the launcher.
    """
    return {
        "kind": "review_infrastructure_defect",
        "source": source,
        "reason": reason,
        "reference": reference,
        "subject_work": "preserved_and_waiting_for_a_bindable_reviewer",
        "subject_scope": "unchanged",
        "allocated_by": "skills/task-creator",
    }


def obligation_statement(entry: dict[str, Any]) -> str:
    """Say where the defect went, so the subject task is visibly not it."""
    filed = entry.get("recorded_as")
    if filed:
        where = f"filed under its own task number as {filed}"
    elif entry.get("allocation_skipped"):
        # A preparation that never starts files nothing: allocating a number for
        # a launch that did not happen would put the outage in the index twice
        # once the real start meets it.
        where = (
            "no number was allocated for it here, because this launch was a "
            "preparation that never started -- a real start files it"
        )
    else:
        where = (
            "its own task number could not be allocated here "
            f"({entry.get('allocation_error') or 'allocation unavailable'}), so file it "
            "through task-creator"
        )
    return (
        "This is a defect in the review machinery, not in the work under review: "
        f"{where}. This task keeps its scope, keeps its work, and waits for a "
        "reviewer it can bind -- it is not accepted unreviewed and not reviewed "
        "by its own author."
    )


def _defect_key(reason: str, reference: str | None) -> str:
    """One key per distinct outage, so a retry does not allocate a second number."""
    normalized = " ".join(f"{reference or ''} {reason}".lower().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _tasks_index_command() -> tuple[list[str], Path]:
    """Resolve the canonical task-number owner, source tree or installed."""
    try:  # package install
        from .task_completion import TASKS_INDEX_PATH
    except ImportError:  # direct repository script
        from task_completion import TASKS_INDEX_PATH
    if TASKS_INDEX_PATH.suffix == ".py":
        return [sys.executable, str(TASKS_INDEX_PATH)], TASKS_INDEX_PATH
    return [str(TASKS_INDEX_PATH)], TASKS_INDEX_PATH


def allocate_infrastructure_task(
    task_dir: Path, *, reason: str, reference: str | None
) -> dict[str, Any]:
    """Give the review-machinery defect its own task number, through its owner.

    `task-creator` allocates numbers; this asks it to, rather than growing a
    second allocator here. The number belongs to the defect, so the subject task
    can stay exactly what it was.
    """
    resolved = task_dir.resolve()
    if resolved.parent.name != "tasks":
        # Numbers are allocated inside a workspace `tasks/` root. A task that is
        # not in one has no index to file against, and saying so is better than
        # creating a `tasks/` directory somewhere nobody looks.
        return {
            "recorded_as": None,
            "allocation_error": (
                f"{resolved} is not inside a workspace `tasks/` root, so no task "
                "number can be allocated for the defect here"
            ),
        }
    command, index_path = _tasks_index_command()
    title = f"Review infrastructure defect: {reason or reference or 'reviewer unavailable'}"
    summary = (
        f"Raised while task {task_dir.name} tried to obtain an independent review "
        f"({reference or 'review unavailable'}). {reason} The subject task keeps its "
        "own scope and waits for a reviewer it can bind."
    )
    env = dict(os.environ)
    env["TASKS_INDEX_ROOT"] = str(resolved.parents[1])
    result = subprocess.run(
        [*command, "add", title[:180], summary],
        capture_output=True,
        text=True,
        env=env,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        return {
            "recorded_as": None,
            "allocation_error": detail or f"exit {result.returncode}",
            "allocated_through": str(index_path),
        }
    return {
        "recorded_as": result.stdout.strip().splitlines()[-1] if result.stdout.strip() else None,
        "allocated_through": str(index_path),
    }


def record_infrastructure_obligation(
    task_dir: Path,
    *,
    event_id: str,
    source: str,
    reason: str,
    reference: str | None = None,
    recorded_at: str | None = None,
    allocate: bool = True,
    persist: bool = True,
) -> dict[str, Any]:
    """File the defect under its own number and append the durable obligation.

    Once per event that raised it, and once per distinct defect: a retry of the
    same outage reuses the number already allocated for it instead of filling
    the index with copies of one problem.

    `persist=False` describes the same obligation without creating it, for a
    launch that is only being prepared: it may report the outage it would run
    into, and it may not allocate a number or write a ledger for work that has
    not started.
    """
    path = task_dir / OBLIGATIONS_LEDGER
    key = _defect_key(reason, reference)
    allocation: dict[str, Any] | None = None
    for value in _read_jsonl(path):
        if value.get("event_id") == event_id:
            return value
        if value.get("defect_key") == key and value.get("recorded_as"):
            allocation = {
                "recorded_as": value["recorded_as"],
                "allocated_through": value.get("allocated_through"),
                "reused_existing_number": True,
            }
    if allocation is None and allocate and persist:
        try:
            allocation = allocate_infrastructure_task(
                task_dir, reason=reason, reference=reference
            )
        except (OSError, subprocess.SubprocessError, ImportError, IndexError) as exc:
            # The refusal itself must survive a failure to file. An unfiled
            # defect is recorded as unfiled rather than silently dropped.
            allocation = {"recorded_as": None, "allocation_error": str(exc)}
    entry = {
        "schema_version": SCHEMA_VERSION,
        "event_id": event_id,
        "recorded_at": recorded_at or utc_now(),
        "defect_key": key,
        **(allocation or {"recorded_as": None, "allocation_skipped": True}),
        **infrastructure_obligation(source=source, reason=reason, reference=reference),
    }
    entry["separate_task_number"] = entry.get("recorded_as") or "unfiled"
    entry["statement"] = obligation_statement(entry)
    if persist:
        _append_jsonl(path, entry)
    return entry


def infrastructure_obligations(task_dir: Path) -> list[dict[str, Any]]:
    """Every review-machinery defect this task ran into and must not absorb."""
    return _read_jsonl(task_dir / OBLIGATIONS_LEDGER)


def admit_launch(
    task_dir: Path,
    *,
    workflow: str,
    author_runner: str,
    access_grant: dict[str, Any] | None,
    contract: dict[str, Any],
    declared_reviewer: str | None = None,
    review_launch: bool = False,
    expected_author_runner: str | None = None,
    assurance: dict[str, Any] | None = None,
    review_pairing: dict[str, Any] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    configured_resolver: Callable[[str], str | None] = resolve_executable,
    persist: bool = True,
) -> dict[str, Any]:
    """Decide this launch, and refuse a material launch with no reviewer.

    Deciding is all this does. An admitted decision is handed back uncommitted,
    because it says who authored this number's work and who may review it, and a
    launch that never starts an author has authored none of it. `commit_admission`
    is the single act that turns the decision into this number's binding, and the
    caller performs it at the point where the author actually starts -- after
    every preparation that can still refuse. Nothing else writes the binding.

    A refusal is recorded here, because it binds nobody and because the task's
    own state is where a caller looks to find out why nothing started.

    `persist=False` is a launch that is only being prepared and will not run: it
    is evaluated and refused exactly like a real one -- that report is the whole
    point of preparing it -- and it writes nothing at all, neither its own
    refusal nor the outage number another number owes. The sibling write
    admission already works this way: a dry run opens no write scope.
    """
    record = evaluate(
        task_dir,
        workflow=workflow,
        author_runner=author_runner,
        access_grant=access_grant,
        contract=contract,
        declared_reviewer=declared_reviewer,
        review_launch=review_launch,
        expected_author_runner=expected_author_runner,
        assurance=assurance,
        review_pairing=review_pairing,
        which=which,
        configured_resolver=configured_resolver,
    )
    if record.pop("infrastructure_defect", False):
        # The outage is another number's work, and it is filed as one before the
        # refusal is reported, so the report can say where it went.
        obligation = record_infrastructure_obligation(
            task_dir,
            event_id=f"launch-admission:{record['evaluated_at']}",
            source="launch_admission",
            reason=str(record["pair"].get("detail", "")),
            reference=record["pair"].get("outcome"),
            recorded_at=record["evaluated_at"],
            persist=persist,
        )
        record["infrastructure_obligation"] = obligation
        record["message"] += " " + obligation["statement"]
        # The notification carries where the outage went for the same reason the
        # message does: the caller has to see that this task is not the defect.
        record["refusal_reason"] = (
            record.get("refusal_reason", "") + " " + obligation["statement"]
        ).strip()
    if record["decision"] == "refused":
        if persist:
            _write_json(task_dir / ADMISSION_RECORD, record)
            _append_jsonl(task_dir / ADMISSIONS_LEDGER, record)
        raise ReviewAdmissionError(record)
    return record


def commit_admission(
    task_dir: Path, record: dict[str, Any], *, launch_token: str | None = None
) -> dict[str, Any]:
    """Bind this launch to the number, and hand back what withdraws it again.

    This is the only writer of the binding, and the caller calls it where the
    author actually starts. Everything a launch does before that -- evaluating
    the pair, refusing, reporting the refusal, loading an application policy,
    building a command -- can still end in nothing running, and a launch that
    ran nothing must not be found later as the family that authored this
    number's work: that reverses which family may review it and admits the
    author's own family in place of the reviewer that was bound.

    The commitment is written before the binding it withdraws, and it is written
    to the task rather than kept by the caller. A receipt that lives only in the
    committing process is a receipt every failure that outlives that process
    cannot use: the detached watcher refusing before its child, and the parent
    killed between the commit and the spawn, are exactly the launches that start
    no author. Until `confirm_admission` records that an author did start, this
    commitment is outstanding and `bound_author_admission` does not read the
    binding it made -- so a launch nobody is left to withdraw still binds
    nothing.
    """
    try:
        from .review_sources import decision_basis
    except ImportError:
        from review_sources import decision_basis
    record["source_review_decisions"] = decision_basis(task_dir)
    path = task_dir / ADMISSION_RECORD
    receipt = {
        "schema_version": SCHEMA_VERSION,
        "admission_id": record.get("admission_id"),
        "launch_token": launch_token,
        "committed_at": utc_now(),
        "previous_record_existed": path.exists(),
        "previous_record": _read_json(path) or None,
    }
    _write_json(task_dir / ADMISSION_COMMITMENT, receipt)
    _write_json(path, record)
    _append_jsonl(task_dir / ADMISSIONS_LEDGER, record)
    return receipt


def admission_commitment(task_dir: Path) -> dict[str, Any] | None:
    """The committed binding whose author has not been observed to start.

    Its presence is the whole difference between a launch that bound this number
    and a launch that only got as far as saying it would.
    """
    receipt = _read_json(task_dir / ADMISSION_COMMITMENT)
    return receipt if receipt.get("admission_id") else None


def _outstanding_commitment(
    task_dir: Path,
    receipt: dict[str, Any] | None,
    launch_token: str | None,
) -> dict[str, Any] | None:
    """The outstanding commitment a caller is entitled to settle, if any.

    A caller settles the launch it is part of and no other. An identity that
    does not match the outstanding commitment means this launch's commitment was
    already settled -- confirmed by an author that started, or withdrawn by
    whichever process got there first -- and settling whatever is outstanding
    now would be settling somebody else's launch.
    """
    commitment = admission_commitment(task_dir)
    if commitment is None:
        return None
    if receipt and receipt.get("admission_id") != commitment.get("admission_id"):
        return None
    if launch_token is not None and commitment.get("launch_token") != launch_token:
        return None
    return commitment


def confirm_admission(
    task_dir: Path,
    *,
    receipt: dict[str, Any] | None = None,
    launch_token: str | None = None,
) -> dict[str, Any] | None:
    """Record that this launch's author started, so its binding is final.

    Called where the author process exists and nowhere else. From here the
    binding is this number's, and no later failure withdraws it: the work the
    author may already be writing has to keep the reviewer it was admitted with,
    and handing that work back to the pair the number had before it would be the
    same reversal from the other side.
    """
    commitment = _outstanding_commitment(task_dir, receipt, launch_token)
    if commitment is None:
        return None
    (task_dir / ADMISSION_COMMITMENT).unlink(missing_ok=True)
    update_source_index(task_dir)
    return commitment


def annul_admission(
    task_dir: Path,
    receipt: dict[str, Any] | None = None,
    *,
    reason: str,
    launch_token: str | None = None,
) -> dict[str, Any] | None:
    """Withdraw a committed binding whose author never started after all.

    Some refusals live past the moment of commitment -- the watcher may fail to
    spawn, the watcher may refuse before its child, and the child may fail before
    it runs -- and the binding they leave behind is exactly as wrong as one
    committed too early: a launch that wrote nothing would be this number's
    latest author. The ledger is append-only, so the withdrawal is appended as
    its own fact, and the current-launch record is put back to the byte state it
    had before the commit.

    The commitment on disk decides, not the caller's copy of it: any process that
    can still end this launch may withdraw it, and only one of them does. A
    confirmed commitment is gone from disk, so a refusal arriving after the
    author started withdraws nothing.
    """
    commitment = _outstanding_commitment(task_dir, receipt, launch_token)
    if commitment is None:
        return None
    entry = {
        "schema_version": SCHEMA_VERSION,
        "kind": ANNULLED_ADMISSION,
        "annuls": commitment["admission_id"],
        "recorded_at": utc_now(),
        "reason": reason,
        "statement": (
            "task-runner withdrew the review binding of a launch that never started "
            f"an author: {reason} The pair this number had before it stands, and the "
            "reviewer bound to that pair is still the one that may review this work."
        ),
    }
    _append_jsonl(task_dir / ADMISSIONS_LEDGER, entry)
    path = task_dir / ADMISSION_RECORD
    previous = commitment.get("previous_record")
    if previous:
        _write_json(path, previous)
    elif not commitment.get("previous_record_existed") and path.exists():
        path.unlink()
    # Cleared last: while it is there the admission binds nothing, so a process
    # that dies part way through a withdrawal leaves the same answer the
    # withdrawal was going to give.
    (task_dir / ADMISSION_COMMITMENT).unlink(missing_ok=True)
    update_source_index(task_dir)
    return entry


def recorded_admission(task_dir: Path) -> dict[str, Any]:
    return _read_json(task_dir / ADMISSION_RECORD)


def launch_is_review(task_dir: Path) -> bool:
    """Whether the launch now running was admitted as this number's review.

    Asked of the admission record rather than of the task contract, because
    `require_review_verdict_contract` leaves its requirement in the contract
    permanently: after one review, every later author run would look like a
    review to anything reading that flag, and the rework phase would disappear
    from the history the acceptance gate measures approvals against.
    """
    classification = recorded_admission(task_dir).get("classification")
    if not isinstance(classification, dict):
        return False
    return classification.get("work_class") == REVIEW


def finding_identity(finding: Any) -> str:
    """Name a finding the way a later round can recognise it again.

    A reviewer's own `id` is the identity when it publishes one, because that is
    what it will reuse when the same defect survives a fix. Free-text findings
    fall back to a digest of their normalized text, which recognises a literally
    repeated finding and honestly fails to recognise a reworded one.
    """
    if isinstance(finding, dict):
        identifier = str(finding.get("id", "")).strip()
        if identifier:
            return identifier
        text = " ".join(
            str(finding.get(key, "")).strip()
            for key in ("title", "summary", "description", "detail")
        ).strip()
    else:
        text = str(finding).strip()
    normalized = " ".join(text.lower().split())
    if not normalized:
        return "unnamed"
    return "text:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _rounds(task_dir: Path) -> list[dict[str, Any]]:
    return _read_jsonl(task_dir / ROUNDS_LEDGER)


def review_rounds(task_dir: Path) -> list[dict[str, Any]]:
    """Every review round this task number has already had. Never a budget."""
    return _rounds(task_dir)


def repeat_warning(repeated: Iterable[str], round_number: int) -> str:
    names = ", ".join(sorted(repeated))
    return (
        f"execution quality warning: review round {round_number} returned "
        f"finding(s) {names}, already demonstrated in an earlier round of this "
        "task and fixable then. Rework continues; this is reported, not enforced."
    )


def validate_review_decision(decision: Any) -> list:
    """Validate the common decision payload before any accepted round append.

    Dev-pipeline owns a different envelope and finding vocabulary from file
    tasks. Only their common decision/findings invariant belongs here.
    """
    if not isinstance(decision, dict):
        raise ValueError("review decision must be an object")
    outcome = round_decision(decision)
    if outcome == "unreadable":
        raise ValueError("review decision has no supported verdict")
    findings = decision.get("findings", [])
    if not isinstance(findings, list):
        raise ValueError("review findings must be an array")
    if outcome == "rework" and not findings:
        raise ValueError("rework review must publish unresolved problems")
    if outcome == "approved" and findings:
        raise ValueError("approved review cannot retain unresolved findings")
    for finding in findings:
        if isinstance(finding, dict) and "id" in finding and (
            not isinstance(finding["id"], str) or not finding["id"].strip()
        ):
            raise ValueError("review finding id must be non-empty text")
        if not isinstance(finding, (str, dict)) or finding_identity(finding) == "unnamed":
            raise ValueError("review finding must have a non-empty identity or description")
    return findings


def standard_review_decision(task_dir: Path, verdict: str | None) -> dict:
    """File-task publication: current round, matching verdict, real findings.

    All standard rework publications use this owner, independent of transport
    budgets. An approval without a file remains valid for repository reviews;
    a present publication is always validated against the verdict.
    """
    if verdict not in {"approved", "rework"}:
        raise ValueError("independent review published no single supported verdict")
    path = task_dir / "review-findings.json"
    if verdict == "approved" and not path.exists():
        return {"decision": verdict, "findings": []}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("independent review published no readable problem list") from exc
    if (path.is_symlink() or not isinstance(value, dict)
            or type(value.get("schema_version")) is not int or value["schema_version"] != 1):
        raise ValueError("independent review problem list has the wrong schema")
    if type(value.get("round")) is not int or value["round"] != len(_rounds(task_dir)) + 1:
        raise ValueError("independent review problem list is not for the current round")
    if value.get("decision") != verdict:
        raise ValueError("independent review problem list disagrees with its verdict")
    if "findings" not in value:
        raise ValueError("standard review publication has no findings array")
    findings = validate_review_decision(value)
    if len(findings) > 20:
        raise ValueError("standard rework review must publish one to twenty unresolved problems")
    for finding in findings:
        if not isinstance(finding, dict):
            raise ValueError("standard review finding must be an object")
        # Length is form, not substance: a long id or summary still names a
        # real problem the author must see, so it is never a refusal.
        for field in ("id", "summary"):
            text = finding.get(field)
            if not isinstance(text, str) or not text.strip():
                raise ValueError(f"standard review finding has an invalid {field}")
    if len({item["id"].strip() for item in findings}) != len(findings):
        raise ValueError("standard review finding ids must be unique")
    return value


def standard_review_action(task_dir: Path, review: dict | None = None) -> dict:
    """Choose a standard task's next action from durable, observable inputs.

    This is deliberately separate from acceptance: a waiting file task can
    hand over useful work without claiming that independent review approved it.
    """
    try:
        from . import review_progress, task_phases
    except ImportError:
        import review_progress
        import task_phases
    review = review if review is not None else independent_review_status(
        task_dir, author_phases=task_phases.author_work_entries(task_dir))
    phases = task_phases.read_phases(task_dir)
    before = review_progress.latest_snapshot(task_dir, phases)
    try:
        repositories = author_target_repositories(task_dir)
        current = review_progress.snapshot(task_dir, repositories)
        last = review.get("last_round", {})
        # Retiring accepted source is not new work. Compare active obligations
        # without rewriting the historical review's exact source snapshot.
        comparison = {**before, "repositories": {p: state for p, state in before.get("repositories", {}).items()
                                                 if p in repositories}} if before else None
        changed = review_progress.changes(task_dir, comparison, current, last) if comparison else []
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        return {"action": "stop_invalid_candidate", "reason": str(exc), "waiting_for_user": False}
    # An author outcome belongs to the input that produced it. A continuation
    # invalidates the saved wait; its newly finished author can establish a new one.
    review_index = phases.get("review_candidate_index")
    author_index = phases.get("author_phase_index")
    author_since = (type(author_index) is int and type(review_index) is int
                    and author_index > review_index)
    author = current["author"]
    if before and not author_since and before.get("user_input") == current.get("user_input") and not changed:
        author = before.get("author", author)
    waiting = author.get("status") == "blocked" and author.get("status_detail") == "missing_user_input"
    result = {"waiting_for_user": waiting, "changed_basis": changed,
              "unresolved_findings": last.get("findings", []) if round_decision(last) == "rework" else []}
    # Protocol failures are not rounds and can never send work to its author.
    obligations = infrastructure_obligations(task_dir)
    attempt = before.get("attempt") if before else None
    protocol = next((item for item in reversed(obligations)
                     if item.get("source") == "standard-review:protocol"
                     and item.get("event_id") == f"standard-review:{attempt}"), None)
    if protocol and not changed:
        return {**result, "action": "stop_review_infrastructure", "reason": protocol["reason"],
                "infrastructure_obligation": protocol}
    if before and waiting and not changed and last.get("review_attempt") == attempt:
        return {**result, "action": "wait_user"}
    if not review.get("required") or review.get("satisfied"):
        return {**result, "action": "wait_user" if waiting else "none"}
    if not before or changed:
        return {**result, "action": "review"}
    if author_since:
        return {**result, "action": "stop_no_progress"}
    # Only a validated rework for this exact snapshot authorizes another author.
    if round_decision(last) == "rework" and last.get("review_attempt") == attempt:
        return {**result, "action": "rework"}
    return {**result, "action": "stop_review_infrastructure",
            "reason": "independent review did not establish a current decision"}


def pre_model_review_recovery(task_dir: Path, proof_path: Path) -> dict:
    """Validate an operator-attested recovery; never infer no-model from an exit code.

    The operator owns the external preflight observation and recovery probe.
    Admission owns binding it to this terminal attempt and unchanged candidate.
    The next phase retains the proof; no history is reset or round invented.
    """
    try:
        from . import review_progress
        from .task_contract import published_review_verdict
    except ImportError:
        import review_progress
        from task_contract import published_review_verdict
    if proof_path.is_symlink() or not proof_path.is_file():
        raise ValueError("recovery proof must be a regular non-symlink file")
    raw = proof_path.read_bytes()
    proof = json.loads(raw)
    before = review_progress.latest_snapshot(task_dir)
    if not isinstance(proof, dict) or type(proof.get("schema_version")) is not int or proof["schema_version"] != 1:
        raise ValueError("invalid pre-model recovery proof schema")
    attempt = before.get("attempt") if before else None
    if not attempt or proof.get("attempt") != attempt:
        raise ValueError("recovery proof does not name the current failed attempt")
    action = standard_review_action(task_dir)
    if action["action"] != "stop_review_infrastructure" or action["changed_basis"]:
        raise ValueError("recovery requires an unchanged candidate stopped on review infrastructure")
    if (task_dir / "review-findings.json").exists() or published_review_verdict(task_dir) is not None:
        raise ValueError("a reviewer publication cannot use pre-model recovery")
    if any(item.get("review_attempt") == attempt for item in review_rounds(task_dir)):
        raise ValueError("a substantive review cannot use pre-model recovery")
    if any(item.get("event_id") == f"standard-review:{attempt}"
           for item in infrastructure_obligations(task_dir)):
        raise ValueError("a review publication protocol failure cannot use pre-model recovery")
    meta = _read_json(task_dir / ".runner/runner.json")
    admission = meta.get("review_admission", {})
    if (not isinstance(admission, dict) or admission.get("admission_id") != attempt
            or meta.get("workflow") != "standard" or meta.get("review_kind") != "technical"
            or meta.get("outcome") not in {"failed", "recovered_failed", "recovered_blocked"}
            or not meta.get("finished_at")
            or type(meta.get("exit_code")) is not int or meta["exit_code"] == 0
            or type(proof.get("exit_code")) is not int
            or proof["exit_code"] != meta["exit_code"]):
        raise ValueError("recovery requires the matching nonzero terminal reviewer record")
    infrastructure_task = proof.get("infrastructure_task")
    if not isinstance(infrastructure_task, str) or not infrastructure_task.strip():
        raise ValueError("recovery must name its separate infrastructure task")
    infrastructure_path = Path(infrastructure_task).expanduser().resolve()
    if infrastructure_path == task_dir.resolve() or not (infrastructure_path / "task.md").is_file():
        raise ValueError("recovery requires an existing separate infrastructure task")
    probe = proof.get("recovery_probe")
    if (proof.get("review_session_started") is not False
            or not isinstance(proof.get("model_call_evidence"), str)
            or not proof["model_call_evidence"].strip()
            or not isinstance(probe, dict) or type(probe.get("exit_code")) is not int
            or probe["exit_code"] != 0
            or not isinstance(probe.get("command"), str) or not probe["command"].strip()
            or not isinstance(proof.get("operator"), str) or not proof["operator"].strip()):
        raise ValueError("recovery needs operator-attested pre-model failure and successful recovery probe")
    return {"proof": proof, "sha256": hashlib.sha256(raw).hexdigest(),
            "path": str(proof_path.resolve()), "failed_attempt": attempt}


def lost_review_candidate(task_dir: Path, run_id: str, action: dict) -> dict:
    """Bind an explicit retry to the current lost technical review and its subject."""
    try:
        from . import review_progress, run_facts
    except ImportError:
        import review_progress
        import run_facts

    meta = _read_json(task_dir / ".runner/runner.json")
    if not run_id or meta.get("run_id") != run_id:
        raise ValueError("the run id does not name the current run")
    before = review_progress.latest_snapshot(task_dir)
    attempt = before.get("attempt") if before else None
    admission = meta.get("review_admission")
    if (not attempt or not isinstance(admission, dict) or attempt != admission.get("admission_id")
            or attempt != recorded_admission(task_dir).get("admission_id")
            or admission.get("decision") != "admitted_review"
            or meta.get("workflow") != "standard" or meta.get("review_kind") != "technical"):
        raise ValueError("the run is not the current admitted technical review attempt")
    if (action["action"] != "stop_review_infrastructure"
            or action.get("changed_basis") or action.get("infrastructure_obligation")
            or any(row.get("review_attempt") == attempt for row in review_rounds(task_dir))):
        raise ValueError("recovery requires an unchanged candidate without a round or protocol obligation for this attempt")
    fact = run_facts.current_fact(task_dir, meta)
    if (not meta.get("pid_namespace") or meta.get("finished_at") or meta.get("exit_code") is not None
            or not fact or fact["kind"] != "run_supervision_lost"
            or fact["role"] != "reviewer" or fact["grants_write"] is not False):
        raise ValueError("loss of both recorded read-only review processes is not established")
    proofs = before.get("evidence")
    author = before.get("author")
    if not isinstance(proofs, dict) or not isinstance(author, dict) or "source_basis" not in before:
        raise ValueError("the lost review has no complete candidate snapshot")
    candidate = review_progress.snapshot(task_dir, author_target_repositories(task_dir), include_evidence=True)
    if (any(before.get(key) != candidate[key] for key in review_progress.SUBJECT_FIELDS)
            or before["source_basis"] != candidate["source_basis"]
            or any(review_progress.evidence_hash(task_dir, path) != digest
                   for path, digest in proofs.items())):
        raise ValueError("the lost review's subject or bound evidence has changed")
    candidate["author"] = author
    candidate["lost_review_recovery"] = {"event_id": fact["event_id"], "lost_attempt": attempt}
    return candidate


def record_review_round(
    task_dir: Path,
    *,
    event_id: str,
    decision: dict[str, Any] | None,
    review_provider: str | None = None,
    recorded_at: str | None = None,
    review_attempt: str | None = None,
    review_selection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append one review round and report findings this task has already seen.

    Rounds are appended without any ceiling. A repeated finding produces a
    warning for the user and changes nothing about whether rework proceeds: the
    honest deeper finding of a later round and the same finding coming back both
    keep the task moving, and only the second one is a quality signal.

    Replaying the same lifecycle event returns the round it already recorded, so
    a projector that re-reads its ledger does not invent a repeat.
    """
    existing = _rounds(task_dir)
    for entry in existing:
        if entry.get("event_id") == event_id:
            return entry
    findings = validate_review_decision(decision)
    identities: list[str] = []
    if isinstance(findings, list):
        for finding in findings:
            identity = finding_identity(finding)
            if identity not in identities:
                identities.append(identity)
    seen: set[str] = set()
    for entry in existing:
        seen.update(str(value) for value in entry.get("finding_ids", []))
    repeated = [identity for identity in identities if identity in seen]
    entry = {
        "schema_version": SCHEMA_VERSION,
        "round": len(existing) + 1,
        "recorded_at": recorded_at or utc_now(),
        "event_id": event_id,
        "review_provider": review_provider,
        "reviewer_family": family_of(review_provider),
        "decision": str(decision.get("decision", "")) or None,
        "finding_ids": identities,
        "findings": findings,
        "review_attempt": review_attempt,
        "repeated_finding_ids": repeated,
    }
    if review_selection:
        # Who reviewed and why not the other provider, kept with the round.
        entry["review_selection"] = {
            key: review_selection.get(key)
            for key in ("preferred_reviewer", "reviewer", "reason", "probe")
        }
    entry["warning"] = repeat_warning(repeated, entry["round"]) if repeated else None
    if review_attempt is not None:
        try:
            from .review_progress import finding_evidence
        except ImportError:
            from review_progress import finding_evidence
        entry["finding_evidence"] = finding_evidence(task_dir, findings)
    _append_jsonl(task_dir / ROUNDS_LEDGER, entry)
    return entry


def round_decision(entry: dict[str, Any]) -> str:
    """`approved`, `rework`, or `unreadable` for one recorded round."""
    decision = str(entry.get("decision", "")).strip().lower()
    if decision in APPROVED_DECISIONS:
        return "approved"
    if decision in REWORK_DECISIONS:
        return "rework"
    return "unreadable"


def review_launch_hint(task_dir: Path, reviewer_runner: str | None) -> str:
    """How to obtain the review this task is waiting for, in one command.

    A gate that refuses acceptance without saying what would satisfy it reads as
    a dead end. The review is a phase of this same number, so the command names
    this task directory rather than a new one.
    """
    return (
        "Run the bound review as a phase of this same task number: "
        f"`task_runner.py review {task_dir}`."
    )


def independent_review_status(
    task_dir: Path, *, author_phases: Iterable[dict[str, Any]] = ()
) -> dict[str, Any]:
    """Whether the work as it now stands carries the approval it was admitted with.

    For model-review strategies three things have to hold, each read from an append-only record this
    module or `task_phases` already keeps rather than from anything a run says
    about itself:

    - the number bound the configured reviewer to material work at all;
    - its most recent review round approved, and the family that approved is the
      family that binding named -- not merely some family other than the
      author's, because a third family is not the review this work was admitted
      with;
    - no author work has been recorded since that approval, so the approval is
      of what is there now rather than of something a later rework replaced.

    `author_phases` are the phase-history entries that mean the author was
    working -- the caller passes them because `task_phases` owns that vocabulary.
    Nothing here counts rounds: an unapproved round says "not yet", never "no
    more".
    """
    binding = bound_author_admission(task_dir)
    status: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "required": binding is not None,
        "satisfied": True,
        "rounds": len(_rounds(task_dir)),
    }
    if binding is None:
        status["reason"] = (
            "this task number bound no independent reviewer to material work"
        )
        return status
    pair = binding.get("pair") if isinstance(binding.get("pair"), dict) else {}
    strategy = str(
        binding.get("assurance_strategy")
        or pair.get("assurance_strategy")
        or CROSS_PROVIDER
    )
    reviewer_family = pair.get("reviewer_family")
    author_family = pair.get("author_family")
    status.update(
        {
            "reviewer_runner": pair.get("reviewer_runner"),
            "reviewer_family": reviewer_family,
            "author_family": author_family,
            "admitted_at": binding.get("evaluated_at"),
            "assurance_strategy": strategy,
        }
    )
    if strategy == LIVE_ACCEPTANCE_ONLY:
        status["required"] = False
        if _rounds(task_dir):
            status["satisfied"] = False
            status["reason"] = (
                "assurance strategy `live_acceptance_only` names no model reviewer, "
                "but a model review round is recorded"
            )
        else:
            status["reason"] = (
                "assurance strategy `live_acceptance_only` requires configured live "
                "evidence and intentionally claims no model review"
            )
        status.pop("action", None)
        return status
    status["action"] = review_launch_hint(task_dir, pair.get("reviewer_runner"))
    rounds = _rounds(task_dir)
    if not rounds:
        status["satisfied"] = False
        status["reason"] = (
            f"{reviewer_family} was bound as this task's independent reviewer "
            "before the author started, and it has recorded no review round yet"
        )
        return status
    last = rounds[-1]
    status["last_round"] = {
        "round": last.get("round"),
        "decision": last.get("decision"),
        "reviewer_family": last.get("reviewer_family") or family_of(last.get("review_provider")),
        "recorded_at": last.get("recorded_at"),
        "findings": last.get("findings", []),
        "finding_ids": last.get("finding_ids", []),
        "finding_evidence": last.get("finding_evidence", {}),
        "review_attempt": last.get("review_attempt"),
    }
    try:
        from .review_progress import latest_snapshot
    except ImportError:
        from review_progress import latest_snapshot
    current_candidate = latest_snapshot(task_dir)
    if current_candidate and last.get("review_attempt") != current_candidate.get("attempt"):
        status["satisfied"] = False
        status["reason"] = "the current standard review attempt has no accepted decision"
        return status
    outcome = round_decision(last)
    last_family = status["last_round"]["reviewer_family"]
    if outcome != "approved":
        status["satisfied"] = False
        status["reason"] = (
            f"review round {last.get('round')} by {last_family} did not approve "
            f"(decision {last.get('decision')!r}); useful corrections have no limit; "
            "the standard next-action owner distinguishes correction, user wait and no progress"
        )
        return status
    pairing = binding.get("review_pairing")
    if isinstance(pairing, dict) and pairing.get("configured"):
        # Under an installation pairing the reviewer is chosen at review time:
        # the preferred family, or the author's family only as a recorded
        # fallback after a failed probe of the preferred one.
        preferred_family = family_of(PROVIDER_TO_RUNNER.get(str(pairing.get("preferred_reviewer"))))
        selection = last.get("review_selection") or {}
        fallback_round = _is_recorded_fallback(pairing, selection, last_family == author_family)
        if last_family != preferred_family and not fallback_round:
            status["satisfied"] = False
            status["reason"] = (
                f"the approval on record is round {last.get('round')} by {last_family}, "
                f"which is neither the preferred {preferred_family} reviewer nor a "
                "recorded fallback after a failed probe"
            )
            return status
        strategy = ISOLATED_SAME_PROVIDER if fallback_round else CROSS_PROVIDER
        reviewer_family = last_family
    if (
        strategy != ISOLATED_SAME_PROVIDER
        and author_family
        and last_family == author_family
    ):
        status["satisfied"] = False
        status["reason"] = (
            f"the approval on record was recorded for the {last_family} family, "
            "which authored this work; an author's approval of itself is not the "
            "independent review this task was admitted with"
        )
        return status
    if not reviewer_family or reviewer_family == "unknown":
        status["satisfied"] = False
        status["reason"] = (
            "this task's author admission names no reviewer family, so no "
            f"approval -- including round {last.get('round')} by {last_family} -- "
            "can be checked against the binding it was admitted with"
        )
        return status
    if last_family != reviewer_family:
        status["satisfied"] = False
        status["reason"] = (
            f"{reviewer_family} was bound as this task's independent reviewer "
            f"before the author started, and the approval on record is round "
            f"{last.get('round')} by {last_family}; a third family's approval is "
            "not the review this work was admitted with"
        )
        return status
    try:
        from .review_sources import position, record_identity
    except ImportError:
        from review_sources import position, record_identity
    admitted_rounds = binding.get("source_review_rounds")
    admitted_decisions = binding.get("source_review_decisions")
    if (isinstance(admitted_decisions, list) and record_identity(last) in admitted_decisions
            or admitted_decisions is None and type(admitted_rounds) is int
            and admitted_rounds >= position(task_dir / ROUNDS_LEDGER)):
        status["satisfied"] = False
        status["reason"] = "the current author was admitted after the recorded approval; its work needs review"
        return status
    approved_at = str(last.get("recorded_at", ""))
    later = [
        entry
        for entry in author_phases
        if str(entry.get("entered_at", "")) > approved_at
    ]
    if later:
        status["satisfied"] = False
        status["author_work_after_approval"] = later[-1]
        status["reason"] = (
            f"the approval was recorded at {approved_at}, and the author worked "
            f"again at {later[-1].get('entered_at')}; what is here now has not been "
            "reviewed"
        )
        return status
    isolation = (
        " in a separate read-only session"
        if strategy == ISOLATED_SAME_PROVIDER
        else ""
    )
    status["reason"] = (
        f"review round {last.get('round')} by {last_family}{isolation} approved this "
        "work and no author work was recorded after it"
    )
    return status


def assurance_binding(
    record: dict[str, Any], assurance: dict[str, Any] | None
) -> dict[str, Any]:
    """Check that the assurance a dev-pipeline run will use is the bound pair.

    A dev-pipeline launch does not review anything itself: the core does, using
    the assurance configuration the installation supplies. So the binding made
    before the author starts is only real if that configuration names the same
    reviewer or live-evidence strategy. A disagreement or missing assurance on a
    material dev-pipeline launch is refused here; same-provider isolation and
    live-only are explicit strategies, not fallbacks.
    """
    pair = record.get("pair") if isinstance(record.get("pair"), dict) else {}
    classification = record.get("classification")
    work_class = (
        classification.get("work_class") if isinstance(classification, dict) else None
    )
    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "bound_reviewer_runner": pair.get("reviewer_runner"),
        "bound_reviewer_family": pair.get("reviewer_family"),
        "assurance_review_provider": None,
        "assurance_strategy": None,
        "bound": True,
    }
    if work_class != MATERIAL or record.get("decision") != "admitted":
        result["outcome"] = "not_material_work"
        result["detail"] = "no reviewer was bound to this launch, so none can be contradicted"
        return result
    if not isinstance(assurance, dict) or not assurance:
        result.update(
            {
                "bound": False,
                "outcome": "assurance_missing",
                "detail": (
                    "this dev-pipeline launch carries no assurance configuration, so "
                    f"the {pair.get('reviewer_family')} reviewer bound to it would "
                    "never be asked to review anything"
                ),
            }
        )
        return result
    provider = assurance.get("review_provider")
    strategy = assurance.get("strategy")
    result["assurance_review_provider"] = provider
    result["assurance_strategy"] = strategy
    if strategy == LIVE_ACCEPTANCE_ONLY:
        if pair.get("assurance_strategy") != LIVE_ACCEPTANCE_ONLY:
            result.update(
                {
                    "bound": False,
                    "outcome": "assurance_strategy_mismatch",
                    "detail": "admission and dev-pipeline assurance strategies disagree",
                }
            )
            return result
        result["outcome"] = LIVE_ACCEPTANCE_ONLY
        result["detail"] = (
            "assurance strategy `live_acceptance_only` intentionally binds no model "
            "reviewer and requires its configured live scenarios"
        )
        return result
    if not isinstance(provider, str) or not provider.strip():
        result.update(
            {
                "bound": False,
                "outcome": "assurance_reviews_nobody",
                "detail": (
                    f"the assurance configuration names no review provider (strategy "
                    f"`{strategy}`), so the {pair.get('reviewer_family')} reviewer "
                    "bound to this launch would never review it"
                ),
            }
        )
        return result
    if family_of(provider) != pair.get("reviewer_family"):
        result.update(
            {
                "bound": False,
                "outcome": "assurance_reviewer_mismatch",
                "detail": (
                    f"{pair.get('reviewer_family')} was bound as this launch's "
                    f"independent reviewer, and the assurance configuration hands the "
                    f"review to `{provider}` ({family_of(provider)})"
                ),
            }
        )
        return result
    result["outcome"] = "bound"
    result["detail"] = (
        f"the assurance configuration reviews with `{provider}`, the "
        f"{pair.get('reviewer_family')} family bound before the author starts"
    )
    return result


ASSURANCE_REFUSAL_ACTION = (
    "Supply the dev-pipeline launch with an assurance configuration whose "
    "`review_provider` is the family bound to this task, or name that family in "
    "the task contract's `review_policy.reviewer_runner` so the two agree."
)


def assurance_refusal(binding: dict[str, Any]) -> dict[str, str]:
    """The refusal text for an assurance that would not run the bound review."""
    reason = (
        "task-runner refuses to start the author: this dev-pipeline launch would "
        f"not be reviewed by the pair it was admitted with -- {binding.get('detail')}."
    )
    return {"summary": reason, "requested_action": ASSURANCE_REFUSAL_ACTION}
