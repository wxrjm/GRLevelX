@echo off
title MRMS Rotation Tracks
cd /d "%~dp0"
set PY=py -3
%PY% --version >nul 2>&1 || set PY=python
%PY% --version >nul 2>&1 || (echo Python is not installed. Get it from https://www.python.org/downloads/ and check "Add to PATH". & pause & exit /b 1)
%PY% -c "import numpy, PIL" >nul 2>&1 || %PY% -m pip install --user numpy pillow
%PY% rotation_tracks_gr.py
pause
