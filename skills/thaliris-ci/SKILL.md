---
name: thaliris-ci
description: 在 Windows 上跟踪当前 Thaliris 任务对应的 GitHub Actions 运行，自动建立本地回执，核对提交与重跑次数。适用于推送后等待 CI 或连接断开后复核同一次运行。不会启动、重跑或取消远端工作流。
---

# Thaliris CI 观察

使用 PowerShell 7.3+ 和当前用户已安装的固定启动器。仅由负责观察的 Codex 线程运行。任务和线程标识只用于关联证据，权限按原任务执行。

1. 在要验证的仓库内核对 `git rev-parse HEAD`。从已有证据或 `gh run list --commit <SHA> --json databaseId,attempt,headSha,workflowName,status,conclusion` 选定目标。核对仓库和工作流，使用确切的运行编号与尝试次数。不要默认取最新或第 1 次。多条工作流分别判断。
2. 取当前已获授权的 Thaliris 任务 ID。由观察者填好参数，勿要求用户编写 JSON。把下面的占位符替换成实值。运行中或预计耗时较长时，用固定启动器 `execution-wait --tool-source` 提供的 observeOwnedCommand 包裹这条前台命令。如果外层返回运行中的句柄，继续等待该句柄。

   ```powershell
   pwsh -NoProfile -File "$HOME/.codex/skills/thaliris-ci/scripts/watch.ps1" -Run 'https://github.com/OWNER/REPO/actions/runs/RUN_ID/attempts/ATTEMPT' -TaskId 'TASK_UUID'
   ```

3. 只有 `RUN_COMPLETED` 且 `conclusion=success` 才表示所选运行成功。看到失败任务或需介入时查看对应证据，不把观察退出码当成 CI 结论。提交、仓库或轮次不符时先核对原始选择，不能自动切到另一轮。
4. 连接中断时，先确认原观察是否仍在运行。若本地观察已终止且远端状态为 UNKNOWN，优先通过 GitHub 连接器按同一仓库和 SHA 查询运行，匹配运行编号，并核实尝试次数。连接器缺少轮次时用 `gh run view RUN_ID --repo OWNER/REPO --json headSha,attempt,status,conclusion` 复核。无法确认就保留 UNKNOWN。需要继续观察时使用相同参数，新目录保留前一次记录。禁止因断线重跑 CI。

脚本在标准错误输出中打印当前用户 LocalAppData 下的目录，其中有 `identity.json` 和 `receipt`。只在本地保留。没有固定启动器、任务、线程标识或可验证的本地检出时，直接用 GitHub 工具只读查询，说明未建立本地关联。
