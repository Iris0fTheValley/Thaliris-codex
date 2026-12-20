#requires -Version 7.3
[CmdletBinding()]
param(
    [Parameter(Position=0)][ValidateSet('Save','Check','Inspect','Arm','Watch','Restart','Finish','Cancel','RepairCli')]
    [string]$Action = 'Check',
    [string]$Thread = $env:CODEX_THREAD_ID,
    [string]$Next,
    [string]$Ticket,
    [switch]$IdleConfirmed,
    [switch]$Apply
)
$ErrorActionPreference = 'Stop'
$phaseTimeoutMs = 120000

function Get-UserString($Name) {
    $key = Get-Item -LiteralPath 'HKCU:\Environment'
    if ($Name -in $key.GetValueNames() -and $key.GetValueKind($Name) -eq 'String') {
        return $key.GetValue($Name)
    }
}

function Get-PlainPatchedItem($part) {
    $entry = Get-Item -LiteralPath $part -Force
    if ($entry.FullName -ne $part -or $entry.LinkType -or ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Unexpected core-patched link or path'
    }
    return $entry
}

function Get-PatchedVersionDirectory($baseDir) {
    $current = Get-Item -LiteralPath (Join-Path $baseDir 'current') -Force
    # Inspect the immediate target. Resolving the whole chain could hide a second link.
    $target = $current.LinkTarget
    if (!$current.PSIsContainer -or $current.LinkType -ne 'Junction' -or
        ![string]::Equals([IO.Path]::GetDirectoryName($target), $baseDir, 'OrdinalIgnoreCase') -or
        [IO.Path]::GetFileName($target) -cnotmatch '\A[0-9]+(?:\.[0-9]+){3}\z') {
        throw 'Unexpected core-patched junction or target'
    }
    return $target
}

function Get-RegisteredPatchedCli($profileDir = [Environment]::GetFolderPath('UserProfile')) {
    # Match only the user's persistent desktop override. Never execute this file here.
    $codexDir = Join-Path $profileDir '.codex'
    $baseDir = Join-Path $codexDir 'core-patched'
    $expected = Get-UserString 'CODEX_CLI_PATH'
    $versioned = [string]::Equals($expected, (Join-Path $baseDir 'current\codex.exe'), 'OrdinalIgnoreCase')
    if (!$versioned -and ![string]::Equals($expected, (Join-Path $baseDir 'codex.exe'), 'OrdinalIgnoreCase')) { return }
    foreach ($part in $profileDir, $codexDir, $baseDir) {
        $null = Get-PlainPatchedItem $part
    }
    $dir = $baseDir
    if ($versioned) {
        $dir = Get-PatchedVersionDirectory $baseDir
        $null = Get-PlainPatchedItem $dir
    }
    $entry = Get-PlainPatchedItem (Join-Path $dir 'codex.exe')
    if ($entry.PSIsContainer) { throw 'Missing core-patched executable' }
    if ($versioned -and (Get-PatchedVersionDirectory $baseDir) -ne $dir) { throw 'Changed core-patched junction' }
    return $expected
}

function Get-ObservedProcessKey($Row) {
    # Win32_Process reports microseconds. Compare with the same live process at FILETIME precision.
    $process = Get-Process -Id $Row.ProcessId -ErrorAction Stop
    $started = $process.StartTime.ToFileTimeUtc()
    if (!$Row.CreationDate -or $process.Id -ne $Row.ProcessId -or $process.SessionId -ne $Row.SessionId -or
        $process.Path -ne $Row.ExecutablePath -or
        [Math]::Abs($started - $Row.CreationDate.ToFileTimeUtc()) -ge 10 -or $process.HasExited) {
        throw 'Desktop process changed during inspection'
    }
    @{ id = $process.Id; start = $started.ToString() }
}

