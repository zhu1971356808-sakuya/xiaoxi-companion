@echo off
cd /d "%~dp0"
node build-and-sync.mjs || exit /b 1
echo [OK] xiaoxi_rain_daily_2k synced to Wallpaper Engine.
