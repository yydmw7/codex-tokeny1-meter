@echo off
setlocal
cd /d "%~dp0"
title Codex Usage Meter
echo Offline usage report - no network listener.
python meter.py report
pause
