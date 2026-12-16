param(
    [string]$TrackerFolder = $PSScriptRoot,
    [switch]$Full
)

$python = Join-Path $TrackerFolder '.venv\Scripts\python.exe'
$refresh = Join-Path $PSScriptRoot 'refresh_tracker.py'

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Tracker virtual environment not found at $python. Pass -TrackerFolder with the path to your existing tracker."
}

$refreshArgs = @('--tracker-folder', $TrackerFolder)
if ($Full) {
    $refreshArgs += '--full'
}
& $python $refresh @refreshArgs
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
