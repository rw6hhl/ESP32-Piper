@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo Локальный синтезатор Piper для ESP32
echo Адрес: http://%COMPUTERNAME%:8088/  (порт 8088)
echo Остановка: Ctrl+C
echo.
".venv\Scripts\python.exe" -u tts_server.py --model "voices\ru_RU-irina-medium.onnx" --port 8088
pause
