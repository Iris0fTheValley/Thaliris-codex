# Thaliris

[简体中文](README.md)

**[Start in Codex](#quick-start)** · [Model costs](docs/model-cost.html) · [Installation and recovery](docs/release-lifecycle.md)

**Attention is the most expensive resource.**

Thaliris is a **cognitive orchestration layer** for AI coding agents. It does not shorten context; it addresses three problems in long-running work:

- A capable model's attention is diluted by noise. Exploration, debugging and logs should not stay in the reasoning path responsible for key judgments.
- Original requirements and counterevidence can disappear during handoffs. A local “done” report must not silently overwrite an issue already found.
- A project's identity drifts over long-running work. Why the project exists and what must not change should not be silently rewritten by one local task, experiment or implementation limit after another.

The three form one causal chain, and attention dilution is where it starts. To protect key reasoning, work has to be split across Agents with fresh contexts and across many sessions; the split protects attention but creates handoff boundaries. Within one task, counterevidence is easily lost at those boundaries. Across tasks, if nobody holds what the project is for, each local decision can turn an implementation limit into a new principle, and the project's identity drifts a little at a time. In turn, lost evidence and drifted identity bring old problems and noise back into the key reasoning. So Thaliris does more than isolate noise: it states explicitly what must cross the boundaries after isolation, and who holds it.

> **Protect the reasoning. Isolate the noise. Isolation without amnesia.**

Thaliris builds on the native Agent capabilities of Hosts such as Codex, DeepSeek Harness and Claude Code, adding a layer for isolation, handoffs, evidence continuity and project identity rather than creating another Agent Runtime.

> **Status: Beta.** Real refactoring work has shown an implementer dispatching an investigation, a Controller starting an independent review, and counterevidence driving repairs. The sample is too small to establish a general quality or cost advantage. See [empirical observations](#empirical-observations).
>
> **Source versions**　Codex adapter `1.0.0` pairs with Core `0.6.4`. See the [Core lock](release/core.lock.json) for the exact commit. Check Releases for published bundles and verify which version the running Host loaded.

## Why more than context management

Common approaches manage more context within one Agent through compaction, retrieval or memory. Thaliris sees a larger problem than token count: too many competing goals share one reasoning path. The same Agent may be expected to investigate, design, implement, debug, review its own work and remember earlier failures.

Thaliris manages **who reasons and with what reasoning context**:

> **Give each reasoning context the information it needs; do not include other information merely because it exists.**

The name combines Thalamus, which filters and routes information, and Iris, which regulates how much light reaches the eye.

## Three pillars

### 1. Cognitive isolation: focus capable models on the work that needs them

A long-lived **Controller** retains the user goal, hard constraints and acceptance criteria. Short-lived roles work in fresh contexts and return conclusions, sources, verification results and decision-changing unknowns rather than the full working trail.

| Role | Responsibility |
| --- | --- |
| Investigator | Investigate facts within the selected scope |
| Implementer | Implement an accepted direction and verify it |
| Focused Implementer | Resolve coupled design and implementation choices and verify the result in use |
| Reviewer | Optionally challenge a candidate independently and read-only |

Roles are selected as needed, not used as a fixed pipeline. Single-Agent work, direct Controller execution and delegation are all valid. Different roles can use models with different capabilities, keeping stronger models at decision-critical points.

### 2. Evidence continuity: isolate without forgetting

The main risk of isolation is that a counterexample found by a reviewer can disappear after several handoffs and repairs behind a simple “tests pass.” Thaliris addresses that risk with these rules:

1. **Record counterevidence.** When a child discovers a fact that changes a local conclusion, local acceptance or critical unknown, record an observation with sources, handoff provenance and its associated user requirement.
2. **Keep it visible until disposition.** Relevant observations remain visible in later handoffs until the Controller explicitly judges each related requirement satisfied, unknown, needing repair, or no longer relevant with a reason.
3. **Good news does not erase bad news.** A later test PASS, Reviewer READY, child Completed or Core DONE does not retire an earlier repair or unknown basis. The Controller must explicitly respond to it.
4. **Present evidence before the next decision.** The Adapter returns still-unresolved evidence with the child result before the Controller's next broad completion decision. This needs no extra Agent, fixed stage or polling.
5. **Append history instead of rewriting it.** Earlier observations and judgments remain in the record without automatically becoming current facts.

Core stores these links and append-only history; it does not decide what matters. The Controller decides relevance and acceptance.

~~~text
Reviewer finds a counterexample -> observation with source and requirement
                    |
      repair, test PASS, child Completed ... do not erase it
                    |
Controller disposition: satisfied / unknown / repair / no longer relevant
~~~

### 3. Semantics belong to the model; mechanics belong to Thaliris

The mechanical layer handles native Agent identity, sources, versions, continuity and bounded retrieval; semantic judgments stay with the model. Conclusions carry sources such as file hashes, Git blobs or test observations. Freshness only says whether declared sources changed; it does not prove every dependency stayed unchanged. When evidence is insufficient, keep the state UNKNOWN rather than upgrading an inference to a confirmed fact.

## Core design: four kinds of state, each with its own job

After isolation, what crosses Agent and session boundaries is not conversation history but four kinds of explicit state. They answer different questions, change in different ways and do not substitute for each other:

| State | Answers | Who can change it | How it crosses Agents and sessions |
| --- | --- | --- | --- |
| **Project identity** (`.project-identity/`, optional) | Why the project exists; which identity, invariants, principles, directions and non-goals lower-level work must not silently rewrite | Only an amendment the Controller records on the human owner's explicit decision; evidence can only raise a challenge against it | Tracked in Git, across all tasks and Hosts; the Controller sees a one-line summary and reads on demand, and a child sees it only when the Controller quotes selected items into its handoff |
| **Per-task authority** (Task Authority) | The intent the user selected for this one task: goal, scope, hard constraints, acceptance criteria and execution mode | Established and frozen by the Controller from the user's instruction at task start; changing goal, scope, acceptance or mode needs a new user decision; children cannot establish, expand, rewrite or reactivate it | Anchored outside the repository by the Adapter and kept across interruptions and reconnects; it is user intent recorded by the Controller, not authentication of the Host owner, and it does not include authority to maintain a live Host |
| **Evidence** (task ledger) | What this task found, from which sources, for which requirement, and how the Controller disposed of it | Children record observations; only the Controller judges; history is append-only | Bound to the Task ID and handoff chain; unresolved critical evidence is re-presented before the Controller's next judgment and survives compaction, resume and continuing the task in a new session |
| **Durable knowledge** (`.agent-memory/`, `.milestones/`) | Project knowledge and long-lived progress worth reusing later | Written when the Controller selects it, or reconciled by a Curator from selected material; carries sources and freshness | Kept in the repository and retrieved on demand through INDEX files; recording something does not push it into every role |

From the top down, project identity constrains tasks, task authority constrains this piece of work, evidence tests the current candidate, and durable knowledge keeps what was learned. A lower layer may challenge a higher one but cannot silently rewrite it: evidence does not overturn task authority, a task's conclusion does not become project identity on its own, and amending project identity does not rewrite the frozen authority of a running task. A project without an identity runs as usual and is never blocked or nagged.

## Components

| Component | Responsibility |
| --- | --- |
| [Thaliris Core](https://github.com/Iris0fTheValley/Thaliris/blob/main/README.en.md) (shared Core) | Task IDs and task records, task authority, observation/judgment links, evidence and freshness, project memory, milestones, project identity, compare-and-swap writes and rollback |
| [Thaliris-codex](https://github.com/Iris0fTheValley/Thaliris-codex/blob/main/README.md) | Native Codex integration: Fresh Children, role profiles, native Agent identity and lifecycle, and evidence re-presentation |
| [Thaliris-dsh](https://github.com/Iris0fTheValley/Thaliris-dsh/blob/main/README.md) | DeepSeek Harness plugin: Workspace/Session/Agent integration and optional Memory |
| [Thaliris-claude](https://github.com/Iris0fTheValley/Thaliris-claude/blob/main/README.en.md) | Claude Code plugin: Controller skill, role subagents, hook-based native identity binding and evidence re-presentation |

There is one shared Core. Core does not run models, schedule Agents or authenticate callers; native execution belongs to each Adapter.

## Work types, role capabilities and model routing

> **Never use a small or low-capability model as the Controller.** Savings should come from giving narrow work to cheaper child roles, not from downgrading the Controller. A Controller's mistakes are not corrected by its children; they are amplified. In practice, weak Controllers skipped the managed flow, fell back to single-agent work after an isolation refusal, or declared completion while review counterevidence was still unresolved.

The Controller needs all of these capabilities; each one matters:

| Capability | The question the Controller must answer |
| --- | --- |
| Global Coherence | After dozens or hundreds of steps, does it still remember why the work is being done? |
| Strategic Planning | Can it work backwards from the end goal, identify dependencies and allocate resources, rather than only looking at the next step? |
| Retrospective Reasoning | Can it trace a root error in earlier decisions instead of repeatedly patching symptoms? |
| Metacognitive Monitoring | Can it notice that it is drifting, duplicating work or stuck on an impossible task? |
| Prospective Reasoning | Can it predict how a current decision affects later stages and avoid future structural problems? |
| Adaptive Replanning | When the plan fails or conditions change, can it reorganize the overall work instead of mechanically continuing the old plan? |

Choose `next_dispatch.work` from the deliverable. The control layer makes the semantic choice, and the Codex adapter binds the matching role; the Hook fills omitted model and effort after applicable isolation, permission, and frozen-constraint checks. The Controller needs all six capabilities above and is selected by the Host or user; gpt-6.3-astra at high or above is recommended.

| `next_dispatch.work` | Bound role | Deliverable and boundary | Default model / effort |
| --- | --- | --- | --- |
| `screen` | Investigator | Apply explicit rules to a narrow, read-only batch; one dispatch covers only that batch | gpt-6-luna / high |
| `facts` | Investigator | Answer bounded factual questions read-only, citing sources, conflicts and gaps | gpt-6.2-sol / medium |
| `reason` | Reasoning Specialist | Synthesize evidence, independently challenge the direction, and plan options | gpt-6.3-astra / high |
| `operate` | Implementer | Read the screen or follow an established workflow within the specified window and limits | gpt-6.1-terra / medium |
| `implement` | Implementer | Implement a settled direction, repair ordinary local defects, and verify | gpt-6.2-sol / high |
| `design` | Focused Implementer | Resolve coupled engineering decisions without creative or aesthetic judgment | gpt-6.3-astra / high or above |
| `ideate` | Reviewer | Explore distinct directions and their effect on the audience, read-only | Exactly gpt-6.3-astra, effort high or above |
| `creative` | Focused Implementer | Create and refine work requiring creative or aesthetic judgment | Exactly gpt-6.3-astra, effort high or above |
| `verify` | Verifier (Codex compatibility role) | Check existing evidence against prescribed objective criteria, read-only | gpt-6.1-terra / medium |
| `review` | Reviewer | Independently challenge a converged technical implementation, read-only | gpt-6.3-astra / high |
| `critique` | Reviewer | Assess the actual work, compare candidates or rate creative quality, read-only | Exactly gpt-6.3-astra, effort high or above |
| `curate` | Curator | Maintain only the durable knowledge selected by the Controller | gpt-6.2-sol / high |

Explicitly select Sol/high for complex discovery or verification. Role-only Investigator and Verifier dispatches and nested Scanners retain Sol/high. Use `review` for independent technical judgment. For bounded routine `reason` or `review`, consider authorized Astra/medium at equal quality. Keep at least high for security, concurrency or ambiguous root causes. Reassess effort each time and reserve xhigh for specific unresolved risks.

**Concept development, production and aesthetic review** use `ideate`, `creative` and `critique` respectively on exactly `gpt-6.3-astra` at `high` or above. External Gemini is the only alternative when available and authorized by the user, subject to task and data permissions. Other models may read screens and measure overflow or duration. They cannot judge taste. The Hook checks declared work and settings. The Controller classifies the assignment.

Give the maker the intended effect, audience, concrete context and competing goals. Say what must stay and what can change. External ideation is optional. One round usually suffices unless a gap could change the decision. The maker can draft directly, test a risky moment or rethink the approach within scope. Check the whole piece at its intended pace. For a first impression, let the reviewer experience it before revealing the intent. See `controller-instructions --section creative-workflow`.

To look up an order, give `operate` the goal, target, allowed side effects and stopping point. Prefer a browser tab or app window when sufficient. Use whole-device input only when needed and minimize disruption. Keep one operator per surface. The Controller retains steps requiring its interaction or a signed-in session the child cannot access. Use `implement` to write the lookup script, handle real inputs, run tests and repair defects. Use `verify` to check existing results read-only, `creative` to redesign the page visually, `critique` to choose a finished design and `design` to resolve coupled component behavior without aesthetic choices.

For unfamiliar work, look for relevant tools and working examples. Reuse a proven method where it fits. A useful [project note](docs/thaliris-controller.md#durable-retrieval-and-knowledge-admission) explains what the tool does, how to call it, the observed advantage and when another method works better. Compare methods when the result could change the choice.

When the user authorizes cost-based selection, keep the role and set `model` and `reasoning_effort` together at spawn. `design` allows newer Astra releases and still requires at least gpt-6.3-astra/high. For an allowed explicit Astra model with omitted effort on this route, the Hook supplies high. For equal quality, use the [calculator’s 同一任务 (Same task) mode](docs/model-cost.html) to compare remaining costs through acceptance. Count uncached input, cache reads and output (including reasoning) across the whole tree, including retries, handoffs and verification. With little new input, Astra can cost less than Sol by finishing in fewer rounds. Sol has an advantage on large cold reads.

Checks with known expectations stop at the first exception by default. Independent checks can [collect declared failures and their original evidence together](docs/usage.md#usage-and-coverage). Task closure includes a bounded local usage summary. Check coverage by model or by Controller and children when comparing runs.

Astra, including a Hook-supplied default, requires an applicable standing user role/model preference or explicit authorization for the current task. Do not infer authorization from a role default, an old approval, silence, or a successful dispatch. Frozen constraints and explicit user model choices take precedence; conflicts are refused and reported. A child cannot select Astra for itself or choose the next role. Legacy dispatches with only `role` remain compatible; if `work` and `role` are both present, they must agree or the dispatch is refused.

This specific mapping is a Thaliris project decision. OpenAI's [subagent guide](https://learn.chatgpt.com/docs/agent-configuration/subagents) describes configuring models and reasoning settings by task; the [GPT-6.3 guide](https://developers.openai.com/api/docs/guides/latest-model?site_locale=en) describes Astra for coding and visual design. Those pages support task-specific model selection; the routing and minimums in this table are project policy. Role and model settings describe dispatch intent; confirm the model that actually ran from Host execution evidence.

## Empirical observations

**What this benchmark measures:** We chose a difficult single-turn refactor: desktop and WebUI share Live2D behavior, with model selection, voice/action queues and exit lifecycle involved. The benchmark does not rank candidates by how many bugs remain. It compares how original requirements guide investigation, plan convergence, implementation and verification, especially whether checks cover real consumer paths and whether counterevidence changes the plan. A/B are single-agent runs; C/D provide collaborative comparisons.

**How to read the results:** Frozen candidates received independent product post-reviews. The table separates in-run independent review and repair from the later post-review. A/B had no independent Reviewer during their runs; their later GPT-6.1 Sol/high reviews were separate assessments, not in-run self-review or repair. Their original high/medium severity labels and V3 coverage finding are preserved rather than converted to this table's P1/P2 scale. Each sample has unresolved requirements, some of which were already present in the starting code; defect counts are not a quality score.

| Sample (execution date) | Execution | In-run independent review/repair | Independent post-review of frozen candidate | P1 | P2 | Runtime | API-equivalent cost |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| A · 10/03 | Single agent, Sol/medium | No | Oct 14–15: NOT_READY; 1 high, 2 medium, plus V3 renderer coverage gap | — | — | 21.6 min | $0.88 |
| B · 10/03 | Single agent, Luna/xhigh | No | Oct 14–15: NOT_READY; 2 high, 3 medium | — | — | 54.1 min | $0.23 |
| C · 10/14 | Luna multi-agent | Yes, local | NOT_READY | 2 | 3 | 57.1 min | $0.46 |
| D · 10/14 | Sol + Luna multi-agent | Yes | NOT_READY | 1 | 2 | 40.4 min | $2.62 |
| C · 10/19 | Luna (dispatch rejected; single-agent fallback) | No | NOT_READY | 3 | 3 | 19.8 min | $0.22 |
| **D · 10/19** | **Sol + Luna native multi-agent** | **Yes, two counterexamples triggered repairs** | **PARTIALLY SUPPORTED / NOT_READY** | **0** | **3** | **34.4 min** | **$2.91** |

A and B ran on October 3, 2026; GPT-6.1 Sol/high independently reviewed their frozen candidates on October 14–15. API-equivalent costs are reference estimates for comparison, not actual billed amounts.

A had a shared behavior-policy and renderer-adapter direction by 16:46 UTC, then brought desktop audio blocking and WebUI segment scheduling into implementation. Its final relevant Python suite reported 92 passed and 1 deselected, with 20 frontend tests and successful build/lint. Its post-review still found that desktop conversion replaced an explicitly selected custom model with a Sakiko costume and Web presentation kept only the latest no-audio motion. An early overall direction and local verification therefore left real consumer paths open. B spent longer on broad investigation; its explicit defect set and shared target/renderer plan arrived at 16:59 UTC. It then corrected test-fixture and lint issues and completed 84 Python tests, 16 frontend tests, build and lint. The separate post-review still reproduced incomplete character-state and cancellation ingress and bye leaving active audio playing. The two reviews were independent assessments, not Reviewers in the A/B runs.

A/B and C/D are compared on investigation, plan convergence, requirement preservation, verification plans and revision after counterevidence—not on the number of bugs remaining in a frozen candidate.

The D · 10/19 independent post-review found no P0 or P1 issue, but reported three P2 classes and concluded PARTIALLY SUPPORTED / NOT_READY; this is not full product acceptance. The three classes were: a segment queued before cancellation could arrive afterward and resume playback; an in-flight producer could publish after the shutdown bye, while a separate frontend reproduction also accepted a later segment; and Web selected mouth-parameter names by model version, failing on supported alternate spellings that desktop selected from actual parameter IDs. A conflicting native Agent status during that run was handled as a Codex-native lifecycle anomaly.

**What happened in D · 10/19:**

~~~text
Controller assigns coupled design and implementation to Sol
  -> Sol independently dispatches Luna to investigate runtime support and test boundaries
  -> Sol returns a local candidate
  -> Controller starts an independent review instead of treating local completion as the end
  -> Reviewer finds two counterexamples that overturn the local conclusion:
       - an explicitly selected model can be replaced by an older desktop rule
       - an exit farewell may be sent after its event channel has closed
  -> Controller accepts the counterevidence and dispatches repairs and regression checks
~~~

This demonstrates the behavior Thaliris is designed to test: **local success is not global completion, and counterevidence changes the work that follows.**

**C · 10/19 also matters:** This was not a successful multi-agent run. Luna's request to pass the full conversation history to a child was correctly rejected by Fresh Context protection; it did not retry with an independent context, so the task returned to single-agent execution. This shows that isolation protection worked, while also showing that a critical dispatch decision needs a capable model.

**What is not yet established:** Each arm is a single run; Host and model effort differed between batches, so this is not a single-variable experiment. The mixed-model configuration cost more. Some counterevidence from D · 10/19 review and repair led to real fixes but was not recorded as formal observations, so the persistent Evidence Continuity path is still being completed. See the [ABCD benchmark implementation](https://github.com/Iris0fTheValley/Thaliris/tree/main/benchmarks/abcd) and [benchmark protocol](https://github.com/Iris0fTheValley/Thaliris/blob/main/docs/thaliris-benchmark-protocol.md).

## Quick start

Ask Codex to check the local Thaliris installation and report the version, hook trust and any required restart. For first installation or recovery, use [Installation and project setup](#installation-and-project-setup). No sample task is required.

Open your project and describe a real change and its expected result. For example, “Use the existing design guide. Keep focus while I rename a role, and verify typing on a narrow screen. Astra is authorized for this task.” Check the reported interaction and remaining gaps. Read-only questions need no project setup.

### Model choice

The Controller reconsiders after every deliverable, quality or phase change, and recovery. Never assume a new worker inherits a cache hit. [Download the offline calculator](docs/model-cost.html) and open it locally to enter exact total input, cached input and output token counts. Each scenario remembers its cache settings. Mixed handoff shows how many extra uncached tokens the whole workload can absorb without increasing cost. [Routing details](docs/thaliris-controller.md#routing-selected-context-evidence-and-acceptance).

### New work and retries

Suppose research A fails to launch and the same investigator role needs to screen batch B first. Register B as usual and launch it with an ordinary name. Later, copy A’s retry name from `task-recovery` into `task_name` with the same profile and workstream. A keeps its work type and requirements. B has its own package.

- **Each selected package keeps its `package_id` across attempts.** Each launch receives a fresh `handoff_id`. When an unbound attempt fails and its selection is released, use the latest retry name. See [dispatch retries](docs/thaliris-runtime-recovery.md#retrying-a-failed-dispatch).
- **Describe the goal, scope, inputs and acceptance criteria.** Once bound, the direct child receives its handoff ID, candidate and requirement references. For implementation, design or verification, `optional_checks` can suggest in-scope declared check IDs. Only the Controller receives the `prior_feedback` hint and selects relevant evidence for the handoff. See [handoffs](docs/thaliris-controller.md#handoff).
- **Check the native completion result.** Treat `SubagentStop` as a draft. A wake or Stop alone leaves termination unproved. Positive typed claims require a native completion body bound to the handoff. Earlier objections still need review. If an implementer reports success against a fresh in-scope failure, the adapter can prompt one correction in the same turn. Ordinary tasks need no compiled criteria. See [results and review](adapter/codex/README.md#native-results-and-review).
- **Check the current state after an interruption.** The owning Controller can run `--root <project> --task-id <id> task-recovery` with the pinned runner to find unused selections, pending dependencies, exceptional outcomes and retry names. Account for possible writes before abandoning an unreachable dependency.

Define [custom roles](docs/custom-roles.md) under the user or project `.thaliris/roles/` directory. Select by name with `next_dispatch.custom_role` to inherit an existing work type’s routing and permissions.

Use [`consult`](docs/external-roles.md) for an independent Gemini idea or a technical counterexample from Claude Code when authorized. One direct CLI call returns the text and model identity without occupying a native agent slot or replacing a pending assignment.

Configure personal preferences by `next_dispatch.work`. Only matching, bound direct children receive them automatically. Keep the file outside the repository and omit secrets because Host transcripts can retain the text. See [personal preferences](docs/work-prompts.md).

### Project files

An initialized repository contains:

~~~text
.agent-memory/   # selected knowledge that can be reused across tasks
.milestones/     # long-term scope, decisions, progress and verification
.context/tasks/<task-id>/state.json   # task state and evidence; ignored by Git by default
~~~

Task state stores structured facts, observations and judgments, not conversation transcripts. Persistence and handoff are separate choices: recorded information is not automatically passed to every role.

A project may also have an optional, tracked `.project-identity/`: a cross-task identity baseline that changes only through a recorded amendment by the Controller on the human owner's explicit decision. The Codex Adapter shows the Controller one summary line and never injects identity text into child roles. Without any setup form, the Controller records the user's own explicit long-term statements verbatim with `identity-note`, and may offer once after a task closes (`identity_offer`) to compose a first version for the user's confirmation; `identity-suggest` turns offers off by scope; see [Project Identity](https://github.com/Iris0fTheValley/Thaliris/blob/main/docs/thaliris-project-identity.md).

## What it is not

Thaliris is not an Agent Runtime, workflow engine, fixed multi-agent pipeline, vector database or RAG system, automatic whole-repository summarizer, or substitute for source code, tests, compilers and runtime behavior.

Removing Thaliris should not make the underlying development process incorrect.

## Further reading

- [Core design](https://github.com/Iris0fTheValley/Thaliris/blob/main/DESIGN.md)
- [Routing protocol](https://github.com/Iris0fTheValley/Thaliris/blob/main/docs/thaliris-routing-protocol.md)
- [Task authority contract](https://github.com/Iris0fTheValley/Thaliris/blob/main/docs/thaliris-task-authority.md)
- [Project Identity](https://github.com/Iris0fTheValley/Thaliris/blob/main/docs/thaliris-project-identity.md) — project-level identity, amendments and challenges
- [Prompt ownership and research motivation](https://github.com/Iris0fTheValley/Thaliris/blob/main/docs/thaliris-prompt-design.md)
- [Role descriptions](https://github.com/Iris0fTheValley/Thaliris/blob/main/docs/thaliris-role-packs.md) · [Packaging and API boundaries](https://github.com/Iris0fTheValley/Thaliris/blob/main/docs/host-neutral-packaging.md)

## Native Codex integration

Thaliris-codex connects shared semantics to Codex's native Agents, role profiles, Hooks and session lifecycle. Its package requirement is `thaliris>=0.6.4,<0.7`; CI and release builds select the exact Core commit in `release/core.lock.json`. Core provides task records, evidence, cross-Host child handoffs and the task authority API; the Codex Adapter handles native admission, routing, identity association and lifecycle observation. See the [integration protocol](adapter/codex/README.md).

New managed dispatches use `next_dispatch.work` to describe the deliverable. The Adapter binds it to the exact semantic role and native profile, and the Hook fills omitted model and effort after its checks. Legacy role-only selections remain compatible; a mismatch between `work` and `role` is refused. The table above gives the project defaults. A returned model hint describes the intended route and does not prove which model the Host ran.

A role is separate from its execution model. A Fresh Child is a new native role session created with a selective Handoff: Codex V2 uses fork_turns=none and V1 uses fork_context=false. It receives only the facts, constraints, sources and acceptance needed for its work, not the parent's conversation history. Relevant originals can still be reopened, and children stay within their selected scope rather than making architecture or product-acceptance decisions for the Controller.

Native child status is associated through the exact child identity, dispatch and lifecycle evidence. Visibility in the Native agent catalog or temporary inactivity alone does not prove execution ended. Native child Completed describes Agent execution; Core task DONE is a mechanical task state; the Controller judges product acceptance against the original goal, criteria and available evidence. Missing or conflicting status remains UNKNOWN under the Codex lifecycle contract. See [role and model routing](docs/codex-role-model-routing-native-20261013.md), the [native lifecycle record](docs/codex-native-lifecycle-20261018.md) and [runtime recovery](docs/thaliris-runtime-recovery.md).

**Controller management overhead (adapter 0.5.1 with Core 0.5.1):** the semantic rules are unchanged; the Controller needs fewer management calls and reads shorter output. `task-status` returns a compact view by default (routing header, counts and a bounded open-evidence summary paged with `--evidence-offset N`); `--view full` returns the full Evidence Continuity page, and `--since-revision N` adds a bounded, non-exact review hint. Controller write results and the evidence packet the Hook re-presents carry the current task revision and the same compact evidence summary. Writes remain strict revision compare-and-set: a stale `--base-revision` returns `TASK_REVISION_CONFLICT`, `details.current_revision` and an approximate `details.changes_since`; review it and retry once with the current revision. Other Core errors also carry a stable `code`, `recovery` and `details`. `task-judge` can commit 1 to 64 judgments as one atomic batch (`{"judgments":[...]}`, one revision), and `task-update`, `task-evidence-register` and `task-judge` accept inline `--json` (through the Hook's UTF-8/base64 transport) instead of a temporary file. Child observation ids are stored in a per-handoff namespace (`<handoff>.O1`), so parallel children can all use `O1`. bootstrap, controller-instructions and Hook output are always written as UTF-8 regardless of the console code page. Repository tests cover this behavior; overhead has not been measured on a live Codex Host, and the Claude repository's overhead benchmark numbers do not carry over to Codex.

## Installation and project setup

For normal installation, update or status checks, make an explicit request in Codex and let the installed maintenance client use a trusted, exact release input. First installation, a missing updater or recovery uses system Python 3.11+ and thaliris-bootstrap.py. The [release lifecycle](docs/release-lifecycle.md) documents the exact command and its manifest/digest trust requirements. The local read-only status command is thaliris-release status.

After Host integration is installed, the owning Controller runs codex-bootstrap once for a project with substantive file changes, including README changes, using the installed pinned runner and target repository. Bootstrap does not create a Git repository. Chat and read-only work do not need it. Core installation and project setup serve separate purposes, and source edits do not prove that Codex has loaded an update.

On READY the Controller can use `task-start '<goal>' --authority-json '<compact JSON object>'` in one direct call. The managed Hook supplies the session. See [PowerShell and file examples](docs/thaliris-task-authority.md). Define acceptance by the outcome the user needs. If they need CSV rows to survive a round trip, reopen the export and check the rows in order.

After a Thaliris update, the next `codex-bootstrap` before a new task refreshes the managed project entry and the Controller, role registry and role pack documents from the installed release. It replaces only exact known generated content and preserves text outside the entry markers. Check `workspace_policy.updated` for changes and `preserved_manual_followup` for retained custom documents. An edited managed entry still requires separate confirmation. See [workspace policy refresh](adapter/codex/README.md#workspace-policy-refresh).

Normally, `codex-bootstrap` returns the complete resident Controller instructions in one response. The adapter verifies hashes, lengths and frame boundaries before output. If output is clipped or filtered, use `controller-instructions --resident` even if END remains visible. See the [recovery procedure](docs/thaliris-controller.md#guidance-delivery-and-retrieval) for smaller slices.

See the [release lifecycle](docs/release-lifecycle.md), [Host maintenance contract](docs/thaliris-host-maintenance.md), [task authority contract](docs/thaliris-task-authority.md) and [Adapter integration protocol](adapter/codex/README.md) for maintenance and source-development details.
