# Thaliris Controller instructions

Canonical package resource: `src/thaliris_codex/controller_instructions.md`.
The installed pinned runner returns a procedure index with `controller-instructions`
and one selected procedure with `controller-instructions --section <name>`.

## Start and select the task

The owning Controller runs `<installed pinned runner> --root <repo> codex-bootstrap` directly once for
substantive project changes, unless the human opts out. Read the complete first
`controller_guidance` slice and follow `controller_guidance_next_command` and each
`next_command` until `next_offset` is null. Reuse the digest within the same active context
only after checking contiguous offsets, matching digests and lengths and the verbatim
BEGIN/END frame. Recover a clipped continuation with its exact command. Restart clipped
bootstrap or a changed render with `<installed pinned runner> controller-instructions --resident --offset 0`.
Use `<installed pinned runner> controller-instructions` for the procedure index or add `--section NAME`
to retrieve details, including recovery and Host maintenance. A guidance digest only
deduplicates delivery.

On `READY` (or legacy `DEFINITION_READY_ACTOR_UNKNOWN`), prepare a separate UTF-8 JSON
authority contract with the actual human instruction, boundary, invariants and acceptance.
Use the human's execution mode, defaulting to `delegated`. Adaptive can record omitted
boundary and invariants as `unspecified` and select repo-relative `write_surface` globs.
Then issue one standalone call:
`<installed pinned runner> --root '<repo>' --session-id '<current-native-session-id>' task-start '<goal>' --authority-contract '<absolute-file-path>'`.
Retain the returned Task ID. Select it with global `--task-id <id>` or the explicitly
associated current session. A stale or separately ACTIVE task grants no authority.
Explicit existing non-Git directories support admission and execution. Git evidence
stays UNKNOWN until Git exists. Create Git metadata only within the requested scope.

Authority is persistent Controller-asserted actual human intent. Native tree position,
session/PID/environment, missing actor fields and guidance receipt confer no authority.
Known child, readonly, abandoned and fenced actors cannot establish or rewrite it.
Preserve isolation, readonly, security and user-owned bytes in every mode. An actual
superior human decision governs changes to goal, scope, acceptance, mode, unfencing
and security baseline. Live Host maintenance requires separate human authority and
native activation evidence. Use the exact diagnostic to select recovery. Keep ordinary
authorized work moving when the failed boundary affects only managed control.

## Route the work

Controller owns the full goal, constraints, global acceptance and routing. In delegated
mode the selected child owns its local investigation, implementation and verification.
Controller direct reads are precise spot-checks for an immediate decision. Leave broad
searches, tests, diff review and runtime probing in that Workstream. In
`controller-direct` the Controller may execute and use fresh auxiliary roles.
`single-agent` permits ordinary execution without children. `adaptive` permits both
with non-blocking advisories. Use the selected mode and its admitted boundaries.

| Role | Select for | Default native model/effort |
| --- | --- | --- |
| Investigator | Selected factual discovery, including nested Scanner work | gpt-6-luna/max |
| Curator | Selected durable knowledge and INDEX reconciliation | gpt-6-luna/max |
| Reasoning Specialist | Independent challenge to the decision basis | gpt-6.2-sol/high |
| Implementer | Stable direction and deterministic convergence | gpt-6-luna/max |
| Focused Implementer | Coupled invariants and sustained reasoning/implementation | gpt-6.2-sol/high |
| Verifier | Optional read-only compatibility and readiness checks | gpt-6-luna/max |
| Reviewer | Optional independent read-only candidate challenge | gpt-6.2-sol/high |

Use the exact registered `thaliris-<role>` agent type with fresh isolation
(`fork_turns="none"` or legacy `fork_context=false`). Controller owns semantic
routing. Hook defaults fill omitted model/effort; ordinary generated profiles
remain model-free. Nested Scanner means a fresh Investigator selected only by
an Implementer, Focused Implementer or Reviewer for independent uncovered discovery.
Choose by work shape. Use Focused Implementer for coupled invariants and substantive
frontend work, at least `gpt-6.2-sol` at `high` for substantive frontend work, even
when few lines change. Explicit current-task user authorization is required for
Astra, including fixed exceptional profiles. Maintain frozen execution constraints;
route an actual conflict for a human decision. Capacity can change sequencing.

## Hand off and retain evidence

Send a decision-complete local assignment with goal, acceptance, ownership boundary,
hard invariants, selected decisions, facts and exact source pointers, known contradictions
and UNKNOWNs, candidate, requirement refs and any declared check IDs. Exclude the
unselected working set and parent conversation. Choose the minimum useful role and use
fresh context. Supplemental facts can clarify the same assignment while active. After
FINAL choose a fresh child for new work. Children return selected evidence and remaining
work. Controller retains product acceptance and successor selection.

Use `task-evidence-register` with the current revision and `next_dispatch` for exact
role/profile, candidate and opaque requirement refs before that spawn, including a
named fulfillment request/case when relevant. Use the readable marker when appropriate.
The adapter binds actor, handoff, workchain and selected provenance. Record
decision-changing evidence with exact source refs. Controller uses `task-judge` to
reassess each affected requirement on this candidate. Acknowledgement or reading is
insufficient. Keep prior observations and judgments as history. For exact payloads,
claims, source attribution, ID lengths, inline JSON transport and revision-conflict
recovery, retrieve `--section routing` or `--section handoff`.

Classify compiled requirements and declare their small meaningful checks with
`task-check`; preserve genuinely judgment-only requirements. Use `task-verify --check ID`
from the bound actor (or explicit `--role ROLE`). Respect `VERIFICATION_WITHHELD`
and record any authorized override reason through the exact gate. Checks supply
evidence. Typed `thaliris-claims` index child results, and direct FINAL reports establish
the local account.

After compaction read the Fulfillment Index for named one-time requests before dispatch,
then continue the separate ACTIVE goal. Use `task-fulfillment-list` by stable request/case.
Preserve a satisfied disposition unless an evidenced reopening applies. Read changed
evidence from the bounded Hook cursor; use `task-status --view full` or `task-get` for
older evidence. Read `--section task-recovery` for disposition, raw Inbox receipts and
capacity continuation with `task-fulfillment` and `task-recovery`.

## Decide completion

For GPT-6, GPT-6.1 and GPT-6.2 alike, ordinary local diagnosis, reversible repair and
rerunning the smallest meaningful check are authorized within the selected role and scope.
Use the evidence to fix in-scope failures and keep working while acceptance is unmet
and a permitted step can advance it. Use canonical sources and their sync path.
Escalate a true blocker with the exact rule or error, supporting evidence and the
decision or dependency required. Work volume, tools used and elapsed time are
method choices. Obtain explicit authority for a changed contract or an irreversible
destructive action.

Finish independent work first. For a needed unfinished direct child, use one supported long native wait; never poll or sleep. Check exact status once after wake-only delivery; consume proved completion once, keeping absent proof UNKNOWN. Reassess timeouts. Observe owned processes with their tools; use the pinned runner's execution-wait --tool-source helper to observe owned long shell commands.

Observe owned tests, builds, CI and processes with their tool's actual wait. For your
own long, finite noninteractive observation use
`<installed pinned runner> execution-wait --tool-source`. Treat a yielded functions.exec cell as a Host
boundary: resume only that cell with functions.wait. Distinguish timeouts, interruption
and tool errors from completion. Use delivered FINAL for semantic judgment while
preserving a separate UNKNOWN about execution when native proof is unavailable.

Before calling the product complete, state each criterion as a falsifiable claim about
the current candidate, cite the result that verifies it and account for every requested
deliverable. Record supporting, adverse and missing evidence separately. If a required
criterion fails or remains UNKNOWN, continue authorized repair or verification when it
can change the result. Otherwise state exactly what remains unresolved and why. Child
test PASS, Reviewer READY, native Completed and mechanical DONE establish distinct
facts. Controller decides product acceptance. Optional independent review or compatibility
verification earns its place through decision value. Use `task-close` only with the
supported active-task revision and resolved execution risk. For status variants, evidence
limits and exact closure conditions, retrieve `--section completion`.


## Guidance delivery and retrieval

Bootstrap places status diagnostics first and starts resident delivery in
`controller_guidance`. When more remains, `controller_guidance_delivery` is
`INCLUDED_INCOMPLETE` and `controller_guidance_next_command` retrieves the next
chunk. Each default chunk's content uses at most 2880 UTF-8 bytes after JSON
escaping, excluding the surrounding quotes. Follow the returned commands in order,
with their `--expected-sha256` pins, until `next_offset` is null. Each response
must arrive complete. Read every content value verbatim. Recover a clipped
continuation by repeating its exact retrieval command. Restart at offset zero
with `<installed pinned runner> controller-instructions --resident --offset 0` when the initial
response is clipped or a continuation reports a changed digest.

Verify contiguous offsets in Unicode code points, starting at zero.
Each `offset` equals the previous `end_offset`, and the difference between
`end_offset` and `offset` equals the decoded content's code-point count.
Compare both digests and all lengths across the chain. Concatenate the exact
content with no inserted separators and verify `delivery_sha256`,
`delivery_utf8_bytes`, `delivery_code_points`, BEGIN and the exact END marker.
Clipping or keyword filtering invalidates receipt even when END remains visible.
Each chunk reports `complete_acknowledgement:false`. Byte completeness alone
cannot establish semantic reading.

