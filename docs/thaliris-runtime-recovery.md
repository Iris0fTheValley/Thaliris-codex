# Runtime drift and administrative recovery

Thaliris follows Detect -> Diagnose -> Decide -> Repair/Accept -> Continue.
Runtime drift is evidence for a decision. Ordinary repository reads, source
edits, focused tests, investigation, and repairs remain available with managed
assurance UNKNOWN. An unexplained change denies only the affected dangerous
control operation. A legitimate upgrade can be selected at a new isolated
runtime path; the old manifest is archived, owned generated definitions are
updated, and user-owned collisions are preserved for an explicit decision.

Host maintenance uses [separate explicit intent and authorized byte ownership](thaliris-host-maintenance.md). Supported uninstall followed by normal immutable reinstall replaces the old-compatible-checkout recovery recipe; project admission is an independent control decision. Unknown role documentation is preserved as manual follow-up. No runtime renderer or manifest by itself supplies historical authorization.

`doctor` reports concrete paths and expected/actual hashes for runtime files,
Python bytecode, hooks, and profile definitions. A changed package or `.pyc`
file must not execute before platform validation. Python `-B` suppresses writes
but can still read caches, so caches remain executable inputs in the exact
manifest. An ordinary workspace source edit is outside that installed-runtime
boundary. CLI version, responding daemon version, topology, configuration,
authorization, running state, and health are separate observations. Same
executable path, inherited environment, PID, process ancestry, and SessionSource
do not prove daemon ownership or current Controller identity.
Installation rejects an existing manifest that is a nonfile, symlink, junction,
or has a linked ancestor before any installed-package import or executable
probe. Host installation ownership also cannot cross a linked home ancestor.

The Windows entrypoint pins a separate PowerShell preflight by hash and checks
the complete runtime before invoking Python. Its inline degraded policy is a
compressed generated literal so the physical command stays below cmd's 8191
character limit. The outer Host command uses a quoted PowerShell `-Command`
gzip loader for the same closed generated literal; ownership recognition
decodes it and requires exact regenerated command equality. It does not
evaluate hook input as code. A damaged runtime,
preflight, or trampoline emits a precise diagnostic and preserves ordinary
work. Managed state writes and unsafe authority grants remain denied.

## A running Host that still loads an earlier install

`codex-install` changes files on disk. A running Codex app-server keeps the
hook commands it loaded at startup, which is why a changing install reports
`install_status: RESTART_CODEX_ONCE`. Those loaded commands still pin the
earlier runtime manifest digest. If that digest fails against the current
`thaliris-install.json`, the on-disk preflight checks three things, on this
failure path only:

- the old pin is the runtime manifest of an archived committed generation in
  `thaliris-host-generations/`;
- the current manifest is the `after` manifest of a committed generation, and
  that generation's trampoline and preflight bytes match the files on disk;
- the current runtime passes the full runtime check.

If all three hold, the preflight reports `THALIRIS_RUNTIME_STALE_HOST_LOAD`:
the process still runs hook arguments of an earlier committed generation and the
installed generation is current. Otherwise it keeps `THALIRIS_RUNTIME_DRIFT`.
Both diagnoses apply the same degraded policy. Control stays denied, ordinary
work stays available and assurance stays UNKNOWN. Neither proves which identity
the Host loaded. There is no hot reload, so restart Codex (the app-server) once.
Task, authority and Controller association are kept on disk.

If the upgrade also replaced the trampoline (and with it the preflight digest
the trampoline pins), the loaded Host command's own inline check fails first
with `script drift`. Since adapter 0.5.5 that command's inline recovery runs a
compact form of the same check against the trampoline the Host pinned: the old
pin is in a committed generation, the trampoline, preflight and manifest on
disk are a committed generation's `after` bytes, and the current runtime
verifies. A damaged or missing preflight therefore stays drift: a restart
would not repair it. Then it
reports `THALIRIS_RUNTIME_STALE_HOST_LOAD` too; otherwise
`THALIRIS_RUNTIME_DRIFT: platform preflight unavailable (script drift)`. Inline
recovery keeps the concrete cause in parentheses instead of a generic message.
To fit cmd's 8191-character line, the command carries its pin payload as plain
JSON rather than base64.

Commands loaded from 0.5.4 or earlier carry the earlier recovery code and still
report only `platform preflight unavailable` for this case. Right after an
install that reported `RESTART_CODEX_ONCE`, treat that as an unrestarted Host
and restart once. If it persists after the restart, it is real drift.

### Restricted PowerShell execution policy

Through 0.5.4 the trampoline ran the hash-checked preflight as a script file
(`& thaliris-preflight.ps1`). Windows client editions default to the
`Restricted` execution policy, which refuses every script file, so on such a
machine each hook fell into inline recovery and reported
`THALIRIS_RUNTIME_DRIFT: platform preflight unavailable` even right after a
clean install and restart. This blocked managed child dispatch indefinitely.
Since 0.5.5 the trampoline reads the preflight once, checks that hash, and
runs those same bytes as a script block. Execution policy does not apply to
it, and the file cannot change between the check and the run. Verification
and policy are unchanged; this does not set or rely on any execution policy.

