# Persistent task authority

Task authority is selected human task intent, recorded by an explicit
Controller operation. Native Root identity remains UNKNOWN: the pinned Codex
source identifies ThreadSpawn children, but built-in Review may omit identity
fields. UserPromptSubmit also receives generated delegate input and supplies
no mechanical human-original signal. Neither it nor session equality, field
absence, environment or process ancestry creates authority.

The governance boundary accepts the Controller's selection of the actual
human instruction. Shared OS access and indistinguishable unrecognized
delegates are outside universal authentication; this is not cryptographic
human authentication or an OS privilege boundary. Known children, readonly
roles and fenced actors cannot establish, rewrite, enlarge or recover task
authority through the managed Hook. Direct obvious control-file writes are
denied for every mode. The installed pinned runtime remains a separate trust
boundary; changed runtime bytes are never reblessed by repository authority.

After bootstrap reports READY, the owning Controller runs the installed
runner in one standalone call. Use a short literal goal and one compact
JSON object. The managed Hook supplies the current session and transports
the literal object. Here is a PowerShell example.

```powershell
& '<installed thaliris-run.cmd>' --root '<repo>' task-start 'Keep blank CSV rows' --authority-json '{"human_instruction":"Keep blank rows when I export and reopen CSV files.","boundary":"CSV import and export","invariants":"Preserve quoted fields","acceptance":"Reopening the export restores the blank rows in order."}'
```

For a new assignment in another project, this call also associates the
session with the target. Bootstrap alone can leave managed reads such as
`identity-note --role controller --list` with
`THALIRIS_REPOSITORY_ASSOCIATION_UNKNOWN`. Run the authorized task start
above before those reads. For existing work, recover its association.
Do not create a task just to read notes.

Select nonempty strings for the user's instruction, boundary, invariants
and acceptance. Preserve the desired result and the user's constraints.
Leave optional implementation ideas open. Omit `execution_mode` unless the
user explicitly chooses a mode. In PowerShell double embedded ASCII apostrophes
and use JSON Unicode escapes for smart quotes.

For long contracts or without Hook injection, save the same UTF-8 JSON
object in a separate call. Supply the current native thread ID explicitly
and pass the absolute path to `--authority-contract`.

```powershell
& '<installed thaliris-run.cmd>' --root '<repo>' --session-id '<current-native-thread-id>' task-start '<goal>' --authority-contract '<absolute-contract-file-path>'
```

The selected contract admits the task without a bootstrap digest or one-shot
Hook bearer. The Hook rejects known child, readonly and fenced actors; it does
not attest human authorship or promote an unknown actor to CONTROLLER.
Optional legacy proofs remain strictly checked when supplied. Missing session
observation stays absent; it does not revoke the selected human intent.
The external anchor lives under the platform user's
`.thaliris/task-authority/`, independently of CODEX_HOME and repository config.
It binds resolved project path, task UUID, goal, boundary, invariants,
acceptance, mode and lifecycle, retaining state/lifecycle snapshots, security
baseline and monotonic fences. The project path is the workspace identity;
moving the checkout is a distinct project and requires a new selected grant.

Authority persists across turns, network, Hook, session and daemon interruption.
Unknown Host wait/reentry capability does not revoke task intent or block its
explicit establishment. It remains an UNKNOWN readiness observation; no wait
cap or automatic completion reentry is manufactured from the authority grant.
An intact ACTIVE anchor permits bootstrap continuation, checked control
commands and new fresh handoffs without a new Root identity proof. Child
binding still requires exact parent/session/turn/handoff evidence; reconnect
does not rebind an old child. Authority ends on task closure, human revocation,
Controller abandonment or replacement. A retired anchor cannot revive copied
ACTIVE state. Goal, scope, acceptance, mode, unfencing and a different security
baseline require a superior decision from actual human instruction, never
child-written prompts, state or config. There is no automatic expansion API.

Execution modes are explicit task intent:

- `delegated` keeps managed work under Controller direction. The Controller selects
  each next deliverable instead of following a fixed role sequence.
