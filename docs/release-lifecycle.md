# Release lifecycle

The release client selects a bundle, verifies both wheel archives, prepares a
runtime at its permanent physical path, and executes that candidate's own plan
and installer. Package versions describe compatibility; they never establish a
release or installation identity. The existing `thaliris codex-maintenance-plan`,
`codex-install` and `codex-uninstall` interfaces remain available.

## Normal agent-driven maintenance

The normal user request is "install/update/repair/check Thaliris" in Codex.
The root model chooses the actual maintenance instruction and trusted exact
release input, checks local status, and invokes the verified installed updater.
Users need not handle manifests, wheels, candidates or maintenance contracts.
Release selection remains a separate trust decision: unsigned `latest` and a
same-origin checksum are not trust roots. Automatic trusted discovery is deferred.

For integrated maintenance the model supplies `--current-user-intent`, the actual
`--human-instruction`, and explicit absolute `--home`, `--project`, `--cache` and
trusted release inputs to the installed `thaliris-release` console, or its exact
Python with `-I -B -m thaliris_codex.release_manager`. The Hook admits only one
standalone, unambiguous invocation of its verified installed updater. It rejects
known children/delegates, readonly, fenced and abandoned actors; unsupported
entrypoint spellings, compounds, injected tokens and duplicate arguments fail closed.
The flag and instruction alone never grant permission.

The Hook observes each valid `UserPromptSubmit` as a new epoch, including identical
prompts and prompts beyond the legacy telemetry ring. It stores hashes, never prompt
text, separately under `~/.thaliris/host-maintenance`. It does no language/keyword
classification. The Hook issues a ten-minute single-use execution capability bound
to the latest observed prompt, session, action, home, project/cache, release input
and digest, behavior flags, instruction hash, installed/updater identity, Hook
ABI/spec/protocol and exact resume-contract hash. The process consumes it atomically
before preparation. Replay, cross-session/scope use and changed evidence fail closed.
It rechecks prompt epoch, fences, updater/installed identity and resume bytes before
dispatch; a new prompt before dispatch requires a fresh operation. Once the exact
Host transaction starts, later input does not safely interrupt or undo it: its
journal and original contract remain the recovery authority.

This is **Hook-observed, model-selected shared-OS governance**, not authentication
of a human or a universal Controller. `host_actor_assurance` remains `UNKNOWN`.
Native actor fields that are absent cannot distinguish an otherwise identical
delegate; a Hook epoch proves the latest observed prompt event, not an independently
attested native user-turn identity. Those limitations are not promoted to guarantees.
Damaged/missing observations, restrictions or fence evidence grant no capability.

All mutation still uses the selected candidate's exact maintenance plan, ownership
receipt and recoverable transition. An observation is audit metadata, never legacy
adoption or an overwrite grant. Existing standalone exact-contract maintenance stays
available. An older installed Hook still rejects the new high-level path; transition
to a supporting Hook uses that existing explicitly authorized exact-contract route.
Disk updates never prove the running Desktop loaded the new Hook.

## Explicit CLI and standalone bootstrap/recovery

System Python 3.11 or newer is the only client prerequisite. Obtain and trust
`thaliris-bootstrap.py` from a selected release first. Obtain that release's
`release.json` SHA-256 from an independently trusted selection, then run:

```powershell
py -3.11 thaliris-bootstrap.py install --manifest https://github.com/Iris0fTheValley/Thaliris-codex/releases/download/RELEASE/release.json --manifest-sha256 TRUSTED_DIGEST --standalone-maintenance --human-instruction "Install this exact Thaliris release into my Codex home."
```

Replace `RELEASE` and `TRUSTED_DIGEST` with the actual selected tag and 64-digit
digest. The instruction must be the actual human request. The client creates and
removes its own disposable pip bootstrap environment, installs the verified
archives there, and prepares a dedicated runtime without pip, setuptools or
executable `.pth` files. No checkout, manual pip/venv setup or project pytest run
is needed. The base Python standard library and operating system remain trust
dependencies. A standalone executable that works without system Python is deferred.

Bootstrap is for first installation, missing updater and recovery. It does not
duplicate candidate verification or provide the normal cache-hit updater path.
`--standalone-maintenance` explicitly selects baseline instruction governance only
when no managed installation exists; it cannot replace missing integrated evidence.
It grants no attested session or actor identity. With damaged installed ownership,
use the preserved exact-contract recovery route rather than a broad bootstrap repair.

