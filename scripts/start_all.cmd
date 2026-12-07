@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo [XiaoXi] Starting bridge.py + dashboard_server.py in background...
wscript.exe "%~dp0run_hidden.vbs"
echo [XiaoXi] Observatory: http://127.0.0.1:3018
timeout /t 3 /nobreak >nul
