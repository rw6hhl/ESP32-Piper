#!/usr/bin/env bash
# Установка голосового информатора погоды на Orange Pi (Armbian, ARM64).
# Звук выводится через USB-звуковую карту CM108 (ALSA), выбор устройства —
# автоматический (CM108 находится по имени в `aplay -l`), при желании
# меняется в веб-интерфейсе.
#
# Запуск из папки пакета:
#   cd linux
#   chmod +x install.sh start.sh
#   sudo ./install.sh
#
# Результат:
#   /opt/weather-voice          — программа, окружение, голос
#   служба systemd weather-voice — автозапуск
#   веб-интерфейс на порту 8080

set -euo pipefail

APP_DIR="/opt/weather-voice"
SERVICE="weather-voice"
RUN_USER="${SUDO_USER:-$USER}"
MODEL_NAME="ru_RU-irina-medium"
PORT="8080"
VOICE_URL="https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/irina/medium"
SHERPA_URL="https://huggingface.co/alphacep/vosk-model-small-ru/resolve/main"
PKG_DIR="$(cd "$(dirname "$0")/.." && pwd)"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Запустите через sudo: sudo ./install.sh" >&2
  exit 1
fi

ARCH="$(uname -m)"
echo "== Архитектура: $ARCH, пользователь: $RUN_USER"
if [[ "$ARCH" != "aarch64" ]]; then
  echo "Внимание: готовые колёса piper-tts есть только для 64-бит (aarch64)." >&2
fi

echo "== Установка пакетов"
apt-get update
apt-get install -y python3 python3-venv python3-pip alsa-utils libportaudio2 curl ca-certificates

echo "== Каталог $APP_DIR"
mkdir -p "$APP_DIR/models"
cp "$PKG_DIR/weather_voice.py" "$APP_DIR/weather_voice.py"
cp "$PKG_DIR/requirements.txt" "$APP_DIR/requirements.txt"

echo "== Виртуальное окружение"
if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
  python3 -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/pip" install --upgrade pip
"$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"

if [[ ! -f "$APP_DIR/models/$MODEL_NAME.onnx" ]]; then
  echo "== Загрузка голоса $MODEL_NAME (60 МБ)"
  curl -L --fail -o "$APP_DIR/models/$MODEL_NAME.onnx" "$VOICE_URL/$MODEL_NAME.onnx"
  curl -L --fail -o "$APP_DIR/models/$MODEL_NAME.onnx.json" "$VOICE_URL/$MODEL_NAME.onnx.json"
fi

if [[ ! -f "$APP_DIR/models/sherpa-ru/encoder.int8.onnx" ]]; then
  echo "== Загрузка модели распознавания речи (27 МБ)"
  mkdir -p "$APP_DIR/models/sherpa-ru"
  curl -L --fail -o "$APP_DIR/models/sherpa-ru/encoder.int8.onnx" "$SHERPA_URL/am/encoder.int8.onnx"
  curl -L --fail -o "$APP_DIR/models/sherpa-ru/decoder.onnx" "$SHERPA_URL/am/decoder.onnx"
  curl -L --fail -o "$APP_DIR/models/sherpa-ru/joiner.onnx" "$SHERPA_URL/am/joiner.onnx"
  curl -L --fail -o "$APP_DIR/models/sherpa-ru/tokens.txt" "$SHERPA_URL/lang/tokens.txt"
fi

echo "== Права и группа audio"
chown -R "$RUN_USER":"$RUN_USER" "$APP_DIR"
usermod -aG audio "$RUN_USER" || true

echo "== Служба systemd"
cat > "/etc/systemd/system/$SERVICE.service" <<UNIT
[Unit]
Description=Weather voice informer (Piper, local playback)
After=network-online.target sound.target
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
SupplementaryGroups=audio
WorkingDirectory=$APP_DIR
ExecStart=$APP_DIR/.venv/bin/python -u $APP_DIR/weather_voice.py --model $APP_DIR/models/$MODEL_NAME.onnx --port $PORT --device auto
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now "$SERVICE"

if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow "$PORT/tcp" >/dev/null || true
  echo "== ufw: порт $PORT открыт"
fi

sleep 4
echo "== Состояние службы"
systemctl --no-pager --lines=8 status "$SERVICE" || true

echo "== Звуковые устройства (aplay -l)"
aplay -l 2>/dev/null || true

IP="$(hostname -I | awk '{print $1}')"
cat <<INFO

Готово.

  Веб-интерфейс:  http://$IP:$PORT
  Логи:           journalctl -u $SERVICE -f
  Перезапуск:     sudo systemctl restart $SERVICE

Звук: USB-карта CM108 определяется автоматически (в списке устройств
интерфейса будет пункт «Авто: USB CM108, иначе default»). Если CM108
подключена, но звук идёт не туда — выберите её в поле «Устройство вывода»
или проверьте `aplay -l` и mixer: `alsamixer -c <номер карты>`.
INFO
