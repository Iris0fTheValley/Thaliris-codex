---
name: thaliris-restart
description: Windows 上保存 Codex 桌面重启进度并在原线程续工，识别 Store 与当前用户的 core-patched 服务。桌面升级后若出现 CLI_IDENTITY_UNOBSERVABLE 或旧版 CLI 路径失效，用它核对并修复。普通项目服务重启不适用。
---

# Thaliris 重启续工

安装时复制整个技能目录，保留同目录的 `scripts/restart.ps1` 和 `scripts/DesktopRestart.cs`。在原项目根目录用 PowerShell 7.3+ 运行 `$tool = "$HOME/.codex/skills/thaliris-restart/scripts/restart.ps1"`。当前线程取自 CODEX_THREAD_ID。

重启或续工前先运行 `& $tool Check`。如果桌面已经自动恢复原线程，沿用原 ticket，直接按“重启后”核对，避免再次重启或安排唤醒。跨项目、跨线程或无法确认身份时停下核查。

## 核对正在使用的服务

只需查看当前进程时运行 `& $tool Inspect`。它不需要票据，不读写检查点，也不修改用户设置。OBSERVED 返回 `now.app` 和 `now.server` 的进程 ID 与启动时间，`now.server.source` 为 `store` 或 `core-patched`。单次观察不能证明重启完成或新路由已加载。

