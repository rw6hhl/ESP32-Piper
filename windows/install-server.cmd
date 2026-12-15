@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Установка локального синтезатора Piper ===
echo.

where python >nul 2>&1
if errorlevel 1 (
  echo Не найден python. Установите Python 3.10+ и повторите.
  pause
  exit /b 1
)

if not exist .venv (
  echo Создание окружения .venv ...
  python -m venv .venv || goto :err
)

echo Установка пакетов ...
.venv\Scripts\python.exe -m pip install --upgrade pip || goto :err
.venv\Scripts\python.exe -m pip install -r requirements.txt || goto :err

if not exist voices mkdir voices

if not exist "voices\ru_RU-irina-medium.onnx" (
  echo Загрузка русского голоса irina (60 МБ) ...
  curl -L --fail -o "voices\ru_RU-irina-medium.onnx" ^
    https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx || goto :err
  curl -L --fail -o "voices\ru_RU-irina-medium.onnx.json" ^
    https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx.json || goto :err
)

echo.
echo Готово. Запуск сервера: start-tts.cmd
pause
exit /b 0

:err
echo.
echo Ошибка установки. Проверьте интернет и права на папку.
pause
exit /b 1
