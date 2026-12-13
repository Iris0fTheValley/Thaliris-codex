#requires -Version 7.3
[CmdletBinding()]
param(
    [Parameter(Position=0)][ValidateSet('Save','Check','Arm','Watch','Restart','Finish','Cancel','RepairCli')]
    [string]$Action = 'Check',
    [string]$Thread = $env:CODEX_THREAD_ID,
    [string]$Next,
    [string]$Ticket,
    [switch]$IdleConfirmed,
    [switch]$Apply
)
$ErrorActionPreference = 'Stop'

function Get-DesktopPair($pkg = (Get-AppxPackage -Name OpenAI.Codex)) {
    if (!$pkg -or $pkg.PackageFamilyName -ne 'OpenAI.Codex_2p2nqsd0c76g0') { throw 'Desktop package unavailable' }
    $app = Join-Path $pkg.InstallLocation 'app/ChatGPT.exe'
    $cli = Join-Path $pkg.InstallLocation 'app/resources/codex.exe'
    $session = (Get-Process -Id $PID).SessionId
    $rows = @(Get-CimInstance Win32_Process -Filter "Name='ChatGPT.exe' OR Name='codex.exe'" |
        Where-Object { $_.SessionId -eq $session })
    $apps = @($rows | Where-Object { $_.ExecutablePath -eq $app })
    $roots = @($apps | Where-Object { $_.ParentProcessId -notin $apps.ProcessId })
    if ($roots.Count -ne 1) { throw 'No unique desktop in this Windows session' }
    $parents = @($roots[0].ProcessId) + @($apps | Where-Object ParentProcessId -eq $roots[0].ProcessId | Select-Object -ExpandProperty ProcessId)
    $servers = @($rows | Where-Object {
        $_.ExecutablePath -eq $cli -and $_.ParentProcessId -in $parents -and $_.CommandLine -match '\sapp-server(?:\s|$)'
    })
    if ($servers.Count -ne 1) { throw 'No unique desktop app-server' }
    @{ app = Get-ProcessKey $roots[0].ProcessId; server = Get-ProcessKey $servers[0].ProcessId }
}

function Get-ProcessKey([int]$Id) {
    $p = Get-Process -Id $Id
    @{ id = $p.Id; start = $p.StartTime.ToFileTimeUtc().ToString() }
}

function Compare-DesktopPair($Old, $Now) {
    $sameApp = $Old.app.id -eq $Now.app.id -and $Old.app.start -eq $Now.app.start
    $sameServer = $Old.server.id -eq $Now.server.id -and $Old.server.start -eq $Now.server.start
    if ($sameApp -and $sameServer) { return 'WAITING' }
    if (!$sameApp -and !$sameServer -and [long]$Now.app.start -gt [long]$Old.app.start -and
        [long]$Now.server.start -gt [long]$Old.server.start) { return 'REOPENED' }
    return 'PARTIAL'
}

function Read-Checkpoint {
    $row = Get-Content -LiteralPath $file -Raw | ConvertFrom-Json -AsHashtable
    if ($row.format -ne 1 -or $row.thread -ne $Thread -or $row.root -ne $root) { throw 'Wrong thread or project' }
    if ($row.ticket -isnot [string] -or $row.ticket -notmatch '^[0-9a-f-]{36}$' -or
        $row.until -isnot [long]) { throw 'Invalid checkpoint' }
    if ($Ticket -and $row.ticket -ne $Ticket) { throw 'Checkpoint was replaced' }
    $row
}

function Save-Checkpoint($Row, [bool]$Replace) {
    $tmp = "$file.$([guid]::NewGuid()).tmp"
    [IO.File]::WriteAllText($tmp, ($Row | ConvertTo-Json -Depth 5))
    [IO.File]::Move($tmp, $file, $Replace)
}