function Assert-StorePackage($pkg) {
    if (@($pkg).Count -ne 1 -or $pkg.PackageFamilyName -ne 'OpenAI.Codex_2p2nqsd0c76g0' -or
        $pkg.SignatureKind -ne 'Store' -or $pkg.IsDevelopmentMode -ne $false -or $pkg.Status -ne 'Ok' -or
        ![IO.Path]::IsPathFullyQualified($pkg.InstallLocation)) {
        throw 'No unique healthy Store desktop package'
    }
}

function Read-DesktopArgument([ref]$Tail) {
    # Consume one argument, including quoted spans. Pairs of backslashes and
    # escaped quotes cannot open or close a span. Leave unrelated prompts unread.
    if ($Tail.Value -cnotmatch '\A((?>[^ \t"\\]+|\\[\\"]?|"(?>[^"\\]+|\\[\\"]?)*"(?!"))+)(?:[ \t]+|\z)') {
        throw 'Ambiguous desktop CLI command'
    }
    $Tail.Value = $Tail.Value.Substring($Matches[0].Length)
    return $Matches[1] -creplace '\\([\\"])|"','$1'
}

function Test-ServerCommand($Row) {
    $line = $Row.CommandLine
    if ([string]::IsNullOrWhiteSpace($line)) { throw 'Unreadable desktop CLI command' }
    if ($line -notmatch '\A(?:"([^"]+)"|([^" \t]+))(?:[ \t]+|\z)') { throw 'Ambiguous desktop CLI command' }
    $exe = $Matches[1] ?? $Matches[2]
    $tail = $line.Substring($Matches[0].Length)
    # Only overrides may precede the desktop verb. Consume option values
    # before inspecting subcommands so configuration text cannot select a mode.
    $server = $false
    while ($tail) {
        $arg = Read-DesktopArgument ([ref]$tail)
        $name, $value = $arg -split '=', 2
        if ($name -cin '-c','--config' -or ($server -and $name -ceq '--listen')) {
            if ($null -eq $value) { $value = Read-DesktopArgument ([ref]$tail) }
            if (!$value -or $value.StartsWith('-') -or ($name -cne '--listen' -and $value -cnotmatch '\A[^= \t]+=')) {
                throw 'Ambiguous desktop CLI command'
            }
            continue
        }
        if ($arg -cin '-h','--help','-V','--version','--print-startup-config') { return $false }
        if (!$server) {
            if ($arg -ceq 'app-server') { $server = $true; continue }
            if ($arg.StartsWith('-') -and $tail -match '\bapp-server\b') { throw 'Ambiguous desktop CLI command' }
            return $false
        }
        if ($arg -cin 'generate-json-schema','generate-ts','daemon','proxy','help') { return $false }
        if ($arg -cnotin '--analytics-default-enabled','--stdio') { throw 'Ambiguous desktop CLI command' }
    }
    if (!$server) { return $false }
    if ($exe -ne 'codex.exe' -and $exe -ne $Row.ExecutablePath) { throw 'Unexpected app-server command path' }
    return $true
}

