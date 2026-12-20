#requires -Version 7.3
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../skills/thaliris-restart/scripts/restart.ps1')
Add-Type -LiteralPath (Join-Path $PSScriptRoot '../skills/thaliris-restart/scripts/DesktopRestart.cs')
function New-DesktopRestart { throw 'Unexpected desktop access' }
$temp = [IO.Directory]::CreateTempSubdirectory('thaliris-test-').FullName
function Get-RestartDirectory { $temp }
function Start-Process { throw 'Unexpected launch' }
function Get-AppxPackage { $package }
function Get-CimInstance { $snapshot }
function Get-Process($Id) {
    if ($Id -eq $PID) { return @{SessionId=5} }
    if (!$live[$Id]) { throw 'Missing fake process' }
    return $live[$Id]
}
function Get-UserString($Name) {
    if ($Name -eq 'CODEX_CLI_PATH') { return $settings.override }
    if ($Name -eq 'THALIRIS_CODEX_EXECUTABLE') { return $settings.pin }
    throw 'Unexpected setting'
}
function Set-UserCliPin($Path) { $settings.pin=$Path; $settings.writes++ }
function New-TestProcess($Path, [int]$Id, [int]$Parent, $Command = '', $Session = 5) {
    $time = [datetime]::UtcNow.Date.AddSeconds($Id)
    $live[$Id] = @{Id=$Id; Path=$Path; SessionId=$Session; StartTime=$time.AddTicks(9); HasExited=$false}
    [pscustomobject]@{Name=[IO.Path]::GetFileName($Path); ExecutablePath=$Path; SessionId=$Session
        ProcessId=$Id; ParentProcessId=$Parent; CreationDate=$time; CommandLine=$Command}
}
function Step($Action, $Ticket) {
    $Next = 'test'
    Invoke-RestartStep
}
function Expect($Actual, $Expected) {
    if ($Actual -ne $Expected) { throw "Expected $Expected, got $Actual" }
}
function Reject([scriptblock]$Call, $Pattern) {
    try { & $Call } catch {
        if ($_.Exception.Message -match $Pattern) { return }
        throw
    }
    throw "Expected failure matching $Pattern"
}
if (!$Thread) { $Thread = [guid]::NewGuid().ToString() }
$path = Join-Path $temp "$Thread.json"
try {
    $package = @{InstallLocation=(Join-Path $temp 'OpenAI.Codex_26.1209.5187.0_x64__2p2nqsd0c76g0')
        Architecture='X64'; Version='26.1209.5187.0'; Status='Ok'; SignatureKind='Store'
        PackageFamilyName='OpenAI.Codex_2p2nqsd0c76g0'; IsDevelopmentMode=$false}
    $desktop = Join-Path $package.InstallLocation 'app\ChatGPT.exe'
    $current = Join-Path $package.InstallLocation 'app\resources\codex.exe'
    $profileDir = Join-Path $temp 'Test User'
    $patched = Join-Path $profileDir '.codex\core-patched\codex.exe'
    $outside = Join-Path $temp 'other\core-patched\codex.exe'
    $settings = @{override=$patched; writes=0}
    $live = @{}
    $main = New-TestProcess $desktop 10 1
    $bridge = New-TestProcess $desktop 11 10
    $store = New-TestProcess $current 20 10 'codex.exe app-server'
    $server = New-TestProcess $patched 21 11 ('"' + $patched + '" -c features.code_mode_host=true app-server --analytics-default-enabled --stdio -c log=true -c model=test')
    $foreign = New-TestProcess $outside 22 11 'codex.exe app-server'
    $unrelated = @(
        New-TestProcess $patched 23 10 'codex.exe app-server' 6
        New-TestProcess $patched 24 999 'codex.exe app-server'
        New-TestProcess $patched 25 10 'codex.exe app-server-test'
        New-TestProcess $current 26 10 'codex.exe exec "describe app-server here"'
        New-TestProcess $outside 27 11 'codex.exe -c model=test exec app-server'
        New-TestProcess $current 29 10 'codex.exe "exec" "app-server"'
        New-TestProcess $current 30 10 'codex.exe app-server generate-json-schema --experimental'
        New-TestProcess $patched 31 11 'codex.exe app-server --analytics-default-enabled -c log=true "generate-ts" --out "Test Dir"'
        New-TestProcess $outside 32 11 'codex.exe app-server --help'
    )
    # Substitute only the profile location. Exercise link and type checks on temporary files.
    $resolvePatched = ${function:Get-RegisteredPatchedCli}
    function Get-RegisteredPatchedCli { & $resolvePatched $profileDir }
    [void][IO.Directory]::CreateDirectory($patched)
    Reject { Get-RegisteredPatchedCli } 'Missing core-patched executable'
    [IO.Directory]::Delete($patched)
    [IO.File]::WriteAllText($patched, 'placeholder')
    $link = Join-Path $temp 'alias.exe'
    $null = New-Item -ItemType HardLink -Path $link -Target $patched
    Reject { Get-RegisteredPatchedCli } 'link or path'
    [IO.File]::Delete($link)
    Expect (Get-RegisteredPatchedCli) $patched
    $tree = @($main,$bridge) + $unrelated
    $snapshot = $tree + $server
    $inspection = Step Inspect
    Expect $inspection.status OBSERVED
    Expect (Test-Path -LiteralPath "$path.guard") $false
    Expect (Test-Path -LiteralPath $path) $false
    $pair = $inspection.now
    Expect $pair.server.source core-patched
    Expect $pair.server.id 21
    Expect $pair.app.id 10
    Expect (Resolve-DesktopPair $package ($tree + $store) 5).server.source store
    # The desktop reports its registered path through current, not the version path.
    & {
        $baseDir = Split-Path $patched
        $junction = Join-Path $baseDir 'current'
        $selected = Join-Path $junction 'codex.exe'
        $version = Join-Path $baseDir '26.1215.5372.0'
        $binary = Join-Path $version 'codex.exe'
        $settings = @{override=$selected}
        $running = New-TestProcess $selected 33 11 ('"' + $selected + '" app-server --stdio')
        $snapshot = $tree + $running
        [void][IO.Directory]::CreateDirectory($version)
        [IO.File]::WriteAllText($binary, 'placeholder')
        $null = New-Item -ItemType Junction -Path $junction -Target $version
        $observed = Step Inspect
        Expect $observed.status OBSERVED
        Expect $observed.now.server.source core-patched
        Expect $observed.now.server.id 33
        Reject { Resolve-DesktopPair $package ($tree + $server) 5 } 'Unrecognized'
        $lookalike = New-TestProcess ($selected.Replace('current', "cur`u{200b}rent")) 34 11 'codex.exe app-server'
        Reject { Resolve-DesktopPair $package ($tree + $lookalike) 5 } 'Unrecognized'
        Reject { Resolve-DesktopPair $package ($snapshot + $store) 5 } 'No unique'
        $settings.override = $binary
        Expect (Get-RegisteredPatchedCli) $null
        Reject { Step Inspect } 'Unrecognized'
        $settings.override = $selected
        $null = New-Item -ItemType HardLink -Path $link -Target $binary
        Reject { Step Inspect } 'link or path'
        [IO.File]::Delete($link)
        [IO.Directory]::Delete($junction)

        # Reject an ordinary current directory and junctions to lookalikes or other parents.
        foreach ($bad in $junction, (Join-Path $baseDir '26.1215.5372.0-old'),
                (Join-Path $temp '26.1215.5372.0'), (Join-Path $version '26.1215.5372.0')) {
            [void][IO.Directory]::CreateDirectory($bad)
            $fileInBad = Join-Path $bad 'codex.exe'
            [IO.File]::WriteAllText($fileInBad, 'placeholder')
            if ($bad -ne $junction) { $null = New-Item -ItemType Junction -Path $junction -Target $bad }
            Reject { Step Inspect } 'junction or target'
            [IO.File]::Delete($fileInBad)
            [IO.Directory]::Delete($junction)
        }
        $chained = Join-Path $baseDir '26.1215.5372.1'
        $null = New-Item -ItemType Junction -Path $chained -Target $version
        $null = New-Item -ItemType Junction -Path $junction -Target $chained
        Reject { Step Inspect } 'link or path'
        [IO.Directory]::Delete($junction)
        [IO.Directory]::Delete($chained)
    }
    Expect (Test-ServerCommand @{CommandLine='codex.exe --config "key=a b" "app-server"'}) $true
    Expect (Test-ServerCommand @{CommandLine='codex.exe app-server --stdio'}) $true
    Expect (Test-ServerCommand @{CommandLine='codex.exe app-server --listen stdio:// --config="key=--help generate-ts" -c mode=daemon'}) $true
    Expect (Test-ServerCommand @{CommandLine='codex.exe -c "key=\"app-server help\"" app-server -c "key=\"proxy --print-startup-config\""'}) $true
    Expect (Test-ServerCommand @{CommandLine='codex.exe exec "app-server --unknown"'}) $false
    Expect (Test-ServerCommand @{CommandLine='codex.exe --help app-server'}) $false
    Expect (Test-ServerCommand @{CommandLine='codex.exe --config=key=help app-server --listen=stdio:// --help'}) $false
    foreach ($command in 'generate-json-schema','generate-ts','daemon','proxy','help','--help','-h','--print-startup-config') {
        Expect (Test-ServerCommand @{CommandLine="codex.exe app-server $command"}) $false
        Expect (Test-ServerCommand @{CommandLine="codex.exe app-server --stdio $command"}) $false
        Expect (Test-ServerCommand @{CommandLine=('codex.exe app-server --config "key=a b" "' + $command + '"')}) $false
    }
    foreach ($suffix in '--unknown','--stdio --unknown','--stdio=true','future-command','-c','--config missing-value','--listen','-c "key=unterminated','"pro""xy"') {
        Reject { Test-ServerCommand @{CommandLine="codex.exe app-server $suffix"} } 'Ambiguous'
    }
    Reject { Resolve-DesktopPair $package $tree 5 } 'No unique desktop app-server'
    Reject { Resolve-DesktopPair $package @($main,$server) 5 } 'No unique desktop app-server'
    Reject { Resolve-DesktopPair $package ($tree + $server + $store) 5 } 'No unique desktop app-server'
    Reject { Resolve-DesktopPair $package ($tree + $foreign + $store) 5 } 'No unique desktop app-server'
    Reject { Resolve-DesktopPair $package ($tree + $foreign) 5 } 'Unrecognized'
    $other = New-TestProcess $desktop 12 1
    Reject { Resolve-DesktopPair $package ($snapshot + $other) 5 } 'No unique desktop in'
    $early = New-TestProcess $patched 9 11 'codex.exe app-server'
    Reject { Resolve-DesktopPair $package ($tree + $early) 5 } 'lineage'
    $unreadable = New-TestProcess $current 28 10
    Reject { Resolve-DesktopPair $package ($snapshot + $unreadable) 5 } 'Unreadable'
    Reject { Test-ServerCommand @{CommandLine='other.exe app-server'; ExecutablePath=$patched} } 'command path'
    Reject { Test-ServerCommand @{CommandLine='codex.exe --unknown app-server'} } 'Ambiguous'
    Reject { Test-ServerCommand @{CommandLine='codex.exe --stdio app-server'} } 'Ambiguous'
    foreach ($candidate in @($null,$outside,"$patched.bak")) {
        $settings.override=$candidate
        Reject { Get-DesktopPair } 'Unrecognized'
    }
    $settings.override=$patched
    $live[10].Path=$outside
    Reject { Get-DesktopPair } 'changed'
    $live[10].Path=$desktop
    $live[11].HasExited=$true
    Reject { Get-DesktopPair } 'changed'
    $live[11].HasExited=$false
    $live[21].StartTime=$server.CreationDate.AddTicks(10)
    Reject { Get-DesktopPair } 'changed'
    $live[21].StartTime=$server.CreationDate.AddTicks(9)
    $live[21].SessionId=6
    Reject { Get-DesktopPair } 'changed'
    $live[21].SessionId=5
    $package.IsDevelopmentMode=$true
    Reject { Get-DesktopPair } 'healthy Store'
    $package.IsDevelopmentMode=$false
    Reject { Resolve-DesktopPair @($package,$package) $snapshot 5 } 'healthy Store'

    # Real checkpoint and guard, simulated desktop, activation and monotonic time.
    & {
        $claim = Join-Path $temp "desktop-10-$($pair.app.start).once"
        $freshMain = New-TestProcess $desktop 40 1
        $freshServer = New-TestProcess $patched 41 40 'codex.exe app-server'
        $changedSource = New-TestProcess $current 42 40 'codex.exe app-server'
        $live[10] | Add-Member ScriptMethod WaitForExit {
            $this.calls++
            if ($scenario -eq 'no-exit') { $events.clock.ElapsedMilliseconds = 120000; return $false }
            return $this.calls -ge 2
        }
        function Test-Expired { return $events.expired }
        function New-RestartTimer {
            $events.clock = @{ElapsedMilliseconds=0}
            $events.clock
        }
        function Start-Sleep($Milliseconds) {
            Expect $Milliseconds 500
            $events.sleeps++
            $events.clock.ElapsedMilliseconds += 500
            if ($scenario -eq 'unlock') { $busy.Dispose() }
            if ($scenario -eq 'cancel') { Expect (Step Cancel $ticket).status CANCELLED }
            if ($scenario -eq 'expire') { $events.expired = $true }
        }
        function Get-CimInstance($ClassName, $Filter) {
            if ($Filter -match 'codex\.exe') {
                if ($events.closes -and $live[10].calls -ge 2) {
                    $events.observations++
                    if ($scenario -eq 'delayed' -and $events.observations -le 32) { return $freshMain }
                    if ($scenario -eq 'unconfirmed') { return $freshMain }
                    if ($scenario -eq 'source') { return @($freshMain,$changedSource) }
                    return @($freshMain,$freshServer)
                }
                if ($scenario -eq 'changed' -and (Test-Path -LiteralPath "$path.$ticket.watch")) {
                    return @($freshMain,$freshServer)
                }
                return $snapshot
            }
            Expect $Filter "Name='ChatGPT.exe'"
            Expect $live[10].calls 2
            $events.scans++
            if ($scenario -eq 'persistent' -or ($scenario -eq 'delayed' -and $events.scans -le 32)) { return $bridge }
            if ($events.scans -eq 1) {
                if ($scenario -in 'drain','cancel','expire','new') { return $bridge }
                if ($scenario -eq 'unknown') { return @{SessionId=5; ExecutablePath=$null} }
                if ($scenario -eq 'reused') {
                    return @{SessionId=5; ExecutablePath=$desktop; ProcessId=11; CreationDate=$bridge.CreationDate.AddSeconds(1)}
                }
            }
            if ($events.scans -eq 2) {
                if ($scenario -in 'new','last-moment') { return $other }
                if ($scenario -eq 'expire-at-launch') { $events.expired=$true }
                if ($scenario -eq 'timeout') { $events.clock.ElapsedMilliseconds=120000 }
            }
        }
        function New-DesktopRestart {
            $client = [pscustomobject]@{}
            $client | Add-Member ScriptMethod RequestExit {
                Expect $args[0] 10
                Expect $args[1] $live[10].StartTime.ToFileTimeUtc()
                Expect $args[2] 5
                $events.closes++
                if ($scenario -eq 'exit-error') { throw 'Exit refused' }
                if ($scenario -eq 'denied') { return 5 }
                if ($scenario -eq 'late-error') { $live[10].HasExited = $true; return 351 }
                return 0
            }
            $client | Add-Member ScriptMethod OpenDesktop {
                Expect (Test-Path -LiteralPath $claim) $true
                $events.launches++
                if ($scenario -eq 'launch-error') { throw [IO.IOException]::new('Launch failed', -2147024864) }
                return 40
            }
            $client
        }
        function Test-WatchCase($scenario, $scans, $sleeps, $launches) {
            $events = @{scans=0; sleeps=0; launches=0; expired=$false}
            $live[10].calls = 0
            $ticket = (Step Save).ticket
            [IO.File]::Delete($claim)
            $busy = if ($scenario -in 'unlock','locked') { [IO.File]::Open("$path.guard",'Open','ReadWrite','None') }
            try {
                if ($scenario -eq 'launch-error') { Reject { Step Watch $ticket } 'Launch failed' }
                elseif ($scenario -in 'persistent','locked') { Reject { Step Watch $ticket } 'did not clear' }
                else { Step Watch $ticket }
            } finally { if ($busy) { $busy.Dispose() } }
            Expect $events.scans $scans
            Expect $events.sleeps $sleeps
            Expect $events.launches $launches
            if ($scenario -ne 'cancel') { Expect (Step Cancel $ticket).status CANCELLED }
            Expect (Step Check).status NONE
        }
        Test-WatchCase clear 2 0 1
        Test-WatchCase drain 3 1 1
        Test-WatchCase persistent 240 240 0
        Test-WatchCase unknown 1 0 0
        Test-WatchCase reused 1 0 0
        Test-WatchCase new 2 1 0
        Test-WatchCase last-moment 2 0 0
        Test-WatchCase cancel 1 1 0
        Test-WatchCase expire 1 1 0
        Test-WatchCase expire-at-launch 2 0 0
        Test-WatchCase timeout 2 0 0
        Test-WatchCase unlock 3 1 1
        Test-WatchCase locked 240 240 0
        Test-WatchCase launch-error 2 0 1

        function Test-IndependentOperator { $scenario -ne 'internal' }
        function Test-RestartCase($scenario, $closes, $launches, $failure) {
            $events = @{scans=0; closes=0; launches=0; observations=0; expired=$false}
            $live[10].calls = 0
            if ($scenario -ne 'claimed') { [IO.File]::Delete($claim) }
            $ticket = (Step Save).ticket
            $IdleConfirmed = $true
            if ($failure) {
                Reject { Step Restart $ticket } $failure
                if ($scenario -in 'exit-error','no-exit') { Reject { Step Restart $ticket } 'already armed' }
            } else {
                $result = Step Restart $ticket
                Expect $result.status REOPENED
                Expect $result.now.app.id 40
                Expect $result.now.server.id 41
                Expect $result.now.server.source core-patched
                Expect $result.ticket $ticket
                Expect $result.closeRequested $true
                Expect $result.activation $(if ($launches) { 'Activated' } else { 'Occupied' })
            }
            Expect $events.closes $closes
            Expect $events.launches $launches
            $live[10].HasExited = $false
            Expect (Step Cancel $ticket).status CANCELLED
        }
        Test-RestartCase internal 0 0 'independent operator'
        Test-RestartCase changed 0 0 'target changed'
        Test-RestartCase exit-error 1 0 'Exit refused'
        Test-RestartCase denied 1 0 ([regex]::Escape([ComponentModel.Win32Exception]::new(5).Message))
        Test-RestartCase late-error 1 1
        Test-RestartCase no-exit 1 0 'did not exit'
        Test-RestartCase unknown 1 0 'Activation stopped'
        Test-RestartCase last-moment 1 0
        Test-RestartCase delayed 1 1
        Test-RestartCase source 1 1 'partially changed'
        Test-RestartCase unconfirmed 1 1 'Reopen unconfirmed'
        Test-RestartCase launch-error 1 1 'Launch failed'
        Test-RestartCase claimed 1 0
        Test-RestartCase clear 1 1
    }

    function Get-DesktopPair { $pair }
    Expect (Step Check).status NONE
    $a = (Step Save).ticket
    Expect (Step Check $a).status WAITING
    Reject { Step Save } 'already pending'
    Reject { Step Finish $a } 'not both'
    Reject { Step Restart $a } 'independent operator'
    Push-Location $temp
    try { Reject { Step Check } 'Wrong thread or project' } finally { Pop-Location }
    $guard = [IO.File]::Open("$path.guard",'Open','ReadWrite','None')
    try { Reject { Step Cancel $a } 'Open' } finally { $guard.Dispose() }
    function Start-Process($FilePath,$ArgumentList,$WindowStyle) {
        Expect ([IO.Path]::GetFileName($FilePath)) pwsh.exe
        Expect $WindowStyle Hidden
        Expect $ArgumentList[3] Watch
        Expect $ArgumentList[-1] $a
        [IO.File]::WriteAllText("$path.$a.watch",'1234')
        @{Id=1234; HasExited=$false}
    }
    $armed = Step Arm $a
    Expect $armed.status ARMED
    Expect $armed.closeRequested $false
    Reject { Step Arm $a } 'Already armed'
    Expect (Step Cancel $a).status CANCELLED
    $b = (Step Save).ticket
    Reject { Step Cancel $a } 'replaced'
    $pair.server.start = ([long]$pair.server.start + 1).ToString()
    Expect (Step Check).status PARTIAL
    Reject { Step Finish $b } 'not both'
    $pair.app.start = ([long]$pair.app.start + 1).ToString()
    foreach ($source in 'store','unknown',$null) {
        $pair.server.source=$source
        Expect (Step Check).status PARTIAL
        Reject { Step Finish $b } 'not both'
    }
    $pair.server.source='core-patched'
    Expect (Step Check).status REOPENED
    Reject { Step Finish $a } 'replaced'
    Expect (Step Finish $b).status FINISHED
    Reject { Step Finish $b } 'No pending'
    $legacy = (Step Save).ticket
    $data = Get-Content -Raw -LiteralPath $path | ConvertFrom-Json -AsHashtable
    $pair.app.start = ([long]$pair.app.start + 1).ToString()
    $pair.server.start = ([long]$pair.server.start + 1).ToString()
    $pair.server.source='store'
    foreach ($badSource in 'core-patched','unknown','',$null) {
        $data.before.server.source=$badSource
        [IO.File]::WriteAllText($path, ($data | ConvertTo-Json -Depth 5))
        Expect (Step Check $legacy).status PARTIAL
        Reject { Step Finish $legacy } 'not both'
    }
    $data.before.server.Remove('source')
    [IO.File]::WriteAllText($path, ($data | ConvertTo-Json -Depth 5))
    $pair.server.source='core-patched'
    Expect (Step Check $legacy).status PARTIAL
    Reject { Step Finish $legacy } 'not both'
    $pair.server.source='store'
    Expect (Step Check $legacy).status REOPENED
    Expect (Step Finish $legacy).status FINISHED
    $c = (Step Save).ticket
    $data = Get-Content -Raw -LiteralPath $path | ConvertFrom-Json
    $data.until = 1
    [IO.File]::WriteAllText($path, ($data | ConvertTo-Json -Depth 5))
    Expect (Step Check).status EXPIRED
    Reject { Step Finish $c } 'expired'
    $d = (Step Save).ticket
    Reject { Step Finish $c } 'replaced'
    $snapshot = @($main)
    Expect (Get-ReopenState @{}) Occupied
    $snapshot = @()
    $package.Status='Disabled'
    Reject { Get-ReopenState @{} } 'healthy Store'
    $package.Status='Ok'
    Expect (Step Cancel $d).status CANCELLED
    Expect (Step Check).status NONE
    # Test only fake user settings. No registry writes or actual desktop restart.
    $old = $current.Replace('5187.0_x64','2770.0_x64')
    $settings.pin=$old
    function Get-DesktopPair($pkg) {
        if ($settings.conflict) { $settings.pin='custom' }
        if ($settings.offline) { throw 'No unique desktop' }
        return $pair
    }
    Expect (Step RepairCli).status STALE
    Expect $settings.writes 0
    $Apply = $true
    foreach ($source in 'core-patched','unknown',$null) {
        $pair.server.source=$source
        Reject { Step RepairCli } 'requires a running Store'
        Expect $settings.writes 0
        Expect $settings.pin $old
    }
    $pair.server.source='store'
    foreach ($candidate in @($null, 'codex', (Join-Path $temp 'codex.exe'), $old.Replace('_x64','_arm64'),
        $old.Replace('2770.0_x64','6000.0_x64'), $old.Replace('2p2nqsd0c76g0','foreign'))) {
        $settings.pin=$candidate
        Expect (Step RepairCli).status PRESERVED
    }
    $settings.pin=$old
    [void][IO.Directory]::CreateDirectory((Split-Path $old))
    [IO.File]::WriteAllText($old,'retained')
    Expect (Step RepairCli).status PRESERVED
    $settings.pin=$old.Replace('2770.0_x64','2771.0_x64')
    $package.SignatureKind='Developer'
    Reject { Step RepairCli } 'Store desktop'
    $package.SignatureKind='Store'
    $settings.offline=$true
    Reject { Step RepairCli } 'No unique desktop'
    $settings.offline=$false
    $settings.conflict=$true
    Reject { Step RepairCli } 'selection changed'
    Expect $settings.pin custom
    Expect $settings.writes 0
    $settings.conflict=$false
    $settings.pin=$old.Replace('2770.0_x64','2771.0_x64')
    $result=Step RepairCli
    Expect $result.status REPAIRED
    Expect (Get-Content -Raw -LiteralPath $result.backup | ConvertFrom-Json).previous $result.previous
    Expect $settings.pin $current
    Expect (Step RepairCli).status CURRENT
    Expect $settings.writes 1
    'restart checkpoint tests passed'
} finally {
    if ([IO.Path]::GetDirectoryName($temp) -eq [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetTempPath()) -and
        [IO.Path]::GetFileName($temp) -like 'thaliris-test-*') {
        Remove-Item -LiteralPath $temp -Recurse -Force
    }
}
