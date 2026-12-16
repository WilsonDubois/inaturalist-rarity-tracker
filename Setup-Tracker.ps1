param(
    [string]$TrackerFolder = $PSScriptRoot,
    [string]$INaturalistUsername,
    [string]$SpreadsheetId,
    [string]$PythonCommand
)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $TrackerFolder -PathType Container)) {
    New-Item -ItemType Directory -Path $TrackerFolder | Out-Null
}
$TrackerFolder = (Resolve-Path -LiteralPath $TrackerFolder).Path
$configPath = Join-Path $TrackerFolder 'tracker_config.json'
$venv = Join-Path $TrackerFolder '.venv'
$venvPython = Join-Path $venv 'Scripts\python.exe'
$versionCheck = 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'

if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    $pythonArgs = @()
    if (-not $PythonCommand) {
        if (Get-Command py -CommandType Application -ErrorAction SilentlyContinue) {
            $PythonCommand = 'py'
            $pythonArgs = @('-3')
        } elseif (Get-Command python -CommandType Application -ErrorAction SilentlyContinue) {
            $PythonCommand = 'python'
        } else {
            throw 'Install Python 3.10 or later, open a new PowerShell window, and run setup again.'
        }
    }
    & $PythonCommand @pythonArgs -c $versionCheck
    if ($LASTEXITCODE -ne 0) { throw 'Setup needs Python 3.10 or later.' }
    & $PythonCommand @pythonArgs -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Python could not create the virtual environment.' }
}

& $venvPython -c $versionCheck
if ($LASTEXITCODE -ne 0) { throw 'The existing virtual environment needs Python 3.10 or later.' }

$requirements = Join-Path $PSScriptRoot 'requirements.txt'
& $venvPython -m pip install -r $requirements
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check the pip error and rerun setup.' }

if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) {
    if (-not $INaturalistUsername) { $INaturalistUsername = Read-Host 'iNaturalist username' }
    if (-not $SpreadsheetId) {
        $SpreadsheetId = Read-Host 'Google Sheets URL or spreadsheet ID (blank to use existing sheet_id.txt)'
    }
    $INaturalistUsername = $INaturalistUsername.Trim()
    $SpreadsheetId = $SpreadsheetId.Trim()
    if ($SpreadsheetId -match '^https://docs\.google\.com/spreadsheets/(?:u/[0-9]+/)?d/([A-Za-z0-9_-]+)(?:[/?#]|$)') {
        $SpreadsheetId = $Matches[1]
    }
    if ($INaturalistUsername -notmatch '^[A-Za-z0-9_-]+$') { throw 'Enter your iNaturalist login name.' }
    $sheetIdToCheck = $SpreadsheetId
    if (-not $sheetIdToCheck -and (Test-Path -LiteralPath (Join-Path $TrackerFolder 'sheet_id.txt') -PathType Leaf)) {
        $sheetIdToCheck = (Get-Content -LiteralPath (Join-Path $TrackerFolder 'sheet_id.txt') -Raw).Trim()
    }
    if ($sheetIdToCheck -notmatch '^[A-Za-z0-9_-]+$') { throw 'Enter a valid spreadsheet URL or ID.' }
    @{
        inaturalist_username = $INaturalistUsername
        spreadsheet_id = $SpreadsheetId
    } | ConvertTo-Json | Out-File -LiteralPath $configPath -Encoding utf8 -NoClobber
    Write-Host "Created $configPath"
} else {
    Write-Host "Using existing configuration at $configPath"
}

$credentialsFolder = Join-Path $TrackerFolder 'Credentials'
New-Item -ItemType Directory -Force -Path $credentialsFolder | Out-Null
if (-not (Test-Path -LiteralPath (Join-Path $credentialsFolder 'credentials.json') -PathType Leaf)) {
    Write-Host "Before the first refresh, place your Google Desktop OAuth client JSON at $credentialsFolder\credentials.json."
}
Write-Host 'Run Refresh-Tracker.ps1 with the same TrackerFolder to sync observations.'