function Resolve-DesktopPair($pkg, $rows, [int]$session, $Helpers) {
    Assert-StorePackage $pkg
    $app = Join-Path $pkg.InstallLocation 'app\ChatGPT.exe'
    $cli = Join-Path $pkg.InstallLocation 'app\resources\codex.exe'
    $rows = @($rows | Where-Object SessionId -eq $session)
    $apps = @($rows | Where-Object { $_.Name -eq 'ChatGPT.exe' -and $_.ExecutablePath -eq $app })
    $roots = @($apps | Where-Object { $_.ParentProcessId -notin $apps.ProcessId })
    if ($roots.Count -ne 1) { throw 'No unique desktop in this Windows session' }
    $main = $roots[0]
    $parents = @($main) + @($apps | Where-Object ParentProcessId -eq $main.ProcessId)
    # Count matching servers before classifying their binary, so mixed or unknown origins cannot win.
    $servers = @($rows | Where-Object {
        $_.Name -eq 'codex.exe' -and $_.ParentProcessId -in $parents.ProcessId -and
        (Test-ServerCommand $_)
    })
    if ($servers.Count -ne 1) { throw 'No unique desktop app-server' }
    $server = $servers[0]
    $parent = @($parents | Where-Object ProcessId -eq $server.ParentProcessId)
    if ($parent.Count -ne 1 -or $parent[0].CreationDate -lt $main.CreationDate -or
        $server.CreationDate -lt $parent[0].CreationDate) { throw 'Invalid desktop process lineage' }
    $source = 'store'
    if ($server.ExecutablePath -ne $cli) {
        $patched = Get-RegisteredPatchedCli
        if (!$patched -or ![string]::Equals($server.ExecutablePath, $patched, 'OrdinalIgnoreCase')) {
            throw 'Unrecognized desktop app-server path'
        }
        $source = 'core-patched'
    }
    $appKey = Get-ObservedProcessKey $main
    if ($parent[0].ProcessId -ne $main.ProcessId) { $null = Get-ObservedProcessKey $parent[0] }
    $serverKey = Get-ObservedProcessKey $server
    $serverKey.source = $source
    # Keep only identities from the verified desktop snapshot, never command lines.
    if ($null -ne $Helpers) {
        foreach ($child in $apps) {
            if ($child.ProcessId -ne $main.ProcessId -and $child.CreationDate -ge $main.CreationDate) {
                $Helpers[$child.ProcessId] = $child.CreationDate
            }
        }
    }
    return @{app=$appKey;server=$serverKey}
}

function Get-DesktopPair($pkg = (Get-AppxPackage -Name OpenAI.Codex), $Helpers) {
    $session = (Get-Process -Id $PID).SessionId
    $rows = @(Get-CimInstance Win32_Process -Filter "Name='ChatGPT.exe' OR Name='codex.exe'")
    Resolve-DesktopPair $pkg $rows $session $Helpers
}

