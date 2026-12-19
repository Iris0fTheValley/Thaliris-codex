# Personal prompts by work

| Location | Who receives it | What belongs here |
| --- | --- | --- |
| Global and project AGENTS entries | Controller and fresh children | Shared boundaries and startup pointers. Headings do not restrict visibility. |
| Bootstrap and Controller recovery | Owning Controller | Assignment, routing and acceptance decisions |
| Native role profile | Every assignment using the profile | Stable responsibilities and capabilities |
| Selected handoff | Assigned child | Goal, constraints, relevant inputs and acceptance criteria |
| Work preference | Bound direct child matching the selected work | Optional personal methods for that kind of work |

Use the most specific applicable location. A reviewer can receive technical
review, ideation or critique. A shared profile cannot isolate these cases.
Even a work key can cover multiple domains. Leave broad keys unset when the
preference only fits one domain. This controls automatic delivery, not file
access or what a participant can repeat in a handoff or report.

## Configuration

Create `~/.thaliris/work-prompts.json` in your own user profile to give
different guidance to children that share a native role. For example, the
following preferences apply to technical work. A creative assignment using
the same profile gets none of them.

```json
{
  "design": "Trace the caller and the failure path before changing shared state.",
  "implement": "Exercise the changed behavior with one real input.",
  "review": "Show a concrete reproduction for each blocking finding."
}
```

Edit the file yourself. Omit a key to disable it, or remove the file to
disable all preferences. A new managed dispatch reads the current settings.
No profile regeneration or extra handoff marker is needed on an adapter
that includes this feature.

Use a UTF-8 JSON object of at most 32 KiB. Keys are the exact
[`next_dispatch.work` values](../src/thaliris_codex/dispatch.py). Each value
must be a nonblank string of at most 2,048 UTF-8 bytes without NUL characters.
Malformed files, duplicate or unknown keys and invalid values disable the
whole file silently. There is no default key, role fallback or project
override. Neither `CODEX_HOME` nor `THALIRIS_HOME` selects this location.

Use a regular file outside the managed project. Keep your user profile and
`.thaliris` private. The adapter rejects symlinks, reparse points and files
with multiple hard links. On POSIX it also checks ownership and rejects
group or public write access to the file and both directories. On Windows,
the user profile's access controls provide that protection. Managed tools
guard obvious direct writes. This is advisory text on a shared machine.
Keep secrets out of it. Host transcripts or a model response can retain
model-visible content.

## When a child receives guidance

Only the Controller's explicit work selection on a verified, live, top-level
handoff is eligible. The original spawn message and hash stay intact, even
if the Host presents encrypted text. No preference is inferred from that
text, a role alone, a task name or an unconfirmed native identity. Generic
children, nested Scanners and the Controller receive no prompt through this
feature. The text grants no authority and changes no route or tool decision.

The adapter uses [Codex hook context](https://developers.openai.com/codex/hooks/)
at `SubagentStart` if the native spawn identity is already verified. If the
parent's native spawn result arrives later, the adapter holds a pending flag
and sends the preference once on the next eligible child `PreToolUse` or
`PostToolUse`. A denied call leaves the flag pending. The first action may
already have been chosen. A child that finishes without another eligible
event can miss the preference. The adapter stores no prompt body in its
task ledger, recovery inbox or audit records.

Only a compact event carrying the exact live child identity can restore a
preference. Current root-only `SessionStart` events cannot identify a child.
Returning a hook response alone does not prove that a particular Host
loaded it into the model's context.
