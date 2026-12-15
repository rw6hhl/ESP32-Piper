@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo === Установка голосового информатора погоды (Windows 10/11) ===
echo.

where python >nul 2>&1
if errorlevel 1 (
  echo Не найден python. Установите Python 3.10+ с python.org,
  echo отметив "Add Python to PATH", и повторите.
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

if not exist models mkdir models

if not exist "models\ru_RU-irina-medium.onnx" (
  echo Загрузка русского голоса irina, 60 МБ ...
  curl -L --fail -o "models\ru_RU-irina-medium.onnx" ^
    https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx || goto :err
  curl -L --fail -o "models\ru_RU-irina-medium.onnx.json" ^
    https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx.json || goto :err
)

if not exist "models\sherpa-ru" mkdir "models\sherpa-ru"

if not exist "models\sherpa-ru\encoder.int8.onnx" (
  echo Загрузка модели распознавания речи, 27 МБ ...
  curl -L --fail -o "models\sherpa-ru\encoder.int8.onnx" ^
    https://huggingface.co/alphacep/vosk-model-small-ru/resolve/main/am/encoder.int8.onnx || goto :err
  curl -L --fail -o "models\sherpa-ru\decoder.onnx" ^
    https://huggingface.co/alphacep/vosk-model-small-ru/resolve/main/am/decoder.onnx || goto :err
  curl -L --fail -o "models\sherpa-ru\joiner.onnx" ^
    https://huggingface.co/alphacep/vosk-model-small-ru/resolve/main/am/joiner.onnx || goto :err
  curl -L --fail -o "models\sherpa-ru\tokens.txt" ^
    https://huggingface.co/alphacep/vosk-model-small-ru/resolve/main/lang/tokens.txt || goto :err
)

echo.
echo Готово. Звук выводится на встроенную звуковую карту Windows.
echo Запуск: windows\start.cmd  затем откройте http://127.0.0.1:8080
pause
exit /b 0

:err
echo.
echo Ошибка установки. Проверьте интернет и права на папку.
pause
exit /b 1
