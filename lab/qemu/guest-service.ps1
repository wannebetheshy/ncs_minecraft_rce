param([string]$Channel = 'main', [int]$DefaultJobLimitSeconds = 900)
$base = 'http://10.0.2.2:8767'
$work = 'C:\lab\work'
New-Item -ItemType Directory -Force -Path $work | Out-Null
$log = Join-Path $work ("service-" + $Channel + ".log")
function Note($m) {
    Add-Content -Path $log -Value ("{0:o} {1}" -f (Get-Date), $m)
}

if ($Channel -eq 'main') {
    # Keep a second instance alive on the control channel: it answers while the main instance is busy with a job.
    $adminRunning = $true
    try {
        [void][System.Threading.Mutex]::OpenExisting('Global\lab-service-admin')
    } catch {
        $adminRunning = $false
    }
    if (-not $adminRunning) {
        Start-Process -FilePath 'powershell.exe' -ArgumentList '-NoProfile', '-WindowStyle', 'Hidden', '-ExecutionPolicy', 'Bypass', '-File', 'C:\lab\guest-service.ps1', '-Channel', 'admin' -WindowStyle Hidden
    }
}
$owned = $false
$mutex = New-Object System.Threading.Mutex($true, ('Global\lab-service-' + $Channel), [ref]$owned)
if (-not $owned) {
    Note "another $Channel instance is already running"
    exit 0
}
Note ("service start, channel " + $Channel + ", user=" + [Security.Principal.WindowsIdentity]::GetCurrent().Name + " session=" + (Get-Process -Id $PID).SessionId)

function Read-Text($path) {
    if (Test-Path $path) {
        $item = Get-Item $path
        if ($item.Length -gt 200000) { return "[[output truncated, $($item.Length) bytes]]" }
        return [string](Get-Content -Path $path -Raw)
    }
    return ''
}

while ($true) {
    $job = $null
    try {
        $r = Invoke-WebRequest -UseBasicParsing -Uri "$base/job?channel=$Channel" -TimeoutSec 20
        if ($r.StatusCode -eq 200 -and $r.Content.Length -gt 0) { $job = $r.Content | ConvertFrom-Json }
    } catch { }
    if ($job) {
        $reply = @{ id = $job.id; exit = $null; out = ''; error = '' }
        $stem = Join-Path $work ('job-' + $job.id)
        try {
            $p = $null
            switch ($job.type) {
                'cmd' {
                    $p = Start-Process -FilePath 'cmd.exe' -ArgumentList ('/c "' + $job.cmd + '"') -RedirectStandardOutput "$stem.out" -RedirectStandardError "$stem.err" -NoNewWindow -PassThru
                }
                'ps' {
                    [IO.File]::WriteAllText("$stem.ps1", [string]$job.ps1)
                    $p = Start-Process -FilePath 'powershell.exe' -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "$stem.ps1" -RedirectStandardOutput "$stem.out" -RedirectStandardError "$stem.err" -NoNewWindow -PassThru
                }
                'start' {
                    $p = Start-Process -FilePath ([string]$job.exe) -ArgumentList ([string]$job.args) -PassThru
                    $reply.out = "pid=" + $p.Id
                }
                'upload' {
                    $name = [uri]::EscapeDataString([string]$job.name)
                    Invoke-WebRequest -UseBasicParsing -Uri "$base/upload?name=$name" -Method Post -InFile ([string]$job.path) | Out-Null
                    $reply.out = "uploaded " + $job.name
                }
                default { $reply.error = "unknown job type " + $job.type }
            }
            if ($p -and $job.type -ne 'start') {
                if ($job.wait -eq $false) {
                    $reply.exit = 'running'
                } else {
                    # A job without a limit would block its channel for good when it hangs.
                    $limit = [int64]$DefaultJobLimitSeconds
                    [void][int64]::TryParse([string]$job.timeout, [ref]$limit)
                    $clock = [Diagnostics.Stopwatch]::StartNew()
                    while (-not $p.HasExited -and ($limit -le 0 -or $clock.Elapsed.TotalSeconds -lt $limit)) {
                        Start-Sleep -Milliseconds 500
                        $p.Refresh()
                    }
                    if ($p.HasExited) {
                        $reply.exit = $p.ExitCode
                    } else {
                        & taskkill.exe /PID $p.Id /T /F | Out-Null
                        $reply.error = "job did not finish within $limit s and was killed"
                    }
                    $reply.out = (Read-Text "$stem.out") + (Read-Text "$stem.err")
                }
            }
        } catch { $reply.error = ($_ | Out-String) }
        try {
            Invoke-WebRequest -UseBasicParsing -Uri "$base/result" -Method Post -Body ($reply | ConvertTo-Json -Compress) -ContentType 'application/json; charset=utf-8' | Out-Null
        } catch { Note "cannot post result: $_" }
    }
    Start-Sleep -Seconds 2
}