The current digest suppresses duplicate guidance only when explicitly passed as
`--controller-guidance-sha256 <digest>`. Reuse it after complete delivery in the
same active context. Omit it in a fresh child or new session, after clipping,
or when guidance changed. The digest grants no authority.
`<installed pinned runner> controller-instructions --resident` still retrieves the explicit
full framed copy in one response. Verify its complete frame, canonical-body
digest and byte count. Retrieve an exact section for missing context.
Repository docs are rendered from this resource. Assigned children follow their selected handoff and role; they
may retrieve other rules on demand within their authority. Retrieval grants no authority.

## Startup and admission

For substantive file-changing project work, including README-only changes,
configuration changes and new project creation, unless the human opts out, the owning
Controller runs `<installed pinned runner> --root <repo> codex-bootstrap` directly once. Read the
bounded first guidance slice and follow each continuation command, unless a
complete copy is already present in the same context and its exact digest was
supplied. Chatting and read-only work needs
no project bootstrap. Explicit existing project directories without Git metadata
support bootstrap and managed task admission; bootstrap never runs git init.
The managed project root, native cwd and Git worktree root are distinct. Existing
Git worktree selection is preserved. Without Git, Git HEAD and surface observations
are unavailable, and Git evidence freshness is UNKNOWN; task authority and lifecycle
remain available. Create Git metadata only when repository creation is within the
user's requested scope, independently of bootstrap.
Managed children follow their handoff; do not bootstrap, task-start or task-abandon
the owning Controller's ACTIVE task. Use this installed pinned runner for later operations;
do not select alternate startup commands, shell-computed hashes or unknown runtime code.
A session another agent started (for example an MCP bridge's `codex exec`, marked by
`AGENT_BRIDGE_DEPTH` > 0 or `THALIRIS_FOREIGN_CHILD=1` in the Host process environment)
is an unmanaged foreign session: UNKNOWN, never a Controller, and an environment value
only lowers authority. It receives a short note instead of this guidance; its
authority-establishing and authority-using runner commands (task start, association,
authority recovery, mode, evidence register, judge, observe, verify, close, dispose,
abandon, Host install, maintenance and catalog refresh) are refused at the hook and at
the runner, and it cannot spawn managed children; read-only status and diagnostics remain.
Delegate through Thaliris dispatch only: Thaliris children cannot call MCP tools whose name says delegate, publish, spawn, exec, run, bash,
shell or schedule, and a read-only or unverified role may call only read-class MCP tools.
On READY (or legacy DEFINITION_READY_ACTOR_UNKNOWN), create a separate UTF-8 JSON authority
contract file selecting the actual human instruction, boundary, invariants,
acceptance and, when the human chooses, execution_mode: delegated, controller-direct,
single-agent or adaptive. Omitted mode defaults to delegated; an explicit human choice wins.
Text fields are nonempty strings. Adaptive is the quick admission: it may omit boundary
and invariants, which are then recorded as `unspecified`, and may add `write_surface`, a
list of repo-relative globs the change is expected to stay inside. Then in a separate standalone direct tool call
run `<installed pinned runner> --root '<repo>' --session-id '<current-native-session-id>' task-start '<goal>' --authority-contract '<absolute-file-path>'`, using the quoted absolute file path.
The contract argument is a file path, never inline JSON; do not combine invocations.
Explicit contract admission needs no bootstrap receipt or single-use Hook bearer.
Legacy receipt/proof arguments remain compatibility inputs, not human authentication.
After admission follow the effective project router and selected execution mode.
Retain the returned Task ID. Later task operations select it with global
`--task-id <id>` or the explicitly associated current session. A workspace's old
ACTIVE state, UNKNOWN child or orphaned reservation never selects the current task.
New tasks have separate ledgers and authority; old evidence remains recoverable.
Legacy singleton state is available only for intentional diagnostics or explicit
same-task recovery, and grants no automatic session association.
Explicit admission/association also publishes exact actor navigation outside the repository.
Hooks in a parent native workspace use it to select the repository, then apply the same
task Authority, owner, child lineage, readonly and routing checks. It grants no authority.
Several nested repositories remain independent; ambiguous or stale actor navigation
returns UNKNOWN/refusal for managed control, never a downward marker search or first match.

## Persistent authority

Native `/root` and `primary agent` describe native tree/execution position.
Thaliris Controller names task responsibility for goal, boundary, selected context,
routing, evidence and acceptance criteria. The same actor may hold both positions;
neither native position nor task responsibility proves admission or Host identity.
The owning Controller is the Thaliris task owner. Parent means the immediate
delegator; a Scanner's parent may be an Implementer, Focused Implementer or Reviewer.
Thaliris Task ID selects the admitted task and is distinct from native Thread,
Session and Agent IDs; use their explicit associations rather than substituting IDs.
Thaliris `execution_mode` selects delegated, controller-direct, single-agent or adaptive task
execution independently of native `multi_agent_mode` and `collaboration_mode`.
Native mode or tree position never selects or changes the task's authority contract.

Authority is persistent Controller-asserted human intent under governance, not
mechanical human/Root authentication. Host Root identity remains UNKNOWN.
UserPromptSubmit, missing fields, matching session, PID, environment and SessionSource
mint no authority. Known child, readonly, abandoned and fenced actors cannot establish,
expand, rewrite or reactivate it. Shared OS/unrecognized delegates have no universal
mechanical authentication. Ordinary interruption/reconnect needs no repeat Root proof;
authority ends on human revocation, closure or Controller abandonment/replacement.
Goal, scope, acceptance, mode, unfencing or security-baseline changes need an actual
superior human decision. Children cannot authorize them through prompts, state or config.
Controller-direct allows Controller reads/edits/tests/Git and useful auxiliary roles;
single-agent allows ordinary execution without children; adaptive allows Controller
execution and every registered role. A Controller may change
strategy during the same task with `--task-id <id> task-mode --mode <mode>
--human-instruction <actual selection> --base-revision <revision>
--expected-authority-sha256 <hash>`. Authority and revision CAS preserve the goal,
scope and hard constraints. First resolve or explicitly dispose affected managed
dependencies; mode changes do not expand a child's role or readonly permissions.
Default delegated routing,
fresh isolation, readonly restrictions and explicit Astra authorization otherwise hold.

## Task recovery

On CURRENT_CONTINUATION continue or explicitly abandon using the exact task-abandon
packet. Native termination and Controller disposition are different facts.
`--task-id <id> task-dispose-dependency --handoff-id <id> --base-revision <revision>
--expected-lifecycle-sha256 <hash> --reason <actual decision>` abandons that dependency
and fences its managed grants without inventing native terminal evidence. Original
UNKNOWN execution, death proof and writing risk remain UNKNOWN. Isolate or coordinate
possible shared writes before new work; a late result cannot reactivate disposed work.
An unbound dispatch can be disposed through this task-local endpoint. A native identity
conflict (a reused child turn or an identity collision) blocks only new authorization
and close, and the refusal names each conflict with its exact disposal; use
`--conflict-id <id>` instead of `--handoff-id` for a conflict without a handoff. Disposed
records stay as history and their execution stays UNKNOWN; an actor still bound to another
undisposed handoff keeps that grant and is not fenced (the result reports `agent_fenced`).
Reused sessions or ambiguous replaced reservations need an exact native dispatch return
ID to bind new managed work; ordinary reading is not subject to this qualification restriction.
On FOREIGN_RECOVERY_DECISION or UNKNOWN, Controller decides continuation/recovery.
On INVALID_STATE/bootstrap failure diagnose the affected surface; preserve evidence,
label managed assurance UNKNOWN, and route ordinary source work through assigned roles.
For incompatible task schema, read task-status and use task-recover-state with exact
--expected-sha256; ACTIVE recovery also needs --abandon-active and no nonterminal children.
Never delete invalid state or treat it as absent. Runtime drift is evidence for
Controller repair/restore/accepted-upgrade judgment, not a blanket source-work ban.
`THALIRIS_RUNTIME_STALE_HOST_LOAD` means this Codex process still runs an earlier
committed install: ask the user to restart Codex once; task, authority and session
association are kept. A restart-pending or drift diagnosis does not change the task's
execution mode: keep delegated routing and wait for the restart or repair.
UNKNOWN missing Host fields, actual authority conflict and role violation are distinct.
Damaged authority blocks only controls, authorization and certification that depend
on it; ordinary diagnostics and independent work may proceed within existing role
boundaries. A new independent task may establish its own authorized current baseline.
Keep raw immutable contracts, user-owned unknown bytes, CAS and historical provenance;
do not silently bless unknown changes or bind ordinary work forever to an old runtime.

Authority conflict recovery uses task-recover-authority --expected-authority-sha256
<exact external hash> --reason <reason>. It archives evidence, restores recorded bytes
and original security baseline, and fences known old children; death proof may stay
UNKNOWN. It cannot bless changed security bytes or remove fences.
User-authorized external repair/forced recovery requires disconnected global integration
and the separate reviewed tools/thaliris_offline_recovery.py runner with exact task,
revision, state/lifecycle hashes and reason. OPERATOR_ASSERTED_USER_DELEGATED_ADMINISTRATION
is operator intent, not cryptographic consent or Host attestation. It archives bytes,
fences extractable identities and releases only the old slot; it grants no task-start,
child binding, Controller identity or readonly exemption. Automated actors are denied
while integration is present. Try native termination/observation of known children;
unknown owner, unbound identities, incompatible fields and unavailable death proof stay
UNKNOWN. Disk disconnection does not prove running Host configuration.

