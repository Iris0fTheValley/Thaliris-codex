# 如何减少往返并核对用量

[English](#usage-and-coverage)

只要下一步能按已知规则确定，就可以让工具在同一次调用中继续。例如，先检查构建产物是否就绪，只有确认就绪才运行验证。遇到意外输出，即使命令退出码是 0 也要停下来核对。判断质量、解释失败、取舍和最终验收仍由相应负责人承担。

简单检查优先复用已有测试或原生循环。对于无需交互、能自行结束的命令，固定入口的 `execution-wait --tool-source` 提供三种选择。工具只跟踪自己启动的命令。执行状态不明时，先查原进程或持久回执。

- 等待单条长命令，用 `observeOwnedCommand`。
- 检查顺序和预期都已确定，用 `runOwnedChecks`。精确字符串或正则都要匹配完整输出，包括换行。
- 下一步取决于上一步的输出，用 [`runOwnedSteps`](execution-wait.md#branching-on-a-command-result)。生成器只会收到退出码为 0 的完整输出，核对后再按已知规则决定是否发出下一条命令。

两种多步调用都保留原始返回值。在同一工具会话中，用 `load(evidence_key)[i]` 复查第 `i` 步（从 0 开始）。未返回存储键时看 `evidence[i]`。跨会话交接时保留可重新打开的原件。

`runOwnedChecks` 默认遇到首个异常就停。仅当同一版本的检查彼此独立，且失败后仍可继续时，才传入 `{independent: true}`。为各步的 `exception` 指定正整数 `exit_code` 和精确的非空完整诊断 `expect`。两者都匹配且输出与成功预期不同，才会把失败记入 `exceptions` 后继续。其他异常、取消或状态不明都会停止。

简短交付可在原写入命令中读回文件，直接返回落盘结果或需要决定的异常。保留原件供复核，按需查看大文件。固定计算可放在已有入口附近，每次用当前输入重算。批量检查另有摘要模式。工具会话能保存证据时，`runOwnedChecks` 用 `matched` 统计成功步骤，另列已声明且匹配的 `exceptions`，遇到意外则指出停止位置。

## 提交最后一次判断并尝试关闭

只有当主控已经决定如何判断证据并决定关闭任务时，才在固定入口的一次独立调用中使用 `--task-id <id> task-judge --role controller --base-revision <n> --input decisions.json --close`。也可用 `--json`，支持单条、批量及 `task-status --view judge` 提供的分组。若还要根据判断结果决定下一步，省略 `--close`。

两步分别提交。判断失败就停止。判断成功后，关闭只使用该次判断返回的版本，重新核对任务、主控、执行风险和验证结果。`--override-reason` 仅作用于判断。若关闭受阻，命令返回非零退出码，`judgment.revision` 和 `judgment.appended` 标明已写入的版本和条目。先查 `task-status` 并处理阻塞原因，仍需关闭时只按当前版本执行 `task-close`。关闭本身不代表产品验收。

若看到 `TASK_AUTHORITY_CHECKPOINT_FAILED`，Core 已写入回执所示的变更。请保留回执，先用同一任务的 `task-status` 核对授权记录。授权恢复可能回到较早的快照。不要重放已提交的操作，尤其是回执中 `status` 为 `DONE` 时不要再次关闭。

## 什么时候读用量

- **开始或恢复时**，若近期多个同模型回执显示缓存读取比新增输入和输出合计还贵，主控会看到一条等价成本提示。比较后续可能节省的重读与重建上下文的代价。保留仍在工作的负责人和必要证据。压缩本身不会再触发提示。
- **任务关闭时**，`native_usage` 默认在锁外合计读取最多约 16 MiB 的未压缩日志尾部，所有线程共用。长任务往往只有局部读数。主控可在 `task-close` 或 `task-judge --close` 后加 `--usage` 或 `--usage roles`，关闭成功后一次读取任务范围内的完整可用历史。缺失不会阻止关闭。
- **仍在执行时**，任务主控可用固定入口的 `--root <project> --task-id <id> task-recovery --usage` 查询详细用量。明细和关闭摘要都从任务首次绑定主控时开始统计，涵盖主线程和已绑定的原生子线程。同一主线程中穿插的其他工作也可能计入。缺少起点的旧任务显示 `unknown`。
- **离线复查时**，在装有对应适配器的环境里从仓库根目录运行下方命令。它读取指定本机线程和索引中所有原生后代，包括未绑定到 Thaliris 任务的线程。可省略起止日期。时间段左闭右开。

```sh
python tools/agent_tree_audit.py --usage --root <thread-uuid> --sessions-dir <codex-home>/sessions --from 2026-12-01T00:00:00Z --until 2026-12-02T00:00:00Z
```

所有用量入口都可用 `--usage roles` 只看角色分项和覆盖情况。整个查询窗内至少有一条响应回执时才列出 `by_role`。此时仅有工具调用的角色额度为 `null`。全窗无响应回执时只返回 `coverage: unknown`，可能另附 `diagnostic`。任务查询按绑定角色归组，离线复查按索引中的原生角色映射归组。未知角色归入 `by_role.unknown`。

## 怎样判断是否真的节省

`observed` 表示选中的线程均读到了回执且没有发现已知缺口。`partial` 提醒有抽样、缺失、损坏或未计价项。`unknown` 表示无法给出读数。分段历史检查依据首行声明的起点和前一段的末尾序号。段内缺行或缺失首行元数据时，检查可能漏报。

显式查询 `--usage` 遇到缺少解码器的 `.zst` 文件时，`partial` 和 `unknown` 都会附带 `diagnostic`。请用支持 `compression.zstd` 的 Python（通常为 3.14 或更新版本），或在装有可用 `zstandard` 的环境里重跑上方离线命令。

详细结果按 `controller`、`children` 和 `by_model` 展示同一份 `totals`，失败子线程是子集。角色视图保留时间范围、总额度、缺失和抽样线程数，并直接列出无效记录、不可读文件、重复响应、未定价响应和推断模型的计数。摘要不保存对话、不改变任务状态。

按每个线程唯一的响应回执统计。新增输入等于输入减去缓存读取。输出已含推理。缺少模型字段时使用当时可见的设置，数量见 `inferred_models`。无法定价的响应计入 `unpriced_responses`，只有未知模型时金额为空。按[标准速率](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business)折算的额度与实际账单可能不同，外部服务另计。

比较相同任务、输入、风险和验收范围下从开始到验收的全部消耗，包括失败与修复。对照检查覆盖、误报漏报和用户能看到的结果。单靠退出码、较少响应或某项成本占比无法判断质量或可节约的比例。

## Usage and coverage

Combine operations while a known rule determines the next step. For example, check whether a build is ready and run verification only if it is. Stop for judgment or unexpected output, even on exit zero. Prefer existing tests or a simple native loop. For finite noninteractive work, the pinned runner's `execution-wait --tool-source` offers three options.

- `observeOwnedCommand` waits for one long command.
- `runOwnedChecks` compares fixed checks against the entire expected output including line endings.
- [`runOwnedSteps`](execution-wait.md#branching-on-a-command-result) lets a generator branch on prior output. Validate the complete exit-zero output before yielding another command.

For either sequence, inspect `load(evidence_key)[i]` in the same tool session or `evidence[i]` on direct return. Keep durable originals for handoff. Reconcile an uncertain launch before doing anything that could repeat it.

`runOwnedChecks` stops on the first exception by default. Use `{independent: true}` only when each check can run on the same revision regardless of the others. For a known failure, declare a step's `exception` with a positive integer `exit_code` and a specific nonempty full diagnostic in `expect`. Only a match on both, distinct from successful output, goes into `exceptions` and lets the sequence continue. Unexpected results, cancellation and uncertainty stop it.

For a short deliverable, the write command can read the file back and return the saved result or flag an exception that needs a decision. Keep the original for review and inspect large files on demand. You can put routine calculations near the existing entry point and recompute from current inputs. For batch checks, when the tool session can store evidence, `runOwnedChecks` counts successes in `matched`, lists declared matches in `exceptions` and identifies where an unexpected result stopped the run.

When the owning Controller has decided both the judgments and closure, use the pinned runner once with `--task-id <id> task-judge --role controller --base-revision <n> --input decisions.json --close`. The usual `--json`, batch and group forms work too. Omit `--close` when the judgment result could change the decision.

These are separate commits. A rejected judgment stops the command. Closure uses the committed judgment revision and rechecks task, owner, execution risk and verification. Any `--override-reason` applies only to judgment. If closure fails, the command exits nonzero and returns the recorded `judgment.revision` and `judgment.appended`. Inspect `task-status`, resolve the blocker and retry only `task-close` at the current revision if appropriate. Closure does not establish product acceptance.

On `TASK_AUTHORITY_CHECKPOINT_FAILED`, Core already committed the write shown in the receipt. Keep the receipt and inspect `task-status` for the same task to reconcile authority. Recovery can restore an earlier snapshot. Do not replay a committed write or retry closure when the receipt shows `DONE`.

When recent cache reads dominate, task start or resume can show a cost comparison to the owner. It never forces a context switch. By default, `native_usage` at closure shares a roughly 16 MiB tail budget across uncompressed files. The owning Controller can add `--usage` or `--usage roles` to `task-close` or `task-judge --close` to read the full available task history once outside the lock after success. Missing data does not block closure.

For details on an active task use the pinned runner with `--root <project> --task-id <id> task-recovery --usage`. Task reports start at the first controller binding and cover the controller thread, including interleaved work, and bound native children. Older tasks without a start time return `unknown`. The offline command above uses the installed adapter environment and the entire indexed native tree. Both time bounds are optional. The start is inclusive and the end exclusive. Compressed histories need Python 3.14+ or optional `zstandard`.

If an explicit `--usage` query encounters a `.zst` file without a decoder, both `partial` and `unknown` results include a `diagnostic`. Rerun the offline command above with Python providing `compression.zstd` or with a working `zstandard` installation.

`observed` means all selected threads had receipts without detected gaps. The split history check compares the first header's declared boundary with the preceding segment's final ordinal. It can miss gaps within a segment or a missing header. Sampling, gaps, invalid data or unpriced responses yield `partial`. Missing observations yield `unknown`.

All usage commands accept `--usage roles` for a compact breakdown. The view includes `by_role` only if the query window contains at least one response receipt. In that case, roles with only tool calls have `null` credits. With no response receipts in the entire window, the result contains only `coverage: unknown` and an optional `diagnostic`. Task queries group by bound role. Offline queries map native roles from the index. Unrecognized roles appear under `by_role.unknown`. The role view retains the time window, total credits, missing and sampled thread counts, and counts of invalid records, unreadable files, duplicate responses, unpriced responses and inferred models.

The detailed report breaks down the same totals by `controller`, `children` and `by_model`. Count response deltas once, subtract cache reads from input, and count reasoning within output. See `inferred_models` for model fallback and `unpriced_responses` for omissions. [Standard equivalents](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business) exclude external providers and can differ from billing. Compare the entire cost through acceptance, including retries, with equivalent coverage and user-visible quality.
