# 主控直接咨询外部模型

当另一个视角可能改变下一步选择时，主控可以直接运行 `consult`。一次调用完成登记、执行和结果回收。不会创建 Codex 子代理，也不会消耗或替换已有的 `next_dispatch`。

| 需要解决的问题 | 外部协作可以做什么 |
| --- | --- |
| 创意提案越来越像，或方向还没定 | 在定稿前请 Gemini 独立构思。交代受众、感受、约束和可改变的部分，留出提出新方向的空间 |
| 工程方案沿同一假设反复返工 | 发一段获准分享的最小复现，请 Gemini 提出其他机制，或请 Claude Code 找技术反例。原负责人用实际结果检验 |
| 日期替换、固定规则批筛、已有明确检查 | 沿用原有执行角色，省去外部往返 |

外部服务需要对应的使用和数据分享许可。主控选择是否调用。发现本机 CLI 和收到某个关键词都不会触发外发。仅限本机处理的内容不能交给云端模型，原生角色也要核实实际执行位置。

## 找到入口

安装与本版 `release/core.lock.json` 匹配的 Core 和 Codex 适配器。以下命令用安装的固定入口，传 `--root <项目>`，任务命令另传 `--task-id <任务>`。Windows 需要 PATH 上的 `agy.exe` 或 `claude.exe`。

主控在任务开始、恢复、上下文压缩或路由更新时看到可用入口和适用场景。这个提示只检查可执行文件的位置。单独运行 `xhost-models` 可查看安装情况，无需启动供应商进程。已知准确模型 ID 或已配置自定义角色时可以直接使用。

| `external.provider` | 查找模型 | 可用工种 |
| --- | --- | --- |
| `antigravity` | `xhost-models --provider antigravity` 通过 `agy models` 查询当前账号的单模型 ID | `screen`、`facts`、`reason`、技术 `review`。其中 Gemini 还支持 `ideate`、`critique`、原创文本 `creative` |
| `claude` | `xhost-models --provider claude` 只核对路径和离线别名，也可填完整的 `claude-…` 模型 ID | `screen`、`facts`、`reason`、技术 `review` |

## 一次咨询

用真实候选、已登记的需求编号和可用模型 ID 替换示例值。将下面的 JSON 作为 `consult --json '<对象>'` 的参数，或放入 UTF-8 文件，用 `consult --input <文件>` 读取。需要指定任务版本时可加 `--base-revision <版本>`。

```json
{
  "work": "ideate",
  "candidate": "C1",
  "requirement_refs": ["R1"],
  "external": {
    "provider": "antigravity",
    "model": "<可用的 Gemini ID>",
    "prompt": "给成人看的无对白短片。观众应该先好奇，最后发现自己也有同样的习惯。现有提案都靠梦醒揭底，能否从日常声音出发，换个角度构思？"
  }
}
```

直接读取 `text`、`provider`、`requested_model`、`model` 和 `usage`。模型回报和调用成本以能核实的信息为准。结果是待判断的材料，不能改变任务权限。普通聊天若已有获准的直调技能，例如 `gemini-ideas`，可按技能的适用范围使用，无需专门创建受管任务。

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
{"custom_role":"second-opinion","candidate":"C1","requirement_refs":["R1"],"external":{"provider":"claude","prompt":"假设日志只会追加。轮转时有哪些遗漏风险？"}}
```

将第二段 JSON 直接交给 `consult`。主控看到角色名、来源、工种、模型和简介。每次新咨询都解析当前定义，核对供应商后才会发送角色指令和简报。两者都需要获得分享许可。正文保存在本地任务存储中，Host 和供应商也可能记录输入与输出。

## 恢复和已有任务

- 调用等待较久时继续等待原命令。工具回执丢失时从 `task-recovery` 的 `external_handoffs` 找回交接 ID，用 `xhost-result --handoff <id>` 读取原文和实际模型。未确认结果前避免重复调用。
- 外部进程在空目录中通过标准输入读取选定文本。此路径不委派项目写入、工具操作或二次派发。账号、模型或权限不符合要求时报告失败，不自动换模型或重发。单代理和冻结模型限制的任务不开放该路径。
- 已登记的 `next_dispatch.external` 仍沿用原路线。用 `expected_agent_type`（`thaliris-antigravity` 或 `thaliris-claude-code`）隔离派发，仅传 `relay_command`，省略原生模型和强度。不要再用 `consult` 重发同一份简报。旧选择和未启动重试从 `task-recovery` 恢复。分步的 `xhost-reserve` 与 `xhost-run` 仍可使用。
- 撤回尚未派发的原生选择用 `cancel_next_dispatch`，取消运行中的外部交接用 `task-dispose-dependency`。取消不代表远端已经停止计费。

[Codex 子代理说明](https://learn.chatgpt.com/docs/agent-configuration/subagents) · [Antigravity CLI](https://antigravity.google/docs/cli/headless/) · [Claude Code CLI](https://code.claude.com/docs/en/cli-reference)