- `controller-direct` permits Controller reads, edits, fixes, tests,
  verification, documentation, Git and closure without an implementation
  spawn. Supported fresh auxiliary roles remain available when useful.
- `single-agent` permits ordinary Codex work and closure and rejects children.
- `adaptive` permits Controller execution and all registered roles. The
  contract may omit boundary and invariants in this mode. See the
  [admission procedure](thaliris-controller.md#startup-and-admission).

No explicit human override means `delegated`. Every mode retains fresh role
isolation, reviewer/verifier readonly, and Astra authorization from an applicable
standing user role/model preference or explicit approval for this task. Defaults do not
create authorization; frozen constraints and explicit user model choices still apply.
For Codex, the Controller selects `next_dispatch.work` for new work; the Adapter
resolves it to the matching role. Legacy role-only selections remain compatible, and
work/role conflicts are rejected. See the [Codex integration protocol](../adapter/codex/README.md)
for the route table and model defaults.
When no child handoff was issued, closure needs no child execution proof in any mode.
When auxiliary handoffs exist, exact native terminal evidence must resolve every child's
execution risk, with no pending, active, unknown or conflicting identities/statuses.
Historical handoff or Start/Stop completeness and success of the latest handoff do not
decide mechanical closure. SubagentStop is optional observation,
and missing/delayed Stop cannot veto proved native completion. Stop, wake signals
or result prose alone cannot prove completion. Core `task-close` records `DONE` after
its selected-task, active-state and revision checks; it does not inspect product behavior.
The Codex adapter additionally protects residual execution and authorization risk.
Exact native terminal evidence for a pending spawn retires the reservation without
granting managed permissions; retained dispatch provenance prevents a delayed Start
from consuming a later reservation. V2 canonical task names cannot substitute for
native Start IDs. Those observations establish execution state only.
Controller integrates the original objective, acceptance criteria and available evidence
to decide product completion, route repair or useful extra verification, and record
mechanical closure. Reviewer is an optional independent read-only challenge; no separate
closing handoff or new child is required. Test `PASS`, Reviewer `READY`, native `Completed`
and mechanical `DONE` remain distinct.
The accepted Completed payload is exactly `{"completed": <string or null>}`;
null proves execution completion without result text and never supplies semantic
acceptance. Other value types, extra fields and unsupported shapes remain UNKNOWN. A
contradictory native status blocks both new managed handoffs and task closure.

State, lifecycle or security conflicts leave the external authority unchanged.
`task-status` reports its exact hash and a bounded recovery action:

```text
thaliris --task-id <task-id> task-recover-authority --expected-authority-sha256 <hash> --reason "recover the interrupted task"
```

This continues existing authority: it archives the external anchor and current
repository evidence, restores the last recorded state/lifecycle and original
security bytes, and adds fences for known old children. It does not bless
current changed security config or unfence actors. Attempt native termination
or observation of known old children where available; missing death proof
remains UNKNOWN and does not permanently lock recovery. Old children are never
called Completed; issue a new delegated handoff if additional delegated work is needed.
No new child is required solely for the Controller's product-completion decision.
An interrupted write between repository and anchor updates may require this
restore; the prior recorded state is retained. New work can then continue
under the same task UUID, goal, scope, acceptance and execution mode.

For Codex, the checkpoint boundary remains the checked CLI for Core task
mutations and the checked adapter for lifecycle writes. The public
`thaliris.authority.AuthorityStore` is the Core-owned Python API for other
adapters. It imports Core and the standard library, without importing Codex
lifecycle, runtime identity, bootstrap or CLI code. Ordinary ledger calls
still do not implicitly issue task authority: an authorized adapter explicitly
establishes the selected contract and checkpoints its checked writes.

Core owns contract schema validation, execution-mode values, project/task/goal
identity, intent provenance, external anchor naming, state and protected-file
hashes/snapshots, retired-state checking, history, recovery CAS, exact-byte
archives and restoration. The external anchor accompanies the existing Core
task ledger; it is not a second task ledger. Core does not interpret the
contract, authenticate an actor, enforce semantic routing, or decide whether
verification is sufficient to finish.

`thaliris_codex.task_authority` remains the Codex compatibility facade. Its function
signatures, external directory, record fields and conflict error names remain
available. Codex supplies its protected config paths, origin session hash,
lifecycle path/snapshot, and session/agent fences. Its recovery callback resets
native child evidence and adds old child fences. Core never invents a generic
Host/session identity or calls a Host to infer those facts.

An adapter can use the same Python Core from a transport process:

```python
from pathlib import Path
from thaliris import authority, core

# root is an explicit existing managed project directory; Git is optional.
# These calls require adapter authorization.
core.init(root)
store = authority.AuthorityStore(
    root, Path.home() / ".thaliris" / "task-authority",
    protected_paths=(".context/config.json", "host/security.json"),
)
core.task_start(root, goal, None, None, actor="controller")
store.establish(core.task_show(root)["state"], selected_contract)
store.check()

# After a checked core.task_update(...), anchor the new state bytes.
store.checkpoint()

# Restore the last anchored state and original protected bytes after a conflict.
store.recover(authority.digest(store.path()), "Restore the existing task intent")

# After the adapter authorizes closure, DONE state retires the anchor.
core.task_close(root, core.task_show(root)["state"]["revision"])
store.checkpoint()
```

Record and recovery results contain JSON-compatible values. A transport process
converts incoming workspace/storage/path strings to `Path` objects and calls
this API; Core does not define a Node plugin or Host wire protocol.

The adapter chooses the external storage directory and protected paths from
its trusted boundary, rather than mutable repository config. Core records
selected task intent with neutral provenance (`SELECTED_TASK_INTENT`) and makes
no Host actor assurance claim. An adapter may supply its own immutable
provenance and Host assurance fields. The Codex facade preserves its existing
`CONTROLLER_ASSERTED_HUMAN_INSTRUCTION` provenance and `UNKNOWN` Host assurance
in stored anchors and recovery results. Core recovery reports the recorded
provenance without adding Host assurance or native death-proof claims; the
Codex recovery adapter supplies its existing `UNKNOWN` death-proof metadata.
`establish` can carry explicit `adapter_fields` without overwriting Core-owned
identity fields. For
native evidence, `check(evidence={digest_field: (path, conflict_error)})` checks
adapter-supplied paths against the existing record. `recover` accepts
`archive_paths={archive_relative_path: native_path}`, `restore_adapter(record)`
and that same evidence mapping. The adapter owns native snapshot validation,
fencing and its restoration callback; it must preserve intent and the original
security baseline. Recovery also accepts callables for the archive and evidence
maps; they receive the locked anchor record so native paths are derived after
the CAS and active-status checks. Core holds the repository lock during recovery.
Other mutations run at the adapter's previously checked command boundary; the
repository/anchor checkpoint is not a multi-file transaction. Interrupted
writes can require recovery to the prior anchor. `checkpoint` retires deleted
state as ABANDONED and never reactivates a retired anchor.

For Codex, Host actor assurance and native death proof remain UNKNOWN. Core
does not generate either claim. External anchors and evidence are private local
state and must not be committed. Deleting or forging the external store through
shared OS access is outside this governance boundary; it is not treated as an
authenticated human decision.

An explicit `execution_constraint: "luna-only"` in the authority contract
requires a dedicated `codex-install --execution-constraint luna-only`
installation. Core 0.4.3 retains the selected constraint as immutable intent;
Codex validates the matching ordinary role profiles and freezes their public
configuration hashes. The same role IDs, instructions, routing and readonly
restrictions apply. Explicit contract admission anchors current public configuration;
an old SessionStart snapshot does not prove a contract violation. Optional legacy
proof admission retains its exact session snapshot checks. The effective Host role
map and CLI overrides remain UNKNOWN. Missing or
mismatching SubagentStart models leave the child unbound with tools denied;
the hook cannot prevent the first model invocation. Astra profiles and
per-spawn model/effort overrides remain denied under this constraint.
