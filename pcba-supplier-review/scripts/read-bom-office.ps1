<#
.SYNOPSIS
Reads an approved local BOM in spreadsheet Protected View and writes values to a new local JSON file.
.DESCRIPTION
The script only uses Excel or WPS Protected View. Access or export restrictions stop the operation.
It preserves physical rows, hidden rows, cell values and the displayed text of non-string cells.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Workbook,
    [Parameter(Mandatory)][string]$Out,
    [ValidateSet('Excel', 'WPS')][string]$Application = 'Excel',
    [string[]]$Sheet,
    [ValidateRange(1, 2147483647)][int]$MaxCells = 250000
)

$ErrorActionPreference = 'Stop'
$source = Get-Item -LiteralPath $Workbook
if ($source -isnot [IO.FileInfo] -or $source.Extension -notin '.xls', '.xlsx', '.xlsb', '.xlsm') {
    throw 'Select an approved local Excel workbook (.xls, .xlsx, .xlsb, or .xlsm).'
}
$destination = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Out)
if ([IO.Path]::GetExtension($destination) -ne '.json' -or (Test-Path -LiteralPath $destination)) {
    throw 'The output must be a new .json file in an approved local directory.'
}

$progId, $processName = if ($Application -eq 'Excel') { 'Excel.Application', 'EXCEL' } else { 'KET.Application', 'et' }
$sharedInstance = [bool](Get-Process -Name $processName -ErrorAction SilentlyContinue)
$app = $null
$view = $null
$book = $null

try {
    $app = New-Object -ComObject $progId
    $view = $app.ProtectedViewWindows.Open($source.FullName, '', $false, $false)
    if ($null -eq $view) {
        throw 'This provider does not expose a Protected View workbook through COM.'
    }
    $book = $view.Workbook
    if ($null -eq $book -or -not $book.ReadOnly) {
        throw 'The provider did not return a read-only workbook.'
    }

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

    $payload = [ordered]@{
        schema = 'pcba-bom-office-v1'
        source = [ordered]@{
            path = $source.FullName
            application = $Application
            version = [string]$app.Version
            mode = 'protected-view'
        }
        worksheets = $sheets
    }
    $json = $payload | ConvertTo-Json -Depth 12
    $parent = [IO.Path]::GetDirectoryName($destination)
    $temporary = Join-Path $parent ('.pcba-bom-' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [IO.File]::WriteAllText($temporary, $json, [Text.UTF8Encoding]::new($false))
        [IO.File]::Move($temporary, $destination)
    } finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -ErrorAction SilentlyContinue }
    }
    Get-Item -LiteralPath $destination
} catch {
    throw "BOM read stopped. Verify that the approved application permits read-only COM access and local export, or provide an authorized readable table. $($_.Exception.Message)"
} finally {
    if ($view) { try { $view.Close() } catch { Write-Warning 'Could not close the Protected View window.' } }
    if ($app -and -not $sharedInstance) {
        try { $app.Quit() } catch { Write-Warning 'Could not release the spreadsheet application.' }
    }
}
