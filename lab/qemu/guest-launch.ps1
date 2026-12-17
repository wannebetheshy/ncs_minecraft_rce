$ErrorActionPreference = 'Stop'
# The Windows build of Mesa reports OpenGL 4.2 by default; the game needs a higher core version.
$env:MESA_GL_VERSION_OVERRIDE = '4.6'
# Without a graphics card Mesa otherwise picks its D3D12 driver on the software rasteriser of Windows, and that ends the game.
$env:GALLIUM_DRIVER = 'llvmpipe'
# Without the Game Bar, Windows asks for an app to open the "ms-gamingoverlay" link over every game.
foreach ($v in 'HKCU:\Software\Microsoft\Windows\CurrentVersion\GameDVR', 'HKCU:\System\GameConfigStore') {
    New-Item -Path $v -Force | Out-Null
}
Set-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\GameDVR' AppCaptureEnabled 0 -Type DWord
Set-ItemProperty 'HKCU:\System\GameConfigStore' GameDVR_Enabled 0 -Type DWord
$cfg = Get-Content -Raw -LiteralPath 'C:\lab\work\play.json' | ConvertFrom-Json
New-Item -ItemType Directory -Force -Path 'C:\lab\run' | Out-Null
$p = Start-Process -FilePath ([string]$cfg.javaw) -ArgumentList ([string]$cfg.args) -WorkingDirectory ([string]$cfg.gameDir) -PassThru
Write-Output ("pid=" + $p.Id)
