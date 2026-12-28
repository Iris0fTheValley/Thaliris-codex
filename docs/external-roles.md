# 把外部模型派给原生子代理

安装与本版 `release/core.lock.json` 匹配的 Core 和 Codex 适配器，在支持受管 Hook 的 Host 里工作。使用对应 CLI 的本机登录和订阅。Windows 需要 PATH 上的 `agy.exe` 或 `claude.exe`。

| Codex 原生角色 | 任务包里的 `provider` | 可选模型 |
| --- | --- | --- |
| `thaliris-antigravity` | `antigravity` | `xhost-models --provider antigravity` 调用 `agy models`，按账号返回的单模型 ID 选 |
| `thaliris-claude-code` | `claude` | `xhost-models --provider claude` 只核对安装路径并列出离线别名，也可填完整的 `claude-…` 模型 ID |

以下命令都用安装的固定入口，带上 `--root <项目>`，任务命令还需要 `--task-id <当前任务>`。单独运行 `xhost-models` 可以查看两种角色和安装情况，不会启动任何供应商进程。模型目录和离线别名都不能保证账号仍有配额。

## 一次派发

主控用 `task-evidence-register --role controller --base-revision <当前版本> --input <文件>` 登记一份 UTF-8 JSON。候选和需求编号须已存在。示例只发送一个独立的问题。

```json
{
  "next_dispatch": {
    "work": "reason",
    "candidate": "C1",
    "requirement_refs": ["R1"],
    "external": {
      "provider": "claude",
      "model": "sonnet",
      "prompt": "两个目录各有一份配置，项目覆盖全局。请指出整份覆盖与逐字段覆盖各自的失败场景。"
    }
  }
}
```

1. 用返回的 `next_dispatch.expected_agent_type` 调用原生 `spawn_agent`，设 `fork_turns="none"`，选一个任务名，`message` 只传 `dispatch_hint.relay_command` 原文。省略 `model` 和 `reasoning_effort`。
2. 正常等待子代理。需要原文、来源或实际模型时，用 `xhost-result --handoff <next_dispatch.external.handoff_id>`。查看 `executor_host`、`usage.model` 和 `text`。原生子代理的交接 ID 与这里的外部交接 ID 不同。
3. 选择反重力时，将 `provider` 改为 `antigravity`，用目录中可用的 ID 替换 `model`。切换模型需登记新任务包。

Codex 的[原生子代理](https://learn.chatgpt.com/docs/agent-configuration/subagents)使用父线程的模型提供方。这里的两个原生角色由 Luna/high 转交已绑定的单次命令，供应商 CLI 执行实际问题。原生转交会产生少量 Codex 开销。想省掉转交时，主控可用同一份 `next_dispatch` **内部对象** 作为输入文件，直接执行 `xhost-reserve --role <下表角色> --base-revision <当前版本> --input <文件>`，再用返回的 `launch_args` 执行。两条路径择一。

| 工作 | 直接派发的 `--role` | 模型范围 |
| --- | --- | --- |
| `facts`、`screen` | `investigator` | 两种供应商 |
| `reason` | `reasoning-specialist` | 两种供应商 |
| `review` | `reviewer` | 两种供应商，仅技术审查 |
| `ideate`、`critique` | `reviewer` | 获授权的 Antigravity Gemini |
| `creative` | `reasoning-specialist` | 获授权的 Antigravity Gemini，仅原创文本 |

## 固定常用角色

在 `~/.thaliris/roles/second-opinion.toml` 或项目的 `.thaliris/roles/second-opinion.toml` 定义[自定义角色](custom-roles.md)。项目文件整份覆盖同名全局文件。

```toml
work = "review"
provider = "claude"
model = "sonnet"
description = "复核技术方案中的隐含假设"
instructions = "先指出会改变结论的反例，再解释影响范围。"
```

```json
{"next_dispatch":{"custom_role":"second-opinion","candidate":"C1","requirement_refs":["R1"],"external":{"provider":"claude","prompt":"假设日志只会追加。轮转时有哪些遗漏风险？"}}}
```

主控会看到角色名、来源、工种、模型和简介。只选角色名不会向外发送内容。选定时显式确认供应商，角色指令和本次问题一起冻结。外发前确认两者都获准分享。正文保存在本地任务存储中，Host 和供应商也可能记录输入与输出。

## 边界和恢复

- 外部进程从标准输入读取文本，在空目录运行。只发所选材料，不委派项目写入、工具操作或继续派发。既有的挂钩式 Claude 只读交接仍支持原来的 `claude_model` 输入格式。
- `task-recovery` 可找回未启动和可重试任务的命令，`external_handoffs` 列出仍在运行和近期结束的交接。原生启动失败后按回执中的任务名重试，沿用原模型和原问题。撤回未派发选择用 `cancel_next_dispatch`。已绑定的交接用 `task-dispose-dependency` 取消，取消不能证明供应商停止了计费。
- 账号验证失败、模型回报不符、超时或异常工具活动都会报告失败。不会自动换模型或再次消费配额。单代理任务和冻结模型限制的任务不开放此路径。
- 参数参考 [Antigravity CLI](https://antigravity.google/docs/cli/headless/) 和 [Claude Code CLI](https://code.claude.com/docs/en/cli-reference)。