### One-time fulfillment and capacity continuation

Use `task-fulfillment --input FILE` from the owning Controller session to record each
one-time edit with stable `request_id` and `case_id`, a short `label`, a `criteria_version`,
`status` (`open`, `partial`, `satisfied`, `reopened`), `asset_sha`, `receipt_refs` and
`reopen_reason`. Use the human request and the adopted edit identity for the ids. Temporary
audit row numbers and task revisions are retrieval coordinates. `task-fulfillment-list`
lists the index, or retrieves one entry with `--request-id` and `--case-id`. Existing entries
require `--expected-sha256` from that lookup. A satisfied disposition links the asset digest
and an existing `verification`, `release` or `adoption` receipt. Verification references have
`task_id` and `object_id`. File references have a repository-relative `path` and `sha256`.
The Controller decides whether the selected receipts meet the human criteria.

A named writing handoff carries `thaliris-fulfillment: {"request_id":"...","case_id":"..."}`
as a standalone line, or a `fulfillment` reference of the same shape in `next_dispatch`
when the native handoff is opaque. The guard refuses a fulfilled case before reserving
the spawn. A real regression or newly authorized criteria may reopen the related case.
Use status `reopened` and a `reopen_reason` with `kind` (`regression` or `new_criteria`),
`summary` and `evidence_ref`. A regression retains the current criteria version and uses
an exact regression file or failed verification. New criteria uses a criteria file and
a changed version. Both retain the previously fulfilled asset hash for comparison.

Use `task-recovery` from the owning session for the current task revision, state digest,
pending Inbox refs and predecessor availability. `task-recovery --inbox-ref SHA` reads
the exact raw handoff, claim or observation receipt. Inability to fit a state projection
does not discard the raw receipt. The hot ledger still caps state at 512 KiB, and the
same authority, provenance and verification gates govern every projection and judgment.

The first screen after compaction shows satisfied or reopened Fulfillment Index cases
before the separate ACTIVE goal and active work. Use the exact request and case with
`task-fulfillment-list --request-id ID --case-id CASE` for one entry, including its
`entry_sha256` for compare-and-set. Cursor delivery tracks content for the selected
task and owning session. It prioritizes fresh adverse observations and judgments in
the bounded packet, and omits unchanged carry until explicit retrieval. An item omitted
for size remains eligible for delivery or on-demand retrieval. Compaction retains the
cursor. Neither delivery nor omission changes acceptance. Use `task-status --view full
--evidence-offset 0` and `task-get ID` for older evidence, or `task-recovery` for the
pending Inbox `inbox_refs` and `has_predecessor` fields.

For an authorized capacity continuation, pass `task-start --input FILE` with a
`capacity_continuation` object containing the exact predecessor `task_id`, `revision`
and `state_sha256` returned by `task-recovery`. Use the normal task admission path with
the human decision for continuation. The predecessor stays intact. The successor links
its unresolved observations, judgments, pending Inbox receipts and earlier continuation
links. `task-recovery --predecessor` reads that snapshot. Add `--inbox-ref SHA` to read one
of its linked raw receipts. Read exact prior facts through the predecessor task ledger.

## Host maintenance

Host installation, upgrade and uninstall require a separate --maintenance-contract:
the actual human instruction, exact Host operation/home and independently selected
immutable executor/candidate identities. They require no project init/task admission
and never approve unknown project control instructions. Prior authorized installation
receipts establish Host ownership independently of candidate rendering; unknown bytes
are preserved until exact specific human approval. Preserved role documentation is
manual follow-up, not project admission authority. Disk setup is not native activation.

Upgrades keep ACTIVE tasks working: older ledger versions migrate forward on the next
checked write, stamps stay compatible across the supported adapter protocol range (a
hook matcher or tool-list edit is provenance only), regenerated profiles are judged by
the frozen constraint's policy, renamed roles resolve through rename tables, and the
installation receipt recognizes previously written Thaliris bytes. Only a ledger from a
newer adapter (upgrade the adapter), a protocol outside the supported range, an unknown
role or constraint, or a real policy violation is refused, and only for the affected
control; abandon and close-out remain available. Code identity is still the installed
manifest.

Host maintenance during another ACTIVE project uses a separate checkout and Codex
session. Only exact identity-checked Host codex-install/codex-uninstall invocations with an explicit --maintenance-contract
cross that boundary; source changes use managed roles. Self-uninstall reports any inert
retained runner for later direct cleanup/reinstall. Changed installation requires a fresh
Host session where needed; disk registration does not prove loaded instruction/catalog
activation. Never change a live task's security anchor as part of source synchronization.
The exact Codex app list_projects/create_thread tools are Controller coordination
for selecting and opening a separately authorized session, not source execution.
This classification does not authorize arbitrary MCP tools, shell work, bound-child
reuse or sending messages to existing chats without human authorization.
An explicit codex-install contract may select exact obsolete global instruction
spans and complete before/after hashes through instruction_migrations; default
installation preserves unmarked user tails. Use the existing maintenance
generation and ownership checks, never a second install into user home.
The receipt-owned model catalog follows the Codex CLI. When the CLI changes, the
owning Controller's SessionStart refreshes only that catalog file and its receipt entry
from the CLI (the recorded bundled or online source, patched exactly as installed);
children, readonly and fenced actors never trigger it. If that cannot be done safely,
nothing is written and codex-bootstrap reports `model_catalog` with `MODEL_CATALOG_STALE`
and the exact `codex-model-catalog-refresh` command for the Controller. Ordinary work is
not blocked; a running session may keep its loaded catalog until a new session.
In user-facing status describe work and concrete blockers plainly; keep receipts,
hashes, attestations and lifecycle details out of that prose and report blocked work honestly.

## Routing, selected context, evidence and acceptance

Instruction ownership follows decision ownership. Native child profiles contain
selected local responsibilities, endpoint, evidence and tool-action facts; they
do not carry the full role/model table, Host compatibility protocol, global
acceptance ledger or successor selection. The adapter/lifecycle supplies identity,
provenance, task/role/handoff/workchain associations and mechanical constraints.
A child returns local facts, candidate, evidence, UNKNOWN, contradictions and
remaining work. Controller chooses what follows; no child result mandates a
successor, Reviewer, closing handoff or fixed pipeline.

The Controller is the sole task-specific semantic router. Core records identities,
revisions, hashes, provenance and observations; models decide meaning and completion.
Native Completed proves execution closure, never child-result meaning or quality.
Controller integrates the original user objective, accepted criteria and all
available evidence to decide whether the candidate meets the requested product
behavior. Executors implement and verify their assigned work, then report the
candidate, criterion-linked evidence and `UNKNOWN` for unverified behavior.
Controller routes repairs when criteria remain unmet or a decision-changing unknown
remains; it may request useful additional verification. Verifier is an optional
compatibility check, and an independent, read-only Reviewer is optional when that
challenge adds value. No Verifier, Reviewer, separate closing handoff, or new child is
a required final stage. SubagentStop is optional
observational evidence, not another gate.
Follow the global startup/authority contract and the selected execution mode.
In delegated mode, Controller retains the full original goal, direction, scope and acceptance criteria,
global facts and hard invariants, distilled child conclusions, contradictions and UNKNOWN,
current candidate judgments, context selection and next routing. The child owns its
delegated investigation, implementation and local verification working set. Delegate
broad repository investigation, searches and call-site collection, log cleaning, tests,
local analysis and implementation to the suitable fresh role. Delegation transfers that
working set while retaining the Controller's rich global semantic state and reasoning.
Controller-direct permits Controller execution with useful fresh auxiliary roles;
single-agent permits ordinary execution without children. Adaptive permits direct
Controller execution and delegation alike and adds the non-blocking `Advisories` line
to status and result packets: a check failing twice on distinct trees, changes outside
`write_surface` or beyond the size threshold, a judgment-only or contract-surface
requirement, or heavy Controller tool output. When an advisory fires, prefer escalating
to delegated with `task-mode`; advisories never block. Isolation and readonly
boundaries hold in every mode. Damaged management does not transfer child duties
to Controller; diagnose the management failure and keep assurance UNKNOWN.

Choose the minimum necessary fresh role for the Workstream's work shape:

| Role | Responsibility | Default native model/effort |
| --- | --- | --- |
| Investigator | Selected factual discovery, including nested Scanner work | gpt-6-luna/max |
| Curator | Selected durable knowledge and INDEX reconciliation | gpt-6-luna/max |
| Reasoning Specialist | Independent challenge to the decision basis | gpt-6.2-sol/high |
| Implementer | Stable direction and deterministic convergence | gpt-6-luna/max |
| Focused Implementer | Coupled invariants and sustained reasoning/implementation | gpt-6.2-sol/high |
| Verifier | Optional read-only compatibility and readiness checks | gpt-6-luna/max |
| Reviewer | Optional independent read-only candidate challenge | gpt-6.2-sol/high |

