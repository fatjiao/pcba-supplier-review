<#
.SYNOPSIS
Reads an approved local BOM with a read-only spreadsheet client and writes values to a new local JSON file.
.DESCRIPTION
Auto and ReadOnly use macro-disabled, read-only Excel or WPS without refreshing workbook links.
ProtectedView explicitly requests the provider's Protected View. Client restrictions stop the operation.
TimeoutSeconds limits the lifetime of a stalled client request.
It preserves physical rows, hidden rows, cell values and the displayed text of non-string cells.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Workbook,
    [Parameter(Mandatory)][string]$Out,
    [ValidateSet('Excel', 'WPS')][string]$Application = 'Excel',
    [string[]]$Sheet,
    [ValidateRange(1, 2147483647)][int]$MaxCells = 250000,
    [ValidateSet('Auto', 'ProtectedView', 'ReadOnly')][string]$Mode = 'Auto',
    [ValidateRange(1, 3600)][int]$TimeoutSeconds = 120,
    [Parameter(DontShow)][string]$WorkerState
)

$ErrorActionPreference = 'Stop'
$progId, $processName = if ($Application -eq 'Excel') { 'Excel.Application', 'EXCEL' } else { 'KET.Application', 'et' }
$sourceMode = if ($Mode -eq 'ProtectedView') { 'protected-view' } else { 'read-only-no-macro' }

function Read-Worksheets($book) {
    $remaining = [long]$MaxCells
    $sheets = @(
        foreach ($worksheet in $book.Worksheets) {
            if ($Sheet -and $worksheet.Name -notin $Sheet) { continue }
            $range = $worksheet.UsedRange
            $firstRow = [int]$range.Row
            $firstColumn = [int]$range.Column
            $rows = [int]$range.Rows.Count
            $columns = [int]$range.Columns.Count
            $remaining -= [long]$rows * $columns
            if ($remaining -lt 0) {
                throw "Selected UsedRange exceeds MaxCells=$MaxCells. Select the BOM sheets or set an appropriate larger limit."
            }
            $rangeValues = $range.Value2
            $matrix = $rangeValues -is [array] -and $rangeValues.Rank -eq 2
            if (-not $matrix -and $rows * $columns -ne 1) {
                throw "The provider did not return all cell values for '$($worksheet.Name)'."
            }
            $firstMatrixRow = if ($matrix) { $rangeValues.GetLowerBound(0) } else { 0 }
            $firstMatrixCol = if ($matrix) { $rangeValues.GetLowerBound(1) } else { 0 }
            [ordered]@{
                name = $worksheet.Name
                first_row = $firstRow
                first_column = $firstColumn
                column_count = $columns
                visibility = [int]$worksheet.Visible
                rows = @(
                    for ($row = 0; $row -lt $rows; $row++) {
                        $values = [object[]]::new($columns)
                        $display = [ordered]@{}
                        for ($column = 0; $column -lt $columns; $column++) {
                            $value = if ($matrix) { $rangeValues[($row + $firstMatrixRow), ($column + $firstMatrixCol)] } else { $rangeValues }
                            $values[$column] = $value
                            if ($null -ne $value -and $value -isnot [string]) {
                                $display[[string]($firstColumn + $column)] = [string]$range.Cells.Item(($row + 1), ($column + 1)).Text
                            }
                        }
                        [ordered]@{
                            row = $firstRow + $row
                            hidden = [bool]$worksheet.Rows.Item($firstRow + $row).Hidden
                            values = $values
                            display_text = $display
                        }
                    }
                )
            }
        }
    )
    foreach ($name in $Sheet) {
        if ($name -notin $sheets.name) { throw "Worksheet '$name' was not found." }
    }
    if (-not $sheets.Count) { throw 'The provider did not expose any readable worksheets.' }
    $sheets
}

