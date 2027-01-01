$ErrorActionPreference = 'Continue'

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$launcher = Join-Path $scriptDir 'start-beta.py'
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) {
    $launcher = Join-Path (Join-Path (Join-Path $scriptDir 'release') 'beta') 'start-beta.py'
}
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) {
    [Console]::Error.WriteLine('[start-beta] ERROR: start-beta.py was not found.')
    exit 1
}

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$check = "import struct,sys; raise SystemExit(0 if sys.version_info[:2]==(3,12) and struct.calcsize('P')==8 else 1)"
$candidates = @(
    @{ Name = 'py'; Prefix = @('-3.12') },
    @{ Name = 'python'; Prefix = @() },
    @{ Name = 'python3.12'; Prefix = @() }
)

$selected = $null
$selectedPrefix = @()
foreach ($candidate in $candidates) {
    $command = Get-Command $candidate.Name -ErrorAction SilentlyContinue
    if ($null -eq $command) {
        continue
    }
    $commandPath = $command.Source
    $testArgs = @()
    $testArgs += $candidate.Prefix
    $testArgs += @('-c', $check)
    try {
        & $commandPath @testArgs 2>$null | Out-Null
        $exitCode = $LASTEXITCODE
    }
    catch {
        $exitCode = 1
    }
    if ($exitCode -eq 0) {
        $selected = $commandPath
        $selectedPrefix = $candidate.Prefix
        break
    }
}

if ($null -eq $selected) {
    [Console]::Error.WriteLine('[start-beta] ERROR: Python 3.12 64-bit was not found.')
    [Console]::Error.WriteLine('[start-beta] Install Python 3.12 x64 from https://www.python.org/downloads/windows/')
    [Console]::Error.WriteLine('[start-beta] Then verify with: py -3.12 --version')
    exit 1
}

$runArgs = @()
$runArgs += $selectedPrefix
$runArgs += $launcher
$runArgs += $args
& $selected @runArgs
exit $LASTEXITCODE