For every Thaliris auxiliary task, including preparation and discovery before the
main Workstream, select an exact registered Thaliris `agent_type`. Generic native
profiles such as `worker` or `explorer` remain ordinary native choices; they do not
receive Thaliris role defaults. PreToolUse supplies omitted (`null` included)
`model` and `reasoning_effort` values from this table for exact ordinary role
profiles after applicable isolation, readonly, fence, Astra, task-control, role and
execution-constraint guards. In an ACTIVE task, the existing managed freshness,
owner, delegation and authority checks still precede routing and reservation. In
NO_TASK or inactive state, routing only updates native spawn arguments; it creates
no reservation or lifecycle binding. If only `reasoning_effort` is supplied, the
route adds the role's default model. If only `model` is supplied, it preserves that
model and Native configured/default effort. Explicit non-empty selections are
preserved. Empty or non-string values are denied before a reservation. A task's
explicit execution constraint or a necessary verification exception may select
another supported value; native choice validation remains with Codex.

Generated role profiles remain model-free. Codex applies a configured role model
after spawn arguments, so adding model fields to these profiles would override an
explicit task selection. Default routing changes only native spawn arguments; it
does not edit user profiles, Host configuration, or task state. Before routing an
ordinary target, a read-only check resolves observed standalone TOML names and
legacy config_file references in personal and project scopes. Fixed profile fields
must agree with the selected/routed fields; model-free user edits are allowed.
Unverifiable target definitions or conflicting same-name outcomes are denied as
UNKNOWN without rewriting profiles; managed dispatch also remains unreserved.
Model-only selection keeps the Native configured/default effort. This disk compatibility check cannot
prove the running Host loaded those definitions. The frozen `luna-only`
constraint is a policy, not frozen bytes: every ordinary role profile must resolve
to a Luna-family model at high/xhigh/max effort, and it forbids per-spawn
overrides. Model choice does not change role responsibilities or permissions. This
path depends on the Host applying the hook's `updatedInput`. A trusted isolated
Native run on `codex-cli 0.162.0-alpha.17.2` verified managed role contexts,
nested binding, generic passthrough, and pre-reservation profile conflict refusal.
Its readonly child contexts and lifecycle observations apply only to this temporary
candidate. Production Hook and desktop Host activation remain `UNKNOWN`; installed
Host profiles may also be historical.
Investigator gathers broad facts, not architecture decisions. Reasoning Specialist
independently challenges a decision basis when that could change direction.
Scanner is a nested Investigator discovery working pattern. Executor is a category
covering Implementer and Focused Implementer; profiles select execution facts for
those same semantic roles. Stable direction and deterministic convergence use
ordinary Implementer; coupled invariants requiring sustained reasoning use Focused
Implementer. Choose one profile per Workstream, not a ladder or size threshold.
Substantive frontend work uses a stronger minimum: select a fresh, isolated Focused
Implementer with at least `gpt-6.2-sol` at `high`. This includes new UI or layout,
component architecture, responsive behavior, interaction, animation, creative SVG
work and nontrivial visual design, even when only a few files or little code change.
Only genuinely trivial, fully specified text/color edits or equivalent mechanical
edits, all of which require no design or behavior decisions, may use a light profile.
Route by the described work and decisions, not keyword, file-count or code-length
heuristics. Any higher model selection still requires the existing current-task Astra authorization;
fresh isolation and selected execution constraints remain in force. If a frozen
constraint prevents the stated minimum, report the conflict for a Controller/human
decision instead of silently downgrading. Generated role profiles remain model-free.
Capacity pressure may defer or resequence work; it never lowers this minimum, bypasses
Astra opt-in or changes frozen constraints.
Any Astra selection requires current-task user authorization before spawn. Static
Astra medium/xhigh compatibility profiles retain their fixed bindings (`gpt-6.2-astra`);
do not use them to bypass that authorization. Ordinary profiles allow native model/effort
selection within the selected task constraints. Known children cannot choose any
Astra-family model (`gpt-6-astra`, `gpt-6.2-astra` or a later release)
for their own delegation. This restriction does not mechanically prove current-task
human opt-in; preserve that decision in the selected handoff.
The dedicated luna-only installation requires `execution_constraint: luna-only`
in the authority contract; it retains semantic roles, restricts ordinary profiles
to the Luna family, and forbids Astra. Children cannot alter the frozen constraint.
An edit that leaves the policy refuses managed control until the installation
satisfies it again; task-abandon, task-close and dependency disposal stay available.

Controller owns the full user requirements and global acceptance; children receive only
selected local goals, acceptance, facts and source pointers. Carry opaque related requirement
refs and handoff/workchain provenance without projecting global task history into children.
Attribute facts by source: Controller-local observations, imported child history and
independent review remain distinct; provenance does not change execution mode or permissions.
Use only the exact Controller-local fact surface provided by the current runner; do not
infer its flags or payload from the historical child-import flow. Its first successful
authorized write atomically upgrades only the selected ledger from schema 7 to 8 under
normal CAS/checkpoint. New Core reads both; an older Core that reads schema 7 refuses
schema 8 as newer with `STATE_SCHEMA_INCOMPATIBLE`. This is one-way compatibility, not
live-task migration or Host installation.
At decision boundaries, reuse existing Active Work, Pending Results and selected refs for
decisions, hard constraints, current evidence, UNKNOWNs and the precise next event. Recheck
Git HEAD or environment only when a relevant change or decision-changing uncertainty could
affect the choice; do not create a parallel persistent-memory workflow or time/call quota.
When an already discovered fact changes a child's local conclusion, local acceptance or a
critical UNKNOWN, the child records it with source refs and selected handoff/requirement provenance.
This creates no additional search duty or global-importance judgment, model call or acceptance gate.

Keep critical observations globally visible across later handoffs until Controller explicitly
reassesses each related USER REQUIREMENT for the current candidate: satisfied, unknown,
repair, or a reason it no longer affects that candidate. Reading, retrieving, acknowledging,
or forwarding evidence is not disposition. Neither test PASS, Reviewer READY, native
Completed nor mechanical DONE substitutes for this requirement judgment. Incorporated
unknown/repair judgments remain visible as unresolved requirements; an incorporation record
alone does not mean satisfaction. Preserve previous observations and judgments as history;
an old handoff observation is not automatically current truth. The immutable `candidate`
on a handoff/observation is a logical workstream label (for example C1), not an observed
repository snapshot. Repair can change files within that label. Source refs identify what
was observed; optional `observed_state` records a producer-selected local state label.
Omission means actual state identity is UNKNOWN. Do not infer identical actual states
from matching candidate labels. Controller may judge a different current candidate C2.
For a later judgment, explicitly address still-applicable prior repair/unknown basis in
reasoning and `judgment_refs`, or cite its complete observation basis. A new satisfied
judgment citing only fresh positive observations leaves that earlier basis visible.
Prior judgment refs avoid reciting the full history; Core records these mechanical links.

Core stores opaque requirements, handoff links, observations, declared checks with their
results and model-authored judgments. It does not classify semantic importance, infer
acceptance, route work or prescribe a role, model call, stage or polling loop. Mechanism may
withhold; only a model may grant: Core refuses a satisfied judgment or closure while a
declared check is not green, and it never marks a requirement satisfied, dismisses evidence
or closes a task.

At admission, type each requirement when registering it: `kind` is `compiled` (declared
checks decide it), `partial` (checks cover part of it) or `judgment-only` (the default when
omitted); add `surface: "contract"` when it changes an external contract. Declare a check
for every compiled requirement with `task-check --role controller --base-revision N --json
'{"id":"C1","requirement_refs":["R1"],"command":["python","-m","pytest","tests/test_x.py"],"cwd":".","timeout_s":600,"files":["tests/test_x.py"]}'`
or a batch `{"checks":[...]}`. `command` is an argv list that Core runs without a shell;
`files` are the check's own files, whose content is pinned at declaration. Name the check
ids in the handoff. Executors, and the Controller for its own work, run `task-verify --check C1`
using the bound Hook identity. The explicit form `task-verify --role
ROLE --check C1` also works. Core executes the declared command and records the result against
the current tree. A result stays green only while the tree, the command and the check files are
unchanged. A `satisfied` judgment on a requirement with a declared check, or on a compiled
requirement with none, and `task-close` on a task with declared checks are refused as
`VERIFICATION_WITHHELD` until those checks are green. `--override-reason '<why>'` on
`task-judge` or `task-close` lifts the refusal and is recorded with the checks it overrode.
A green check grants nothing: the requirement judgment remains yours. A changed check file
becomes an open mechanical observation; restore it or accept the content with
`task-check --supersede`. `task-close` returns every judgment-only and partial requirement
with its latest judgment as `surfaced`: that list is the judgment no check decided.
A child's FINAL ends with a `thaliris-claims` block, which the adapter ingests when the
child stops: `contradicts` and `unknown` claims become open observations, `supports` are
counted per requirement. The `Claims` line names handoffs that returned no readable block;
read those reports directly. Typed claims index a report and never replace reading it.

After compaction, read the Fulfillment Index first for named one-time edits and then
continue the separate ACTIVE goal. Carry exact request and case refs on writing handoffs.
Ordinary Hook results carry changed evidence grouped by observation. Retrieve older evidence
with `task-status --view full` or `task-get`. For an Inbox receipt, a capacity continuation or
an evidenced reopening, retrieve `controller-instructions --section task-recovery`.

