# Web/Node server runtime smoke check: start server, wait until URL answers, stop server.
# Exit codes: 0 = OK, 1 = FAIL, 3 = SKIPPED (port already in use by something else).
param(
    [Parameter(Mandatory = $true)][string]$StartCmd,
    [Parameter(Mandatory = $true)][string]$Url,
    [int]$TimeoutSec = 60,
    [string]$WorkDir = "."
)
$ErrorActionPreference = 'Continue'

function Finish([int]$code, [string]$msg) {
    Write-Output $msg
    if ($code -eq 1 -and $script:LogPath -and (Test-Path -LiteralPath $script:LogPath)) {
        Write-Output "--- last 15 lines of server log (full log: $script:LogPath) ---"
        Get-Content -LiteralPath $script:LogPath -Tail 15 | ForEach-Object { Write-Output $_ }
    }
    exit $code
}
function Test-Url([string]$u, [int]$t) {
    try { $r = Invoke-WebRequest -UseBasicParsing -Uri $u -TimeoutSec $t; return [int]$r.StatusCode }
    catch { if ($_.Exception.Response) { return [int]$_.Exception.Response.StatusCode } ; return 0 }
}
function Stop-OwnListeners([int]$port, [datetime]$since) {
    # Kill only processes that listen on this run's port AND started after this run began.
    try {
        $conns = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
    } catch { return }
    $pids = @($conns | ForEach-Object { $_.OwningProcess } | Sort-Object -Unique)
    foreach ($procId in $pids) {
        $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
        if (-not $p) { continue }
        try { $started = $p.StartTime } catch { continue }
        if ($started -ge $since) { Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue }
    }
}

$uri = [uri]$Url
$isLocal = ($uri.Host -eq 'localhost' -or $uri.Host -eq '127.0.0.1')
$port = $uri.Port
$script:LogPath = Join-Path $env:TEMP ("harness-smoke-server-" + [guid]::NewGuid().ToString('N') + ".log")

$pre = Test-Url $Url ([Math]::Max(1, [Math]::Min(5, $TimeoutSec)))
if ($pre -ne 0) { Finish 3 "SKIPPED: $Url already answers before start (another server is running on that port)" }

$startedAt = Get-Date
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$proc = $null; $early = $false; $httpCode = 0
$exitCode = 1; $msg = "FAIL: smoke script error before server check"
try {
    $proc = Start-Process -FilePath cmd.exe -ArgumentList "/d /s /c `"($StartCmd) > `"$($script:LogPath)`" 2>&1`"" -WorkingDirectory $WorkDir -PassThru -WindowStyle Hidden
    while ($true) {
        if ($proc.HasExited) { $early = $true; break }
        $remain = $TimeoutSec - $sw.Elapsed.TotalSeconds
        if ($remain -le 0) { break }
        $reqSec = [int][Math]::Max(1, [Math]::Min(5, [Math]::Ceiling($remain)))
        $httpCode = Test-Url $Url $reqSec
        if ($httpCode -ge 200 -and $httpCode -lt 500) { break }   # 404 counts as alive (API servers have no page at /)
        $remain = $TimeoutSec - $sw.Elapsed.TotalSeconds
        if ($remain -le 0) { break }
        Start-Sleep -Milliseconds ([int][Math]::Min(2000, $remain * 1000))
    }
    $secs = [int]$sw.Elapsed.TotalSeconds
    if ($early) { $exitCode = 1; $msg = "FAIL: server process exited early (exit code $($proc.ExitCode))" }
    elseif ($httpCode -ge 200 -and $httpCode -lt 500) { $exitCode = 0; $msg = "SMOKE OK: $Url answered HTTP $httpCode within ${secs}s" }
    elseif ($httpCode -ne 0) { $exitCode = 1; $msg = "FAIL: $Url kept answering HTTP $httpCode (server error) for ${TimeoutSec}s" }
    else { $exitCode = 1; $msg = "FAIL: $Url did not answer within ${TimeoutSec}s" }
}
catch {
    $exitCode = 1; $msg = "FAIL: smoke script error: $($_.Exception.Message)"
}
finally {
    # Always stop the whole process tree (cmd -> npm -> node) before reporting.
    if ($proc -and -not $proc.HasExited) { & taskkill /PID $proc.Id /T /F 2>$null | Out-Null }
    if ($isLocal) { Stop-OwnListeners $port $startedAt }
}
if ($exitCode -eq 0) { Remove-Item -LiteralPath $script:LogPath -Force -ErrorAction SilentlyContinue }
Finish $exitCode $msg
