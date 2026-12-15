@echo off
chcp 65001 >nul
title Погода — локальный режим
rem Голосовой информатор погоды без ESP32.
rem Запускает приложение (свёрнуто) и открывает страницу в браузере.
cd /d "%~dp0.."

powershell -NoProfile -ExecutionPolicy Bypass -Command "$c=New-Object Net.Sockets.TcpClient; try { $c.Connect('127.0.0.1',8080); $up=$true } catch { $up=$false } finally { $c.Close() }; if (-not $up) { Start-Process -FilePath '.venv\Scripts\python.exe' -ArgumentList '-u','weather_voice.py','--model','models\ru_RU-irina-medium.onnx','--port','8080' -WindowStyle Minimized }"

powershell -NoProfile -ExecutionPolicy Bypass -Command "for ($i=0; $i -lt 60; $i++) { $c=New-Object Net.Sockets.TcpClient; try { $c.Connect('127.0.0.1',8080); $up=$true } catch { $up=$false } finally { $c.Close() }; if ($up) { break }; Start-Sleep -Milliseconds 500 }"

start "" "http://127.0.0.1:8080"
