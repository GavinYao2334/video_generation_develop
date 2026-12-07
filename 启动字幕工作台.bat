@echo off
chcp 65001 >nul
title Subtitle Studio
rem Double-click to start. The browser opens automatically; close this window to quit.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo 还没有安装运行环境，请先按 README.md 里的“安装”步骤操作。
  echo The environment isn't installed yet. Follow the Installation steps in README.md first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" app.py
pause
