@echo off
title Recon placefile server
cd /d "%~dp0"
where py >nul 2>nul && (py -3 recon_gr.py %*) || (python recon_gr.py %*)
pause
