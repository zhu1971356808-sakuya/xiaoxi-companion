@echo off
chcp 65001 >nul
echo ============================================================
echo   XiaoXi Cloud Studio ComfyUI WebUI (GCP G4 Blackwell 48GB · Krea 2 + MiniMax H3)
echo   唤醒虚机后请在浏览器打开: http://127.0.0.1:18188
echo   关闭本窗口即断开隧道，云端闲置 8 分钟后自动关机停费！
echo ============================================================
python "%~dp0..\gcp_krea2_client.py" start
pause