function Test-Expired($Row) { [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() -ge $Row.until }

function Get-RestartDirectory {
    Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Thaliris/Restart'
}

function Invoke-Locked([scriptblock]$Work) {
    $guard = [IO.File]::Open("$file.guard",'OpenOrCreate','ReadWrite','None')
    try { & $Work } finally { $guard.Dispose() }
}

function Wait-ForExitAndReopen($Row, $AppProcess) {
    # A timer can expire the request. Only exit of the exact process can trigger launch.
    while (!$AppProcess.WaitForExit(5000)) {
        if (!(Test-Path -LiteralPath $file) -or (Read-Checkpoint).ticket -ne $Row.ticket -or
            [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() -ge $Row.until) { return }
    }
    Invoke-Locked { Open-IfPending $Row }
}

function Open-IfPending($Row) {
    if (!(Test-Path -LiteralPath $file) -or (Read-Checkpoint).ticket -ne $Row.ticket -or
        [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() -ge $Row.until) { return }
    $app = Join-Path (Get-AppxPackage -Name OpenAI.Codex).InstallLocation 'app/ChatGPT.exe'
    if (Get-Process -Name ChatGPT -ErrorAction Ignore | Where-Object {
        $_.SessionId -eq (Get-Process -Id $PID).SessionId -and $_.Path -eq $app
    }) { return }
    Start-Process -FilePath (Join-Path $env:WINDIR 'explorer.exe') -ArgumentList 'shell:AppsFolder\OpenAI.Codex_2p2nqsd0c76g0!App' -WindowStyle Hidden
}

function Get-UserCliPin {
    $key = Get-Item -LiteralPath 'HKCU:\Environment'
    $name = 'THALIRIS_CODEX_EXECUTABLE'
    if ($name -in $key.GetValueNames() -and $key.GetValueKind($name) -eq 'String') {
        return $key.GetValue($name)
    }
}

function Set-UserCliPin($Path) {
    [Environment]::SetEnvironmentVariable('THALIRIS_CODEX_EXECUTABLE', $Path, 'User')
}

function Repair-DesktopCli {
    $old = Get-UserCliPin
    if (!$old) { return @{status='PRESERVED'} }
    $pkg = Get-AppxPackage -Name OpenAI.Codex
    if (@($pkg).Count -ne 1 -or $pkg.PackageFamilyName -ne 'OpenAI.Codex_2p2nqsd0c76g0' -or
        $pkg.SignatureKind -ne 'Store' -or $pkg.IsDevelopmentMode -or $pkg.Status -ne 'Ok') {
        throw 'No unique healthy Store desktop package'
    }
    $cli = Join-Path $pkg.InstallLocation 'app\resources\codex.exe'
    if ($old -eq $cli) { return @{status='CURRENT'; processMatches=($env:THALIRIS_CODEX_EXECUTABLE -eq $cli)} }
    # Match only a previous version in this exact package family, architecture and library.
    $prefix = [regex]::Escape((Join-Path (Split-Path $pkg.InstallLocation) 'OpenAI.Codex_'))
    $suffix = [regex]::Escape("_$($pkg.Architecture)__2p2nqsd0c76g0\app\resources\codex.exe")
    if ($old -notmatch ('^' + $prefix + '(\d+\.\d+\.\d+\.\d+)' + $suffix + '\z') -or
        [version]$Matches[1] -ge [version]$pkg.Version) { return @{status='PRESERVED'} }
    try {
        $null = Get-Item -LiteralPath $old -Force -ErrorAction Stop
        return @{status='PRESERVED'}
    } catch [System.Management.Automation.ItemNotFoundException] {}
    $null = Get-DesktopPair $pkg
    $plan = @{status='STALE'; previous=$old; current=$cli; processMatches=($env:THALIRIS_CODEX_EXECUTABLE -eq $cli)}
    if (!$Apply) { return $plan }
    $plan.backup = Join-Path $base "cli-$([guid]::NewGuid()).json"
    [IO.File]::WriteAllText($plan.backup, ($plan | ConvertTo-Json))
    if ((Get-UserCliPin) -cne $old) { throw 'CLI selection changed during repair' }
    Set-UserCliPin $cli
    if ((Get-UserCliPin) -cne $cli) { throw 'CLI selection write not confirmed' }
    $plan.status = 'REPAIRED'
    return $plan
}

function Invoke-RestartStep {
    if ($Thread -notmatch '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' -or
        ($env:CODEX_THREAD_ID -and $Thread -ne $env:CODEX_THREAD_ID)) { throw 'Select the current Codex thread' }
    $root = (Get-Item -LiteralPath .).FullName
    $base = Get-RestartDirectory
    if ($Action -eq 'RepairCli') {
        if (!$Apply) { return Repair-DesktopCli }
        [void][IO.Directory]::CreateDirectory($base)
        $file = Join-Path $base 'desktop-cli'
        return Invoke-Locked { Repair-DesktopCli }
    }
    $file = Join-Path $base "$Thread.json"
    [void][IO.Directory]::CreateDirectory($base)
    # Watch acknowledges startup while its caller still owns the transaction.
    if ($Action -eq 'Watch') { return Invoke-CheckpointAction }
    Invoke-Locked { Invoke-CheckpointAction }
}

function Invoke-CheckpointAction {
    if ($Action -eq 'Save') {
        $previous = $null
        if (Test-Path -LiteralPath $file) {
            $previous = Read-Checkpoint
            if (!(Test-Expired $previous)) { throw 'Checkpoint already pending' }
        }
        if ([string]::IsNullOrWhiteSpace($Next) -or $Next.Length -gt 1000) { throw 'Provide a short next step' }
        $row = @{format=1; thread=$Thread; root=$root; next=$Next; ticket=[guid]::NewGuid().ToString()
                 before=Get-DesktopPair; until=[DateTimeOffset]::UtcNow.AddHours(2).ToUnixTimeSeconds()}
        Save-Checkpoint $row ($null -ne $previous)
        return @{status='SAVED'; ticket=$row.ticket; thread=$Thread}
    }
    if (!(Test-Path -LiteralPath $file)) {
        if ($Action -eq 'Check') { return @{status='NONE'} }
        throw 'No pending checkpoint'
    }
    if ($Action -ne 'Check' -and $Ticket -notmatch '^[0-9a-f-]{36}$') { throw 'Use the saved ticket' }
    $row = Read-Checkpoint
    if ($Action -eq 'Cancel') {
        [IO.File]::Delete($file)
        [IO.File]::Delete("$file.$Ticket.watch")
        return @{status='CANCELLED'}
    }
    if (Test-Expired $row) {
        if ($Action -eq 'Check') { return @{status='EXPIRED'; ticket=$row.ticket; until=$row.until} }
        throw 'Checkpoint expired'
    }
    $pair = Get-DesktopPair
    $status = Compare-DesktopPair $row.before $pair
    if ($Action -eq 'Check') {
        return @{status=$status; until=$row.until; thread=$Thread; ticket=$row.ticket; next=$row.next; before=$row.before; now=$pair}
    }
    if ($Action -eq 'Finish') {
        if ($status -ne 'REOPENED') { throw 'Desktop and app-server have not both restarted' }
        [IO.File]::Delete($file)
        [IO.File]::Delete("$file.$Ticket.watch")
        return @{status='FINISHED'}
    }
    if ($status -ne 'WAITING' -or [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() -ge $row.until) {
        throw 'Desktop changed or launch window expired'
    }
    $lock = "$file.$Ticket.watch"
    $appProcess = Get-Process -Id $pair.app.id
    if ($appProcess.StartTime.ToFileTimeUtc().ToString() -ne $pair.app.start) { throw 'Desktop changed' }
    if ($Action -eq 'Watch') {
        $handle = [IO.File]::Open($lock,'CreateNew','Write','Read')
        try { $handle.Write([Text.Encoding]::ASCII.GetBytes("$PID")) } finally { $handle.Dispose() }
        Wait-ForExitAndReopen $row $appProcess
        return
    }
    if ($Action -eq 'Restart' -and (!$IdleConfirmed -or $env:CODEX_THREAD_ID)) {
        throw 'Graceful close requires an independent operator with confirmed Host-wide idle'
    }
    if (Test-Path -LiteralPath $lock) { throw 'Already armed. Cancel before preparing another request.' }
    $watcher = Start-Process -FilePath (Join-Path $PSHOME 'pwsh.exe') -WindowStyle Hidden -PassThru -WorkingDirectory $root -ArgumentList @(
        '-NoProfile','-File',('"' + $PSCommandPath + '"'),'Watch','-Thread',$Thread,'-Ticket',$Ticket)
    $ready = $false
    for ($i=0; $i -lt 100 -and !$watcher.HasExited; $i++) {
        Start-Sleep -Milliseconds 100
        if (Test-Path -LiteralPath $lock) {
            if ([IO.File]::ReadAllText($lock) -eq "$($watcher.Id)" -and !$watcher.HasExited) {
                $ready = $true
                break
            }
        }
    }
    if (!$ready) { throw 'Watcher startup unconfirmed. Keep checkpoint and verify manually.' }
    if ($Action -eq 'Restart') {
        if ((Test-Expired $row) -or $watcher.HasExited -or (Read-Checkpoint).ticket -ne $Ticket -or (Compare-DesktopPair $row.before (Get-DesktopPair)) -ne 'WAITING') {
            throw 'Restart target changed'
        }
        if (!$appProcess.CloseMainWindow()) { throw 'Normal exit unavailable. No force used.' }
    }
    return @{status='ARMED'; watcher=$watcher.Id; closeRequested=($Action -eq 'Restart'); ticket=$Ticket}
}

if ($MyInvocation.InvocationName -ne '.') {
    Invoke-RestartStep | ConvertTo-Json -Depth 6 -Compress
}
