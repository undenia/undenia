# SPDX-License-Identifier: Apache-2.0
# Fails if an MSI (or a folder of release files) contains a kernel driver
# file (.sys, .inf, .cat), installs a driver service or runs a driver
# installation tool. Released Windows packages are user-mode only until the
# minifilter can be signed (EV certificate and Microsoft attestation).
#   ./packaging/msi/check-no-driver.ps1 -Path build\msi\undenia-sensor-0.1.0-x64.msi
#   ./packaging/msi/check-no-driver.ps1 -Path dist
[CmdletBinding()]
param([Parameter(Mandatory)] [string] $Path)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$forbidden = '\.(sys|inf|cat)$'
$bad = [System.Collections.Generic.List[string]]::new()

function Invoke-Com($obj, [string] $name, [string] $kind, $arguments) {
    return $obj.GetType().InvokeMember($name, $kind, $null, $obj, $arguments)
}

# Rows of an MSI query, as arrays of strings (column numbers start at 1).
function Get-MsiRows($db, [string] $query, [int] $columns) {
    $rows = [System.Collections.Generic.List[object]]::new()
    $view = Invoke-Com $db 'OpenView' 'InvokeMethod' @($query)
    Invoke-Com $view 'Execute' 'InvokeMethod' $null | Out-Null
    while ($true) {
        $rec = Invoke-Com $view 'Fetch' 'InvokeMethod' $null
        if ($null -eq $rec) { break }
        $row = @()
        for ($i = 1; $i -le $columns; $i++) {
            $row += [string](Invoke-Com $rec 'StringData' 'GetProperty' @($i))
        }
        $rows.Add($row)
    }
    Invoke-Com $view 'Close' 'InvokeMethod' $null | Out-Null
    return ,$rows
}

function Test-Msi([string] $msi) {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    # 0 = msiOpenDatabaseModeReadOnly
    $db = Invoke-Com $installer 'OpenDatabase' 'InvokeMethod' @($msi, 0)
    $tables = (Get-MsiRows $db 'SELECT `Name` FROM `_Tables`' 1) | ForEach-Object { $_[0] }
    if ($tables -contains 'File') {
        # File names are stored as "short|long".
        foreach ($row in (Get-MsiRows $db 'SELECT `FileName` FROM `File`' 1)) {
            foreach ($part in ($row[0] -split '\|')) {
                if ($part -match $forbidden) { $bad.Add("${msi}: file $part") }
            }
        }
    }
    if ($tables -contains 'ServiceInstall') {
        # ServiceType 0x1: kernel driver, 0x2: file system driver.
        foreach ($row in (Get-MsiRows $db 'SELECT `Name`, `ServiceType` FROM `ServiceInstall`' 2)) {
            if ([int]$row[1] -band 0x3) { $bad.Add("${msi}: driver service $($row[0])") }
        }
    }
    if ($tables -contains 'CustomAction') {
        foreach ($row in (Get-MsiRows $db 'SELECT `Action`, `Target` FROM `CustomAction`' 2)) {
            if ($row[1] -match '(?i)pnputil|fltmc|InstallHinfSection|DIFxApp') {
                $bad.Add("${msi}: custom action $($row[0])")
            }
        }
    }
    if ($tables -contains 'Property') {
        # Deferred custom actions get their command line from a property.
        foreach ($row in (Get-MsiRows $db 'SELECT `Property`, `Value` FROM `Property`' 2)) {
            if ($row[1] -match '(?i)pnputil|fltmc|InstallHinfSection') {
                $bad.Add("${msi}: property $($row[0])")
            }
        }
    }
    [System.Runtime.InteropServices.Marshal]::ReleaseComObject($db) | Out-Null
}

$item = Get-Item -LiteralPath $Path
if ($item.PSIsContainer) {
    foreach ($f in (Get-ChildItem -LiteralPath $item.FullName -Recurse -File)) {
        if ($f.Name -match $forbidden) { $bad.Add("file $($f.FullName)") }
        elseif ($f.Extension -eq '.msi') { Test-Msi $f.FullName }
    }
} else {
    Test-Msi $item.FullName
}
if ($bad.Count -gt 0) {
    foreach ($b in $bad) { Write-Host "::error::kernel driver content: $b" }
    throw "driver content found in $Path"
}
Write-Host "no driver content in $Path"
