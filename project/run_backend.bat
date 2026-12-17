@echo off
title SmartCarParking Backend
echo ========================================================
echo   Dang khoi dong SmartCarParking Backend tren port 8010
echo   Dia chi truy cap Web: http://localhost:8010
echo ========================================================
cd /d "%~dp0"
set PYTHONPATH=%~dp0backend
python -m uvicorn app.main:app --host 0.0.0.0 --port 8010 --reload
pause