function Invoke-OfficeRead {
    Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class PcbaBomWindow {
    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);
}
'@
    $existing = @(Get-Process -Name $processName -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
    $app = $null
    $view = $null
    $book = $null
    $owned = $false
    try {
        $app = New-Object -ComObject $progId
        [uint32]$officeId = 0
        [void][PcbaBomWindow]::GetWindowThreadProcessId([IntPtr]$app.Hwnd, [ref]$officeId)
        $officeProcess = Get-Process -Id $officeId -ErrorAction SilentlyContinue
        if (-not $officeProcess -or $officeProcess.ProcessName -ne $processName -or $officeId -in $existing) {
            throw 'The client did not provide a separate automation instance.'
        }
        $owned = $true
        [IO.File]::WriteAllText((Join-Path $WorkerState 'instance.txt'), "$officeId $($officeProcess.StartTime.ToUniversalTime().Ticks)")

        $app.Visible = $false
        $app.DisplayAlerts = $false
        $app.AskToUpdateLinks = $false
        $app.AutomationSecurity = 3
        if ($app.AutomationSecurity -ne 3) { throw 'The client did not disable workbook macros.' }
        if ($Mode -eq 'ProtectedView') {
            $view = $app.ProtectedViewWindows.Open($Workbook, '', $false, $false)
            if ($null -eq $view) { throw 'The client did not expose a Protected View workbook through COM.' }
            $book = $view.Workbook
        } else {
            $missing = [Type]::Missing
            # UpdateLinks=0, ReadOnly=true, IgnoreReadOnlyRecommended=true, AddToMru=false.
            $book = $app.Workbooks.Open($Workbook, 0, $true, $missing, '', '', $true,
                $missing, $missing, $missing, $missing, $missing, $false)
        }
        if ($null -eq $book -or -not $book.ReadOnly) { throw 'The client did not return a read-only workbook.' }

        $payload = [ordered]@{
            schema = 'pcba-bom-office-v1'
            source = [ordered]@{
                path = $Workbook
                application = $Application
                version = [string]$app.Version
                mode = $sourceMode
            }
            worksheets = @(Read-Worksheets $book)
        }
    } finally {
        if ($view) { try { [void]$view.Close() } catch { Write-Warning 'Could not close the Protected View window.' } }
        elseif ($book) { try { [void]$book.Close($false) } catch { Write-Warning 'Could not close the read-only workbook.' } }
        if ($owned) { try { [void]$app.Quit() } catch { Write-Warning 'Could not release the spreadsheet application.' } }
        foreach ($proxy in $book, $view, $app) {
            if ($null -ne $proxy -and [Runtime.InteropServices.Marshal]::IsComObject($proxy)) {
                [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($proxy)
            }
        }
    }
    $payload
}

if ($WorkerState) {
    try {
        $json = Invoke-OfficeRead | ConvertTo-Json -Depth 12
        [IO.File]::WriteAllText($Out, $json, [Text.UTF8Encoding]::new($false))
        exit 0
    } catch {
        [IO.File]::WriteAllText((Join-Path $WorkerState 'error.txt'), $_.Exception.Message)
        exit 1
    }
}

function Stop-OwnedOffice([string]$state) {
    $identity = Join-Path $state 'instance.txt'
    if (-not (Test-Path -LiteralPath $identity)) { return }
    $officeId, $created = [IO.File]::ReadAllText($identity) -split ' '
    $officeProcess = Get-Process -Id ([int]$officeId) -ErrorAction SilentlyContinue
    if ($officeProcess -and $officeProcess.ProcessName -eq $processName -and
        $officeProcess.StartTime.ToUniversalTime().Ticks -eq [long]$created -and -not $officeProcess.WaitForExit(1500)) {
        $officeProcess.Kill()
        if (-not $officeProcess.WaitForExit(3000)) { throw 'The dedicated spreadsheet instance did not exit.' }
    }
}

$source = Get-Item -LiteralPath $Workbook
if ($source -isnot [IO.FileInfo] -or $source.Extension -notin '.xls', '.xlsx', '.xlsb', '.xlsm') {
    throw 'Select an approved local Excel workbook (.xls, .xlsx, .xlsb, or .xlsm).'
}
$destination = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Out)
if ([IO.Path]::GetExtension($destination) -ne '.json' -or (Test-Path -LiteralPath $destination)) {
    throw 'The output must be a new .json file in an approved local directory.'
}
$parent = [IO.Path]::GetDirectoryName($destination)
if (-not [IO.Directory]::Exists($parent)) { throw 'The approved local output directory must already exist.' }
$runId = [guid]::NewGuid().ToString('N')
$state = Join-Path ([IO.Path]::GetTempPath()) "pcba-bom-$runId"
$temporary = Join-Path $parent ".pcba-bom-$runId.tmp"
[void][IO.Directory]::CreateDirectory($state)
$optionsFile = Join-Path $state 'options.xml'

try {
    @{
        script = $PSCommandPath
        arguments = @{
            Workbook = $source.FullName
            Out = $temporary
            Application = $Application
            Sheet = $Sheet
            MaxCells = $MaxCells
            Mode = $Mode
            WorkerState = $state
        }
    } | Export-Clixml -LiteralPath $optionsFile
    $command = @"
`$options = Import-Clixml -LiteralPath '$($optionsFile.Replace("'", "''"))'
`$arguments = `$options.arguments
& `$options.script @arguments
"@
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
    $powerShell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $worker = Start-Process -FilePath $powerShell -ArgumentList "-NoProfile -NonInteractive -STA -EncodedCommand $encoded" -WindowStyle Hidden -PassThru
    try {
        if (-not $worker.WaitForExit($TimeoutSeconds * 1000)) {
            $worker.Kill()
            [void]$worker.WaitForExit(3000)
            throw "Client timed out after $TimeoutSeconds seconds in $sourceMode mode."
        }
        if ($worker.ExitCode -ne 0 -or -not [IO.File]::Exists($temporary)) {
            $errorFile = Join-Path $state 'error.txt'
            if ([IO.File]::Exists($errorFile)) { throw [IO.File]::ReadAllText($errorFile) }
            throw 'The spreadsheet worker exited without producing read-only data.'
        }
    } finally {
        Stop-OwnedOffice $state
    }
    [IO.File]::Move($temporary, $destination)
    Get-Item -LiteralPath $destination
} catch {
    throw "BOM read stopped ($Application, $sourceMode). Verify that the approved client permits read-only COM access and local export, or provide an authorized readable table. $($_.Exception.Message)"
} finally {
    if ([IO.File]::Exists($temporary)) { [IO.File]::Delete($temporary) }
    foreach ($name in 'options.xml', 'instance.txt', 'error.txt') {
        [IO.File]::Delete((Join-Path $state $name))
    }
    [IO.Directory]::Delete($state)
}