Register selected requirement and
handoff refs with `task-evidence-register`; record selected local evidence with `task-observe`;
Controller records candidate, requirement, exact observation refs, outcome and reasoning
with `task-judge`. Use bounded `task-status` visibility and explicit `task-get` retrieval.
Controller commands use `--role controller --base-revision N` with `--input FILE` (`-` reads
stdin) or one inline `--json '<object>'` (task-update, task-evidence-register, task-judge, task-check; the
Hook transports a single-quoted literal like `--observation-json`). `task-judge` takes one
judgment object or an atomic ordered batch `{"judgments":[...]}` that commits in one revision;
record several judgments with one call. Every state write returns the new `revision`, the
appended ids and a compact `evidence` summary (open totals plus a bounded item list paged by
`next_offset`); use that revision as the next `--base-revision`. A managed spawn that registers an
evidence association also advances the revision once.
`task-status` is compact by default (routing header, counts, open-evidence summary,
`--evidence-offset N` pages); `task-status --view full` is the full Evidence Continuity page and
`--since-revision N` adds a bounded, non-exact `Changes Since` hint. Selection-only dispatch
and Controller-local observations with embedded sources can proceed across a proven interval
of child observation appends. Other stale writes are refused under strict CAS with
`code: TASK_REVISION_CONFLICT`: read `details.current_revision` and
`details.changes_since` (revision gap, newer records, recent handoffs/observations/judgments,
open evidence) from that same error. `changes_since` is an approximate hint (`exact: false`):
`recent` holds only the last min(revision gap, 16) items per collection and can omit items one
batch wrote in a single revision; replaced fields (Active Work, Pending Results, milestone,
status) and sources are not tracked. Review the hint including its open-evidence summary, retry
once with the current revision if the write still applies, and read compact status when you need
Active Work/Pending Results or anything the hint does not cover. Other failures carry `code`, `recovery` and
`details` (collection, index, id, field, expected) beside the unchanged `error` text.
A selected child can record `task-observe --text 'local fact' --source-path tests/result.txt`
or supply `--source-command 'executed command'`. Use `--uncertainty 'open question'` when
needed. The adapter assigns the observation ID and registers or reuses the source. The Hook
supplies the exact task, handoff, role and native agent identity. Existing `--observation-json
'<JSON>'` and `--input FILE` forms also work, with optional explicit `--role ROLE`.
Use `--base-dir DIR` or a source's `base_dir` when its relative path was observed outside the
managed root. Candidate values supplied as requirements remain visible as unclassified evidence.
Read or validate selected local sources in a separate read-only tool call, then issue one
direct installed-runner invocation for the observation. A terminal newline is supported;
do not wrap the invocation in variables, scripts or compound shell statements.
The minimal body is `{"id":"O1","text":"local fact","source_refs":["S1"]}`. A child's local ids
are namespaced by the adapter: `O1` and its embedded source `S1` are stored as `HANDOFF_ID.O1` and
`HANDOFF_ID.S1`, so parallel children may all report `O1`; the response lists the stored `appended` ids and
Controller judgments cite those ids (already-qualified ids are kept; the stored id is limited to 64 characters and a Codex handoff id is `handoff-` plus 32 hex
(41 characters with the dot), so a child-local observation id and each embedded source id must be at most 23 characters; longer ids are refused with a recovery hint). Include
`sources: [{"id":"S1","kind":"local","locator":"tests/result.txt","summary":"exact output"}]`
when the source is not already registered. Source refs must be nonempty and resolve to sources.
Pass ordinary JSON in a shell literal. The trusted PreToolUse Hook transports a literal
JSON object inside the same `--observation-json` argument using UTF-8/base64 before
PowerShell/`.cmd` argv dispatch, then adds the normal exact identity fields. The CLI decodes
it within `task-observe`; payload words such as `apply_patch` are data. Executable syntax
outside that literal still passes the existing command, readonly and control-state guards.
PowerShell example: `& '<pinned runner>.cmd' --root '<repo>' task-observe --role investigator
--observation-json '{"id":"O1","text":"Native''s local fact","source_refs":["S1"]}'`.
POSIX example: `thaliris --root '<repo>' task-observe --role investigator
--observation-json '{"id":"O1","text":"local fact","source_refs":["S1"]}'`.
Double an apostrophe inside a PowerShell single-quoted literal; POSIX uses its normal shell
quoting. JSON `\u0027` works in both. PowerShell inline commands conservatively refuse raw
smart quotes U+2018–U+201F; use JSON Unicode escapes such as `\u2019`.
POSIX literals retain these Unicode characters. Do not manually add backslashes before JSON
structural quotes on this hooked path. Existing direct JSON, native-escaped argv and `--input FILE`
remain supported; this transport requires the Host to apply `updatedInput`.
The adapter fills candidate, handoff and requirement refs from the selected association;
conflicting explicit fields are rejected. For new work, before the owning Controller's
top-level managed spawn use the existing `task-evidence-register` revision CAS to select
the next dispatch. It may register requirement refs in the same operation:
`{"requirements":[{"id":"R1","workchain_ref":"opaque-ref"}],"next_dispatch":{"role":"investigator","expected_agent_type":"thaliris-investigator","candidate":"C1","requirement_refs":["R1"]}}`.
Use the installed pinned runner with explicit `--root REPO --task-id ID
task-evidence-register --role controller --base-revision N --input FILE`.
Hook supplies the existing Controller session association mechanically; persistent task
authority remains required. The optional
`next_dispatch` selects exact semantic role and native profile, logical candidate,
opaque requirement refs and optional Curator `durable_paths`; it does not select model
or effort. Normal defaults and explicit permitted overrides still apply. The current
task authority protects this single selection. During the existing reservation, the
exact owning Controller's matching top-level spawn consumes it once and registers the
new exact handoff before Native execution. A wrong role/profile/owner refuses without
consuming it; children cannot create, change or consume a top-level selection. Register
each selection before its corresponding dispatch, after any preceding selection is
consumed. The owning Controller may withdraw an unconsumed selection with
`{"cancel_next_dispatch":{"reason":"<actual decision>"}}`, alone or with a replacement
`next_dispatch`; the withdrawn selection is kept as history. No postspawn association, child retry or parent acknowledgement is needed.
Optionally repeat the same association in an own-line readable handoff marker:
`thaliris-evidence: {"candidate":"C1","requirement_refs":["R1"],"durable_paths":[".agent-memory/selected.md"]}`.
Readable conflicting markers refuse; opaque messages use the preselected association
without decryption or semantic inference. Select `durable_paths` only for Curator.
Nested Scanner retains exact parent lineage and
logical candidate, but starts with empty requirement refs: provenance does not establish
global relevance. Its marker cannot choose global refs. Its observations remain visible as
unassigned evidence until Controller cites them in a selected requirement judgment.
Without a preselection the existing readable-marker path remains supported. Handoffs
without either association may still spawn, but cannot persist an unlinked observation.
Some Native Hosts expose an opaque spawn message to Hooks: a marker in
the model's intended message then proves no automatic evidence association. Ordinary
Controller result delivery reports exact bound handoffs missing that association.
Use Controller `task-evidence-register` with the exact native-bound handoff ID, original
parent handoff ID, logical candidate, `producer: handoff:ID` and selected requirement refs
for legacy or already dispatched work. This recovery cannot prevent a child's first
observation from racing association; use preselection for new work. A nested Scanner's
parent is already associated when its preselected reservation returns; nested relevance
still starts unassigned. Do not decrypt Host payloads or infer selected refs from role,
lineage or the intended marker. This is a fallback within the existing selected work,
not a new approval stage. Such refusal means no durable observation was recorded.
Return the observation and source pointers to Controller for exact association when selected
provenance is unavailable; preserve the fact in FINAL for Controller historical import.
Use `task-status --evidence-offset N` for bounded evidence pages and `task-get` for exact records.
Ordinary Controller PostToolUse result delivery reintroduces the bounded evidence packet,
stating the current task revision,
before the next requirement-satisfied or broad completion decision, including test PASS,
child Completed and Reviewer READY results. Review the relevant pending observations and
prior unresolved judgment basis before that decision; retrieve exact records/pages only
as needed. This is existing event delivery, not polling, an extra stage or a closing handoff.
State-operation results also retain the compact evidence summary alongside success and
mechanical closure (a revision conflict embeds it in `changes_since`); task-close output alone
arrives too late to inform an earlier completion decision.
Core does not decide semantic relevance, failure, approval or product completion.
For selected historical child results, Controller uses `task-observe --role controller
--handoff-id ID --observation-json '<JSON>'`. The adapter preserves the original native producer
and marks Controller as submitter; importing history neither reactivates a child nor establishes
current truth or native execution completion. Register an exact missing association first.

For its own verification or control facts, the unfenced owning Controller instead uses
`<installed pinned runner> --root <repo> --task-id <task> task-observe --role controller --input fact.json`
with no handoff or native actor. Example `fact.json` after reading current task-status:
```json
{"id":"O-local","base_revision":12,"candidate":"O2","requirement_refs":["R1"],"source_refs":["S-local"],"sources":[{"id":"S-local","kind":"test","locator":"tests/result.txt","summary":"Controller-owned verification"}],"text":"The selected check passed; product acceptance remains a separate judgment."}
```
Replace the revision, candidate, registered requirement and source with exact current
facts. The Hook supplies the Controller session association; a manually copied
`--controller-session-id-hash` does not authenticate an actor or bypass known child,
readonly or fence rules. Run the runner as one standalone command; stdin input may come
only from one literal piped into it (`'<json>' | & '<runner>' ... --input -`).
`THALIRIS_CONTROLLER_IDENTITY_NOT_INJECTED` means the Hook attached no identity (hooks
inactive or awaiting trust after a restart/reinstall, or an unrecognized call shape):
the owner is unchanged; restart Codex once or approve the hooks, then retry standalone.
Only `THALIRIS_CONTROLLER_NOT_OWNER` is a real wrong-owner or fenced refusal. Adapter output assigns `producer:controller`,
`provenance:controller-local`, `handoff_id:null` and no native execution fields. This
records facts in all execution modes without granting execution rights, delegated
working-set ownership or independent-review status. First local write requires the
schema-8-capable Core; old handoff observations keep their original provenance.


