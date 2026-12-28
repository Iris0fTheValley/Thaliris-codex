# 自定义 Thaliris 角色

一个 UTF-8 TOML 文件定义一个角色，文件名去掉扩展名就是派发时用的名字。

| 使用范围 | 文件示例 |
| --- | --- |
| 当前用户的所有项目 | `~/.thaliris/roles/archivist.toml` |
| 单个项目 | `<Thaliris 项目根>/.thaliris/roles/archivist.toml` |

项目根使用受管命令的 `--root`，可以与 Git 根目录不同。项目定义整份覆盖同名全局定义。删除项目文件后，新派发重新使用全局定义。项目文件无效时会报告错误，同名全局定义不会悄悄接管。

```toml
work = "facts"
description = "追溯技术说法的原始出处和适用版本"
instructions = """
优先定位最早可核实的发布记录。指出二手转述遗漏的条件。
如果版本之间结论不同，分别给出证据。
"""
```

- 名称匹配 `[a-z][a-z0-9_-]{0,63}`，内置工种、角色和原生配置名保留。使用普通文件，每份最多 32 KiB。
- `work`、`description`、`instructions` 三个字段均必填。`work` 从 [工种表](../README.md) 选择，继承对应的原生角色、权限、模型路由和约束。审美判断选 `ideate`、`creative` 或 `critique`。只读角色无法通过指令取得写入权限。
- 需要[外部模型](external-roles.md)时，另加成对的 `provider` 和 `model`。主控通过 `consult` 直调外部角色。每次调用读取当前定义，显式确认供应商，指令正文和获准的问题会一起发出。下面的正文投递时点和定义变更规则只适用于普通角色。
- 主控在受管任务启动、重新进入或压缩恢复时看到名称、来源、工种和简介。简介展示前 160 个字符。只在目标子代理身份绑定后投递正文。不要放入密钥，Host 可能记录上下文。

在 `task-evidence-register` 中选择角色，将示例中的候选和需求编号换成实际值。

```json
{"next_dispatch":{"custom_role":"archivist","candidate":"C1","requirement_refs":["R1"]}}
```

使用返回的 `expected_agent_type` 发起隔离派发，本例为 `thaliris-investigator`。可在交接中说明此次目标。自定义名字只用于受管选择，无需生成原生 agent 文件。若同时指定 `role` 或 `work`，须与继承的工种一致。

任务包和重试保留选中的定义标识。选择后改动或删除定义，需要恢复原定义，或取消旧选择再派发。若 Host 先报告子代理启动、稍后才确认身份，正文会延迟到该子代理下一次可用工具事件。没有后续事件时无法补投，关键交付条件仍应写在交接中。
