#!/usr/bin/env bash
# Установка локального синтезатора Piper на Orange Pi (Armbian, ARM64).
#
# Пакет переносит на плату ровно тот же сервер, что работает на компьютере:
# тот же tts_server.py, тот же голос, тот же порт 8088 и то же mDNS-объявление
# _weathertts._tcp. Прошивка ESP32 и вариант для ПК не меняются — плата сама
# найдёт синтезатор в сети.
#
# Запуск из папки с файлами пакета:
#   chmod +x install.sh
#   sudo ./install.sh
#
# Результат:
#   /opt/weather-tts          — программа, окружение, голос
#   сервис systemd weather-tts — автозапуск и перезапуск при сбое
#   порт 8088                 — HTTP для ESP32

set -euo pipefail

APP_DIR="/opt/weather-tts"
SERVICE="weather-tts"
RUN_USER="${SUDO_USER:-$USER}"
MODEL_NAME="ru_RU-irina-medium"
PORT="8088"
VOICE_URL="https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/irina/medium"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Запустите через sudo: sudo ./install.sh" >&2
  exit 1
fi

ARCH="$(uname -m)"
echo "== Архитектура: $ARCH, пользователь: $RUN_USER"
if [[ "$ARCH" != "aarch64" ]]; then
  echo "Внимание: готовые колёса piper-tts есть только для 64-бит (aarch64)."
  echo "На 32-битном Armbian установка может не пройти — используйте образ arm64." >&2
fi

PYVER="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "нет")"
echo "== Python в системе: $PYVER (нужен 3.11–3.13)"
if [[ "$PYVER" == "3.14" ]]; then
  echo "Внимание: для Python 3.14 колёс onnxruntime под ARM64 ещё нет." >&2
fi

echo "== Установка пакетов"
apt-get update
apt-get install -y python3 python3-venv python3-pip curl ca-certificates

echo "== Каталог $APP_DIR"
mkdir -p "$APP_DIR/models"
cp "$SRC_DIR/tts_server.py" "$APP_DIR/tts_server.py"
cp "$SRC_DIR/requirements.txt" "$APP_DIR/requirements.txt"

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

echo "== Права"
chown -R "$RUN_USER":"$RUN_USER" "$APP_DIR"

echo "== Сервис systemd"
cat > "/etc/systemd/system/$SERVICE.service" <<UNIT
[Unit]
Description=Piper TTS server for ESP32 weather voice
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$APP_DIR
ExecStart=$APP_DIR/.venv/bin/python -u $APP_DIR/tts_server.py --model $APP_DIR/models/$MODEL_NAME.onnx --port $PORT
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now "$SERVICE"

# Брандмауэр есть не на всех образах Armbian: если ufw активен — открываем порт.
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow "$PORT/tcp" >/dev/null || true
  echo "== ufw: порт $PORT открыт"
fi

sleep 4
echo "== Состояние сервиса"
systemctl --no-pager --lines=8 status "$SERVICE" || true

IP="$(hostname -I | awk '{print $1}')"
cat <<INFO

Готово. Синтезатор работает на этой плате.

  Проверка:      http://$IP:$PORT/       (кнопка «Синтезировать WAV»)
  Health:        curl http://127.0.0.1:$PORT/health   -> ok
  mDNS-имя:      _weathertts._tcp  (ESP32 находит сам, настраивать адрес не нужно)
  Логи:          journalctl -u $SERVICE -f
  Перезапуск:    sudo systemctl restart $SERVICE

Если сервер Piper ещё запущен на компьютере в той же сети — остановите его
(tts-server\\start-tts.cmd), иначе ESP32 может выбрать любой из двух.
INFO
