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

When editing the file yourself, omit a key to disable it or remove the file to
disable all preferences. A new managed dispatch reads the current settings.
No profile regeneration or extra handoff marker is needed on an adapter
that includes this feature.

Use a UTF-8 JSON object of at most 32 KiB. Keys are the exact
[`next_dispatch.work` values](../src/thaliris_codex/dispatch.py). Each value
must be a nonblank string of at most 2,048 UTF-8 bytes without NUL characters.
When reading preferences, the adapter skips unknown keys and invalid values.
If a key repeats, all its occurrences are ignored. Other valid keys still
work. Unsafe or oversized files, malformed JSON and non-object roots
disable the whole file. There is no default key, role fallback or project
override. Neither `CODEX_HOME` nor `THALIRIS_HOME` selects this location.

The owning Controller can receive a short diagnostic after `task-start`
or `codex-bootstrap` with an active task, and on resume or compaction.
An entry error gives its position in the object, counting from one, and
the reason. The notice omits keys and values. It grants no permission
to change the file.

Use a regular file outside the managed project. Keep your user profile and
`.thaliris` private. The adapter rejects symlinks, reparse points and files
with multiple hard links. On POSIX it also checks ownership and rejects
group or public write access to the file and both directories. On Windows,
the user profile's access controls provide that protection. Managed tools
guard obvious direct writes. This is advisory text on a shared machine.
Keep secrets out of it. Host transcripts or a model response can retain
model-visible content.

## Requesting a local update through the Controller

Only use this route when the user's current instruction explicitly
authorizes changing their personal preferences. The owning Controller
asserts that permission with `--current-user-intent` under the active task's
checked human instruction. The adapter cannot infer consent from the text.
An install or a task about a project alone provides no such permission.

Prepare a separate JSON object in the format above. Use an absolute path
under the user's private home, outside both the project and `~/.thaliris`.
Run the installed pinned runner as one standalone command in the owning
session. Substitute the actual paths and current task revision.

```powershell
& 'C:\Users\example\.codex\thaliris-run.cmd' --root 'D:\project' work-prompts-update --base-revision 12 --input 'C:\Users\example\preferences.json' --current-user-intent
```

Check the selected and changed keys and file hashes in the preview.
Repeat that command with the exact `append_to_command` suffix
(`--apply <plan_sha256>`) to apply it. A changed source, destination,
owner, task, contract or revision requires a new preview. Each command
requires a fresh admission from the installed Hook. A child, readonly
actor, foreign session or bare CLI cannot supply that admission.

Preview and apply require both the source and any existing target to pass
all checks. A parse error identifies the affected file and leaves the
original bytes intact. Repair the file locally before previewing again.
The merge keeps omitted keys. A changed existing file gets a byte-for-byte
backup named `work-prompts.json.backup-<prior_sha256>` beside it before
atomic replacement. An unchanged result leaves the file alone. Keep backups
private. The command prints no prompt text and puts none in the ledger.
It does not install profiles or prove delivery to a child.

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
and sends the preference once on the next eligible event carrying the
exact live child identity. A child `SessionStart` with source `startup`,
`resume` or `clear`, or a `UserPromptSubmit`, can deliver it before tool
use. Otherwise delivery waits for `PreToolUse` or `PostToolUse`. A denied
call leaves the flag pending. The first action may already have been
chosen. A child that finishes without another eligible event can miss
the preference. The adapter stores no prompt body in its task ledger,
recovery inbox or audit records.

Only a compact event carrying the exact live child identity can restore a
preference. Current root-only `SessionStart` events cannot identify a child.
Returning a hook response alone does not prove that a particular Host
loaded it into the model's context.
