@echo off
cd /d "%~dp0"
if exist "%~dp0千川调控预算监控.exe" (
  start "" "%~dp0千川调控预算监控.exe"
  exit /b 0
)
title 千川调控预算监控
set "PY="
if exist "%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe" set "PY=%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python314\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PY goto run
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY set "PY=python"
:run
echo 正在启动千川调控预算监控...
%PY% monitor.py
if errorlevel 1 (
  echo.
  echo 启动失败：请确认已安装 Python 3，或把本窗口发给助手排查。
  pause
)
