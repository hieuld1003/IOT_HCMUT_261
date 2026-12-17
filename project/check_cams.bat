@echo off
title Nhan Dien Webcam USB
cd /d "%~dp0"
python Scripts/identify_cameras.py
pause
