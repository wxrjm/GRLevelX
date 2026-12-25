@echo off
cd /d "%~dp0"
py -m pip install --quiet numpy pillow
start "" http://127.0.0.1:8765/
py mrms_flash_gr.py
pause
