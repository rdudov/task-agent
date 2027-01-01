---
name: task-runner
description: Use this skill when a substantial task should be delegated to a child CLI agent. It launches Codex, Claude Code, or Cursor Agent against a task directory, resolving the child runner from the parent CLI agent, writes progress scaffolding, supervises the detached run, provides status polling, and can run a task through the dev-pipeline workflow.
---

## Current review policy

Pre-author statement review accepts an explicitly configured `isolated_same_provider` assurance through the existing prepared-assurance seam. Such a reviewer must have read-only access and no repository write grant. Product statement validation accepts that admitted strategy. Unconfigured Codex↔Claude pairing remains unchanged.


# Task Runner

This skill launches a child CLI agent to execute a task from its task directory.

Use the standard single-child workflow by default. Use the dev-pipeline workflow when a task should run through the evidence-gated dev-pipeline lifecycle instead.

Before implementation, use the canonical no-code-first order: do nothing;
remove or disable; configure or reuse; simplify; only then add the smallest
necessary code and state why the observed gap required it. Independent review
treats avoidable code or needless complexity as a defect.

Apply the shared review guidance from `task_contract.REVIEW_MATERIALITY`
when assessing findings. See [Assessing review findings](../../docs/task-execution.md#assessing-review-findings)
for how to challenge a proposed fix while preserving independent approval.

## Artifacts

The runner expects:

- `task.md`
- `plan.md`

It creates or updates:

- `trace.md`
- `status.json`
- `.runner/prompt.txt`
- `.runner/runner.json`
- `.runner/terminal-runs.jsonl`: permanent task-owned lifecycle evidence for all
  access modes, including read-only runs; replacement of runner.json retains the
  prior terminal identity/end before it can disappear
- `.runner/runner.log`
- `.runner/review-admission.json` for the current launch,
  `.runner/review-admission-commitment.json` while a committed binding is waiting
  for its author to start, and `reviews/admissions.jsonl` for every admission
  this number has made
- `reviews/rounds.jsonl` and `reviews/infrastructure-obligations.jsonl`, once a
  review round or a review outage happens

The child is asked to publish `progress.json` for long runs, and to place explicitly requested output files in `deliverables/` with `deliverables/manifest.json`.

`.runner/prompt.txt` is also the readable record of what the child or reviewer
was told. It names one target repository as its path and multiple repositories
as a comma-separated path list, never as a Python `Path` or list
representation; a repository-less author prompt omits that line.

The dev-pipeline workflow also creates `dev-pipeline/`.

For downstream run/review news use `scripts/task_engine.py facts TASK` (Python:
`task_engine.facts(task_dir, cursors, baseline=False)`), not internal runner
helpers or child transcripts. Establish the first boundary with `--baseline`;
pass the returned `cursors` as `--cursors JSON` on subsequent reads and persist
them in the caller's existing checkpoint only after handling the events. Pages
carry primary byte ranges/SHA256 and `more`; observations and failed wakes do
not acknowledge work. Canonical review ledgers stay under task-owned `reviews/`,
outside the replaceable runner record. Retention, legacy enablement and changed
ledger recovery are documented in `docs/task-execution.md` under “Durable run and
review facts”. It also covers pre-upgrade current terminals and proven loss of
both identity-bound processes, without inventing an exit code or accepting a
published verdict as a round. `TASK_AGENT_OWNER_TURN` optionally correlates a
caller's explicit action receipt with the authoritative started run/role; it is
not authorization. This archive creates no queue, admission policy or scheduler.

An application that already supervises the entire worker service or container
may use `start --foreground` and `review --foreground`. These forms keep the
same admission, binding, phases, review rounds and completion decision, but wait
for the child in the caller process instead of detaching a watcher that the
outer container would terminate. The recorded supervision durability is
`caller_owned`; foreground never supplies a missing assurance strategy or
reviewer. Once the durable pending launch claim exists, foreground supervision
releases the preparation ownership lock just as a detached launch does; live
process identity and the pending claim continue to refuse concurrent starts.

## Runner Selection

The child runner follows the parent CLI agent. `task_runner.py` owns that decision, so callers that never read this file get the same resolution. The order is:

1. an explicit `--runner codex|claude|agent`, which always wins;
2. the `TASK_AGENT_CHILD_RUNNER` environment variable;
3. the nearest `claude` or `codex` process ancestor;
4. a single vendor's session markers in the environment (`CODEX_THREAD_ID`, `CLAUDECODE`), used only when no CLI ancestor is visible;
5. the documented fallback `codex`.

Ancestry outranks environment markers because both CLIs pass the other vendor's session variables to their children untouched, so a nested chain shows both. For the same reason every child is launched with all vendor session markers scrubbed from its environment; each CLI repopulates its own.

Ancestry is read from `/proc` where available and from `ps` otherwise. On a host with neither, detection degrades to environment markers and then to the fallback, and the recorded reason says so (`no_parent_signal:no_process_ancestry`). Detection never fails the launch.

The resolved runner and the rule that produced it are recorded as `runner` and `runner_resolution` in `.runner/runner.json`, `status.json`, and `trace.md`, so no run is ambiguous after the fact.

## Access Modes

The normal standard path is role-based. `author` owns `danger-full-access`:
full disk and network access with no approval prompts. A narrower sandbox
keeps stopping an author one step before the result — a read-only `.git` in a
copy inside the task directory, a browser that cannot render, a dependency that
cannot be installed — and a child that cannot be asked to approve anything has
no way past it. The role still requires the exact Git worktree set and derives and
probes each worktree's Git directory and common directory before spawn, because
an author that cannot commit its own tested work does not have a working write
profile. Other work is protected by the single-writer admission, not by a
sandbox. The generated prompt adds two things only the child can do: before
long work it proves from its own process that it can write the task directory,
each worktree, and the Git directories, and it works in a copy that belongs to
the task — the target itself when that is the task's own worktree or clone,
otherwise a Git worktree it registers below the task directory, which the
terminal cleanup owner already removes. `review` owns the
composite review profile: the bound candidate set is read-only, the task
notebook remains writable for findings/evidence/verdicts, and Bash plus network
remain available for live checks. Callers do not select a sandbox or repeat the
target for those roles. A missing, invalid, duplicate,
or unwritable worktree or Git-metadata target refuses before a child starts,
and a review refuses when a binding that claims repository writes has no exact
target set. A read-only author may retain exact targets, which the reviewer
reuses read-only. A binding created before role-owned access profiles refuses
with an instruction to relaunch the author or rework through the current runner;
the reviewer never reconstructs targets from historical runner metadata. A
repository-less author binding remains reviewable with an empty candidate set;
the reviewer still writes only its task notebook.

A continuation may exclude source already approved by its bound reviewer. The
admission owner keeps earlier unresolved targets alongside the latest author's
set. It retires a target only after a later author admission excludes it and
the latest source snapshot has a matching approved bound read-only round, all
source write scopes closed before that snapshot, and the exact final clean
fingerprint. A missing path, a narrower grant, or an approval of different bytes
does not suffice. New targets and later unreviewed scopes remain mandatory.
`review` and candidate comparison/snapshot use that one selection. Workspace
publication and cleanup request the full historical set: a source approval
releases only its review obligation. History stays unchanged, retirement alone
is not progress, and new documents need fresh review. No model, assurance or live-acceptance
policy changes, and no manual ledger reset or recreation of removed copies is
needed.

Snapshots capture exact canonical grant/scope record hashes per source; a
committed author captures retained review decision hashes, including the latest
round. Matching these identities establishes same-second stage order and retains
later unresolved source even when Git bytes are equal. Recovery computes those
identities from the readable records, so restored offsets never supply order.
Positional-only snapshots cannot release source; older pre-position snapshots
retain conservative unambiguous legacy handling without rewriting history. The current
admission record's rebuildable `source_review_index` is advanced by the existing
admission/round/phase/write owners, with latest source state and unresolved
scopes only. Warm selection uses that compact state, including a valid empty set
and legacy single-record bindings, without fallback admission/history reads;
writers fold appended records only against their matching observed pre-append
fingerprint. Unexplained growth, replaced/truncated inputs, missing cache or an
interrupted update recover from original records through the same reducer. The
rebuild asks `bound_author_admission` for the existing current binding when no
author was recovered, preserving its pending/annulled exclusions even with an
empty or non-author ledger. Projection version 3 invalidates older incomplete
caches. This owner fallback is recovery-only; warm reads never scan history. The
next real owner write persists recovery; read-only observations and dry-run
never do. No extra journal, manual reset or history limit is introduced.

The generic `start` command retains explicit access modes for read-only lookup,
installation-specific operation, and dev-pipeline integration:

Access level is expressed once, through `--sandbox-mode`, and mapped per runner:

| `--sandbox-mode` | Codex child | Claude child |
| --- | --- | --- |
| `workspace-write` (`start` default) | `--sandbox workspace-write`, cwd repo root, `sandbox_workspace_write.network_access=true` | `acceptEdits`, native sandbox writable only in cwd/temp, `sandbox.network.allowedDomains=["*"]` |
| `danger-full-access` (`author`) | `--sandbox danger-full-access`, cwd repo root | permission bypass plus `--add-dir <workspace root>` |
| `read-only` | task directory writable through a scoped `workspace-write` with `sandbox_workspace_write.network_access=true` and no `exclude_slash_tmp`; subject remains outside writable roots | `Read`, `Grep`, `Glob`, Bash and the native write tools inside an outer OS write boundary — a read-only mount namespace on Linux, a Seatbelt profile on macOS; only the task directory, `.state/`, and Claude runtime storage are writable |

**Network and temporary space are grants, not privileges.** Every sandboxed
child in either runner reaches the network, and every one of them keeps a
writable `/tmp` (private on Linux for the Claude reviewer, the host's on macOS). Without the network a live gate fails on the sandbox instead of
on the work and is indistinguishable from a real outage — a child that cannot
resolve `github.com` reports a reviewed, committed candidate as unpublishable,
and a child that cannot resolve a provider host reports the provider as down.
Without `/tmp`, `tempfile` has no usable directory and `pytest` fails before it
collects, so a reviewer cannot run the suite it is reviewing. `/tmp` holds no
product state and is never the subject under review. The price of the network
grant is stated rather than hidden: reading is unrestricted for both CLIs, so a
child with network can technically carry host secrets out. What follows is a
standing constraint on this launcher — do not widen the set of secrets a child
can reach, and do not put them in the prompt — not a narrower sandbox. An
installation that wants a narrower boundary changes `CLAUDE_SANDBOX_NETWORK` and
`CODEX_SANDBOX_NETWORK_ARGUMENTS`, which are the single place either grant is
expressed.

Plain `--sandbox read-only` without a task notebook is the one mapping that
cannot carry the Codex grant: `network_access` is a workspace-write setting and
has no read-only equivalent. Every role launch supplies a notebook, so this
affects only a bare `start --sandbox-mode read-only` used for lookup.

The workspace root is the directory a full-access child is pointed at: Claude receives it as an added directory and the prompt names it for sibling projects. It defaults to the parent of this checkout and is overridden with `TASK_AGENT_WORKSPACE_ROOT`. Nothing else in the runner hardcodes an absolute path.

Workspace-write and full-access children of both runners keep the repository as
their working directory. That directory decides which rules load: a full-access
Codex child once started in the workspace root above the repository and ran
with no `AGENTS.md` at all. Full access has no sandbox for a directory to
bound, so nothing is lost by starting it here. Read-only reviews instead use their task notebook as cwd;
Claude discovers applicable `CLAUDE.md`/`AGENTS.md` files from that nested path,
while the prompt carries the reviewer role and subject explicitly.

Claude's restricted modes are built on Linux and need `bubblewrap` and `socat`. The launcher checks both before starting and **fails closed** when they are missing; it never downgrades a requested boundary, because that would make task artifacts claim a confinement that never applied. On a host that cannot hold the requested mode, either run the child through Linux or choose `danger-full-access` deliberately.

macOS holds exactly one restricted form: the `read-only` reviewer with its task
notebook, which is what `review` launches. Its boundary is the outer one, so
Claude's own sandbox is not needed. The launcher wraps the child in
`/usr/bin/sandbox-exec` with a profile that allows everything except file
writes, denies writes everywhere, and re-allows the same set the Linux namespace
rebinds: the notebook, `.state/`, `~/.claude`, `~/.claude.json`, `~/.cache`, and
`/dev`. Reading, Bash, the network, and ssh are untouched. `workspace-write`
still refuses on macOS.

- **Temporary space.** macOS has no private `/tmp` to hand out, so the host's
  `/tmp` and the per-user temporary directory (`$TMPDIR`) are writable: Claude
  keeps its Bash scratch in the first and `tempfile` uses the second. This is
  the grant the Codex mapping already makes on Linux. Because that space is
  shared with the host, each review candidate is denied by name, and the
  profile orders its rules so that the most specific path decides: a candidate
  inside temporary space or inside the notebook stays read-only, and a notebook
  inside its candidate stays writable.
- **Proof before launch.** A profile is text until the kernel enforces it.
  Before the reviewer starts, the watcher runs a probe under the exact
  `sandbox-exec` prefix of the command it is about to launch: one file must be
  created in the notebook, and creation must be denied in the home directory,
  in this checkout, and in every candidate. Any other outcome — a missing
  `sandbox-exec`, a write that got through, a sandbox that would not apply —
  ends the launch as `failed_to_launch` with no child. A passed probe is
  recorded as `write_boundary` in `.runner/runner.json`, next to the `command`
  that carries the profile, and named in `trace.md`.
- **Seatbelt does not nest.** A process that is already confined cannot start
  another `sandbox-exec`, so a reviewer cannot launch a second boundary-held
  child, and a launcher run from inside one refuses at the probe.
- **Setuid programs do not run.** Seatbelt refuses to execute a setuid binary,
  so `ps`, `top`, and `sudo` fail with `Operation not permitted` inside the
  boundary. `pgrep` and `lsof` work and answer the same process questions.
- **What the boundary is.** It stops the reviewer's own process tree from
  writing files. Like the Linux form, which leaves the network and host-process
  visibility unchanged, it is not a jail against a child that deliberately asks
  another host process to write for it.

Read-only review protects the subject, not the reviewer's notebook. Codex maps
the mode to a workspace-write sandbox rooted at the task directory. Claude
disables its nested sandbox, exposes Read/Grep/Glob/Web/Bash/Write/Edit with
non-interactive permission bypass, and relies on an outer bubblewrap namespace
whose host mount is read-only; only the notebook, task index, temporary space,
and Claude-owned runtime storage are rebound writable. The filesystem boundary
does not restrict network access, host-process visibility, or signals. It lets
the reviewer search, write `findings.md`, close its own task, and run tests that
do not write live host state; such tests must redirect their runtime state to
the notebook or `/tmp`. An admitted review prompt
names the reviewer role, subject, author, repository, and required verdict so the
child reviews rather than re-executing the author task.

Restricted runs load only the project settings source, so `CLAUDE.md`, rules, and skills stay discoverable while user and local permission history does not load. They fail before launch if a checked-in `.claude/settings.json` contains hooks, other command-bearing configuration, plugins, non-read permission allow rules, added directories, unsandboxed excluded commands, extra write paths, filesystem disablement, proxy or network allowances, or Unix sockets.

`--model` applies only to the resolved runner, so a Codex model slug can never reach `claude`. A Claude child otherwise uses the account default unless `CLAUDE_CHILD_DEFAULT_MODEL` pins one.

## Commands

Run a standard author. The role owns its write profile — full access, with the
exact repository set verified writable — and the caller names only that set and
may let the parent runner be detected. Use `start --sandbox-mode` instead only
when a child must be deliberately confined:

```bash
.venv/bin/python skills/task-runner/scripts/task_runner.py author \
  tasks/001-example --repo /path/to/target-repo
```

Select a standard Codex author explicitly when needed:

```bash
.venv/bin/python skills/task-runner/scripts/task_runner.py author \
  tasks/001-example --repo /path/to/target-repo --runner codex
```

For one candidate spanning repositories, repeat `--repo /path/to/target-repo`. Standard
Codex and Claude receive each as an additional root; Cursor Agent receives it as
an additional root while retaining task-agent as its primary workspace. Write
modes verify the target with an exclusive random-file create/delete probe
against both worktree and Git metadata before spawn, and the author repeats
that proof from inside its own process before long work. A read-only launch
names its `--repo` targets as sources: nothing is probed and its prompt asks for
no write proof, since a probe there could only fail. The resolved author
profile is recorded in the existing admission ledger, so the reviewer cannot
be pointed at a different result.

Run the already-bound reviewer after the author finishes. No repository or
sandbox argument is accepted: the command reuses the author's exact candidate
set read-only while keeping the task notebook writable and live checks
available.

Only that admitted read-only access profile makes a product or technical review
non-recursive at an installation's pre-start boundary. A caller-controlled
review kind does not exempt a launch that has repository write access; such a
launch is treated as author work and must satisfy the current statement review
and delivery gate.

```bash
.venv/bin/python skills/task-runner/scripts/task_runner.py review tasks/001-example
```

Run a task through the dev-pipeline workflow:

```bash
.venv/bin/python skills/task-runner/scripts/task_runner.py start tasks/001-example \
  --workflow dev-pipeline --repo /path/to/target-repo
```

`--repo` is repeatable everywhere, but the dev-pipeline core drives one owner
workspace, so this workflow resolves the repeatable value to that single path
before it reaches the watcher and the adapter, and names the repositories it was
given when there is more than one. A launch with no `--repo` is still refused.

Name the reviewing family explicitly when the launch should not take the first
independent one installed:

```bash
.venv/bin/python skills/task-runner/scripts/task_runner.py start tasks/001-example \
  --runner claude --reviewer-runner codex
```

If a runner rejects a model as unsupported for the current account, treat that as recoverable runner configuration drift rather than a user-task blocker: use a currently supported model.

Check progress:

```bash
.venv/bin/python skills/task-runner/scripts/task_runner.py status tasks/001-example
.venv/bin/python skills/task-runner/scripts/task_runner.py trace tasks/001-example
```

`status` includes a `progress` block when the child published a usable `progress.json`. See "Live Progress" below for what counts as usable.

Ask the public engine what a task is and where it stands:

```bash
.venv/bin/python skills/task-runner/scripts/task_engine.py state tasks/001-example
.venv/bin/python skills/task-runner/scripts/task_engine.py phases tasks/001-example
.venv/bin/python skills/task-runner/scripts/task_engine.py actuality tasks/001-example
.venv/bin/python skills/task-runner/scripts/task_engine.py admission tasks/001-example --repo /path/to/target-repo
```

`task_engine.py` is the surface for anything downstream — a product layer, a
transport adapter, another installation. It composes the existing owners and
answers in JSON, so a consumer never imports a helper out of `task_runner.py`
and never breaks when one is renamed. `state` returns identity, phase, phase
sequence, contract gate status, completion readiness, actuality, supervision and
any outstanding Git write result in one document.

Restore supervision of a child whose watcher was lost:

```bash
.venv/bin/python skills/task-runner/scripts/task_runner.py reattach tasks/001-example
```

## Coordinator Wake

A coordinator waits for the end of its executors' runs instead of polling them.
`start`, `author` and `review` record the tmux pane they were typed from
(`TMUX`/`TMUX_PANE`, or `TASK_AGENT_WAKE=tmux:<pane>`) with the pane's process id
in `.runner/wake-target.json`; a launch from no pane keeps the target an earlier
launch recorded. When the watcher has written a run's terminal record and is
exiting (an installation entry point may still be sending its own ending notice
from it, and a launch refuses while that watcher lives), it types
one line into that pane — task, role, how the run ended, the summary path
(`report.md`, else `status.json`) — pauses, and submits it with Enter. Each run
is told once; `.runner/wake.jsonl` records `delivered`, `failed` or
`target_gone` (the pane is gone or now belongs to another process). A wake
failure is traced and never changes the run's ending. `task_runner.py
wake-sweep [--hours 72]` is the model-free safety net: it finds every task with
a wake target whose latest run has no live child or watcher under the recorded
kernel identity and was not yet told, and tells it, saying so when the watcher
never reported the end. Installations run it on a timer. Child environments
drop `TMUX`, `TMUX_PANE` and `TASK_AGENT_WAKE`, so a child neither types into
the coordinator's pane nor hands it on.

## Process Supervision

`start` returns as soon as the run is confirmed, and the work continues without it. The caller spawns a watcher in its own session; the watcher spawns the child in another. Neither is in the caller's process group, so closing the terminal that started the run does not end it.

When a watcher for a systemd-scoped run reaches the terminal path, it terminates
all remaining peers in its own cgroup and verifies that only the watcher remains
before accepting completion. It then evaluates the recorded exact admitted
author target set and every task-contained worktree Git registers with those
repositories for task-workspace cleanup. It reads the durable author admissions,
not a final reviewer grant, and never scans directories. Git registration below
the exact task directory proves a worktree's ownership without basename
guessing; an admitted target is only a discovery root and still passes the
existing path and Git-disposability check. The canonical `set-status` transition to
`completed` or `cancelled` retries the same owner when a finished task closes
later after installation, publication, or cancellation. It detects an unfinished
run before acquiring the ownership lock, so a completion subprocess cannot
re-enter a lock held by its supervising parent; the live run still leaves cleanup
to its watcher. A finished run acquires the lock and rechecks the record before
cleanup. Only an admitted target or Git-registered task worktree that is
clean, has no ignored
durable state below `tasks/`, `data/`, or `.state/`, is unoccupied, and whose
HEAD is reachable outside a standalone clone is removed. A Git-registered
worktree below the task directory needs no basename proof; a standalone clone
must be task-named or carry no foreign task-like number and point to another
local repository. An unnumbered canonical checkout stays protected. Several
targets are classified independently, every decision is retained in the
aggregate cleanup record, and the trace names the path and reason for each
retained workspace.
A target with a mountpoint at its root or anywhere below it is
retained before clone or linked-worktree removal starts, so an injected sandbox
bind mount cannot turn a retained refusal into a partially deleted checkout. Remote tracking
refs must refresh successfully before they count as proof; every refusal is
retained with one reason under `scope_cleanup` or
`workspace_cleanup` in `runner.json`, both visible through `status`.
If `git worktree remove` fails, the owner rechecks the checkout path: an intact
path is `retained` with `worktree_remove_failed`, while a checkout Git already
deleted is `removed` with `worktree_registration_remove_failed`, making the
remaining administrative entry explicit instead of falsely claiming the bytes
were retained; an aggregate trace names that path and reason too. Multi-workspace results use `all_task_workspaces_removed`,
`some_task_workspaces_retained`, or `no_task_workspaces`; a failed Git listing is
recorded per target as `worktree_list_failed`.

A recorded pid is not, by itself, a handle on a process: the kernel recycles pids, so a stale pid can name something unrelated. `process_identity(pid)` pins the specific incarnation by hashing the process start-time tick from `/proc/<pid>/stat`. Command text takes no part in it, because a process may rewrite its own argv after launch — the Node-based Codex CLI does. Both identities are recorded in `.runner/runner.json` as `process_identity` and `watcher_process_identity`.

`status` reports `process_alive` together with `process_alive_source`, which says how the verdict was reached: `identity_match` is proof, while a `pid_only_*` source is a weaker guess. `stop` refuses outright on `identity_mismatch` rather than signalling a process group that may no longer be the child's.

**Degradation.** Process identity reads `/proc`, which is Linux-specific. Where it is unavailable, `process_identity()` returns None for every pid; `process_identity_available()` tells that host apart from a dead process, and callers that can tolerate it fall back to pid-only liveness and say so in `process_alive_source`. `reattach` does not tolerate it and fails closed, because its whole job is refusing a child that only looks alive.

`live_run_processes()` does tolerate it, and must. It answers "is anything still running for this task", and the caller acting on that answer is the one refusing a second run and the one refusing an overlapping repository write. Requiring proof on a host without `/proc` — macOS — would report every live run as dead, so precisely the hosts that cannot detect a concurrent run would be the hosts that admit one. Each returned process carries the `evidence` its verdict rests on, and refusal messages name it, so a weaker host is visible rather than silently equivalent.

`reattach` restores a watcher for a child that is still running. It refuses when:

- the recorded pid is alive but its identity no longer matches, which is what a recycled pid looks like;
- a watcher recorded for the task is still live, so a second one would duplicate supervision;
- the run predates identity tracking, or the host cannot produce identities at all.

A recovered watcher is not the child's parent and cannot read an exit code. It observes the identity until it disappears, then reads the terminal state the child was supposed to record. If there is none, it writes terminal `failed` and says so in `trace.md`; a child vanishing is not a completion.

The runner serializes launch ownership and refuses a second live run before it
can overwrite the first run's identities or progress baseline. On hosts where a
systemd manager is reachable, the watcher starts in its own transient scope so
stopping a parent service does not kill the task; the recorded
`supervision_boundary` states whether this stronger boundary was available.

## Live Progress

A long-running child should publish `progress.json` in its task directory:

```json
{
  "schema_version": 1,
  "activity": "Reviewing module 3 of the migration",
  "updated_at": "2026-07-27T14:00:00+00:00",
  "recent_outcome": "Module 2 migrated, 14 call sites updated",
  "completed": 3,
  "total": 8,
  "unit": "modules"
}
```

`schema_version`, `activity`, and `updated_at` are all required. `recent_outcome` is optional. `completed`, `total`, and `unit` are optional **as a group**: publish all three or none, and only when the owner actually knows the bounds. The key is `schema_version`, matching the contract this template's upstream and the `dev-pipeline` owner protocol already use, so the same producer satisfies both.

The reader enforces that contract rather than trusting it. A wrong `schema_version`, a blank `activity`, a missing `updated_at`, or a file that does not parse all make the progress unusable and yield nothing rather than a partial reading. A partial or incoherent count triple is reported as `counts_rejected` instead of being shown as half a measurement, and a boolean is never accepted as a count. This is deliberate: an inferred or fake total is worse than no total, because it reads as a real estimate.

Startup and bookkeeping are not progress. "Preparing the task directory" tells a watching human nothing about the work.

## Dev-Pipeline Workflow

`--workflow dev-pipeline` hands a task to the standalone `dev-pipeline` CLI, which drives an evidence-gated owner session in a target repository:

```bash
.venv/bin/python skills/task-runner/scripts/task_runner.py start tasks/001-example \
  --workflow dev-pipeline --repo /path/to/target-repo
```

It supports `--runner codex` and `--runner claude`, because those are the owner runtimes the dev-pipeline core drives. `--operation start|resume|retry` chooses the lifecycle operation; a retry needs a new `--state-dir` and the previous one, so the earlier attempt stays immutable.

An installation supplies both `--assurance-config` and `--review-packet` to the
normal `start` entrypoint. The runner preserves the two paths across the detached
watcher boundary and the adapter forwards them to the same public
`dev-pipeline owner` process. The installation chooses the assurance strategy and
reviewer; task-agent does not invent either, but it does check that the reviewer
chosen is the family review admission bound to the launch. Dev-pipeline's
unassured path remains for a launch that review admission does not classify as
material; a material launch without assurance is refused before the author
starts, because nothing would ever ask its bound reviewer for a review.

For a supported `task_runner.py stop`, the runner first asks the public core to
bind `handoff request-stop` to the exact active review/rework lock. Only after
that durable write succeeds does it signal the process group. Ordinary resume
then reopens the same phase; an unknown disappearance remains fail-closed.

This workflow depends on the separate public `rdudov/dev-pipeline` project. The
tested commit is pinned in both requirements files, so the documented virtualenv
install provides the CLI. An editable local checkout can replace it during core
development. The runner resolves `.venv/bin/dev-pipeline` first and then `PATH`;
`TASK_AGENT_DEV_PIPELINE_BIN` or `--dev-pipeline-bin` selects an explicit
executable, and an unresolved CLI fails before launch.
Start, direct adapter invocation, and `review-candidate` all use this resolver.

`skills/task-runner/scripts/dev_pipeline_adapter.py` owns the integration. It writes `dev-pipeline/owner-instruction.md` from `task.md`, invokes the public `dev-pipeline owner` command, validates every neutral lifecycle event the core emits, and projects it into the task's own artifacts. Task-local state lives under `dev-pipeline/`: the core's lifecycle state in `core/`, the recorded event stream in `projected-events.jsonl`, and the two cursors that make recording and projecting separately restartable.

Ordering is enforced, not assumed. An event for another task, from a run the adapter is not following, or with a gap in its sequence is refused rather than absorbed; a repeat is ignored. A new attempt, or a new run inside the current attempt, is the one case that legitimately resets the cursor.

Projection is per-artifact:

- `status.json` gets the task state and current step, plus the attempt, run, and last event identity under `dev_pipeline`.
- `trace.md` gets one line per event, each carrying its event id as a marker so a replay cannot duplicate it.
- `progress.json` gets a concrete activity, and a `recent_outcome` only for events that report an actual outcome — startup bookkeeping never becomes one. The adapter never publishes `completed`/`total`/`unit`, because the lifecycle vocabulary carries no bounds and an invented total reads as a measurement. Anything the owner agent publishes itself wins: the adapter marks its own writes with `source: dev-pipeline-adapter` and leaves owner-authored progress untouched.

A clean subprocess exit is not a completion. Both profiles consume one durable
completion decision: task YAML frontmatter is `completed`, `plan.md` has no
unfinished markers, every required evidence gate's latest section records a
passing result, any required reviewer verdict is unambiguous, the independent
review the launch was admitted with has approved the work as it now stands,
enforced policy families have an approved digest-bound review, and the Git work
the task holds is saved and published. A refused completion is
`blocked`; when the owner last published an incomplete bound, the record says
only that the run ended after that published lower bound and does not invent a
stopping point.

When admitted review remains outstanding, the completion owner also persists
`phase_transition` with the next `review` or `rework` role and its bound runner.
When a child claims `completed` and an engine-owned bookkeeping gate refuses
closure, that structured gate result is the declaration; task status, plan,
review-verdict records, policy-family review, and bound-review bookkeeping are
engine-owned. Required live evidence carries its contract `owner`: evidence
owned by author, reviewer, executor, engine, or pipeline may hand off, while an
absent or other owner fails safe as user/external. Live-only scenarios and
installation application policy also remain user/external stops. This ownership
is carried with the gate result and is never inferred from its human wording. For an
author child that records `blocked`, a transition happens only when the child
also declares `phase_handoff: {"kind": "bound_independent_review"}` in its
existing `status.json` and the review and phase ledgers confirm that the bound
reviewer is next. The declaration is reserved for a safe handoff after the
author's work; it must not be written when user action, a credential, live
evidence only the user or an external environment can supply, or another
user-owned blocker remains. Executor- or pipeline-owned evidence does not
prevent a handoff. A recorded reviewer `rework`
verdict is its own declaration and is likewise confirmed by the ledgers. An
engine-owned refusal can carry either `review` or `rework`, so an earlier
bookkeeping gate does not hide the next role. The decision never comes from a
bound admission alone or equality with human wording. It records
`automatic: false`: the ordinary standard phases remain bounded, so an
installation may name the next engineering owner but must not claim the next
process already started. An undeclared or unconfirmed child blocker, a runtime
failure, or another user-owned refusal receives no such transition marker.
Its requested action tells the reader to resolve the displayed reason through
the existing task path; it never instructs them to force `completed` around an
outstanding bound review.

An approval does not close the number by itself. When the bound review has
approved the work as it now stands and an engine-owned gate still refuses, the
completion-gate refusal carries `phase_transition` with `next_phase:
finalization`, `owner_role: author` and the runner the binding names, again with
`automatic: false`. Without it the message got worse exactly when the work got
better: the same unfinished plan step named the author on an unapproved round and
became a bare stop on an approved one. A number with no bound author names
nobody, and a user- or external-owned refusal after an approval stays a real
stop with its own reason.

The reason such a refusal displays is the one that actually ended the close, not
the state the closing step was on its way to writing. An approved finalization
evaluates the gate with the terminal frontmatter deferred, writes the canonical
metadata and re-verifies; when any of those three steps refuses, that refusal is
what the person is told. Re-deriving it afterwards reported `task.md frontmatter
status is 'blocked'` — true about the file, and a description of the engine's own
unfinished bookkeeping rather than of anything the person could act on.

The completion-gate producer is workflow-independent because both standard and
dev-pipeline finalizers consume the same durable completion predicate; the
child-authored `blocked` declaration above remains standard-only because
dev-pipeline projects its own lifecycle events.

When that decision accepts a task that changed a Git repository, write admission
appends a `completion_accepted` receipt naming the write-scope run IDs covered by
that completion. `tasks_index.py set-status ... completed` appends the same
receipt (source `task_closed`) when it closes a task whose bound reviewer
approved and no author work followed. A later writer's admission reads those
same two facts for a task closed before its receipt existed; it never re-derives
completion from the task's working tree, which the finish check has required to
be removed by then. Only a number that bound no reviewer is still asked of the
completion owner. A later task advancing the same repository does not
retroactively stale those accepted scopes; later rework under the original task
creates new scope IDs and therefore new obligations. Pre-receipt ledgers,
including a terminal abandoned scope, are backfilled only when task metadata,
runtime status, phase, and the matching controller attempt all durably say
`completed`. A review requirement added after an ungated terminal attempt also
requires that attempt's independent approval, and enforced policy families
are revalidated by the shared completion owner against the stored Git objects,
full context packet, native reviewer diagnostics, and decision envelope.
Terminal markers or a bare `approved` field alone never manufacture acceptance.
Historical acceptance records the validated candidate head and covers only scope
results at or before that head; a later same-task scope remains outstanding.
The historical check does not require reconstructing a new subject from the
successor worktree or its now-current dependency checkout.

The bounded reviewer decides only the two prose policy families against the
exact candidate. Required live evidence remains a separate completion gate: a
pre-terminal policy review must not require a future delivery/completion receipt
or turn that honest pending state into a policy-family refusal.
Its generated question requires both a digest-bound observation for every
repository candidate and, when delivered source files are bound as artifacts,
an observation naming at least one exact absolute or repository-relative source
path. A repository-level summary alone does not satisfy the completion validator.

Create the bounded policy review over the final committed candidate with:

```bash
.venv/bin/python skills/task-runner/scripts/task_runner.py review-candidate \
  tasks/001-example --repo /path/to/target-repo
```

## Task Phases

One user goal keeps one task number. Review is a phase of that task, and so is
the rework a review asks for — neither gets a number of its own, and neither
appears from outside as unrelated work.

The phase vocabulary is this project's: `planned`, `implementation`, `review`,
`rework`, `live_acceptance`, `blocked`, `completed`, `failed`. `dev-pipeline`
owns the neutral lifecycle events and validates them; `task_phases.py` decides
what they mean for a task. Both profiles produce the same vocabulary — a
`dev-pipeline` run from its events, a `standard` run from what the run was asked
to do and what the task has already been through — so an observer reads one
thing regardless of how the work was executed.

`phases.json` in the task directory is the durable record: the current phase and
an append-only history, each entry naming what caused the transition. Re-entering
the phase a task is already in appends nothing; entering a phase it held before
does, which is why `implementation → review → rework → review → completed` reads
as five entries under one number.

Two mappings are worth stating because the obvious reading of each is wrong:

- A checkpoint during rework stays `rework`. The core emits the same event
  before and after a review, and reading it as `implementation` both times would
  erase the rework phase at the moment it is happening.
- `review_waiting` and `review_refused` are `blocked`, not `rework`. The review
  could not be obtained or cannot be trusted, so the work stops for a human.
  Sending it back around the loop would let it close having never been reviewed.

An unknown event kind moves nothing. A newer core may emit a kind this project
has not heard of, and leaving the task in the phase it is demonstrably still in
beats inventing one.

## Review Admission

A material launch that nobody independent can check is refused before the author
starts.

**Installation review pairing.** `--review-pairing FILE` on `start`/`author`
replaces a directly named `--assurance-config` (passing both is refused). The
file (`review_pairing.py`) names executables per provider, optionally a
`review_model`, and per author provider a `preferred_reviewer` of the other
provider and an optional `fallback: isolated_same_provider`. Before the author
starts, a real one-word launch of the preferred provider decides: it answered
→ a `cross_provider` assurance document; it did not and a fallback is allowed →
`isolated_same_provider` on the author's provider, reason recorded. The
document is then validated and bound like any configured one. The selection,
with its probe, is stored as `review_pairing` in the author admission. `review`
probes again: a preferred provider that came back reviews, one that went away is
replaced by the fallback; the review admission accepts the same provider only
read-only and only after its own failed probe, and the review round carries
`review_selection` (who reviewed and why). Acceptance takes an approval by the
preferred family or by a recorded fallback round. `review` without `--model`
uses the selected provider's `review_model`. No file, no change. `review_admission.py` decides that at launch time, and the decision is
recorded in `.runner/review-admission.json`, `status.json`, and `trace.md`
whatever the outcome.

Two things are decided, both from observable inputs:

**Does this launch need a review?** From what the launcher itself can see: a
write grant on a target repository, a sandbox mode that is not `read-only`, a
non-standard workflow that delivers a candidate, a gated task contract, declared
review gates, a registered `deliverables/manifest.json`. Anything observed puts
the launch in `material`, and an undeclared launch is `material` too — silence is
not an exception.

**The narrow read-only exception** is a structured declaration in
`task_contract.json`, never an adjective in prose:

```json
{"review_policy": {"work_class": "read_only_lookup",
                   "justification": "one-off lookup, no state change"}}
```

The declaration only holds while nothing contradicts it. Declare
`read_only_lookup` and then grant write access, and the launch is material with
`classified_by: declared_read_only_lookup_contradicted_by_observation`. Calling
work trivial in `task.md` classifies nothing at all.

**Which assurance strategy is bound?** `--assurance-config` is the existing
public `dev-pipeline` installation contract and is read before reviewer
resolution under either workflow. `cross_provider` binds the configured other
provider; `isolated_same_provider` binds the configured author provider but only
through the review command's fresh read-only session; `live_acceptance_only`
binds its named live scenarios and records that no model verdict exists; the
author's prompt then names those scenarios and tells it to finish without a
reviewer handoff, and standard completion accepts those scenarios in place of a
contract's `require_review_verdict` line. The
public contract is provider-neutral, but Task Agent's admission policy still
refuses Cursor as a reviewer under every strategy.
An unavailable configured provider refuses without fallback.

With no assurance configuration, behavior is unchanged: Codex work is reviewed
by Claude and Claude work by Codex when that CLI is installed; Cursor remains an
author compatibility runtime and never a reviewer. `--reviewer-runner`,
or `review_policy.reviewer_runner`, can name Codex or Claude explicitly. A host
with no independent default family refuses before author start.

The admission record always names `assurance_strategy` and its source. This is
not cosmetic: consumers must be able to distinguish cross-provider review,
same-provider session isolation, and live acceptance without interpreting a
generic `approved` flag as a stronger guarantee.

The refusal exits non-zero with its reason in its own words, and leaves the task
`blocked` with the same message in `status.json` and `trace.md`. It is also
delivered to whoever asked for the launch, as a `pipeline_stopped` notification
carrying what happened, what to do about it, and the workflow that was refused —
an installation routing or auditing by workflow cannot read that out of the
message text. Task state is something a caller has to go and look at, and a gate
whose whole value is being heard before any author work cannot rely on that. The delivery outcome is recorded next to the
decision as `review_admission.notification`, and a transport that is absent or
broken leaves the refusal exactly as it is — nothing can turn it back into a
launch. It happens before the child is spawned, before the launch's application
policy is prepared, and before Git write admission — the point of it is that no
author work is spent.

**Only a launch that started an author binds anything.** The admission says which
family authored this number's work, so it is decided early and committed late:
`admit_launch` decides and refuses, and `commit_admission` — called where the
watcher is spawned, after the application launch policy, the workflow command and
the prompt — is the single act that makes this launch the number's author.
Refusals that arrive after it, from the watcher that could not be spawned or the
watcher that refused before its child, append an `annulled_admission` entry and
restore the previous record: the ledger is append-only, so a withdrawal is a fact
added rather than history edited, and `bound_author_admission` skips what was
withdrawn.

**The withdrawal outlives the process that committed.** The commitment is written
to `.runner/review-admission-commitment.json` with the launch token, not kept in
the launching process, because the failures that end such a launch are routinely
reached without it: the detached watcher is supervised independently and can
refuse before its child long after the parent is gone, and a parent killed
between committing and spawning leaves no process at all. So the parent's
`abort_start` and the watcher's `report_launch_failure` both withdraw — whichever
gets there, once, for its own launch token, and before the pending launch claim
is released, since releasing it is what makes the task startable again.
`confirm_admission`, called by the process that spawns the child, is what ends
the commitment; until then `bound_author_admission` does not read the binding it
made, so a launch nobody is left to withdraw still binds nothing. After it, the
binding is final: the author may already be writing, and a late refusal must not
hand that work back to the pair the number had before it.

`--dry-run` never reaches that commit, and is additionally evaluated and refused
exactly like a real start — that report is what preparing a launch is for —
without writing its refusal or allocating a number for a review outage it merely
predicted.

**A dry run writes nothing into the task directory.** It resolves the runner,
the access grant, the contract this launch would work from, the admission and
the child prompt, prints the prepared metadata and that decision on stdout, and
leaves the task exactly as the last real run left it: its `.runner/prompt.txt`
and `.runner/runner.json`, its `trace.md`, its `status.json`, its
`task_contract.json`. It also takes no ownership lock and sends no stop message,
because both are acts of a run. The refusals are unchanged — an unusable task
tree, an unbindable reviewer, a contract that already declares a different
review verdict, an unwritable `--repo`, a live run — because each comes from the
resolution rather than from having written something first, and a refused dry
run reports through its own exit code and message. A dry run is a question about
a launch, so asking it about a closed or foreign task has to cost that task
nothing: asking it about task 1212 once replaced the stored prompt and runner
metadata of that task's real fourth review round and moved its card from
`completed` back to `ready`.

The registered application is the other half of that same launch, and it is
consulted before the dry run returns, so silence in the engine alone is not the
guarantee. `LaunchRequestV1.committing` and `StandardSessionRequestV1.committing`
carry the launcher's own answer across the boundary: false when the caller only
asked what this launch would decide. The engine cannot police what an
installation writes and does not try — only the application knows which of its
facts are durable — but an application that keeps per-task state is expected to
decide normally and record nothing when `committing` is false. Companion's
adapter wrote a policy record into the `.runner/` of every task a dry run was
ever pointed at, and moved that task's remembered address, because nothing told
it otherwise.

An installation front end that prepares this launch's assurance itself may hand
the document to the launcher — `main(prepared_assurance=...)` — instead of
pointing at a file for it to read back. Without that, the only way to tell the
launcher which assurance a launch would use is to write `--assurance-config`
into the task first, and a material dev-pipeline launch carrying no assurance is
refused, so the write could not simply be dropped: Companion's entrypoint
rewrote the assurance config and review packet of every gated task a dry run was
pointed at. The handed document is the same one the file holds and takes
precedence over it; a real launch still writes the file, because the
dev-pipeline core reads that path from its own command line.

Every one of those paths used to leave a launch that wrote no line of work
recorded as the latest author, which is enough to lock the bound reviewer out of
its own number as "the author's own family" and admit the family that wrote the
work in its place. The sibling Git write admission has always worked this way: a
dry run opens no write scope, and an abandoned claim is resolved by measurement
rather than by trusting the claimant to still be alive.

**The binding is carried into the run, not just recorded.** A named reviewer
that nothing consults is a note in a file, so the same decision governs both
places where the work could still get out unreviewed:

- a `dev-pipeline` launch is reviewed by the core, using the assurance the
  installation supplies. The launcher checks that this is the same strategy and
  provider binding it just admitted. A model-review strategy naming another
  provider, or a material dev-pipeline launch carrying no assurance at all, is
  refused with `assurance_binding` on the decision saying why. Explicit
  `live_acceptance_only` legitimately names no reviewer and remains gated by its
  scenario evidence. There is no unassured path for material dev-pipeline work.
- a launch asked for a verdict (`--require-review-verdict`) *is* the review. It
  is admitted as `work_class: review`, and it has to be the provider this number
  was promised. The author's family is refused under `cross_provider`, but is
  exactly the required provider under explicit `isolated_same_provider`, and a
  same-provider launch is refused unless its observed sandbox mode is explicitly
  read-only and its grant allows no write. In both admitted
  cases this command creates the separate read-only session. A third provider is
  refused. `live_acceptance_only` refuses a model-review launch rather than
  depicting a verdict. A review whose subject is another task number has no
  binding here to contradict and is left to whoever owns that pairing.

**Acceptance is bound to it too.** `independent_review_status` answers, from this
number's own append-only ledgers, whether the work as it now stands carries the
assurance it was admitted with. Model-review strategies require the latest round
from the exact bound provider to approve, with no author phase entered since;
same-family approval counts only for explicit session isolation. Live-only
assurance requires no round, refuses if one is fabricated, and standard
completion checks every configured scenario against the append-only
`verification.md` results. The shared completion decision refuses otherwise and
names the exact missing condition. A material standard model-reviewed launch
therefore ends `blocked`, waiting for a review phase of the same number:

```bash
.venv/bin/python skills/task-runner/scripts/task_runner.py review tasks/001-example
```

When product acceptance is required in addition to technical review, use the
same bound reviewer and lifecycle rather than another controller:

```bash
.venv/bin/python skills/task-runner/scripts/task_runner.py product-review \
  tasks/001-example --packet tasks/001-example/product-review-packet.md
```

Before an author starts, an installation may use the statement-only variant:

```bash
.venv/bin/python skills/task-runner/scripts/task_runner.py statement-review \
  tasks/001-example --packet tasks/001-example/statement-packet.json \
  --author-runner codex
```

The caller derives `--author-runner` from the product owner's recorded identity
of the person or model that authored the statement; the engine uses it to select
the other family. This is an admitted lifecycle consistency claim, not
cryptographic proof that the caller named the author honestly.

This is a non-recursive review phase of the same task number. It selects the
other model family, grants no repository candidate, reads the task-local packet
before the derived statement, and writes a digest-bound statement result plus
one complete registered `deliverables/statement-review.html` document. The
completeness check compares authored words rather than column-zero Markdown
ordered-list markers; indented numerics, every rendered list item, and all
other authored text are still required. The contract digest binds
canonical JSON content rather than formatting. The statement digest binds only
the authored Markdown body: lifecycle-owned YAML fields such as `status` and
`status_detail` and the chronological `## Status` journal cannot invalidate it,
while a change to the remaining body does. The result repeats the
concise Russian conclusion for the mail body. It does not inspect code, issue
a technical verdict, or register a technical review round. An installation may
use that result as a pre-launch boundary; the public engine does not send mail
or enable installation policy itself.

Both product-review results name the exact admitted review launch that produced
them. Each admission records its review kind, and validation requires that
admission to remain the latest admitted review of the same product stage before
resolving reviewer and author families from the task-local admission ledger.
Later author and technical-review runs do not consume an unchanged statement
verdict; a newer same-stage review supersedes it. Completion therefore has a
reachable order: completion review, mandatory mail receipt, then terminal
re-evaluation. An unrelated technical review or a superseded same-stage review
cannot authorize a new result; identities asserted only inside the result are
never evidence of independence. Because the ledger and result live in the
executor-writable task directory, this is an ordinary lifecycle consistency
binding rather than a tamper-proof security boundary against fabrication of
both files.
Completion additionally binds the full Git-visible candidate:
HEAD, staged index, tracked worktree bytes, and every non-ignored untracked path
and byte digest. A post-review edit in any of those classes invalidates the
result before terminal completion.
At either product stage, an authenticated receipt, approval, or authorization
without an objection remains in `user-verbatim.json` but does not by itself
invalidate the delivered verdict. The mail owner must bind that classification
to the exact reply text and record the canonical verbatim digest immediately
before and after each append. The gate accepts only an unbroken append chain
from the reviewed digest to the current file, so editing an earlier message
fails closed; a caller-provided label alone is not an approval. A substantive message still makes a
completion verdict stale and must be reviewed against the exact candidate.

The HTML renders the full authored statement once as readable content. The shared
result validator compares normalized visible words with the same semantic body
as the statement digest, excluding lifecycle frontmatter and the chronological
`## Status` journal, so a shortened attachment is refused without forcing a
second raw Markdown dump. A statement-review child first passes through the installation's ordinary
standard-run hook for quota handling, then records the nonterminal run outcome
`statement_review_finished`; its prompt explicitly leaves task completion to the
lifecycle owner instead of asking the reviewer to write `completed` or `blocked`.
It never writes a completed task phase or message.
The ordinary watcher records that same distinct run outcome; a replacement
watcher classifies the run from its recorded `review_kind`, not from a generic
state the child may have left, and after validating the result records
`recovered_statement_review_finished` instead of turning it into a failed run.
The separate statement result and Gmail receipt release the author. Both review
commands refuse missing or malformed `user-verbatim.json` input by name before
launch.

Both statement and completion product review require the task-local
`user-verbatim.json`. Its digest is canonical JSON, so formatting-only rewrites
do not invalidate a verdict. Read it before the derived packet and cover every source
message from both `messages` and `excluded_messages` in the structured
`requirement_comparison`. A consciously excluded message remains visible with
exact identity, text and a required reason; its comparison row is
`out_of_scope`. An included receipt or question that adds no requirement stays
visible as `not_a_requirement` with a reason. The completion HTML and JSON map
each verbatim requirement or disposition to the observed result; matching only
the derived task statement is not a verdict. A later user message invalidates a
completion result by changing the bound digest.

The task-local packet is input, not a ledger. It carries the complete user
contract, exact candidate identity, inputs, black-box happy and false-positive
commands, a source manifest for later pull-based explanation, and explicit
case exclusions. The fresh read-only reviewer first writes the four-line product
framing and runs both black-box paths without implementation evidence. It fixes
a separate `Product verdict:` in `deliverables/product-review.html` before
pulling technical context, then writes the ordinary technical `Verdict:` to
`findings.md`. The decisions are both visible and neither satisfies the other.
If the scenarios do not fit the fresh session, the product verdict is `not
established`; it is not continued from compacted or resumed context. Domain
examples belong only in packets, never in this canonical instruction.
Record the packet's normalized task-relative path in the result. Packets may
live in a task-local subdirectory such as `reviews/`; launch and validation
resolve that same path, while traversal outside the task is refused.

A standard review's decision reaches the ledger from the one canonical `Verdict:`
line its contract already requires. When a new admitted review starts, the
runner removes prior canonical verdict lines from `findings.md` while retaining
the surrounding findings; historical decisions already live in
`reviews/rounds.jsonl`. A launch that creates no reviewer restores the prior
line. After installation-specific pause handling, a clean reviewer exit records
the round before completion is evaluated. An approval that passes every other
gate closes task frontmatter through `tasks_index.py` and leaves `status.json`
completed. A
refused, failed, blocked, or paused run reconciles frontmatter to `blocked`, so
an observer that reads the canonical metadata cannot mistake unfinished work for
finished work.
Both standard publications and dev-pipeline decision artifacts retain actual
finding identities; a verdict alone cannot authorize rework.

There is no cap on rework rounds. Review and rework are phases of one task
number, and the runner has nothing that counts down: `rework_rounds` is recorded
as `unlimited` for exactly that reason. A validated rework refuses acceptance
and authorizes a correction. Waiting for user input and unchanged work without
new observable grounds stop automatic cycling; neither is a numeric budget. A technical
limit inside one provider attempt may end a *process*; continuing the same goal
after it needs no user permission. For the same reason the pinned dev-pipeline
revision is one with no review-round limit of its own — a dependency that stops
at a count and asks the user whether to continue would reintroduce the budget
this project does not have.

What the round ledger at `reviews/rounds.jsonl` is for is quality, not budget.
Each reviewer decision the dev-pipeline adapter projects is appended with the
finding identities it carried. When a finding this task already demonstrated
comes back, the projection adds an execution-quality warning to `status.json`,
`progress.json`, and `trace.md` — and changes nothing else. Rework continues. A
finding appearing for the first time, including the deeper one a fix exposes, is
normal iteration and warns about nothing.

A defect in the review infrastructure itself gets a task number of its own, and
the runner files it rather than leaving the rule to prose. When a launch is
refused because no reviewer is installed, and when a `review_waiting` or
`review_refused` event says a review could not be obtained, a task is allocated
through `skills/task-creator` — which owns task identity, so the launcher asks
for a number instead of becoming a second allocator — and the entry appended to
`reviews/infrastructure-obligations.jsonl` names the filed task, the defect, and
the fact that this task's subject and work are unchanged. `status.json` and
`trace.md` say where the defect went.

Repeats of one outage reuse the number already filed for it, keyed on the
defect, so retrying a launch against a host that is still missing a reviewer does
not fill the index with copies of one problem. When there is no workspace
`tasks/` root to file into, the entry says the defect is `unfiled` and why —
never that it was filed.

The work under review is not rewritten to accommodate the outage, and the outage
never licenses a weaker assurance level: the task keeps its scope and waits for
the configured provider or evidence. Naming the author's family without an
explicit `isolated_same_provider` installation strategy remains an incoherent
launch and is simply refused.

## Git Write Admission

Two write-mode runs in one repository do not produce two reviewable candidates;
they produce one working tree nobody can attribute. Before a write-mode child is
spawned, `write_admission.py` takes every lock for the exact repeated `--repo`
set in deterministic Git-common-directory order, durably settles provable
abandoned no-ops, rechecks every blocker, and appends all opening claims or none
before releasing those locks. Scope identity is `run_id + repository`. It records what the run actually
did in an append-only ledger at `.runner/write-admission.jsonl`.

A launch is refused when:

- another task holds an open scope in the same repository and is live or cannot
  be proven absent (`live_overlapping_write`);
- another task changed the repository and its own completion gates have not
  closed, and that task has not been cancelled (`unreviewed_overlapping_write`);
- this task has an older scope whose claimant may still be live or whose
  repository can no longer be measured (`unresolved_own_write_scope`).

A task's *own* unreviewed change never locks it out: repairing that change is
what the rework phase is, and it happens under the same number.

A cancelled task holds nothing. Completion is one terminal answer to an
outstanding change and withdrawal is the other: a task whose canonical status is
`cancelled` will never be asked for its gates again, so an obligation left in its
name would close the repository to every later task forever. Cancelling a task
the ordinary way — `tasks_index.py set-status <task> cancelled` — is therefore
the supported way to release its write scopes, and no separate command or manual
ledger edit exists. The release is not silent: the owning task's ledger gets its
own `scope_released` record naming the reason `owning_task_cancelled`, the
released run IDs, and the state digest each one left behind, so a later reader
can still find that change and see that nobody reviewed it. Withdrawal is an
answer about the task, not about one repository, so it releases every obligation
that task still held wherever it held it — the same breadth a completion receipt
already has. One run writes every repository of an exact set under a single run
ID, so an obligation is identified by its run *and* its repository: a divergent
abandoned run across two repositories is recorded as two released obligations,
each with the state digest measured in that repository, as each one is reached.
Nothing earlier is rewritten, and re-evaluating the same released obligation
appends nothing new. Liveness is
still checked first, so a cancelled task whose writer is live or cannot be proven
absent keeps the repository until `stop` settles it. The status is read live
through the canonical metadata owner: a task moved back out of `cancelled` owes
its review again.

The ledger shape matters, because a single mutable result field had two failures
that independent review reproduced. A read-only or dry run wrote its own
"changed nothing" over an outstanding "changed something", and the obligation to
review that earlier change vanished. And a run that opened a scope and never
closed it became an indeterminate result that blocked every task in the
repository. Here a dry or read-only run opens no scope and appends no result of
its own, so it has nothing to overwrite; a dry run replaces no current-run
metadata either, so it has nothing to preserve ahead of it. An
abandoned scope is durably closed as a no-op
only while the repository still matches its opening fingerprint. A foreign
claimant with unknown liveness refuses another writer without being settled as
dead. If that exact run's own `runner.json` records its matching
`write_scope_run_id` and a terminal outcome, the next real `start`
transfers that evidence into the append-only admission ledger before replacing
current-run metadata. The scope therefore remains settleable across PID namespaces for its
owner or a successor; a terminal record for any other run does not count. A
dead scope with a divergent fingerprint is a recomputed obligation for other
tasks, cleared by a revert or the owner's completed gates; the owner may
continue rework under its existing number while the old ambiguity remains
recomputed rather than durably attributed. An unmeasurable repository still
refuses the owner. If the
original writer later delivers its real close, that record supersedes an
observer's earlier synthetic settlement. Repository state binds
HEAD, tracked worktree bytes, staged bytes, and non-ignored untracked
path/type/content identity. Ignored runtime files are outside that publishable
state.

Host observers consume the same liveness owner through the public
`process_identity`, `process_is_live`, and `runner_pid_namespace_state` API.
The namespace state distinguishes local visibility, a visible foreign
namespace, a provably absent recorded namespace, and a foreign namespace whose
absence cannot be proved. Installation adapters may preserve that vocabulary
but must not reimplement its `/proc` and host-supervision decision.

A launch failure before the child exists is terminal launcher state. It removes
`launch_pending` when it records `failed_to_launch`, so a retry is not refused by
the dead launch's ownership token.

A scope measures the repository, not the child. It records the tracked state
before the run and after it, so anything that changed the repository in between
is attributed to the run — including a human editing the same tree. That is
sound under the discipline admission enforces, where only one writer holds a
repository at a time, and it is the reason the record says *the repository
changed* rather than *this child changed it*.

Whether an outstanding change has been reviewed is not decided here. This module
reports it and the completion owner decides. Pairing policy — who may review
whose work — belongs to the installation that defines it.

### Saved And Published

Reviewed work that never left the disk it was written on is found by walking
every repository on the host, one by one, by a person who happened to think of
it. `git_publication.py` asks the question once instead, at the moment a task
tries to close, and `completion_ready` refuses the close on the answer.

The repositories it asks about are the ones the task already names: every
repository its own author admissions granted for writing, plus every Git
worktree registered below its task directory — the same set the workspace cleanup owner discovers,
before cleanup narrows it to what may be deleted. Nothing is scanned, no
registry of repositories is kept, and a granted directory that is not a Git
repository is not one of them. A set that could not be computed is not an empty
set: if that owner cannot list a repository's worktrees, or a path carries a
`.git` this Git cannot read, the unknown itself is the refusal.

Two questions are asked, because they fail in different places. Every working
tree is asked what it holds that no commit does, since uncommitted bytes exist in
exactly one directory and a task's own worktree hides them from the checkout it
was added from. Every distinct history is asked what its local refs hold that
its remotes do not. A checkout of its own answers for every branch of its Git
directory, once for all worktrees added from it. A linked worktree held without
that checkout answers only for what it has checked out: the Git directory it
shares also holds a common base, other tasks' branches and their next rounds,
which are not this task's work to publish. The reasons are:

- a dirty working tree, naming up to eight uncommitted paths and how many more
  there are — untracked non-ignored files included, because bytes in no Git
  object are the plainest case of work living in one copy;
- commits no remote off this machine has, naming every local branch the
  checkout answers for (and the detached HEAD) that holds them with its count,
  not only the checked-out one: a branch nobody has looked at since committing to
  it is the case this gate exists for;
- no remote at all, so nothing committed there can leave this disk;
- no remote except a directory on this machine, named with the directory it is:
  a push into the clone next door copies the work from one place on the disk to
  another, and the disk still loses both;
- a remote that could not answer, which leaves the question open rather than
  answered.

Which remotes are asked is itself part of the question. Git reaches a plain path,
and the `file://` spelling of one, by opening it here, so a remote whose
`git ls-remote --get-url` answer is a directory on this machine cannot be
evidence that anything left the disk — seven of the twenty-five checkouts on the
host this was written for have exactly one such remote. Those are named and not
asked; a repository left with none but them is refused like one with no remote at
all, and a repository that also has a real remote is judged by that one.

`refs/remotes/*` is deliberately not the evidence either. It is an ordinary local
ref namespace that `git update-ref` writes without a byte leaving the disk, so
each remaining remote is asked directly with `git ls-remote` and the commits it
reports are what count as published. That is a network call: `TASK_AGENT_REMOTE_QUERY_TIMEOUT_SECONDS`
bounds it, defaulting to 30, and a remote that errors or times out is refused by
name rather than assumed good. A commit the remote reports but this repository
does not have is left out of the comparison, which can only make the answer more
cautious; when that happens under a refusal, the refusal says so and says to
fetch.

Asking the remote settles which commits it holds; whether a local branch is
already inside one of them is still a walk over parents here, and Git lets two
local files rewrite that walk. A `refs/replace/*` ref and the graft file each
make a genuine remote tip look like it descends from work that was never sent,
again without a byte leaving the disk, so every command this gate runs has
`GIT_NO_REPLACE_OBJECTS=1` and an empty `GIT_GRAFT_FILE`. What the gate then
states is exactly this and no more: some remote that is not a directory on this
machine reported these commits. Whether that remote's own storage is one disk, a
building away, or a service is beyond what a local check can see, and the gate
does not claim it.

An unborn HEAD above a clean tree holds nothing back and is not refused.

A repository the task could only read is not asked about. Whatever such a
repository holds unpublished belongs to whoever wrote it, and refusing the
reading task for it sent a read-only audit (product task 2007) to write a
deferral for two repositories it never touched. Write access is read from the
records that already state it: the write-scope ledger, the `grants_write` of the
author admissions, and the current run's grant. A task older than all three is
judged as before, on every granted repository.

The refusal is engine-owned, which is what lets an approved review still name
the author as the owner of what is left. Clearing it is the ordinary thing:
push. The only other way past it is the task's own `publication.json`, naming
the repository, why it stays here, and who will send it:

```json
{
  "schema_version": 1,
  "deferred": [
    {
      "repository": "/absolute/path/to/repository",
      "reason": "the remote is unreachable from this host",
      "owner": "product owner"
    }
  ]
}
```

All three fields are required and non-empty. A record that does not parse, or an
entry missing one of them, defers nothing and is named in the refusal itself:
a file nobody can read is not a decision anybody made. That record is the
accountable exception the rule needs, not a formality — the choice to leave work
unsent stays with the person or role who makes it, and nothing here pushes on
their behalf either.

An entry may add `"branch": "<name>"`. Then only that branch is held back; the
working tree and every other branch of the repository are still judged. One held
change kept on its own branch therefore no longer holds back the rest of the
repository's work, which is how 28 finished commits once waited for one
unaccepted change.

### The Finish Check

Reviewed is not finished. `task_finish.py` asks whether the work is finished in
fact, and both `completion_ready` (as the `finish_check` gate, which includes the
publication question above) and `tasks_index.py set-status ... completed` ask
it. Because that command is the one way any session closes a task, the rule holds
for a launched child, a product session, a direct session and a session on
another machine alike; `task_engine.py finish TASK` asks it on demand and exits 1
while anything is unfinished. The answer has two lists: problems, which refuse
the close and are handed back as the list of what is not done, and waits, which
are what the task carries on purpose and are never a reason to refuse.

1. Delivered: the registered deliverables pass `deliverables.py`. Only files
   registered in the task are asked about. Whether a letter or message reached
   the person is not asked: a task need not send anything, and whether the
   person had to receive something and did is judged from the task's own
   conditions by its reviewer and by whoever closes it, not by a receipt rule.
2. Released: the Git work is saved and published (above), and for every product
   in the installation's product table whose repository the task wrote, the
   installed version contains the task's HEAD and each listed service is active
   and was started after that commit. The table is `products.json` at the root
   of the workspace holding `tasks/`, or `TASK_AGENT_PRODUCTS_FILE`; it names the
   repository (`owner/name`), branch, host, install path, an optional
   `installed_commit` command for packages installed elsewhere, services and what
   counts as temporary, and per host its `ssh` alias, `hostnames` and
   `backup_roots`. Without a table this question is not asked. Installing by
   merge or fast-forward keeps the task's HEAD inside the installed version; a
   squash or cherry-pick does not, and needs a `remainder` entry naming the
   product.
3. Preserved: the task directory, and each installation it checks, lie under a
   backup root of their machine, where the table declares roots.
4. Cleaned up: the task has its `finish.json` and nothing in its `temporary`
   inventory still exists — a `path`, `tmux` session, systemd `unit` or `pid`, on
   the named `host` or here. A present item with `keep: {owner, return_event}`
   is a wait. The task creator writes an empty `finish.json` with
   every new task, so an empty list means "nothing temporary" and a missing file
   means "no inventory". A missing file is refused for tasks numbered from the
   table's `finish_record_required_from_task` on (the first number allocated
   after the installation began writing it); older tasks and workspaces without
   that key close as before.
5. Remainder: every `remainder` entry names `what`, `owner` and `return_event`;
   one that also names a `product` excuses that product's release as a wait.

```json
{
  "schema_version": 1,
  "temporary": [
    {"host": "mini-tv", "path": "/tmp/probe-164", "purpose": "hook probe"}
  ],
  "remainder": [
    {"what": "measure the window", "owner": "coordinator", "return_event": "2026-12-28"}
  ]
}
```

The finish check probes paths without following the final symlink and checks
positive PIDs with signal zero. Permission errors and other unknown results
refuse closure even for a kept item. Each remote host receives one batch of
path and PID checks per finish invocation. Configured host names are matched
case-insensitively when an exact name is absent.

Direct SSH runs `python3 -` on the target. An optional host
`inventory_command` in the trusted product table supplies a local argv
vector for another route. It receives the UTF-8 Python probe on stdin,
runs it on the target and forwards its stdout and exit status. The engine
requires a complete response for the current host, request and rows within
20 seconds. A timeout, nonzero exit, malformed or mismatched response leaves
the batch unknown. Each invocation starts a fresh request and uses no previous
responses. Session, unit and release checks use their existing routes.

Cancelling a task does not run the finish check.

### Repeated Workspace Cleanup

The terminal workspace cleanup runs when a run ends and rightly keeps a clone
whose commit no remote has. Publication usually comes later, so that clone used
to stay for good (product task 1949). Every finished run now also repeats the
same cleanup, at most once an hour per workspace
(`.state/workspace-cleanup-retry.json`), for every closed task finished within
the last 45 days whose recorded outcome is a retention that time can resolve:
unpublished, dirty, a live process, a failed fetch or removal. A kept copy
inside the task directory waits 14 days after the task finished, because the
owner keeps repository copies in a task that long; a copy elsewhere goes as soon
as it is published. It reads only
`runner.json` files and uses the same safety predicates; `task_engine.py
cleanup-retry TASK` runs it on demand for the tasks beside TASK.

## Actuality

`task_engine.py actuality` reports how long ago a task was observably touched,
measured from the filesystem. A child's own `updated_at` is a claim: a child
that stalls can leave a fresh timestamp in a file it wrote before it stalled,
and one that dies cannot correct the last it wrote. The mtime of
`progress.json`, `status.json`, `trace.md`, `phases.json` and `verification.md`
is an observation. `.runner/` metadata is excluded deliberately, because the
supervisor touches it on its own schedule and would report freshness the work
does not have.

`TASK_AGENT_ACTUALITY_STALE_SECONDS` sets the reporting threshold; it defaults to
900. It is a reporting threshold, not a control — a run that publishes every few
minutes and one that compiles for half an hour are both healthy.

### Application Adapter API v1

The public engine is installable as `task-agent-engine` and exposes a versioned
installation seam in `task_agent.application_adapter`. Register API v1 with:

```bash
task-agent start /absolute/task --application my_app.task_agent:adapter \
  --destination "$INSTALLATION_DESTINATION" --memory-limit 4G
```

The v1 methods are `launch_policy`, `standard_session`,
`standard_run_finished`, `deliver_event`, `recover_transport`, and
`completion_problems`. They
supply installation values and policy only. The engine continues to own
process supervision, session-state persistence, event
validation/order, artifact projection, and completion refusal.
The projector follows the public core's explicit run boundaries within one
attempt: owner start/resume, independent review, same-session rework, live
acceptance, and an escalated phase blocker may each carry a fresh run identity.
An arbitrary event that changes run identity without one of those boundaries is
still refused.
On adapter restart, the authoritative core ledger is replayed through the same
validator before a new core command runs. Previously consumed event IDs are
no-ops; a missed event is projected and offered to transport once, while an
invalid sequence or identity still refuses continuation.

- `--destination` is opaque. Only its digest may be persisted; never put the
  raw recipient into runner metadata, task artifacts, source, or docs.
- `launch_policy` and `standard_session` receive `committing`. It is false only
  for `--dry-run`, where the engine itself records nothing about the launch. An
  application that keeps durable per-task state — a policy record, a remembered
  address — makes the same decisions and keeps none of them, so that asking
  about a task stays as free as the engine already makes it. The field defaults
  to true, so an adapter written before it behaves exactly as it did.
- `main(prepared_assurance=...)` accepts the installation assurance document an
  in-process front end already built for this launch, in place of reading
  `--assurance-config` back off disk. It takes precedence over the file and
  keeps the same launch decision, so a front end whose own preparation would
  otherwise have to file that document into the task can prepare it and record
  nothing.
- `standard_session` can return native `--session-id`/`--resume` arguments and
  non-secret JSON state. This is the supported standard-workflow continuation
  seam after an application observes an exact quota reset. Secret-bearing state
  keys are refused. The parent forwards the application, operation, and opaque
  destination across the detached watcher boundary; the watcher binds them to
  the exact prepared record and fails the launch if registration, destination
  binding, or native-session data is missing or changed.
- `standard_run_finished` receives the supervised return code and log. An
  installation may parse a structured exact reset, arm its own durable
  scheduler, and return `waiting_for_quota`; it may not invent a reset time or
  replace the native session.
- `deliver_event` receives notable neutral lifecycle events after validation,
  including independent-review start, required rework, review refusal, and an
  exact quota wait.
  Recipient binding, delivery receipts, deduplication, replay, and Telegram are
  installation concerns.
- `recover_transport` receives the durable validated event-log path when the
  projector starts. An installation reconciles its own receipts there; the
  engine never guesses whether repeating a transport send is safe.
- `completion_problems` can enforce cross-family verdict binding and the
  delivery policy of one installation. Problems join the shared completion
  refusal; prose or a child-written `completed` state cannot override them.
- An installation whose terminal side effect itself establishes required live
  evidence may declare those exact ids in
  `completion_preparation_evidence_ids` and implement `prepare_completion`.
  The declaration is an application capability list; each task defers only the
  intersection with evidence ids its effective contract actually enforces.
  The request carries that exact intersection, and the application performs
  only those selected terminal gates.
  The engine calls this optional v1 hook only when the predicate passes with
  exactly those ids and terminal task status deferred. The hook must persist its
  evidence before returning. On success the engine closes metadata through the
  canonical `task-agent-tasks-index set-status` command, then immediately
  evaluates the complete predicate; failure or partial work leaves metadata
  non-complete and remains a refused completion. Applications without the hook
  retain the old order and their owner closes metadata as before. The command
  uses the repository-owned
  `tasks_index.py`; an installed runtime resolves the console entrypoint beside
  its active Python interpreter, including when an adapter loaded the engine as
  top-level modules. When the hook's deferred precondition or preparation itself
  refuses, projection carries
  that exact reason and marks the refusal `automatic_finalization`; it must not
  recompute a full predicate whose still-deferred status check masks the
  blocker. Installation messages use that marker to keep recovery with the
  owner and must not ask the user to run the finalizer-owned metadata transition.
  An exception after preparation, including canonical metadata-owner refusal,
  becomes the same durable automatic-finalization refusal: projection advances
  and the installation receives the rejected terminal event so it can correct
  any completion statement already sent during preparation.

A validated dev-pipeline quota-wait event remains a durable waiting state after
the adapter process exits. Every child-written `completed` state is rechecked
through the full engine predicate plus the registered application policy before
the runner accepts it. The delivered-candidate policy-family review is specific
to dev-pipeline; standard tasks use their authored evidence and verdict gates.
The watcher records `succeeded` only after that acceptance; a clean exit refused
by the gate records `rejected_completion_contract`, and a quota pause records
`waiting_for_quota`.

With no registered application the default v1 implementation is inert, adds no
completion policy, and refuses standard `resume|retry` because their native
meaning would otherwise be invented.
Transport recovery is bound to the adapter cursor's active attempt. The public
engine still exposes the complete append-only projected ledger for audit, but an
installation must not reinterpret terminal events from older attempts using the
current task status or current refusal text.

## Completion Rules

- Keep task progress in `trace.md` and `status.json`, and publish substantive `progress.json` for a long run.
- Follow `skills/task-artifacts/SKILL.md` for `verification.md`, `findings.md`, and plan checkpoints (mandatory before marking done).
- Store task-specific results in the task directory, not under `.runner/`.
- Preserve execution-critical user inputs in task artifacts.
- If external sources are used, write `findings.md` and `sources.md`.
- Requested output files outrank generic task records: completion requires them in `deliverables/` and registered in `deliverables/manifest.json`. `findings.md` is not a substitute. Validate with `skills/repo-health/scripts/check_deliverables.py`.
- Rendering-dependent deliverables require real rendered visual inspection and internal evidence before completion; structural checks alone do not satisfy that gate.
- Verify artifact completeness against the source of truth before reporting success. A successful write or send proves delivery, not completeness.
- Stub-first work is allowed only for new seams or genuinely unavailable external systems. Do not stub over an existing exercisable production path, and do not credit a stub-only run with live evidence.
- Read the target repository's own operating context before raising language, syntax, build, or convention findings, and judge them against its declared runtime.
- When changed source is loaded by active local services or units, restart or reload them, verify they came up cleanly, and record that evidence before reporting done.
- When `task_contract.json` is present, treat it as the execution contract for delegated work, review, and completion gates.
- Preserve the semantic target of the request. If the task names a reference behavior, artifact, provider, model, protocol feature, or runtime branch, implement and verify that named path directly instead of substituting a nearby effect unless the user or task contract explicitly accepts the substitution. Exercising the named path is not sufficient by itself: the named path must be the one that actually makes each key decision in the claimed result. Work that borrows its decisions from another component, owner, or actor and only carries them out through the named path is a substitution, even when that path genuinely ran and the numbers match.
- Organize the code you write the way a competent engineer would in this language, domain, and exact repository: cohesive responsibilities, boundaries a reader can follow, the least structure the job needs, no dumping ground or unjustified layer, and entry documentation that still matches the code. The reviewer judges whether current practice was actually applied and names a material deviation, using professional judgement rather than a pattern catalogue, a required directory tree, or a line count; where the product's reliability depends on a person being able to follow the code, organization no reader can follow blocks the review even when the tests are green.
- Do not assume backward compatibility or a legacy fallback path unless the user request or project contract explicitly requires it.
- Mocked providers, fake models, and test-only harnesses are useful for unit coverage but are not sufficient acceptance evidence for production-reachable runtime branches by themselves.
- If behavior diverges by threshold, mode, provider, credential, feature flag, model path, transport, or fallback logic, each production-relevant branch touched by the task needs explicit validation evidence or a clearly recorded verification gap.
- If git-tracked source changes in a repository with a remote, fetch and sync the base branch before branching, commit after verification, run the pre-push leak check, then push. Completion refuses a granted repository or task-owned worktree that is dirty, holds commits no remote off this machine has, or has no such remote at all — a remote that is a directory here is named and does not count; local-only work or a blocked push clears that refusal only through the task's own `publication.json`, which names the repository, the reason, and who will send it. See "Saved And Published".
- If task lifecycle, skill behavior, orchestration, restore, or resume behavior changes, update project docs in the same source change.
- If a source change was committed locally and then found to be wrong before it was pushed or shared, prefer removing that local commit with `git reset` or another explicit history rewrite after checking the working tree and commit graph. Use a revert commit only for pushed/shared history, ambiguous ownership, or explicit audit-history requirements.
- If the task-runner, prompt pipeline, or parent orchestration caused a material mistake, fix the active task and update the relevant skill/docs/rules in the same corrective pass so the failure mode is less likely to recur. If the prevention change is substantial or changes policy tradeoffs, record concrete options and ask the user before implementing the broad change.
- For services and runtimes, include a smoke check against the real entrypoint in the target launch mode.
- A child that exits non-zero before writing a terminal state does not leave `running` behind: the runner records terminal `failed` with the child exit code in `status.json` and `trace.md`. Treat that as a real failure, not as an unfinished run.

## Standard review progress and user waits

`task_engine.py state TASK` returns `review.next_action`: an object with `action`,
`waiting_for_user`, `changed_basis`, and retained `unresolved_findings`. Consumers
use that answer rather than infer another author run from `satisfied: false`.
Actions are `review`, `rework`, `wait_user`, `none`, `stop_no_progress`,
`stop_invalid_candidate`, and `stop_review_infrastructure`.

Before a technical standard review overwrites runtime status, the runner keeps
`review_candidate` in the existing review phase's `cause` in `phases.json`. The phase writer updates
current review/author indices in the same record, so observers do not search
all prior candidates for the next action.
The snapshot binds the author's canonical status/status_detail and structured
blocker, registered file names and actual SHA-256 bytes, existing Git write-state
fingerprints, requirements.md/task_contract.json hashes, and the existing input
lifecycle's current `run_generation`. No new journal or scheduler is involved.
A continuation is accepted by that input owner and runs under the same task number;
its newly observed generation removes the prior input's wait. Missing or unsafe
registered files refuse comparison, never count as equal candidates. Candidate
comparison uses structural validation only; file-count and byte caps remain the
transport/explicit checker caller's policy.

Standard rework requires `review-findings.json`: schema_version 1, integer round
for the next accepted round, matching decision `rework`, and 1–20 findings with
unique non-empty id and non-empty summary; their length is never a refusal.
Approval uses no findings. The runner validates before any append to reviews/rounds.jsonl,
independent of transport settings. Generic dev-pipeline decision artifacts keep
their own envelope/finding schema; only the common non-empty rework invariant
is shared. A malformed decision creates no valid round and never returns work
to the author. Its infrastructure obligation uses the existing task-number and
idempotence owner; the task preserves its files and answer. A dev-pipeline
reviewer's own `blocked` decision (it asks for an external decision) is a verdict
the task waits on, not a machinery defect, and files no separate number.

For a finding requiring proof, `evidence` contains task-relative paths inside
evidence/ or live-evidence/. Any other path, or an unsafe one, is ignored as a
binding; the finding and its round still stand. A reviewer can name expected paths and the accepted
round binds their hashes, including absent expected files. At the review boundary
the engine also hashes the canonical current structured proof set selected by
completion_review_evidence, once. During rework the author may add proof paths to
an existing finding's evidence array without changing verdict/round/id/summary.
The file must be changed/new and its id must belong to the last accepted round;
adding a mapping to unchanged old proof does not count. New author-selected proof
uses JSON/XML records, as required by the existing executable-evidence workflow;
other file types require the reviewer's recorded baseline. An
unchanged file, unrelated evidence, author prose, answer paraphrase, JSON manifest
formatting, mtime or notebook timestamps cannot authorize repeated review.
Changes to delivered file hashes/names, Git candidate, requirements/contract,
or the authoritative user input can. Real useful corrections have no round cap.

A reviewer checks the available result. A question awaiting the user is not an
author defect or a new verdict. After the first review, unchanged work whose
saved author outcome is blocked/missing_user_input waits for the user; a reviewer
runtime status cannot erase it. Approval of the available part does not complete
a task that still needs a user decision. Delivery-enabled adapters hand over the
current registered files and completion-answer.txt, preserving receipt-based
idempotence. If independent review failed, the handover explicitly says that it
did not finish, including when the author is waiting for the user.

### Explicit recovery after a pre-model technical-review failure

`review TASK --recover-pre-model-failure PROOF_JSON` uses the same bound reviewer,
read-only target set and fresh process. It is an operator-attested recovery, not
an automatic retry or a verdict. Use only after the separate infrastructure task
establishes that no review session started and the failed preflight now succeeds.
An exit code alone proves neither fact. Keep the model/effort installation policy.

The proof is a version-1 JSON object with `attempt` (the failed admission id),
integer nonzero `exit_code`, `infrastructure_task` (absolute separate task directory),
`operator` (who verified the observations), `review_session_started: false`,
nonempty `model_call_evidence` (concrete observation/source), and
`recovery_probe: {"command": "...", "exit_code": 0}`. Keep the source observations
in that infrastructure task and record why its operator can attest them.
The engine checks the unchanged candidate, matching failed terminal runner record,
absence of a substantive round/publication/protocol failure for the attempt, and
existence of the separate task. It does not independently verify external probe
claims. The proof and its SHA-256 are retained in the next review candidate cause.

`--dry-run` validates without consuming the proof or starting a process. A real
retry appends a new attempt snapshot even while the phase remains review; the old
failure and every accepted round remain. Reusing proof naming the earlier attempt
then refuses. Normal review/author/no-progress actions are unchanged. Publication
failures, model-started reviews and author rework cannot use this recovery.

### Explicit recovery after losing a technical review's supervisor

Use the public engine's `facts TASK` to identify a current `run_supervision_lost`
event for a standard read-only technical review. From its PID namespace, run
`review TASK --recover-lost-review RUN_ID --dry-run` with that event's `run_id`.
After checking the preview, remove `--dry-run` to authorize one fresh run through
the bound reviewer and the installation's usual pairing and model policy.

The launcher checks the current run and admission, loss of both recorded kernel
process identities, the unchanged subject and previously bound proof bytes, and
the absence of a round or protocol obligation for the attempt. The fresh attempt
retains the author's recorded outcome and links to the archived loss. The loss
keeps its unknown exit status and any observed publication. Only the fresh
process can add a round through ordinary finalization. A preview consumes
nothing. An old run id, a live or invisible process, or changed subject refuses
recovery. There is no automatic retry. The pre-model recovery command continues
to cover proven failures before model launch.
