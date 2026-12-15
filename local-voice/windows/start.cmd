@echo off
chcp 65001 >nul
cd /d "%~dp0.."
title Голосовой информатор погоды
echo Запуск: http://127.0.0.1:8080  (Ctrl+C — остановка)
echo.
if not exist .venv\Scripts\python.exe (
  echo Окружение не установлено. Сначала запустите windows\install.cmd
  pause
  exit /b 1
)
.venv\Scripts\python.exe -u weather_voice.py --model "models\ru_RU-irina-medium.onnx" --port 8080 %*
pause
