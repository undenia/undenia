# SPDX-License-Identifier: Apache-2.0
#
# Installs the MSI on a disposable machine (CI) and checks, as an
# administrator, that:
#   1. the service starts and `pubkey` answers;
#   2. `enroll` obtains a certificate through the service, with a proof signed
#      by the sensor's key, from a fake enrolment service on loopback;
#   3. the client key is readable by SYSTEM only;
#   4. a second `enroll` is refused without --force, and --if-needed succeeds;
#   5. the token appears neither in an error, nor in a file of the sensor.
param([Parameter(Mandatory = $true)][string]$MsiDir)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false

$msi = (Get-ChildItem -Path $MsiDir -Filter *.msi | Select-Object -First 1).FullName
$log = Join-Path ([IO.Path]::GetTempPath()) 'undenia-install.log'
$p = Start-Process msiexec.exe -Wait -PassThru -ArgumentList '/i', "`"$msi`"", '/qn', '/l*v', "`"$log`""
if ($p.ExitCode -ne 0) { Get-Content $log -Tail 80; throw "msiexec failed ($($p.ExitCode))" }

$exe = "$env:ProgramFiles\Undenia\undenia-sensor.exe"
$data = "$env:ProgramData\Undenia"
$tls = "$data\state\tls"
$server = $null
try {
  # The control pipe is served shortly after the service reports running.
  for ($i = 0; $i -lt 60; $i++) {
    $pub = & $exe pubkey 2>$null
    if ($LASTEXITCODE -eq 0) { break }
    Start-Sleep -Milliseconds 500
  }
  if ($LASTEXITCODE -ne 0) {
    Get-Service UndeniaSensor | Format-List *
    Get-WinEvent -ProviderName 'Undenia Sensor' -MaxEvents 10 -ErrorAction SilentlyContinue | Format-List TimeCreated, Message
    & $exe pubkey
    throw 'pubkey failed'
  }
  Write-Host "Public key: $pub"

  $server = Start-Process python -PassThru -NoNewWindow -ArgumentList "`"$PSScriptRoot\fake_enroll.py`"", '18443'
  for ($i = 0; $i -lt 40; $i++) {
    try { [Net.Sockets.TcpClient]::new('127.0.0.1', 18443).Dispose(); break } catch { Start-Sleep -Milliseconds 250 }
  }
  $url = 'http://127.0.0.1:18443'

  # Refused token: a clear error without the token, nothing written.
  $out = 'und_enr_refused-by-ci' | & $exe enroll --url $url --token-file - 2>&1 | Out-String
  if ($LASTEXITCODE -eq 0) { throw 'a refused token was accepted' }
  if ($out -notmatch '401') { throw "unexpected error: $out" }
  if ($out -match 'refused-by-ci') { throw 'the error shows the token' }

  $out = 'und_enr_accepted-by-ci' | & $exe enroll --url $url --token-file -
  if ($LASTEXITCODE -ne 0) { throw 'enroll failed' }
  $r = $out | ConvertFrom-Json
  if ($r.public_key -ne $pub) { throw 'enroll reports another public key' }
  if ($r.key_file -ne "$tls\client.key") { throw "unexpected key path: $($r.key_file)" }

  # SYSTEM only: even this administrator cannot read the client key.
  $denied = $false
  try { [IO.File]::ReadAllText("$tls\client.key") | Out-Null } catch { $denied = $true }
  if (-not $denied) { throw 'the client key is readable by an administrator' }

  'und_enr_accepted-by-ci' | & $exe enroll --url $url --token-file - 2>$null
  if ($LASTEXITCODE -eq 0) { throw 'a second enrolment replaced the key without --force' }
  'und_enr_accepted-by-ci' | & $exe enroll --url $url --token-file - --if-needed | Out-Null
  if ($LASTEXITCODE -ne 0) { throw '--if-needed failed on an enrolled sensor' }
  'und_enr_accepted-by-ci' | & $exe enroll --url $url --token-file - --force | Out-Null
  if ($LASTEXITCODE -ne 0) { throw '--force failed' }

  $leak = Get-ChildItem -Path $data -Recurse -File -ErrorAction SilentlyContinue |
    Select-String -Pattern 'accepted-by-ci' -SimpleMatch -List -ErrorAction SilentlyContinue
  if ($leak) { throw "the token is stored in $($leak.Path)" }
  if ((Get-Service UndeniaSensor).Status -ne 'Running') { throw 'the service stopped' }
  Write-Host 'enroll: ok'
} finally {
  if ($server) { Stop-Process -Id $server.Id -Force -ErrorAction SilentlyContinue }
  Start-Process msiexec.exe -Wait -ArgumentList '/x', "`"$msi`"", '/qn'
}
exit 0