### Continuing the same Controller after the restart

- **Resumed thread.** The session association
  (`.context/audit/session-tasks/<session hash>.json`), the immutable lifecycle
  owner and the persistent task authority are files, and the restart does not
  touch them. A resumed thread that keeps its native session id needs no
  `task-associate`; re-read with `task-status` and continue. That Codex keeps
  the session id on resume is expected but has not been observed for every Host
  version.
- **New thread.** Associate it with `task-associate --expected-authority-sha256
  <hash>`. It is not the immutable owner, so it cannot create or consume a
  `next_dispatch` preselection. Use a readable `thaliris-evidence:` handoff
  marker instead. Managed spawns rely on the persistent task authority.
- **Controller session hash.** Do not pass `--controller-session-id-hash` by
  hand. The Hook supplies the current value, and a copied value from another
  thread is refused.
- **Children from before the restart.** Check the unfiltered `list_agents`
  once. An empty or incomplete list leaves native execution UNKNOWN.
  Preserve confirmed results and continue with any live children. After a
  resume, a missing child or a blocked wait, the owning Controller can use
  the pinned runner with `--root <project> --task-id <id> task-recovery`.
  The same pointer appears in `task-status` for unresolved dependencies or
  exceptional handoff outcomes.
  In `native_dependencies.unresolved`, compare the SHA-256 of the exact UTF-8
  agent name (including its path) to `task_name_hash`. A pending reservation
  can lack a native identity. A null candidate or requirement list means no
  selected evidence association was found. Never infer identity from a role.
- **Ended handoffs with exceptional outcomes.** The same owner-only
  `task-recovery` read can report `exceptional_handoffs`. It gives the total
  number of matching handoffs and the last eight matching ledger rows, with
  the exact handoff ID, role, selected work and evidence association when
  available. Outcomes are `interrupted`, `errored`, `shutdown` or
  `terminal_conflict` when a recorded terminal status has a native conflict.
  Explicitly disposed handoffs are excluded. Use the recorded association to
  decide what work remains. These outcomes establish neither product acceptance
  nor termination of external processes.
- **Giving up a dependency.** Only after deciding to abandon an unresolved
  handoff, run its `dispose_if_abandoned` command. Check descendants first,
  since disposing the parent includes them. Each command pins the project,
  task, handoff, revision and lifecycle digest. Read `task-recovery` again
  after each change or conflict. Disposal cannot stop a process or rule out
  later writes. Isolate or coordinate actual shared writes, then dispatch
  the remaining work through a fresh authorized handoff. Do not reuse a
  previous child via `followup_task`.
- **Unconsumed preselection.** The owning Controller can withdraw a stale
  `next_dispatch` with `{"cancel_next_dispatch":{"reason":"..."}}` in
  `task-evidence-register`.

### When personal guidance appears to be missing

The owning session receives a short diagnostic for invalid
[personal preferences](work-prompts.md) on resume or compaction and after
a direct `codex-bootstrap` for an active task. For a new task the first
owner check happens after `task-start`. Check the reported entry or file
permissions. Ordinary tools continue to work. No preference text is in the
diagnostic.

The adapter checks the exact child binding again before `SubagentStart`
returns. If the parent confirms the identity later, the next eligible child
event can deliver the selected handoff and preferences once. A child
`SessionStart` or `UserPromptSubmit` can do this before tool use only if
the Host supplies the full matching child identity. Root events cannot
stand in for the child. A denied tool call leaves delivery pending.

By `PreToolUse` or `PostToolUse` the child has already chosen its first
action. A child that finishes without another eligible event can miss the
guidance entirely. Check the actual result against the task requirements.
Include any essential constraint in the original handoff so the child
can use it from the first decision.

### Retrying a failed dispatch

A duplicate name error or missing callback leaves the reservation pending until
there is exact native terminal evidence or the Controller disposes the dependency
as above. Disposal reports `retry_available` only when it releases a selection.
Registration returns a stable `dispatch_hint.package_id`. Each attempt gets
its own `handoff_id`. On disposal or exact unbound failure, interruption or
shutdown, copy the released `task_name` into a fresh spawn with the same
profile and workstream. This selects the original package even when the
message is opaque. All normal checks and native identity binding still apply.
Binding or native completion ends retry eligibility.

Use owner-only `task-recovery` to see the unused `next_dispatch` and the
available `dispatch_retries`, including their candidates and requirement refs.
A compact reminder lists up to three retries. Each failure rotates the name.
Stale `th_retry_` names are refused. Ordinary names never take a retry, even
for the same role and stream. A new `next_dispatch` leaves retries available.
To withdraw one, include its `task_name` alongside `reason` in
`cancel_next_dispatch`. Without a name, cancellation targets the fresh
selection or, if absent, the only retry.

A Host without `task_name` cannot identify a retry. Select explicitly when
using such a Host. Older pending records with `work` retain their evidence
association. Older role-only reservations lack proof of preselection, and
older reservations may omit fulfillment references.

### Refreshing routing in an existing task

