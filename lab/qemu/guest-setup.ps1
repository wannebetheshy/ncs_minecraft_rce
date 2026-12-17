$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$base = 'http://10.0.2.2:8767/files/'
$dl = 'C:\lab\dl'
New-Item -ItemType Directory -Force -Path $dl | Out-Null
$wc = New-Object System.Net.WebClient

function Get-File($name) {
    $part = Join-Path $dl ($name + '.part')
    $done = Join-Path $dl $name
    if (Test-Path $done) { return $done }
    if (Test-Path $part) { Remove-Item $part -Force }
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $wc.DownloadFile($base + $name, $part)
    Move-Item $part $done -Force
    $size = [int]((Get-Item $done).Length / 1MB)
    Write-Host ("downloaded {0} ({1} MB) in {2} s" -f $name, $size, [int]$sw.Elapsed.TotalSeconds)
    return $done
}

$bin = 'C:\lab\deps\runtime\java-runtime-epsilon\bin'
if (!(Test-Path (Join-Path $bin 'javaw.exe'))) {
    $zip = Get-File 'game-deps.zip'
    $sw = [Diagnostics.Stopwatch]::StartNew()
    & tar.exe -xf $zip -C 'C:\lab'
    $code = $LASTEXITCODE
    Write-Host ("extracted the game files in {0} s (tar exit {1})" -f [int]$sw.Elapsed.TotalSeconds, $code)
}
foreach ($dll in 'opengl32.dll', 'libgallium_wgl.dll') {
    if (!(Test-Path (Join-Path $bin $dll))) {
        $zip = Get-File 'mesa.zip'
        & tar.exe -xf $zip -C $dl
        Copy-Item (Join-Path (Join-Path $dl 'mesa') $dll) $bin -Force
        Write-Host "installed $dll into the runtime"
    }
}
Write-Host "files ready"