The installed updater supports these actions:

| Action | Behavior |
| --- | --- |
| `prepare` | Prepare and verify a candidate without changing the Host. |
| `install` | Generate a durable exact plan and execute the candidate installer. |
| `update` | Select the requested release and apply the same owned-byte installation contract. |
| `repair` | Reuse/reconstruct a verified candidate and retry installation under the same ownership rules. |
| `uninstall` | Execute the selected release's uninstaller, preserving unowned bytes and runtime/recovery evidence. |
| `status` | Read local candidate, runtime/ownership/surface, project and pending facts; an optional release adds comparison. |

`thaliris-release` (installed console) and
`python -I -B -m thaliris_codex.release_manager` expose the same actions after a
release environment exists. `--home` selects a Codex home, `--project` selects the
project whose definition facts are diagnosed, and `--cache` selects the final
physical runtime/state directory. Windows defaults use the current Codex package's
physical LocalCache; other platforms require `--cache`. A staged/offline bundle
can use a local manifest path and `--artifacts DIRECTORY`.

`thaliris-release status` needs no manifest, digest, wheel download, candidate
creation or pip environment. An explicit `--manifest` and `--manifest-sha256` pair
adds comparison without changing local facts. Cache-root discovery is independent
of allocating a new runtime leaf. If native cache discovery is unavailable, local
Host facts still work and `cache_inventory` is `UNKNOWN`; an explicit `--cache`
can supply that inventory. On a miss the installed updater creates pip tools
only in a disposable environment; pip never enters an immutable runtime.
Runtime preparation renders the public updater console to start Python with
`-I -B` before imports, including from a plain terminal. That wrapper is created
only inside the new candidate and included in its complete manifest. The primary
launcher ABI and final-path/location checks are unchanged.

Maintenance actions save the exact low-level contract and return `saved_contract`.
If maintenance becomes pending, resume with `--resume SAVED_CONTRACT` and an actual
human retry instruction. This replays the original contract bytes, selected
executor, instruction, prior installation identity and recovery policy. It never
generates approval for a partial generation. Install/update/repair all retain the
normal ownership rules: neither damaged receipts nor modified runtime files gain
permission for broad overwrite or legacy adoption. Resolve those reported manual
actions explicitly. `--refresh-model-catalog` requests an actual upstream refresh;
ordinary same-release maintenance keeps the default catalog lifecycle behavior.

Resume requests receive a new operation capability bound to the original contract
bytes; consumed capabilities are never reusable. If updater/installed evidence is
damaged or unavailable during a partial transition, use the independent exact-contract
recovery interface. A high-level capability does not reauthorize a partial generation.

## Identity and reuse

`release.json` is canonical UTF-8 JSON and binds the expected repository, release
tag, full Core and Adapter source commits, both wheel filenames and SHA-256
digests, Python compatibility, Core state schema, Adapter protocol, managed hook
ABI, maintenance contract and runtime manifest format. Artifacts must name that
repository's exact release download paths. The runtime selection carries the
complete release binding. Both installed `direct_url.json` archive hashes must
match the release, in addition to validating the complete installed runtime
manifest and permanent-location anchor. Version equality cannot substitute.

Successful candidates have separate complete records outside their runtime.
Every reuse validates the original physical path, saved complete release binding,
saved runtime SHA-256, Core and Adapter provenance, console smoke and Host preflight.
The installed updater performs this search before acquiring wheels. A verified hit
skips both wheel acquisition and runtime construction; only a miss invokes acquisition.
Drift produces a cache miss and a new UUID directory; it never mutates the old
runtime. Failed attempts and concurrent attempts likewise retain distinct leaves.
Repeated updates use the installer to evaluate exact bytes and ownership; there
is no version-based shortcut that can report a corrupt installation as current.

Release-backed Host ownership uses a version-3 receipt with an explicit release
binding capability. The earlier version-1 and version-2 readers reject that
format. Legacy receipts remain readable, while an unrecognized release-binding
field in a legacy receipt is not promoted to release ownership.

### Restart decisions

Use the completed install result to decide whether this operation added a
restart request. A successful `HOST_INTEGRATION_UNCHANGED` adds none. It
cannot clear a previous `RESTART_CODEX_ONCE`. The same version can still
repair changed files, so use the actual result even on a retry. For
`INSTALL_INCOMPLETE`, follow the reported recovery action before activation.