function Compare-DesktopPair($Old, $Now) {
    # Format 1 records written before source tracking were Store-only.
    foreach ($key in $Old.app, $Old.server, $Now.app, $Now.server) {
        if ($key -isnot [Collections.IDictionary] -or ($key.id -isnot [int] -and $key.id -isnot [long]) -or $key.id -le 0 -or
            $key.start -isnot [string] -or $key.start -notmatch '\A[1-9][0-9]{0,17}\z') { return 'PARTIAL' }
    }
    $oldSource = $Old.server.source
    if (!$Old.server.Contains('source')) { $oldSource = 'store' }
    if ($Now.server.source -isnot [string] -or $Now.server.source -cnotin 'store','core-patched' -or
        $oldSource -isnot [string] -or $oldSource -cne $Now.server.source) { return 'PARTIAL' }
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

function Invoke-Locked([scriptblock]$Work, [switch]$RetryIfBusy) {
    try { $guard = [IO.File]::Open("$file.guard",'OpenOrCreate','ReadWrite','None') }
    catch [IO.IOException] {
        # Only ERROR_SHARING_VIOLATION on guard acquisition is retryable, never the work.
        if ($RetryIfBusy -and ($_.Exception.HResult -band 0xffff) -eq 32) { return 'Retry' }
        throw
    }
    try { & $Work } finally { $guard.Dispose() }
}

function Test-ReopenPending($Row) {
    if (!(Test-Path -LiteralPath $file)) { return $false }
    $pending = Read-Checkpoint
    return $pending.ticket -eq $Row.ticket -and $pending.until -eq $Row.until -and !(Test-Expired $pending)
}

function New-DesktopRestart {
    if (!('Thaliris.DesktopRestart' -as [type])) {
        Add-Type -LiteralPath (Join-Path $PSScriptRoot 'DesktopRestart.cs')
    }
    [Thaliris.DesktopRestart]::new()
}

function New-RestartTimer { [Diagnostics.Stopwatch]::StartNew() }

function Test-IndependentOperator { !$env:CODEX_THREAD_ID }

function Wait-ForExitAndReopen($Plan) {
    $row = $Plan.row
    $timer = New-RestartTimer
    # A timer can expire a request. Only exit of the exact process permits activation.
    while (!$Plan.process.WaitForExit(1000)) {
        if (!(Test-ReopenPending $row)) { return }
        if ($Action -eq 'Restart' -and $timer.ElapsedMilliseconds -ge $phaseTimeoutMs) {
            throw 'Desktop did not exit normally. No force used.'
        }
    }
    $timer = New-RestartTimer
    do {
        if (!(Test-ReopenPending $row)) { return }
        $state = Get-ReopenState $Plan.helpers
        if ($state -eq 'Clear') {
            # Cancel can win between probes. Never retry a failed activation.
            $state = Invoke-Locked -RetryIfBusy { Open-IfPending $Plan $timer }
        }
        if ($state -ne 'Retry') { return $state }
        Start-Sleep -Milliseconds 500
    } while ($timer.ElapsedMilliseconds -lt $phaseTimeoutMs)
    throw 'Desktop exited but helpers or checkpoint guard did not clear'
}

function Confirm-DesktopRestart($Row, $State) {
    if ($State -notin 'Activated','Occupied') { throw 'Activation stopped. Check ticket and desktop identity.' }
    $timer = New-RestartTimer
    do {
        if (!(Test-ReopenPending $Row)) { throw 'Checkpoint expired or cancelled during startup' }
        # The desktop can be visible before its app-server has started.
        try { $now = Get-DesktopPair } catch { $now = $null; $reason = $_.Exception.Message }
        if ($now) {
            if ((Compare-DesktopPair $Row.before $now) -ne 'REOPENED') {
                throw 'Desktop or app-server identity only partially changed'
            }
            return @{status='REOPENED'; ticket=$Row.ticket; before=$Row.before; now=$now
                     closeRequested=$true; activation=$State}
        }
        Start-Sleep -Milliseconds 500
    } while ($timer.ElapsedMilliseconds -lt $phaseTimeoutMs)
    throw "Reopen unconfirmed ($State). Last observation: $reason"
}

function Get-ReopenState($Helpers) {
    $pkg = Get-AppxPackage -Name OpenAI.Codex
    Assert-StorePackage $pkg
    $app = Join-Path $pkg.InstallLocation 'app/ChatGPT.exe'
    $session = (Get-Process -Id $PID).SessionId
    if ($null -eq $session) { return 'Stop' }
    $state = 'Clear'
    foreach ($process in Get-CimInstance Win32_Process -Filter "Name='ChatGPT.exe'" -ErrorAction Stop) {
        if ($null -eq $process.SessionId) { return 'Stop' }
        if ($process.SessionId -ne $session) { continue }
        if ($process.ExecutablePath -ne $app -or !$process.CreationDate -or !$process.ProcessId) { return 'Stop' }
        if ($Helpers[$process.ProcessId] -ne $process.CreationDate) { return 'Occupied' }
        $state = 'Retry'
    }
    return $state
}

function Open-IfPending($Plan, $Timer) {
    $row = $Plan.row
    $state = Get-ReopenState $Plan.helpers
    if ($state -ne 'Clear') { return $state }
    if (!(Test-ReopenPending $row) -or $Timer.ElapsedMilliseconds -ge $phaseTimeoutMs) { return 'Stop' }
    # Different threads may have armed the same desktop. Claim this exact exit once.
    $app = $row.before.app
    $claim = Join-Path $base "desktop-$($app.id)-$($app.start).once"
    try { [IO.File]::Open($claim,'CreateNew','Write','Read').Dispose() }
    catch [IO.IOException] {
        if (($_.Exception.HResult -band 0xffff) -in 80,183) { return 'Occupied' }
        throw
    }
    $null = $Plan.client.OpenDesktop()
    return 'Activated'
}

function Get-UserCliPin {
    Get-UserString 'THALIRIS_CODEX_EXECUTABLE'
}

function Set-UserCliPin($Path) {
    [Environment]::SetEnvironmentVariable('THALIRIS_CODEX_EXECUTABLE', $Path, 'User')
}

function Repair-DesktopCli {
    $old = Get-UserCliPin
    if (!$old) { return @{status='PRESERVED'} }
    $pkg = Get-AppxPackage -Name OpenAI.Codex
    Assert-StorePackage $pkg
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
    $observed = Get-DesktopPair $pkg
    if ($observed.server.source -cne 'store') { throw 'Store CLI repair requires a running Store app-server' }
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
    if ($Action -eq 'Inspect') { return @{status='OBSERVED'; now=Get-DesktopPair} }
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
    if ($Action -eq 'Watch') { $plan = Invoke-CheckpointAction }
    else { $plan = Invoke-Locked { Invoke-CheckpointAction } }
    if ($Action -notin 'Watch','Restart') { return $plan }
    $state = Wait-ForExitAndReopen $plan
    if ($Action -eq 'Restart') { Confirm-DesktopRestart $plan.row $state }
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
    $helpers = if ($Action -in 'Watch','Restart') { @{} }
    $pair = Get-DesktopPair -Helpers $helpers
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
    if ($Action -eq 'Restart' -and (!$IdleConfirmed -or !(Test-IndependentOperator))) {
        throw 'Graceful close requires an independent operator with confirmed Host-wide idle'
    }
    $lock = "$file.$Ticket.watch"
    if (Test-Path -LiteralPath $lock) { throw 'Already armed. Cancel before preparing another request.' }
    if ($Action -in 'Watch','Restart') {
        $client = New-DesktopRestart
        $appProcess = Get-Process -Id $pair.app.id
        # Pin the process handle before shutdown, even if it exits during RmShutdown.
        $null = $appProcess.SafeHandle
        if ($appProcess.StartTime.ToFileTimeUtc().ToString() -ne $pair.app.start) { throw 'Desktop changed' }
        $handle = [IO.File]::Open($lock,'CreateNew','Write','Read')
        try { $handle.Write([Text.Encoding]::ASCII.GetBytes("$PID")) } finally { $handle.Dispose() }
        if ($Action -eq 'Restart') {
            $helpers.Clear()
            $current = Get-DesktopPair -Helpers $helpers
            if ((Compare-DesktopPair $row.before $current) -ne 'WAITING' -or !(Test-ReopenPending $row)) {
                throw 'Restart target changed'
            }
            $code = $client.RequestExit($pair.app.id, [long]$pair.app.start, $appProcess.SessionId)
            # A late RM error cannot undo an observed exit. Never retry the request.
            if ($code -and !$appProcess.HasExited) { throw [ComponentModel.Win32Exception]::new($code) }
        }
        return @{row=$row; process=$appProcess; helpers=$helpers; client=$client}
    }
    $watcher = Start-Process -FilePath (Join-Path $PSHOME 'pwsh.exe') -WindowStyle Hidden -PassThru -WorkingDirectory $root -ArgumentList @(
        '-NoProfile','-File',('"' + $PSCommandPath + '"'),'Watch','-Thread',$Thread,'-Ticket',$Ticket)
    $timer = New-RestartTimer
    while (!$watcher.HasExited -and $timer.ElapsedMilliseconds -lt $phaseTimeoutMs -and !(Test-Expired $row)) {
        Start-Sleep -Milliseconds 100
        if (Test-Path -LiteralPath $lock) {
            if ([IO.File]::ReadAllText($lock) -eq "$($watcher.Id)" -and !$watcher.HasExited) {
                return @{status='ARMED'; watcher=$watcher.Id; closeRequested=$false; ticket=$Ticket}
            }
        }
    }
    throw 'Watcher startup unconfirmed. Keep checkpoint and verify manually.'
}

if ($MyInvocation.InvocationName -ne '.') {
    Invoke-RestartStep | ConvertTo-Json -Depth 6 -Compress
}
