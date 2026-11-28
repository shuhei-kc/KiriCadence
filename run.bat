@echo off
rem KiriCadence USI wrapper. Register this file as the engine in the shogi GUI.
cd /d "%~dp0"
if not defined KIRICADENCE_CONFIG set "KIRICADENCE_CONFIG=%~dp0config.txt"
set PYTHONDONTWRITEBYTECODE=1
py -3.12 wrapper\main.py
