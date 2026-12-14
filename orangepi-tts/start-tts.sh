#!/usr/bin/env bash
# Ручной запуск синтезатора (для проверки без systemd).
# Использует окружение и голос, установленные через install.sh.
#   ./start-tts.sh            — порт 8088
#   ./start-tts.sh 9000       — другой порт

set -euo pipefail

APP_DIR="/opt/weather-tts"
PORT="${1:-8088}"
MODEL="$APP_DIR/models/ru_RU-irina-medium.onnx"

if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
  echo "Синтезатор не установлен. Сначала: sudo ./install.sh" >&2
  exit 1
fi

if systemctl is-active --quiet weather-tts 2>/dev/null; then
  echo "Сервис weather-tts уже запущен. Остановите его: sudo systemctl stop weather-tts" >&2
  exit 1
fi

echo "Запуск Piper TTS на порту $PORT (Ctrl+C — остановка)"
exec "$APP_DIR/.venv/bin/python" -u "$APP_DIR/tts_server.py" --model "$MODEL" --port "$PORT"
