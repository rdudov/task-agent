#!/usr/bin/env python3
"""Installation review pairing: a preferred reviewer and an allowed fallback.

Without this file nothing here runs and admission keeps its rule: the reviewer
an installation configured is required, and an unavailable one stops the launch
rather than downgrading it.

An installation may instead say, per author provider, which provider should
review and whether a fresh read-only session of the author's own provider may
review when that one cannot be reached:

    {
      "schema_version": 1,
      "providers": {"codex": {"executable": "codex", "review_model": "..."},
                    "claude": {"executable": "claude"}},
      "pairs": {
        "codex": {"preferred_reviewer": "claude", "fallback": "isolated_same_provider"},
        "claude": {"preferred_reviewer": "codex", "fallback": "isolated_same_provider"}
      }
    }

"Reachable" is decided by a real launch of the preferred provider with a
one-word prompt -- executable, login, network path and usage limit all have to
work for it to answer -- never by an executable name on PATH. The probe runs
before the author starts and again before the review, so a provider that came
back in between reviews the work, and one that went away is replaced by the
fallback with the reason written into the record.

The pairing never invents a strategy of its own. It selects one of the two
assurance documents the dev-pipeline contract already defines --
`cross_provider` for the preferred pair, `isolated_same_provider` for the
fallback -- and admission validates and binds that document exactly as if the
installation had named it directly. `review_model` is optional: the model a
review launch of that provider uses when the caller named none, because the
caller cannot know in advance which provider the probe will pick.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCHEMA_VERSION = 1
FALLBACK_SAME_PROVIDER = "isolated_same_provider"
PROVIDERS = ("codex", "claude")
PROBE_TIMEOUT_SECONDS = 180
PROBE_PROMPT = "Reply with the single word OK and nothing else."

Probe = Callable[[str, str], dict[str, Any]]


class ReviewPairingError(ValueError):
    """The installation pairing file cannot be used as written."""


def load(path: str | os.PathLike[str]) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReviewPairingError(f"cannot read review pairing {path}: {exc}") from None
    return validate(value)


def validate(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("schema_version") != SCHEMA_VERSION:
        raise ReviewPairingError("review pairing needs schema_version 1")
    unknown = set(value) - {"schema_version", "providers", "pairs"}
    if unknown:
        raise ReviewPairingError(f"unknown review pairing field: {sorted(unknown)[0]}")
    providers = value.get("providers")
    pairs = value.get("pairs")
    if not isinstance(providers, dict) or not isinstance(pairs, dict) or not pairs:
        raise ReviewPairingError("review pairing needs `providers` and non-empty `pairs`")
    for name, installation in providers.items():
        executable = installation.get("executable") if isinstance(installation, dict) else None
        if name not in PROVIDERS or not isinstance(executable, str) or not executable.strip():
            raise ReviewPairingError(f"review pairing provider `{name}` needs an executable")
        if set(installation) - {"executable", "review_model"}:
            raise ReviewPairingError(f"unknown field for review pairing provider `{name}`")
    for author, pair in pairs.items():
        if author not in PROVIDERS or not isinstance(pair, dict):
            raise ReviewPairingError(f"review pairing has an unsupported author `{author}`")
        if set(pair) - {"preferred_reviewer", "fallback"}:
            raise ReviewPairingError(f"unknown field in review pairing for `{author}`")
        preferred = pair.get("preferred_reviewer")
        if preferred not in PROVIDERS or preferred == author:
            raise ReviewPairingError(
                f"review pairing for `{author}` needs another provider as preferred_reviewer"
            )
        if pair.get("fallback") not in (None, FALLBACK_SAME_PROVIDER):
            raise ReviewPairingError(
                f"review pairing for `{author}` allows only `{FALLBACK_SAME_PROVIDER}` as fallback"
            )
        for provider in (author, preferred):
            if provider not in providers:
                raise ReviewPairingError(f"review pairing names `{provider}` without an executable")
    return value


def probe_command(provider: str, executable: str) -> list[str]:
    """The smallest real non-interactive launch each CLI accepts."""
    if provider == "codex":
        return [
            executable, "--ask-for-approval", "never", "exec", "--ephemeral",
            "--skip-git-repo-check", "--sandbox", "read-only", PROBE_PROMPT,
        ]
    # `--tools` is variadic: `--` ends it, or the prompt is read as a tool name.
    return [executable, "--print", "--tools", "", "--", PROBE_PROMPT]


def probe(provider: str, executable: str) -> dict[str, Any]:
    """Launch the provider once; reachable means it answered and exited 0."""
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    result: dict[str, Any] = {"provider": provider, "probed_at": started}
    with tempfile.TemporaryDirectory(prefix="review-probe-") as scratch:
        try:
            completed = subprocess.run(
                probe_command(provider, executable),
                cwd=scratch,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=PROBE_TIMEOUT_SECONDS,
            )
        except FileNotFoundError:
            return {**result, "available": False, "detail": f"`{executable}` is not installed"}
        except subprocess.TimeoutExpired:
            return {
                **result,
                "available": False,
                "detail": f"`{executable}` gave no answer in {PROBE_TIMEOUT_SECONDS} s",
            }
    answer = completed.stdout.strip()
    if completed.returncode == 0 and answer:
        return {**result, "available": True, "detail": "answered a launch probe"}
    tail = (completed.stderr or completed.stdout or "").strip().splitlines()[-1:] or [""]
    return {
        **result,
        "available": False,
        "detail": f"launch probe exited {completed.returncode}: {tail[0][:300]}",
    }


def _assurance(pairing: dict[str, Any], owner: str, reviewer: str) -> dict[str, Any]:
    strategy = FALLBACK_SAME_PROVIDER if owner == reviewer else "cross_provider"
    providers = pairing["providers"]
    return {
        "schema_version": "1.0",
        "strategy": strategy,
        "owner_provider": owner,
        "review_provider": reviewer,
        "providers": {
            name: {"executable": providers[name]["executable"]}
            for name in sorted({owner, reviewer})
        },
    }


def review_model(pairing: dict[str, Any], provider: str) -> str | None:
    model = pairing["providers"].get(provider, {}).get("review_model")
    return model if isinstance(model, str) and model.strip() else None


def select(
    pairing: dict[str, Any], author: str, *, check: Probe | None = None
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Choose the reviewer for `author` now and the assurance document for it.

    Returns `(None, selection)` when the pairing says nothing about this author,
    so admission falls back to whatever else the launch configured.
    """
    pair = pairing["pairs"].get(author)
    if pair is None:
        return None, {"source": "installation_review_pairing", "configured": False}
    preferred = str(pair["preferred_reviewer"])
    fallback = pair.get("fallback")
    result = (check or probe)(preferred, str(pairing["providers"][preferred]["executable"]))
    selection: dict[str, Any] = {
        "source": "installation_review_pairing",
        "configured": True,
        "author": author,
        "preferred_reviewer": preferred,
        "fallback": fallback,
        "probe": result,
    }
    if result.get("available") or fallback != FALLBACK_SAME_PROVIDER:
        # An unreachable preferred reviewer with no allowed fallback still binds
        # the preferred pair: admission then refuses it exactly as before.
        selection["reviewer"] = preferred
        selection["reason"] = (
            f"preferred reviewer `{preferred}` {result.get('detail')}"
            if result.get("available")
            else f"preferred reviewer `{preferred}` is unavailable ({result.get('detail')}) "
            "and this installation allows no fallback"
        )
        return _assurance(pairing, author, preferred), selection
    selection["reviewer"] = author
    selection["reason"] = (
        f"preferred reviewer `{preferred}` is unavailable ({result.get('detail')}); "
        f"a fresh read-only `{author}` session reviews instead"
    )
    return _assurance(pairing, author, author), selection
