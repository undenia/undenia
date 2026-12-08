# SPDX-License-Identifier: Apache-2.0
# Builds the Undenia Sensor MSI with WiX v5.
#   ./packaging/msi/build.ps1 -ServiceDir <dir> -DriverDir <dir> -OutDir <dir> -Version 0.1.0
# Requires: dotnet tool install --global wix --version 5.0.2
#           wix extension add --global WixToolset.Util.wixext/5.0.2
# Signing is not done here (release-signing pipeline).
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $ServiceDir,
    [Parameter(Mandatory)] [string] $DriverDir,
    [Parameter(Mandatory)] [string] $OutDir,
    [Parameter(Mandatory)] [ValidatePattern('^\d+\.\d+\.\d+$')] [string] $Version
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

foreach ($f in @("$ServiceDir/undenia-sensor.exe", "$DriverDir/undenia-filter.sys", "$DriverDir/undenia-filter.inf", "$DriverDir/undenia-filter.cat")) {
    if (-not (Test-Path -LiteralPath $f -PathType Leaf)) { throw "missing $f" }
}
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$here = $PSScriptRoot
$out = Join-Path $OutDir "undenia-sensor-$Version-x64.msi"
wix build (Join-Path $here 'Product.wxs') `
    -arch x64 `
    -ext WixToolset.Util.wixext `
    -bindpath $here `
    -d "Version=$Version" `
    -d "ServiceDir=$((Resolve-Path $ServiceDir).Path)" `
    -d "DriverDir=$((Resolve-Path $DriverDir).Path)" `
    -o $out
if ($LASTEXITCODE -ne 0) { throw "wix build failed ($LASTEXITCODE)" }
Write-Host "built $out"
