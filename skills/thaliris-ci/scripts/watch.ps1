#requires -Version 7.3
[CmdletBinding()]
param([string]$Run, [string]$TaskId)

$ErrorActionPreference = 'Stop'

function New-CiObservation {
    param([string]$Url, [string]$Task, [string]$Thread, [string]$Base)
    # These labels correlate local evidence. They do not establish authority.
    $uuid = '\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\z'
    if ($Task -notmatch $uuid -or $Thread -notmatch $uuid) {
        throw 'Use the active managed task ID and current Codex thread'
    }
    if ($Url -cnotmatch '\Ahttps://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/actions/runs/([1-9][0-9]*)/attempts/([1-9][0-9]*)/?\z') {
        throw 'Select https://github.com/OWNER/REPO/actions/runs/RUN_ID/attempts/ATTEMPT'
    }
    $repo, $runId, $attempt = $Matches[1], $Matches[2], [int]$Matches[3]
    $checkout = @(git rev-parse --show-toplevel --verify HEAD)
    if ($LASTEXITCODE -ne 0 -or $checkout.Count -ne 2 -or $checkout[1] -cnotmatch '\A(?:[a-f0-9]{40}|[a-f0-9]{64})\z') {
        throw 'Run from a Git checkout with a committed HEAD'
    }
    $identity = @{
        kind='github-actions'; repository=$repo; run_id=$runId; attempt=$attempt
        repo_root=(Get-Item -LiteralPath $checkout[0]).FullName; cwd=(Get-Item -LiteralPath .).FullName
        commit=$checkout[1]; task_id=$Task; parent_id=$Thread; owner_id=$Thread
        child_id="github-actions/$runId/attempts/$attempt"
    }
    $dir = Join-Path $Base "$runId-$attempt-$([guid]::NewGuid())"
    [void](New-Item -ItemType Directory -Path $dir)
    $identity | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $dir 'identity.json') -Encoding utf8NoBOM
    $dir
}

if ($MyInvocation.InvocationName -ne '.') {
    $runner = Join-Path $HOME '.codex/thaliris-run.cmd'
    if (!(Test-Path -LiteralPath $runner -PathType Leaf)) { throw 'Installed Thaliris runner unavailable' }
    $base = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Thaliris/CI'
    $dir = New-CiObservation $Run $TaskId $env:CODEX_THREAD_ID $base
    [Console]::Error.WriteLine("Observation directory: $dir")
    & $runner execution-wait github --identity "$dir/identity.json" --receipt "$dir/receipt"
    exit $LASTEXITCODE
}