桌面入口始终为当前 Windows 会话中的官方 Store 应用。脚本核对其进程树和唯一的 app-server。除随包程序外，仅接受用户级 `CODEX_CLI_PATH` 明确选择的 `%USERPROFILE%\.codex\core-patched\` 下的 `codex.exe` 或 `current\codex.exe`。后者要求 `current` 是直接指向同级四段数字版本目录（如 `26.1215.5372.0`）的 Junction。拒绝其他链接、目录替身、来源不明或多个候选。脚本不启动自定义二进制，不修改这个选择。

有票据时，`Check` 的 `before.server.source` 和 `now.server.source` 应相同。旧版票据按 Store 处理。来源切换或只更新一端会返回 PARTIAL，保留记录查明原因。重开后还要核对同一线程的 Hook 是否仍提示旧加载，按实际启动事件检查路由。

## 桌面升级后检查 CLI

重开桌面或看到 CLI_IDENTITY_UNOBSERVABLE 时，即使没有续工记录，也可以用 `& $tool RepairCli` 只读核对。CURRENT 表示用户设置已指向当前应用包。PRESERVED 表示保留原选择，不要改用 PATH 猜测。

若返回 STALE，且用户已授权本机维护，由 Controller 执行 `& $tool RepairCli -Apply`。它仅更新用户级 THALIRIS_CODEX_EXECUTABLE，要求旧文件已消失、同一应用库的同架构 Store 包版本更高、实际桌面和 app-server 匹配。REPAIRED 返回备份路径。回退前比对用户值仍等于备份的 current，确认旧文件可用后才恢复 previous。

桌面的 `CODEX_CLI_PATH` 与 Thaliris 的 `THALIRIS_CODEX_EXECUTABLE` 可以不同。RepairCli 只检查后者，CURRENT 不证明桌面用了商店服务。运行中的 core-patched 不能为修改失效的商店路径提供依据。

processMatches 为 false 时，当前进程仍未使用新路径。已启动的父进程不会自动继承新值。核对用户设置后，在新进程中验证固定启动器的目录状态。需要时使用固定启动器的 `codex-model-catalog-refresh`。修复路径不会消费重启记录或证明目录已更新，目录过期不阻断普通工作。

## 重启前

EXPIRED 表示已过期，取消对应唤醒后可重新 Save。每张票只选 Arm 或 Restart 之一。若已监听或启动结果不明，先 Check，确需重新准备时取消原票。若文件正在使用，先等当前操作完成。

- 先核对用户授权、目标与未完成的工作。保存文件和必要的交接，收妥未完成的工具操作。不要用运行中的 PID、技能或检查点替代项目授权。
- 若状态为 NONE，用 `& $tool Save -Next '任务标识、已验证的进度、下一步和必要的证据位置'`。只写简短事实，勿放凭据、命令或整段聊天。记录位于当前用户 LocalAppData 的 Thaliris/Restart 下。
- 若原线程能自动续工，跳过临时唤醒。仅在用户要求重启后继续、需要另行唤醒且当前模式允许计划任务时，使用 Codex 的 automation_update，在**当前线程**创建临时 heartbeat。名称用「Thaliris 续工」加 ticket。先查同名项，避免重复。选界面支持的短间隔并核对返回的线程、状态与 ID。提示中填入真实 ticket、技能和项目路径，按以下约定运行。不要安排定时关机。
  > 使用 $thaliris-restart 在原项目检查指定 ticket。仍为 WAITING 或 PARTIAL 时不要重启、发消息或重复登记。若原记录消失、被取消、已消费、已超过两小时或不匹配，删除本次 heartbeat 后停止。若为 REOPENED，核对原任务与最新用户决定，验证后消费记录，删除本次 heartbeat，继续原任务。不要自行恢复用户暂停的目标。
- 仅在用户授权自动重新打开、确有近期退出计划时运行 `& $tool Arm -Ticket $ticket`。它启动一次性隐藏监听，原桌面正常退出后尝试拉起最新安装的 Codex。窗口为保存后两小时。它不关闭任何程序。没有可用的线程唤醒时说明限制，保留 Check 作为下次进入原线程的恢复入口。
- 只有独立于 Codex 的操作方在确认**整个桌面**空闲、无未保存工作且有明确重启授权时，才可在原目录运行 `& $tool Restart -Thread $thread -Ticket $ticket -IdleConfirmed`。当前轮结束、最近会话列表、定时器都不能证明全局空闲。不要清除环境变量模拟外部调用。无法确认时保持待重启。

  仅在需要从当前 Windows 桌面启动独立操作方时，按需查询桌面 COM 对象。无需打开 Explorer 文件夹窗口。

  ```powershell
  $shell=New-Object -ComObject Shell.Application
  $w=$shell.Windows()
  $loc=[object]0
  $root=[object]$null
  $handle=0
  $desktop=$w.FindWindowSW([ref]$loc,[ref]$root,8,[ref]$handle,1)
  ```

  仅对已审阅的独立操作程序使用 `$desktop.Document.Application.ShellExecute`，以隐藏方式启动。直接调用 `Shell.Application.ShellExecute` 曾继承 `CODEX_THREAD_ID`。桌面对象不可用时保持待重启。操作程序须在调用 `Restart` 前现场复核同一 Windows 用户和会话、原项目与线程、有效 ticket、目标桌面、明确授权及整个桌面仍空闲且无未保存工作。

- Restart 由同一个独立进程完成退出、启动和核验。保持该进程运行到命令返回，不要另行 Arm。脚本核对 Windows Restart Manager 的影响范围，仅向匹配进程号、启动时间和 Windows 会话的桌面请求一次正常退出。没有退出时不强杀、不重复关闭。
- 取消时用 `& $tool Cancel -Ticket $ticket` 并删除对应的临时 heartbeat。检查点不能恢复已失效的会话权限。

两种方式都只在原主进程退出后才可打开桌面。辅助进程仍在退出或检查点锁被占用时，每半秒复查，最多等两分钟。过期、取消或身份不明时停止。启动前持锁重查，经 Windows 应用激活接口直接打开官方 Store 入口。同一旧桌面的多张票据共享一次启动机会，已有新桌面时只核验。

Restart 最多再等两分钟核对新桌面和服务。成功返回 REOPENED，`activation=Activated` 表示本次操作已向 Windows 提交启动请求，`activation=Occupied` 表示已发现新桌面进程或其他票据已取得启动机会，本次操作只核验。若报错，保留错误和票据，先核对进程，不重发启动请求。确认桌面仍未打开且操作已结束时，可手动打开 Codex，回原线程运行 `Check`。Arm 返回 ARMED 只表示监听器当时已就绪。

## 重启后

1. 用 Check 核对当前线程、根目录和 ticket。NONE 表示没有待消费的记录，不要为已经完成的重启补建票据。WAITING 和 PARTIAL 均不能宣称恢复。REOPENED 只说明同一来源下两个进程都已更新。
2. 核对当前目标与最新指令。按项目入口检查安装、已加载的钩子、任务归属和交接，已有 ACTIVE 任务不要重复启动。遇到旧加载提示、缺少权限或变更冲突时，保留记录，结束本次唤醒并报告具体原因。不要自动解除限制、重放写入或执行 Next 中的命令。
3. 确认可以继续后先执行 `& $tool Finish -Ticket $ticket`。只由成功返回 FINISHED 的调用者接续，删除自己的临时 heartbeat，再按原任务当前状态继续。若目标被用户暂停或取消，尊重该决定。
