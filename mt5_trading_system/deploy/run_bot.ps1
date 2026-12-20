<#
  Keeps the trading bot running 24/5 on this PC.
    * starts the MT5 terminal if it is not running
    * runs main.py and restarts it if it crashes (10 s back-off)
    * stops for good if main.py deliberately refuses to run (exit code 2 = real account detected)
  Usage:  powershell -ExecutionPolicy Bypass -File deploy\run_bot.ps1
#>
param(
    [string]$Mode = "live",
    [string]$Python = "python",
    [string]$Mt5Path = "C:\Program Files\MetaTrader 5\terminal64.exe"
)

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
New-Item -ItemType Directory -Force -Path "data\logs" | Out-Null
$RunnerLog = Join-Path $Root "data\logs\runner.log"

function Write-RunnerLog([string]$msg) {
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg
    Write-Host $line
    Add-Content -Path $RunnerLog -Value $line -Encoding utf8
}

while ($true) {
    if ($Mode -eq "live" -and -not (Get-Process -Name "terminal64" -ErrorAction SilentlyContinue)) {
        if (Test-Path $Mt5Path) {
            Write-RunnerLog "Starting MetaTrader 5 terminal..."
            Start-Process -FilePath $Mt5Path
            Start-Sleep -Seconds 20
        } else {
            Write-RunnerLog "MT5 terminal not running and not found at $Mt5Path (pass -Mt5Path)."
        }
    }

    Write-RunnerLog "Starting bot (mode=$Mode)"
    & $Python main.py --mode $Mode
    $code = $LASTEXITCODE
    if ($code -eq 2) {
        Write-RunnerLog "Bot refused to start (exit 2: real account or config problem). Not restarting."
        break
    }
    Write-RunnerLog "Bot exited with code $code. Restarting in 10 seconds..."
    Start-Sleep -Seconds 10
}