When the current installed hooks receive `SessionStart` with `source=resume`
or `source=compact`, the associated owner of an ACTIVE task receives the
current work, role and model defaults alongside the recovery screen. This
requires intact task authority. A prompt reaching the current hooks without
either event also gets a short update if the session has no delivery digest
or the rendered routing, resident instructions or creative workflow changed.
The digest in the session's audit `runtime.json` suppresses repeated prompt
updates. It cannot establish that a model read the guidance.

Use the installed defaults for new, unreserved decisions when a summary or an
old Thaliris block in `AGENTS.md` still describes earlier defaults. Keep the
task ID, admitted mode, scope, human choices, constraints, project design,
progress and active handoffs. The refresh leaves queued selections and reserved
routes intact. It neither edits project instructions nor repeats bootstrap.
For a gap, use the pinned runner's `controller-instructions --section route`
or `controller-instructions --section creative-workflow`.

Known children, foreign sessions, readonly and fenced actors receive no routing
update. A matching session filters delivery only and grants no authority.
A Host still using stale commands may need the restart described above.
No callback means no automatic refresh.

Codex 0.159.2's immutable source supplies `agent_id`/`agent_type` on native
ThreadSpawn PreToolUse/PostToolUse events. Its shared `session_id` is inherited
by descendants. Built-in Review delegates use another source variant and omit
agent fields while sharing that session. Thus absence of fields or a matching
owner session alone cannot authorize Controller control. Actor assurance
remains UNKNOWN. An explicit Controller selection of actual human task intent
can establish a persistent external anchor under the accepted governance
boundary; the Hook observes the operation, never human authorship. Definition
readiness is `READY` while actor assurance stays UNKNOWN; admission still requires
the selected human contract. Legacy `DEFINITION_READY_ACTOR_UNKNOWN` responses
carry the same separation. A bootstrap digest or single-use Hook bearer is not
required for explicit contract admission.
See [persistent task authority](thaliris-task-authority.md) for admission,
reconnect recovery, tampering protection and execution modes. Bound children retain their existing
identity, isolation, and readonly rules. The fixture
`codex-0159-actor-source-contract.json` describes upstream serialization, not a
live capture. See [the immutable runtime source](https://github.com/openai/codex/blob/ff6aec96948b70d94983af2641a6b67c94faeff5/codex-rs/core/src/hook_runtime.rs)
and [the Review delegate source](https://github.com/openai/codex/blob/ff6aec96948b70d94983af2641a6b67c94faeff5/codex-rs/core/src/tasks/review.rs).

With no ACTIVE managed task, ordinary fresh role delegation remains available
without creating a managed reservation, owner, or binding. Named Thaliris
spawns still require `fork_turns="none"`. The Controller's semantic routing
agreement remains in force; UNKNOWN mechanical admission does not appoint a
second Controller or let Root take over substantial executor work.
During platform drift, the fallback admits only a named fresh spawn from an
unlinked Git worktree with a safely absent task slot and no existing recovery
fence. A different payload working directory, any native child identity,
inherited context, model override, existing state (including unreadable or
inactive state), or session reuse is denied. These deliberately bounded disk
observations grant no Controller authority or managed child binding.

An informed user can delegate offline administration when an old task cannot
be recovered through the managed chain. Disconnect the global Thaliris hooks
and global startup block first. The separate reviewed repository source runner
`tools/thaliris_offline_recovery.py --core-source-root <reviewed-core-checkout>` accepts the exact task UUID, revision,
state SHA-256, lifecycle SHA-256 (or `ABSENT`), and an explicit reason, with
`--operator-asserted-user-delegation --integration-disconnected`. The Core
argument must name an explicit reviewed Core source checkout containing
`src/thaliris/core.py`; an installed Core package is not a reviewed checkout.
Use a trusted platform Python with `-I -B`; the runner compiles the repository's
`.py` files directly and never imports installed Thaliris or repository
bytecode caches.
It holds the repository lock, verifies the exact packet, archives original
state and lifecycle bytes verbatim (including the incomplete goal), fences
extractable session and agent identities even in partial or malformed ledgers,
verifies the archives/fences, and releases the old slot. It never completes the
old task or creates a new Controller, task, child binding, or readonly exemption.
The final release reobserves lifecycle bytes, including an `ABSENT` packet.
Any late appearance retains the task slot for a new exact archival/fencing
decision; evidence already archived during the failed attempt remains intact.

The authority mode is
`OPERATOR_ASSERTED_USER_DELEGATED_ADMINISTRATION`. Flags are operator assertions,
not cryptographic human consent. Disk disconnection is an operational condition,
not proof of what a running Host loaded. Shared unrestricted OS shell access
provides governance, not privilege separation. Every automated actor, including
an ambiguous Root, is denied this operation while integration is present; an
external human operator can disconnect integration first. The ledger records
old owner assurance, unbound identity, incompatible fields, identity extraction
completeness, and Host termination as UNKNOWN. Attempt native termination or
observation for known old children where available; missing death proof does
not permanently lock informed offline recovery. A damaged existing fence is
preserved and requires a separate informed repair.
