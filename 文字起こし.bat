@echo off
rem recordings\ に置いた録音をまとめて処理する (処理済みのものは飛ばす)
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
uv run mojioko run
echo.
uv run mojioko speakers
echo.
pause
