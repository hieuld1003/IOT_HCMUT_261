# Chay backend tren port 8010
$currentDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $currentDir
$env:PYTHONPATH = Join-Path $currentDir "backend"
Write-Host "========================================================" -ForegroundColor Green
Write-Host "  Dang khoi dong SmartCarParking Backend tren port 8010" -ForegroundColor Green
Write-Host "  Dia chi truy cap Web: http://localhost:8010" -ForegroundColor Cyan
Write-Host "========================================================" -ForegroundColor Green
python -m uvicorn app.main:app --host 0.0.0.0 --port 8010 --reload
