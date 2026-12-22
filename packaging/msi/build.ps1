# SPDX-License-Identifier: Apache-2.0
# Builds the Undenia Sensor MSI with WiX v5 (user-mode files only: the
# minifilter driver is never packaged, see Product.wxs).
#   ./packaging/msi/build.ps1 -ServiceDir <dir> -OutDir <dir> -Version 0.1.0
# Requires: dotnet tool install --global wix --version 5.0.2
#           wix extension add --global WixToolset.Util.wixext/5.0.2
# Signing is not done here (SignPath step of the release workflow).
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $ServiceDir,
    [Parameter(Mandatory)] [string] $OutDir,
    [Parameter(Mandatory)] [ValidatePattern('^\d+\.\d+\.\d+$')] [string] $Version
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$exe = Join-Path $ServiceDir 'undenia-sensor.exe'
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw "missing $exe" }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$here = $PSScriptRoot
$out = Join-Path $OutDir "undenia-sensor-$Version-x64.msi"
wix build (Join-Path $here 'Product.wxs') `
    -arch x64 `
    -ext WixToolset.Util.wixext `
    -bindpath $here `
    -d "Version=$Version" `
    -d "ServiceDir=$((Resolve-Path $ServiceDir).Path)" `
    -o $out
if ($LASTEXITCODE -ne 0) { throw "wix build failed ($LASTEXITCODE)" }
& (Join-Path $here 'check-no-driver.ps1') -Path $out
Write-Host "built $out"
