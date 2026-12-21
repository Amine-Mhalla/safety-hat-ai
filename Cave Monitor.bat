@echo off
title Cave Monitor - supervisor
rem Starts the supervisor app from this folder (wherever the repository is).
cd /d "%~dp0"
python start_cave_monitor.py %*
if errorlevel 1 (
  echo.
  echo Something went wrong - read the message above.
  pause
)
