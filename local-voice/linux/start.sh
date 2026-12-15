#!/usr/bin/env bash
# Ручной запуск без службы systemd (для проверки).
#   ./start.sh            — порт 8080, устройство auto (CM108)
#   ./start.sh 9000       — другой порт
#   ./start.sh 8080 plughw:1,0 — явное устройство ALSA

set -euo pipefail

APP_DIR="/opt/weather-voice"
PORT="${1:-8080}"
DEVICE="${2:-auto}"
MODEL="$APP_DIR/models/ru_RU-irina-medium.onnx"

if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
  echo "Программа не установлена. Сначала: sudo ./install.sh" >&2
  exit 1
fi

if systemctl is-active --quiet weather-voice 2>/dev/null; then
  echo "Служба weather-voice уже запущена. Остановите: sudo systemctl stop weather-voice" >&2
  exit 1
fi

echo "Запуск: http://0.0.0.0:$PORT, устройство вывода: $DEVICE (Ctrl+C — остановка)"
exec "$APP_DIR/.venv/bin/python" -u "$APP_DIR/weather_voice.py" \
  --model "$MODEL" --port "$PORT" --device "$DEVICE"
