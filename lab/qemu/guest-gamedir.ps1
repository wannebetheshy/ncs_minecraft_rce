param([string]$ServersB64, [string]$OptionsB64)
$game = 'C:\lab\game'
New-Item -ItemType Directory -Force -Path $game | Out-Null
[System.IO.File]::WriteAllBytes((Join-Path $game 'servers.dat'), [Convert]::FromBase64String($ServersB64))
[System.IO.File]::WriteAllBytes((Join-Path $game 'options.txt'), [Convert]::FromBase64String($OptionsB64))
Get-ChildItem $game | ForEach-Object { $_.Name + ' ' + $_.Length }