Batch compatible runtime changes before installing. Documentation and test
changes alone need no Host installation. When a restart is due, save work
and wait for a confirmed idle window across the Host. A single turn's
`task_complete` can be followed immediately by another `task_started` in a
continuous goal. Never schedule a shutdown from that event or a fixed delay.
If activity is uncertain, keep the restart pending. After relaunch, check
the new process and the pinned runner separately.

On Windows, copy [thaliris-restart](../skills/thaliris-restart/SKILL.md)
with its enclosing directory to `~/.codex/skills/thaliris-restart` once.
Invoke `$thaliris-restart` in the original thread. If the thread resumes on its
own, check its existing ticket before doing more work. Use a temporary thread
heartbeat only when a separate wake-up is needed and allowed. Arm only watches
for normal exit. An independent operator can use Restart instead after confirming
Host-wide idle. Do not combine them. If the watcher or heartbeat is unavailable,
open the same thread and run Check. Only Finish consumes a verified restart.
No permanent background service or scheduled shutdown is required.

Use `& $tool Inspect` for a read-only snapshot without a checkpoint. It identifies
the Store desktop and its unique app-server in this Windows session. The service
can come from the package or the current user's `CODEX_CLI_PATH` pointing to
`codex.exe` or `current\codex.exe` under `%USERPROFILE%\.codex\core-patched\`.
The latter requires a `current` junction directly targeting a sibling directory
named with a four-part numeric version. No other links are accepted in these
paths. Check requires the same source on both sides of a restart. Older tickets
without a source imply Store. A process snapshot alone cannot verify Host hooks
or routing.

After a Store update, a versioned `THALIRIS_CODEX_EXECUTABLE` may point to a removed
desktop package even while another CLI on PATH works. In the restart skill, run
`& $tool RepairCli` to inspect the user setting without a restart ticket. Only
an authorized Controller should apply a STALE plan with `& $tool RepairCli -Apply`.
This backs up the previous value and updates only a missing older executable in
the same Store family, library and architecture after matching the running desktop
and its packaged app-server. A core-patched server cannot authorize this repair.
Existing processes retain their environment. An updated adapter
can follow the repaired user setting even in a process that inherited the missing
Store path. It checks the newer package path with Windows before using it.
Recheck catalog freshness separately with the pinned runner.

Status keeps runtime identity, available-release skew, project facts, pending
transition state, live Host loading and restart completion as separate facts.
Loaded Host identity and restart completion remain `UNKNOWN` because disk
inspection does not observe the running Host. It also checks receipt-owned files,
the managed global instruction block, owned hook entries and the saved catalog,
mode-hint and wait-guidance fragments. User edits in shared files are preserved
and reported separately from runtime identity. Project generation facts are
read-only diagnostics; they do not authorize an old reader to trust future bytes.
`project_host_relation` compares the project's managed instruction digest with the
current reader and the exact validated installed runtime's read-only bootstrap
diagnostic, after the current Core and Adapter wheel hashes match the selected
manifest. `HOST_UPDATE_REQUIRED` means the project matches the current renderer
while the installed runtime expects different bytes; status recommends updating
the runtime before project initialization. A changed project reports `DIFFERENT`,
and missing or unverified reader evidence reports `UNKNOWN`. This comparison uses
the rendered instruction digest, not package version, and does not report whether
the running Host loaded either copy.
Status includes a read-only candidate reference inventory and preserves drift
evidence. Automatic runtime/failed-attempt garbage collection is deferred: there
is no complete native loaded-runtime reference oracle, and no safe deletion grant
is inferred from an apparently unused cache record.

## Build, gates and trust

Codex adapter 1.0.0 requires Core 0.6.4 or newer within the 0.6 line. The
adapter reads ledger input before taking Core's reentrant task transaction.
It checks authority and lifecycle evidence against one anchor, then holds the
transaction through the ledger mutation and checkpoint. Older stored anchors
still load with their original defaults. CI and
release builds take the exact Core commit from `release/core.lock.json`; that
reviewed pairing identifies the ledger and adapter protocols exercised by the
gates. A manual CI `core_ref` runs a compatibility experiment and leaves the
release lock unchanged.

The tag-triggered `release.yml` workflow first calls the complete `ci.yml` source
suite as a reusable workflow, with no compatibility override, so release
validation uses the reviewed Core lock. It then builds each final wheel once,
constructs the manifest from those archives and exact checkouts, and generates
GitHub build attestations. Six Windows/Ubuntu Python 3.11–3.13 gates download those same bytes,
verify attested repository/workflow/source tag/source commit, then exercise the
actual artifacts through disposable bootstrap, runtime and temporary Host
integration. The final publish job depends on every gate and publishes only that
downloaded bundle. It never rebuilds for publication. The native Codex hook trust
operation is modeled in disposable Host tests; actual live Host loading is a
separate unverified platform boundary.

An attestation verifier should constrain all of these externally selected facts:

```text
gh attestation verify release.json --repo Iris0fTheValley/Thaliris-codex --signer-workflow Iris0fTheValley/Thaliris-codex/.github/workflows/release.yml --source-ref refs/tags/RELEASE --source-digest EXPECTED_ADAPTER_COMMIT --deny-self-hosted-runners
```

Apply the same checks to the bootstrap and wheel files if selecting trust through
GitHub attestations. GitHub documents [attestation generation and permissions](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations),
[verification identity constraints](https://cli.github.com/manual/gh_attestation_verify)
and [release publication APIs](https://docs.github.com/en/rest/releases/releases#create-a-release).
The workflow requires repository/platform attestation support and configured
workflow token permissions. Those remote capabilities, protected tag policy,
successful matrix execution and any published release are not established by
local tests or this document.

The stdlib client deliberately requires an externally selected manifest digest.
It does not implement an online Sigstore verifier or trusted automatic `latest`
discovery. A SHA-256 downloaded beside an unsigned manifest is insufficient. This
means a user must obtain a reviewed digest separately (or verify the GitHub
attestation with independently selected repository, workflow, tag and commit).
This practical UX limitation is retained until the full external trust/discovery
behavior is verified. The bootstrap itself must also be trusted before execution;
the manifest cannot retroactively authenticate code already running.

## Source development

### Native handoff check

Run `python -m scripts.verify_native_spawn_runtime` at the Adapter root with
the selected Core checkout in `THALIRIS_CORE_SOURCE` (default sibling
`core/Thaliris`). The default builds disposable wheels. To test the actual
release wheels, use the matching source versions and select the manifest
digest independently from the bundle.

```powershell
$env:THALIRIS_CODEX_EXECUTABLE = $selectedCodexExe
python -m scripts.verify_native_spawn_runtime --bundle $bundleDirectory --manifest-sha256 $reviewedDigest
```

The probe prefers the CLI's bundled roster. If the role model is missing,
it can read the managed online catalog from the original Codex home after
checking ownership, configuration, catalog digest and CLI reuse identity.
It never refreshes the catalog or substitutes a different child model.
Exit 2 with `UNKNOWN` means a prerequisite was unavailable. For a roster
mismatch, compare the reported CLI version with the executable used by the
desktop before changing any installation.

A real isolated app-server runs the candidate Hooks. A loopback provider
returns synthetic responses. Check `candidate_packages`, `catalog_source`,
`child_request_model` and the routing observations. The probe checks that
the parent sentinel stays out of the fresh child and rejects stale or
misidentified handoffs. Run `python -m pytest tests/test_native_spawn_identity.py
tests/test_native_managed_acceptance.py` separately for protocol fixtures.
This check cannot establish signed-in desktop activation or model quality.

For the full role and prompt comparison, run
`python scripts/verify_model_catalog_runtime.py --json`. When bundled
models are insufficient, this separate probe can restore original templates
from the local model cache in memory. It requires the original export digest
from the receipt and byte-for-byte agreement after reapplying the patch.
Both passes must use the same original. If recovery is unavailable, supply
an original export with `--online-export`. The report distinguishes native
fork and cold resume limitations from regressions in the patched catalog.

### Development fixtures

For synthetic handoff tests, use `simulated_codex_cli` to keep diagnostics
independent of the developer's Codex installation. It selects a missing CLI
under the temporary project. A missing payload field still produces a gap
with an `UNKNOWN` binary identity. Use `managed_role_profile_home` for private
role definitions. Tests of binary attribution use a fixture binary instead.
These fixtures do not apply globally or replace installed-runtime acceptance.

Source checkouts use the existing editable development/test workflow and selected
Core checkout. Release clients do not run it. Local builds from uncommitted source
are verification fixtures and cannot claim publishable source provenance. The
release manifest builder rejects tracked source changes and requires the selected
release tag to resolve to the Adapter checkout commit. Final artifact publication
and production Host maintenance require their separate actual authority.
