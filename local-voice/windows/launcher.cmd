@echo off
chcp 65001 >nul
title Погода — локальный режим
rem Голосовой информатор погоды без ESP32.
rem Запускает приложение (свёрнуто) и открывает страницу в браузере.
cd /d "%~dp0.."

powershell -NoProfile -ExecutionPolicy Bypass -Command "if (-not (Get-NetTCPConnection -State Listen -LocalPort 8080 -ErrorAction SilentlyContinue)) { Start-Process -FilePath '.venv\Scripts\python.exe' -ArgumentList '-u','weather_voice.py','--model','models\ru_RU-irina-medium.onnx','--port','8080' -WindowStyle Minimized }"

powershell -NoProfile -Command "for ($i=0; $i -lt 40; $i++) { if (Get-NetTCPConnection -State Listen -LocalPort 8080 -ErrorAction SilentlyContinue) { break }; Start-Sleep -Milliseconds 500 }"

start "" "http://127.0.0.1:8080"