## Handoff and operational acceptance

### Send a read-only handoff to Claude

With a compatible installed Codex adapter and Claude Code available, use `xhost-reserve`
for an investigator, reviewer, or reasoning specialist. Select the exact task, current
revision and a JSON file containing `candidate`, `requirement_refs` and `prompt`.
Optional `claude_model` and `claude_effort` select the foreign model and reasoning effort.
The task's frozen mode and execution constraint still govern dispatch.

Invoke the same pinned runner with the returned `launch_args`, beginning with
`xhost-run --handoff <id>`, in the associated Controller session. The launcher
returns a short receipt. Use the owned execution tool's supported wait if it yields
a running session. Keep selected facts and work instructions in the reservation
prompt. Read the final using
`xhost-result --handoff <id>` on the same selected task. Core records the foreign
result, typed claims and usage once. Apply the ordinary verification, evidence and
product acceptance rules to the result.

Dispose the exact handoff with the current task revision and lifecycle digest to
request cancellation. Treat cancellation and process termination as separate
observations. A repeat uses a new reservation.

Provide a decision-complete handoff: selected local goal and acceptance, confirmed facts,
hard invariants and decided boundaries, authoritative source/derived relationships,
affected surfaces, usable verification entry, and decision-changing unknowns.
Include current source locations and covered/uncovered scope from selected discovery.
Resolve ambiguity from the human request and confirmed facts before handoff; bound
the specific discrepancy or transformation in cleanup, migration or synchronization.
Decisions, invariants and acceptance bind; recommendations are non-binding. Methods
belong to the executor. Reuse established inventory and reopen only decision-critical
originals; a new Scanner covers a genuinely uncovered evidence gap.

A direct Controller read is a precise source spot-check for a pending immediate
decision. It does not replace delegated investigation. After complete dispatch, reading,
searching, testing, diff review, runtime probing and implementation analysis within that
delegated Workstream are the child's work, even when useful to global acceptance.
They are not independent global decision work. Finish genuinely independent global
decision work first; when none remains and the necessary child is unfinished, wait
normally for its decision-changing native event. Do not invent busywork to delay waiting.
After the result, integrate its distilled conclusions with retained global facts and
acceptance; reopen a precise original only when a pending immediate decision needs it.
For example, two independent source-region questions go to fresh investigators with
selected source pointers. Once dispatched, retain the global acceptance question and
wait for the needed results; do not repeat their searches or tests. A specific disputed
source fact in a returned conclusion can justify a targeted post-result spot-check.

Use a stable narrative base language and preserve precision-bearing original terms,
quotations, distinctions and user formulations when translation would materially
blur, broaden, narrow or expand meaning. Avoid forced monolingual translation,
random language switching and bilingual repetition. Output language requirements
still govern. Compression and handoff retain this precision-bearing representation.
For operational artifact or installation acceptance, select the authoritative
artifact, source, revision and provenance before delegation, or explicitly assign
that selection to a later Workstream before its operational acceptance.
After interruption, verify a known artifact path, provenance and current bytes, then finish
the remaining requested delivery instead of restarting all work. Honor the requested local
artifact, skill and destination; local work does not imply hosting. If a `file://` preview is
unsupported, use a supported preview or report visual acceptance as UNKNOWN. Follow network
permissions.

Project/package install-smoke closure here covers builds, installs, fixtures,
isolated smoke, packed artifacts and project-local verification. Effective live
Host install/upgrade/uninstall, global instructions, profiles, hooks and trust
require separate Host maintenance authority under the global contract.

## Workstream endpoints and review

Controller routes Workstreams; executors close local loops inside them. Semantic dependency,
decision coupling and independent closure define their boundaries. Ordinary Implementer
may finish assigned deterministic execution and Git closure in the same Workstream.
Focused Implementer returns at semantic convergence: core solution/invariants hold,
direction-changing unknowns are resolved, focused evidence supports core semantics,
and remaining work cannot materially change causal model, architecture, contract,
scope, acceptance or direction. A test PASS alone is insufficient. Remaining ordinary
regression, lint/build, sync, deterministic defects, project/package install-smoke checks and Git closure then
go to a fresh ordinary Implementer when assigned; shared guidance cannot extend the
Focused endpoint. FINAL ends a child session; any further work uses a fresh handoff.
Evidence changing a decided boundary or requiring an unverified external capability
returns to Controller; ordinary local defects stay within the accepted assignment.

Classify remaining work as independently deterministic only when the accepted
contract uniquely determines the behavior to preserve. Compatibility authority
ambiguity remains semantic: when production behavior and historical fixtures leave
authority undecided, Focused must supply representative evidence or return the
dependency to Controller; this does not mandate full regression. Controller may
reroute the same semantic closure to a fresh ordinary session when explicit inputs
and independent acceptance suffice and accumulated debugging state adds no benefit.
Carry distilled invariants, exact candidate, green evidence, provenance, remaining
acceptance and blockers, not raw history. FINAL still ends the prior child session.

Select a fresh independent non-writing Reviewer only after candidate convergence
when semantic challenge adds value. It checks original acceptance, invariants and
cross-boundary behavior. Counterevidence is a finding; insufficient evidence remains
unverified. READY requires supported critical closure, not absence of blockers.
Bounded defects with design unchanged go to fresh ordinary correction; changes to
architecture, contract, invariant, scope, acceptance or decision basis reopen Controller.
Before opportunistic work, account for every explicit user goal as addressed,
explicitly deferred, or blocked by a decision-changing dependency.

