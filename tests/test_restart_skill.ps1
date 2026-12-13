#requires -Version 7.3
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../skills/thaliris-restart/scripts/restart.ps1')
$temp = [IO.Directory]::CreateTempSubdirectory('thaliris-test-').FullName
function Get-RestartDirectory { $temp }
function Get-DesktopPair { $pair }
function Start-Process { throw 'Unexpected launch' }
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
$pair = @{app=Get-ProcessKey $PID; server=@{id=2; start='3'}}
$path = Join-Path $temp "$Thread.json"
try {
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
    [IO.File]::WriteAllText("$path.$a.watch",'1234')
    Reject { Step Arm $a } 'Already armed'
    Expect (Step Cancel $a).status CANCELLED
    $b = (Step Save).ticket
    Reject { Step Cancel $a } 'replaced'
    $pair.server.start = '4'
    Expect (Step Check).status PARTIAL
    Reject { Step Finish $b } 'not both'
    $pair.app.start = ([long]$pair.app.start + 1).ToString()
    Expect (Step Check).status REOPENED
    Reject { Step Finish $a } 'replaced'
    Expect (Step Finish $b).status FINISHED
    Reject { Step Finish $b } 'No pending'
    $c = (Step Save).ticket
    $data = Get-Content -Raw -LiteralPath $path | ConvertFrom-Json
    $data.until = 1
    [IO.File]::WriteAllText($path, ($data | ConvertTo-Json -Depth 5))
    Expect (Step Check).status EXPIRED
    Reject { Step Finish $c } 'expired'
    $d = (Step Save).ticket
    Reject { Step Finish $c } 'replaced'
    $file = $path
    $root = (Get-Item .).FullName
    $row = Read-Checkpoint
    $fake = [pscustomobject]@{calls=0; launches=0}
    $fake | Add-Member ScriptMethod WaitForExit { $this.calls++; $this.calls -ge 2 }
    function Get-AppxPackage { @{InstallLocation=$temp} }
    function Get-Process { }
    function Start-Process { $fake.launches++ }
    Wait-ForExitAndReopen $row $fake
    Expect $fake.calls 2
    Expect $fake.launches 1
    Expect (Step Cancel $d).status CANCELLED
    Wait-ForExitAndReopen $row $fake
    Expect $fake.launches 1
    Expect (Step Check).status NONE
    # Test only fake user settings. No registry writes or actual desktop restart.
    $pkg = @{InstallLocation=(Join-Path $temp 'OpenAI.Codex_26.1209.5187.0_x64__2p2nqsd0c76g0')
        Architecture='X64'; Version='26.1209.5187.0'; Status='Ok'; SignatureKind='Store'
        PackageFamilyName='OpenAI.Codex_2p2nqsd0c76g0'; IsDevelopmentMode=$false}
    $current = Join-Path $pkg.InstallLocation 'app\resources\codex.exe'
    $old = $current.Replace('5187.0_x64','2770.0_x64')
    $settings = @{pin=$old; writes=0}
    function Get-AppxPackage { $pkg }
    function Get-UserCliPin { $settings.pin }
    function Set-UserCliPin($Path) { $settings.pin=$Path; $settings.writes++ }
    function Get-DesktopPair($pkg) {
        if ($settings.conflict) { $settings.pin='custom' }
        if ($settings.offline) { throw 'No unique desktop' }
        return $pair
    }
    Expect (Step RepairCli).status STALE
    Expect $settings.writes 0
    $Apply = $true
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
    $pkg.SignatureKind='Developer'
    Reject { Step RepairCli } 'Store desktop'
    $pkg.SignatureKind='Store'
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
