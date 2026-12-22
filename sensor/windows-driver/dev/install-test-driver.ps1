# SPDX-License-Identifier: Apache-2.0
#
# DEVELOPMENT ONLY. Installs (or removes) a test-signed build of the
# undenia-filter minifilter next to an installed Undenia Sensor, so that the
# service runs in capture mode "etw+minifilter".
#
# The released MSI never installs the driver: it is not signed for
# production (that needs an EV certificate and Microsoft attestation
# signing). This script therefore refuses to run unless test signing is
# enabled on this machine (`bcdedit /set testsigning on`, then reboot; test
# machines only).
#
#   ./install-test-driver.ps1 -DriverDir sensor\windows-driver\x64\Release\undenia-filter
#   ./install-test-driver.ps1 -Uninstall
[CmdletBinding(DefaultParameterSetName = 'Install')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Install')] [string] $DriverDir,
    [Parameter(Mandatory, ParameterSetName = 'Uninstall')] [switch] $Uninstall
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'run this script from an elevated PowerShell'
}
$bcd = (& bcdedit.exe /enum '{current}') -join "`n"
if ($bcd -notmatch '(?im)^testsigning\s+Yes') {
    throw 'test signing is not enabled on this machine (bcdedit /set testsigning on, then reboot). The minifilter is not available for production machines.'
}

$service = 'UndeniaSensor'
$exe = Join-Path $env:ProgramFiles 'Undenia\undenia-sensor.exe'
$params = 'HKLM:\SYSTEM\CurrentControlSet\Services\UndeniaFilter\Parameters'

if ($Uninstall) {
    # The filter refuses to unload while running: removal is effective after a reboot.
    # "Published Name: oemNN.inf" precedes "Original Name: undenia-filter.inf".
    $published = pnputil.exe /enum-drivers | Select-String -Context 1, 0 'undenia-filter\.inf'
    foreach ($m in $published) {
        $oem = ($m.Context.PreContext[0] -split ':\s*')[-1].Trim()
        if ($oem -match '^oem\d+\.inf$') { pnputil.exe /delete-driver $oem /uninstall /force | Out-Host }
    }
    Write-Host 'driver package removed; reboot to unload the filter, then restart the service.'
    return
}

foreach ($f in 'undenia-filter.sys', 'undenia-filter.inf', 'undenia-filter.cat') {
    if (-not (Test-Path -LiteralPath (Join-Path $DriverDir $f) -PathType Leaf)) { throw "missing $f in $DriverDir" }
}
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw "the Undenia Sensor is not installed ($exe)" }

# Only this image may connect to the driver's port.
New-Item -Path $params -Force | Out-Null
Set-ItemProperty -Path $params -Name ServiceImagePath -Value $exe -Type String
$acl = Get-Acl -Path $params
$acl.SetSecurityDescriptorSddlForm('D:P(A;CI;KA;;;SY)(A;CI;KA;;;BA)')
Set-Acl -Path $params -AclObject $acl

pnputil.exe /add-driver (Join-Path $DriverDir 'undenia-filter.inf') /install | Out-Host
if ($LASTEXITCODE -ne 0) { throw "pnputil failed ($LASTEXITCODE)" }
fltmc.exe load UndeniaFilter | Out-Host   # already loaded: ignored

# The service looks for the driver at start only.
Restart-Service -Name $service
Write-Host 'test-signed driver installed; the service now reports capture mode etw+minifilter (Application log, source Undenia Sensor, event 1010).'