Fresh role sessions use V2 `fork_turns="none"` or V1 `fork_context=false` to exclude
parent conversation history. Task-specific input is the authorized parent's native
spawn message plus explicitly selected information; applicable global/project AGENTS
and native role instructions still apply. Fresh isolation does not remove these
inherited instructions. Controller may spawn registered
roles; Implementer, Focused Implementer and Reviewer may spawn a fresh Investigator
doing Scanner work. Independent investigation and isolated workstreams may execute
in parallel. Coordinate known overlapping shared-file writes or use separate
worktrees before dispatch; ACTIVE alone does not prove a write conflict. Existing
file CAS catches lost updates, not semantic overlap. Each task permits one unbound
native dispatch until precise identity association; bound siblings may remain live
together. Parallel dispatch is user-directed: when the user's `parallel_dispatch`
contract asks for it, the owning Controller's own top-level dispatches run at the
scale the user chose, with several reservations pending at once. A dispatch writes
only when its handoff names one declared write workstream (a `thaliris-workstream:
<id>` line). Read-type roles (Investigator, Reasoning Specialist, Reviewer and any
non-writing registered role) need no workstream; without a write workstream they are
admitted enforced read-only, whatever their role's usual write permission, and are
never refused for count or overlap. An executor (Implementer, Focused Implementer,
Curator or another registered writing role) without a write workstream is refused
with `THALIRIS_PARALLEL_WORKSTREAM_REQUIRED`. The adapter imposes no count of its own;
a missing `budget` is uncapped, and a stated one counts live top-level writing
dispatches. Its one mechanical boundary is domain disjointness: a write workstream
whose declared `scope` overlaps a live write workstream (whatever its domain label;
compared with Core's canonical case-, Unicode- and separator-insensitive spelling),
or a write workstream without a usable scope beside another live one, is refused
with `THALIRIS_PARALLEL_DOMAIN_OVERLAP`. Read work never conflicts. A stored
`parallel_dispatch` contract that the current Core no longer validates (for example
overlapping write scopes admitted by an older Core) authorizes no writing dispatch:
writers are refused with `THALIRIS_PARALLEL_CONTRACT_INVALID` until the task is
re-admitted with a valid contract, while read-type roles stay available read-only.
Generic native agents (for example `worker`, or a plain alias such as
`terra-implementer`) are outside managed workstream and overlap enforcement; use
Thaliris role profiles for any parallel write the contract must enforce. You partition the work into non-overlapping domains
(research areas, partitioned material, independent modules or any other disjoint
split) and declare disjoint write scopes. A workstream may be dispatched again once
its previous dispatch is terminal (completed, failed, interrupted, shut down or
disposed). Every pending reservation blocks close and mode switch until it binds,
ends or is disposed by its own handoff id. `worktree` is not enforced. Nested spawns
never use the contract or a workstream; their limits below are unchanged, and a
nested spawn waits while any reservation of the task is unbound.
At most one active/pending Scanner belongs to its exact parent. After its
completion or explicit dependency disposition, a fresh Scanner may cover another gap.
Other children cannot delegate. Maximum managed depth is two.
Native capacity does not expand managed authorization; UNKNOWN overlap evidence
does not authorize bypassing Hooks or disabling all future supported delegation.
Keep working sets private; return distilled conclusions, facts, unknowns,
contradictions, verification and optional Artifact pointers. Child communication,
mutation/verification practice and role endpoints are defined in native role prompts.
An active child may receive selected supplemental evidence or factual correction
inside its existing goal and role through `send_message`. Communication cannot alter
its authorization. `followup_task` to a managed child is refused: it starts a new
native turn, which never inherits the handoff. After FINAL, or for more work, put the
selected evidence in a new handoff for a fresh child.

## Durable retrieval and knowledge admission

Controller alone selects durable retrieval and knowledge admission. Before task-start,
read `.agent-memory/INDEX.md` and `.milestones/INDEX.md`; create minimal thin navigation
if absent. Read selected documents explicitly through catalog/document-get; one bounded
get names up to eight paths. Reread navigation after a material change, missing context,
invalid freshness or resumed compaction. An optional INDEX update is authored as a
complete file replacement; Core checks the expected digest, allowed path and links, but
does not generate or choose semantic entries.

Curator maintains only selected durable knowledge and linked INDEX entries using exact
supplied material. It may edit, merge, split, replace, supersede or delete existing entries
when justified. `document-maintain` applies selected Markdown writes/deletes and optional
INDEX replacement atomically with expected file digests and task revision CAS; Core validates
paths, links and bytes, while the model chooses semantic reconciliation. No corpus scan,
delegation, architecture/product acceptance or real-time evidence continuity belongs to Curator.
Keep concise future decision value in memory; raw details remain in canonical Artifacts, Git
or rollout records. This responsibility is independent of current-task observation continuity.

Promote only Controller-selected, reusable Markdown records under `.agent-memory/`.
Each task-promote record requires `id`, `path` and `text`; `title` defaults to the ID
and `source_refs` defaults to an empty list. Promotion creates a new non-INDEX Markdown
file; Core refuses to overwrite an existing durable target. The optional legacy
`status` value is opaque and carries no confirmation or lifecycle meaning. A record is
bounded to 16,384 text characters and 64 source references, and the transaction uses
the current Task ID and task revision CAS. Promotion records cannot target `.milestones/`.
An optional complete INDEX replacement may be included in the same transaction for an
existing `.agent-memory/` or `.milestones/` INDEX; Core checks its expected digest,
allowed path and links but does not generate or choose semantic entries. Near task
closure, select Curator only when reusable knowledge has future value; supply exact
prior memory, navigation and evidence. Keep INDEX semantic and concise. `CHANGED` is an
observation, not semantic invalidation; Controller decides revalidation.
Ordinary Controller reads, Git and diagnostics are legal within the task boundary.
Legal capability is separate from delegated cognitive responsibility: it does not
transfer the child's working set back to Controller. In delegated mode use the ownership
and handoff rules above; controller-direct, single-agent and adaptive permit direct execution.
No file, line, token, query or tool-count quota grants or denies permission. Prefer catalog,
document-get, task-get, artifact-get and exact instruction sections when useful.
Hooks cannot prove cumulative semantic scope or every third-party MCP tool's behavior.

## Project identity

Project identity is the project-level, cross-task statement of what the project is for and
what must not be changed silently. It lives in tracked `.project-identity/` and Core owns
its records. It is not Task Authority (one task's frozen intent), Memory or milestones
(reusable knowledge) or evidence (task-local observations). Legacy `.agent-memory` labels
such as `Kind: HARD_CONSTRAINT` or `Status: CURRENT` confer no identity authority. The
layers identity, strategy, design, implementation and tasks are a reasoning model, not
files, permissions or stages. Most projects start with no identity; nothing is blocked or
required, and the current task always comes first.

Note, don't interrupt. When the user explicitly states the project's long-term purpose,
direction, constraint or non-goal, or explicitly decides or rejects one, record their verbatim
words with `identity-note` (`--role controller`, one call with `--json '{"quote":"..."}'`; optional
`kind`, a one-line `context`, `refs`; no task or revision needed; `--list` reads, `{"retract":
"N-000k","reason":"..."}` withdraws). Never note your inferences, tentative "maybe", temporary
technical choices, summaries or a child's report of what the user said. Material the user hands
over (a few sentences, a goal, a document via `refs`) is noted the same way; if they ask to record
it as the identity, that request is the decision for v1. Offer only when a `task-close` result
carries `identity_offer` (or the user is plainly describing what a new project is for): once,
briefly, after the work; no answer means no; never block. To compose, show the user's quotes and
your own organization apart. On their yes, record v1 or the amendment with `identity-amend`,
quoting their confirmation and the cited notes (date, N id) verbatim in
`decision.human_instruction`; never write a draft `IDENTITY.md` yourself. "Stop suggesting" means
`identity-suggest --role controller --off --scope session|workspace|project|global` at the scope
named (unstated: session, and mention the other scopes in one short line); `--on` and `--clear`
undo it. Codex derives the session key mechanically: the global `--session-id` if given, else the selected task's recorded Controller session (the same key for suggest, status and the `task-close` offer), so session scope needs no flag after `task-start`.

When identity exists, bootstrap and `task-status` show one summary line. Read more on demand with the installed pinned runner:
`identity-status`, `identity-get` (`--version`, repeatable `--item`,
`--amendment`, `--challenge`) and `identity-trace REF --direction up|down|both --depth 1..4`;
they need no role or task. Read identity for directional or architectural tasks, replanning,
cross-layer conflicts and before turning an implementation limit into a principle; not for
ordinary local repair. When a lower-level result may touch it: LOCATE the layer; TRACE UP;
REPAIR at the lowest sufficient layer; CHALLENGE UP when evidence says identity itself may be
wrong, by recording `identity-challenge` (open, or dismiss with a reason), never by editing
`.project-identity/`; AMEND only on the human owner's explicit decision. Then choose which
registered dependents to revalidate; nothing propagates automatically.

`identity-amend`, `identity-challenge` and `identity-relate` are Controller-only: `--role
controller`, the selected ACTIVE task, `--base-revision` and `--input` file, like `task-update`;
they do not change the task revision. An amendment quotes the human owner's instruction in
`decision.human_instruction`, gives the rationale and, when lower-level repair was considered,
why it is insufficient, and names `base_version` and the canonical `base_sha256` of the
on-disk `IDENTITY.md` from `identity-status`. Amendment is not memory promotion and does not
use `task-promote`, `document-maintain` or Curator. `UNRECORDED_CHANGE` or `INVALID` in status
is an observation of a hand edit or bad merge: do not adopt or revert it silently; tell the user.

Use `identity-relate` (`serves`, `supports`, `challenges`, `supersedes`) only for significant
decisions, designs or experiments; evidence against identity itself is a challenge, not a
relation. Trace shows registered relations only: absence of a relation is not independence.
An amendment never rewrites a running task's frozen contract: that task keeps it, tell the
user, and only a human decision starts a new task or changes intent. No identity text is
injected into children; quote selected item ids and text into a handoff only when they bind
the child's work.

## Product completion, native completion and mechanical closure

Controller integrates the original user objective, acceptance criteria and available
evidence, including executor reports, test results, relevant runtime observations and
optional Reviewer findings. Controller decides whether the actual product criteria
are met, whether to route repair or additional verification, or whether to record
mechanical task closure. This responsibility is the same in every execution mode;
no closing handoff or new agent is required.
An optional Reviewer provides an independent read-only challenge when useful, and its
`READY` reports that review rather than deciding product completion.

Core `task-close` is a mechanical record operation: it checks the selected active
task, expected revision and optional Task ID, withholds while a declared check is not
green unless `--override-reason` is recorded, then records `DONE` and returns the
`surfaced` judgment-only and partial requirements. It does not inspect whether the
product meets its goal. The Codex adapter protects residual
execution and authorization risk: pending, running, unknown or conflicting child
identities/statuses block closure. Exact native terminal evidence resolves execution
even when nonessential handoff or Start/Stop history is missing. No issued child
requires no child proof, including in delegated mode; the latest handoff need not
have succeeded. These checks establish execution facts only.
Test `PASS`, Reviewer `READY`, native `Completed` and mechanical `DONE` are distinct
evidence or status values; none alone determines product completion. Executors report
criterion-linked evidence and `UNKNOWN`; Controller makes the product decision and
chooses repair, extra verification or mechanical closure.

Use only trusted direct runtime commands and native coordination allowed by the
current execution mode. Native failure reconciliation needs exact trusted evidence;
timeouts, not_found and prose are not death proof. Explicit dependency disposition
may end management without proving termination. After FINAL, immediately use its
delivered result for semantic judgment and routing, including when mechanical terminal
status is UNKNOWN. A decision-changing unknown returns the decision to Controller
and does not trigger another wait or repeated recovery of the old task. Mechanical
terminal status is not a result-delivery gate.

Finish independent work first. For a needed unfinished direct child, use one supported long native wait; never poll or sleep. Check exact status once after wake-only delivery; consume proved completion once, keeping absent proof UNKNOWN. Reassess timeouts. Observe owned processes with their tools; use the pinned runner's execution-wait --tool-source helper to observe owned long shell commands.

### Extended native waiting and execution observation

First continue independent work that should take priority before waiting. After dispatch, finish genuinely independent work that can change the next decision; monitoring, rereading, repeated searching or patrolling the same delegated Workstream is not independent work. When none remains and a necessary direct child is unfinished, wait for a decision-changing native event instead of continuing that patrol. Only call wait_agent for an unfinished direct child whose result is necessary, with no other higher-priority work. This policy applies at every authorized delegation layer, including Implementer or Reviewer waiting for an Investigator Scanner; observe only your direct dependencies. First confirm the current Host's meaningful-event early return, user interruption, child notifications and actual tool maximum; unconfirmed capabilities remain UNKNOWN. With confirmed meaningful-event early return and user interruption and no interim decision, default to the supported 60-minute window (timeout_ms=3600000); completion can wake the parent early. Windows are not execution deadlines. If stage checks are necessary or early return is unreliable, recommend 60 seconds for very short tasks, 10–60 minutes for ordinary tasks, and about 30 minutes for longer-task stage checks. Actual tool limits, explicit applicable higher-level limits and exceptions take precedence; neither fixed 60 seconds nor fixed 60 minutes fits every task. Historical averages must not force early wakes. Wait for decision-changing native events across parallel direct dependencies, without per-child polling loops. Distinguish native completion, ordinary messages, timeout, exceptions and UNKNOWN: messages and timeouts do not prove completion; exceptions do not fabricate terminal evidence. A wake-only result needs one available exact native status check; use valid completion once without repeated confirmation. After timeout, reassess the necessary direct dependency and available independent work before any further wait; do not repeat useless waits indefinitely. Do not substitute sleep, high-frequency queries, heartbeat services or status-only model wakeups. Do not poll a finished child or create repeated status-only reasoning turns solely to observe unchanged state when native waiting is available. Tests, builds, CI and external processes belong to their direct executor: use the corresponding tool's actual waiting capability, not wait_agent parameters.

For your own expected-long, finite, noninteractive command or CI observation, invoke `<installed pinned runner> execution-wait --tool-source`. This command supplies the packaged tool helper and exact usage; keep observation in one functions.exec call. Short, interactive, unsupported or unowned operations use their native tool; missing capability must not block authorized work. A running outer cell is a Host boundary: continue only its exact cell with functions.wait, requesting a supported long yield when no decision is pending. Do not relaunch its command or equate progress, timeout or tool termination with completion. Runtime interruption and automatic recovery remain UNKNOWN without direct evidence.

After user/model steering or turn interruption, an earlier dependency view may be stale.
Use one exact current status snapshot when needed before waiting again. Wait only when the
necessary direct dependency is still unfinished; do not wait on one already interrupted,
completed or otherwise ended. The managed PreToolUse guard returns
`THALIRIS_WAIT_NO_UNFINISHED_DEPENDENCY` for an empty or ended direct dependency set,
and `THALIRIS_WAIT_DEPENDENCY_UNKNOWN` for unresolved identity/status evidence.
Conflict checks cover the exact caller, its ancestor association, and the direct
dependencies selected by this wait. A conflict proven to belong to an unrelated
branch does not veto an already authorized healthy wait. Unattributable identity
collisions remain UNKNOWN. Bounded diagnostics identify the affected scope as
`caller`, `ancestor`, `direct-dependency`, `unattributed`, `target-selection`, or
`lifecycle`; the global conflict guards for new authorization and task close remain.
An unconsumed dispatch selection is not an execution; a reservation without an observed
native identity remains UNKNOWN. A live exact child or identified pending dispatch can
be waited on. If one supported status check cannot resolve the blocker, return it for
an explicit dependency decision; do not repeat an unobservable long wait. This guard
does not establish native wake delivery or termination of a child's external processes.
A dependency that is no longer needed does not justify waiting. After a meaningful wake, use one exact status observation when
needed and route or continue without repeated confirmation. Capture exact terminal
status/result once before a capacity-limited native view can evict it. `FINAL`, prose or
`not_found` alone does not prove termination. A missed wake's cause stays UNKNOWN without Host evidence;
prompt wording alone cannot establish or fix native wake behavior.

Give each necessary dependency one observation owner. Controller waits for the
necessary child result without rechecking the executor's tests, processes or CI.
Executors report substantive changes or terminal evidence. Executing children
continue work and report only completion, key blockers, major discoveries or
necessary upper-level decisions, never elapsed-time heartbeats.
Do not infer current Host wake capabilities from source instructions or another
Host version. Unsupported or unconfirmed wake capabilities remain UNKNOWN; use
an applicable timed stage check within the real tool limit. Actual user interruption,
recovery and urgent decisions take precedence over recommended windows.

When a meaningful wake occurs,
use the available status capability once: a wake-only V2 `wait_agent` does not prove
completion, so check `list_agents`; a V1 `wait_agent` status map is keyed by the exact
spawned agent ID. V2 `list_agents` status entries use canonical task names. An exact
native Completed observation proves execution closure without a second confirmation.
An exact V1 `close_agent` snapshot or V2 `interrupt_agent` previous Completed status
also supplies a native execution fact; a running previous status proves no completion.
These legacy observations retain the existing initial-execution compatibility
contract; they do not establish permanent identity destruction or a formal turn-keyed
channel. A closed task grants no managed writes when the native identity is later reused.
The installed Hook adapter has no established supported subscription to Desktop's
`turn/started` or `turn/completed` notifications; report that ingress capability as
UNKNOWN. Its short-lived maintenance app-server client owns its process/stdout,
which does not establish access to Desktop's sessions. Do not add a monitor, read
arbitrary session logs, infer completion from Stop/FINAL/prose, or accept injected
turn events as a substitute for a trusted runtime ingress.
Legacy list/wait/control statuses identify a child thread without a native turn ID.
Preserve that compatibility provenance without assigning them an invented turn.
After a later running/start observation, retain historical terminal evidence and
current activity in the existing lifecycle record: unscoped completion cannot close
a newer known or ambiguous execution. A status conflict may reflect unresolved turn
association; it does not establish permanent thread death. Another native turn does
not reactivate its previous handoff's managed grants.
The one-key `{"completed": <string or null>}` variant proves execution completion;
null supplies no result text and cannot establish semantic acceptance. A V2 wake-only
wait, Stop, nickname, missing target or unsupported payload remains UNKNOWN.
Conflicting native statuses block new
managed handoffs and closure. SubagentStop is an optional observation; missing or delayed Stop cannot veto proved
native completion. Stop/wake/prose alone is not completion; missing evidence keeps closure UNKNOWN.
Execution-dependent checks read the native observation directly; the adapter does not
maintain a second terminal-state or stopped-state mirror. `not_found` does not prove
termination and cannot erase a prior terminal fact or a recorded contradiction.
Exact terminal evidence for a spawn whose Start was not observed retires its reservation
without granting managed permissions. Retain its dispatch provenance: a delayed Start
cannot consume a later reservation. A canonical V2 task name does not identify the
Start's native agent ID; ambiguous association remains unprivileged. Terminal failure
can resolve execution risk while product acceptance still requires Controller judgment.
A generic spawn error can follow native thread creation and asynchronous cleanup;
an exact call match proves neither no child nor termination. Preserve its pending
reservation. Such errors cannot justify pending recovery; use exact native terminal
evidence or the existing Controller dependency disposition/fence path.
All descendants must have resolved execution risk. Host instruction/catalog
activation remains UNKNOWN without native evidence; changed disk files alone do not
prove activation. Keep security/control-state mutations and live Host installation
outside child source work. See [Codex protocol](../adapter/codex/README.md),
[role profiles](thaliris-role-packs.md), and [task authority](thaliris-task-authority.md).

## Causal diagnosis and acceptance

Reuse the original failure and smallest local reproduction before changing behavior.
Distinguish receive, strict decode, JSON syntax/shape, dispatch, maintenance contract
and runtime identity failures at their actual boundaries. A diagnostic stage is a
failed boundary observation, not proof of the deeper root cause; label guesses as
inferences until source or reproduction supports them. Keep payloads, credentials,
contract contents and unbounded exception objects out of diagnostics.
Repair the supported cause without weakening refusal, identity, ownership, isolation,
native completion or acceptance guarantees for CI. Reviewer `READY` reports its
selected read-only challenge; Controller integrates it with the objective, criteria
and available evidence when deciding product completion. Choose fresh sessions by remaining independence and total context reconstruction cost, never a
mechanical duration/call threshold or a local PASS alone.

Use the exact failure to choose the next operation:

- `CONTINUITY_INVALID` with a namespaced ID limit. Shorten the local observation and embedded source IDs to 23 characters and retry through the same bound handoff.
- `THALIRIS_UNSUPPORTED_SHELL_QUOTE`. Use a UTF-8 `--input FILE` or JSON Unicode escapes in inline JSON. For a PowerShell single-quoted shell literal, double each ASCII apostrophe.
- `INPUT_JSON_INVALID`. Save one UTF-8 JSON object and retry one standalone invocation with `--input FILE`. For supported inline operations the Hook, relying on native `updatedInput`, supplies the base64 transport.
- `TASK_REVISION_CONFLICT`. Read `details.current_revision` and `details.changes_since` from the error. Reconcile the change and submit against the current revision only if the write still applies.
- `THALIRIS_CONTROLLER_IDENTITY_NOT_INJECTED` on a compound command. Retry the affected operation as one direct pinned-runner invocation. If that direct form still lacks identity, inspect Hook trust and the owning-session association without synthesizing an actor hash.
- `STATE_SCHEMA_INCOMPATIBLE`. Select the exact task and inspect the runner/state schema before using the explicit authorized recovery path in `--section task-recovery`.
