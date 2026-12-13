#requires -Version 7.3
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../skills/thaliris-ci/scripts/watch.ps1')

function Assert-CiRefused([scriptblock]$Call, $Message) {
    try { & $Call } catch {
        if ($_.Exception.Message -match $Message) { return }
        throw
    }
    throw "Expected refusal matching $Message"
}

$temp = [IO.Directory]::CreateTempSubdirectory('thaliris-ci-test-').FullName
$project = Join-Path $temp '项目 仓库'
$base = Join-Path $temp 'observations'
$url = 'https://github.com/Some-Owner/project.name/actions/runs/49086108600/attempts/2'
$task = [guid]::NewGuid().ToString()
$thread = [guid]::NewGuid().ToString()
try {
    foreach ($invalid in $url.Replace('/attempts/2',''), $url.Replace('/2','/0'), "${url}?other", "$url;exit", $url.Replace('github.com','other.example')) {
        Assert-CiRefused { New-CiObservation $invalid $task $thread $base } 'Select https'
    }
    Assert-CiRefused { New-CiObservation $url '' $thread $base } 'managed task'
    Assert-CiRefused { New-CiObservation $url $task '' $base } 'managed task'
    if (Test-Path -LiteralPath $base) { throw 'Created files for invalid input' }
    git init -q $project
    if ($LASTEXITCODE) { throw 'git init failed' }
    $child = (New-Item -ItemType Directory (Join-Path $project '子目录')).FullName
    Push-Location -LiteralPath $child
    try {
        git -c user.name=Fixture -c user.email=fixture@example.invalid commit --allow-empty -qm fixture
        if ($LASTEXITCODE) { throw 'git commit failed' }
        $a = New-CiObservation $url $task $thread $base
        $b = New-CiObservation $url $task $thread $base
        $row = Get-Content -LiteralPath "$a/identity.json" -Raw | ConvertFrom-Json
        if ($row.commit -ne (git rev-parse HEAD) -or $row.repo_root -ne $project -or $row.cwd -ne $child -or
            $row.task_id -ne $task -or $row.owner_id -ne $thread -or $row.parent_id -ne $thread -or
            $row.repository -cne 'Some-Owner/project.name' -or $row.attempt -ne 2 -or
            $row.run_id -ne '49086108600' -or $row.child_id -ne 'github-actions/49086108600/attempts/2' -or
            $row.kind -ne 'github-actions') { throw 'Unexpected checkout or run identity' }
        if ($a -eq $b -or !(Test-Path -LiteralPath "$b/identity.json") -or (Test-Path -LiteralPath "$a/receipt")) {
            throw 'Observation must reserve a new directory and leave receipt creation to the runner'
        }
    } finally { Pop-Location }
    'CI skill tests passed'
} finally {
    if ([IO.Path]::GetDirectoryName($temp) -eq [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetTempPath()) -and
        [IO.Path]::GetFileName($temp) -like 'thaliris-ci-test-*') {
        Remove-Item -LiteralPath $temp -Recurse -Force
    }
}
