$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName System.Windows.Forms
New-Item -ItemType Directory -Force -Path 'C:\lab\work' | Out-Null
$java = 'C:\lab\deps\runtime\java-runtime-epsilon\bin\java.exe'
$o = 'C:\lab\work\java.out'
$e = 'C:\lab\work\java.err'
$p = Start-Process -FilePath $java -ArgumentList '-version' -RedirectStandardOutput $o -RedirectStandardError $e -NoNewWindow -PassThru
$sw = [Diagnostics.Stopwatch]::StartNew()
while (-not $p.HasExited -and $sw.Elapsed.TotalSeconds -lt 120) {
    Start-Sleep -Milliseconds 500
}
if ($p.HasExited) {
    Write-Host ("java -version finished with exit code {0} after {1:N1} s" -f $p.ExitCode, $sw.Elapsed.TotalSeconds)
} else {
    Write-Host "java -version did not finish within 120 s and was stopped"
    & taskkill.exe /PID $p.Id /T /F | Out-Null
}
Write-Host ([string](Get-Content $e -Raw -ErrorAction SilentlyContinue)).Trim()
$bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
Write-Host ("display: {0}x{1}" -f $bounds.Width, $bounds.Height)
Write-Host "ready"
