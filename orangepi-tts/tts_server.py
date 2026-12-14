"""Локальный HTTP-синтезатор речи на Piper для ESP32.

ESP32 запрашивает GET /tts?text=<фраза> и получает WAV (22050 Гц, моно, 16 бит),
который сразу проигрывает через MAX98357A. Модель загружается один раз и
остаётся в памяти, поэтому повторный синтез занимает доли секунды.

Запуск:
    .venv\\Scripts\\python.exe tts_server.py --model voices\\ru_RU-irina-medium.onnx --port 8088

Проверка:
    http://<IP компьютера>:8088/            — страница-проверка
    http://<IP компьютера>:8088/tts?text=Привет — WAV
"""

import argparse
import hashlib
import io
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import imageio_ffmpeg
from piper import PiperVoice
from piper.voice import SynthesisConfig

try:
    from zeroconf import ServiceInfo, Zeroconf
except ImportError:            # без zeroconf сервер работает, но не виден в сети
    ServiceInfo = None

LOG = logging.getLogger("tts")

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


def local_ip() -> str:
    """Адрес компьютера в текущей сети (меняется при переходе между сетями)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))     # пакет не отправляется, нужен только маршрут
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class MdnsAdvertiser(threading.Thread):
    """Объявляет сервис _weathertts._tcp.local и следит за сменой сети.

    ESP32 ищет синтезатор по этому имени через mDNS и сам узнаёт IP и порт.
    При переходе компьютера в другую сеть адрес объявления обновляется.
    """

    SERVICE = "_weathertts._tcp.local."
    NAME = "WeatherVoice Piper._weathertts._tcp.local."

    def __init__(self, port: int):
        super().__init__(daemon=True)
        self.port = port
        self.ip = None
        self.info = None
        self.zc = None

    def run(self):
        if ServiceInfo is None:
            LOG.warning("zeroconf не установлен: автопоиск синтезатора недоступен")
            return
        self.zc = Zeroconf()
        while True:
            try:
                ip = local_ip()
                if ip != self.ip and ip != "127.0.0.1":
                    if self.info is not None:
                        self.zc.unregister_service(self.info)
                    self.info = ServiceInfo(
                        self.SERVICE, self.NAME,
                        addresses=[socket.inet_aton(ip)],
                        port=self.port,
                        properties={"app": "weather-voice", "version": "2.0"},
                        server="weathervoice.local.",
                    )
                    self.zc.register_service(self.info)
                    self.ip = ip
                    LOG.info("mDNS: _weathertts._tcp -> %s:%d", ip, self.port)
            except Exception:
                LOG.exception("mDNS: ошибка публикации")
            time.sleep(10)

# Готовые фразы. WAV нужен странице проверки, MP3 — устройству: 32 кбит/с
# даёт ~4 КБ на секунду речи, поэтому ESP32 скачивает файл целиком в память
# и играет без сетевых пауз (при слабом Wi-Fi поток «рвётся» на 5-8 секунд).
CACHE = {}
MP3_CACHE = {}
CACHE_MAX = 128
CACHE_LOCK = threading.Lock()

VOICE = None
MODEL_NAME = ""
VOICE_LOCK = threading.Lock()
SYN_CFG = SynthesisConfig(length_scale=1.0, sentence_silence=0.15)


def synthesize(text: str) -> bytes:
    """Возвращает WAV в памяти для указанной фразы."""
    key = hashlib.sha1(text.encode("utf-8")).hexdigest()

    with CACHE_LOCK:
        if key in CACHE:
            LOG.info("кэш: %s", text[:40])
            return CACHE[key]

    buf = io.BytesIO()
    with VOICE_LOCK:
        with wave.open(buf, "wb") as wav:
            VOICE.synthesize_wav(text, wav, syn_config=SYN_CFG)
    data = buf.getvalue()

    with CACHE_LOCK:
        if len(CACHE) >= CACHE_MAX:
            CACHE.pop(next(iter(CACHE)))
        CACHE[key] = data
    return data


def synthesize_mp3(text: str) -> bytes:
    """WAV -> MP3 32 кбит/с, 16 кГц, с нормализацией громкости.

    Низкий битрейт нужен, чтобы файл целиком помещался в память ESP32:
    на 15 секунд речи получается около 60 КБ вместо 660 КБ у WAV.
    """
    key = hashlib.sha1(text.encode("utf-8")).hexdigest()
    with CACHE_LOCK:
        if key in MP3_CACHE:
            return MP3_CACHE[key]

    wav = synthesize(text)
    cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error",
        "-f", "wav", "-i", "pipe:0",
        "-ac", "1", "-ar", "16000",
        "-codec:a", "libmp3lame", "-b:a", "32k",
        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
        "-f", "mp3", "pipe:1",
    ]
    res = subprocess.run(cmd, input=wav, capture_output=True)
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError("ffmpeg: " + res.stderr.decode("utf-8", "replace")[:300])

    data = res.stdout
    with CACHE_LOCK:
        if len(MP3_CACHE) >= CACHE_MAX:
            MP3_CACHE.pop(next(iter(MP3_CACHE)))
        MP3_CACHE[key] = data
    return data


class Handler(BaseHTTPRequestHandler):
    server_version = "PiperTTS/1.0"

    def log_message(self, fmt, *args):
        LOG.info("%s - %s", self.address_string(), fmt % args)

    def _send(self, code: int, ctype: str, body: bytes):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query, encoding="utf-8", errors="replace")

        if u.path in ("/", "/index.html"):
            page = (
                "<!DOCTYPE html><html lang='ru'><meta charset='utf-8'>"
                "<title>Piper TTS</title>"
                "<body style='font:16px system-ui;background:#0d1117;color:#e6edf3;padding:24px'>"
                "<h2>Локальный синтез Piper</h2>"
                "<p>Модель: <b>" + MODEL_NAME + "</b></p>"
                "<form action='/tts' method='get'>"
                "<input name='text' size='60' value='Проверка звука. Один, два, три.'> "
                "<button>Синтезировать WAV</button></form>"
                "<p>Для ESP32: <code>http://&lt;IP&gt;:" + str(self.server.server_port) +
                "/tts.mp3?text=...</code> (32 кбит/с, 16 кГц)</p></body></html>"
            ).encode("utf-8")
            self._send(200, "text/html; charset=utf-8", page)
            return

        if u.path == "/health":
            self._send(200, "text/plain; charset=utf-8", b"ok")
            return

        if u.path == "/warm":
            # Прогрев кэша: синтез без передачи аудио. ESP32 вызывает этот
            # адрес заранее, чтобы следующий запрос /tts отдался мгновенно
            # (у HTTP-клиента на устройстве короткий таймаут).
            text = (qs.get("text", [""])[0] or "").strip()
            if not text:
                self._send(400, "text/plain; charset=utf-8",
                           "нет параметра text".encode("utf-8"))
                return
            if len(text) > 600:
                text = text[:600]
            t0 = time.time()
            try:
                synthesize_mp3(text)
            except Exception as exc:
                LOG.exception("ошибка прогрева")
                self._send(500, "text/plain; charset=utf-8",
                           ("ошибка синтеза: %s" % exc).encode("utf-8"))
                return
            LOG.info("прогрев %.2f с: %s", time.time() - t0, text[:60])
            self._send(200, "text/plain; charset=utf-8", b"ok")
            return

        if u.path in ("/tts.mp3", "/mp3"):
            text = (qs.get("text", [""])[0] or "").strip()
            if not text:
                self._send(400, "text/plain; charset=utf-8",
                           "нет параметра text".encode("utf-8"))
                return
            if len(text) > 600:
                text = text[:600]
            t0 = time.time()
            try:
                data = synthesize_mp3(text)
            except Exception as exc:
                LOG.exception("ошибка синтеза MP3")
                self._send(500, "text/plain; charset=utf-8",
                           ("ошибка синтеза: %s" % exc).encode("utf-8"))
                return
            LOG.info("mp3 %.2f с, %d байт: %s", time.time() - t0, len(data), text[:60])
            self._send(200, "audio/mpeg", data)
            return

        if u.path == "/tts":
            text = (qs.get("text", [""])[0] or "").strip()
            if not text:
                self._send(400, "text/plain; charset=utf-8",
                           "нет параметра text".encode("utf-8"))
                return
            if len(text) > 600:
                text = text[:600]

            t0 = time.time()
            try:
                data = synthesize(text)
            except Exception as exc:  # синтез не должен ронять сервер
                LOG.exception("ошибка синтеза")
                self._send(500, "text/plain; charset=utf-8",
                           ("ошибка синтеза: %s" % exc).encode("utf-8"))
                return

            LOG.info("синтез %.2f с, %d байт: %s", time.time() - t0, len(data), text[:60])
            self._send(200, "audio/wav", data)
            return

        self._send(404, "text/plain; charset=utf-8", "не найдено".encode("utf-8"))


def main():
    ap = argparse.ArgumentParser(description="Локальный TTS-сервер Piper для ESP32")
    ap.add_argument("--model", default=os.path.join("voices", "ru_RU-irina-medium.onnx"))
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8088)
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S")

    global VOICE, MODEL_NAME
    model_path = os.path.abspath(args.model)
    if not os.path.isfile(model_path):
        LOG.error("Модель не найдена: %s", model_path)
        sys.exit(1)

    MODEL_NAME = os.path.basename(model_path)

    LOG.info("Загрузка модели %s", model_path)
    t0 = time.time()
    VOICE = PiperVoice.load(model_path)
    LOG.info("Модель загружена за %.1f с", time.time() - t0)

    # Показываем адреса, по которым сервер доступен из локальной сети.
    try:
        host_name = socket.gethostname()
        ips = {ai[4][0] for ai in socket.getaddrinfo(host_name, None, socket.AF_INET)}
    except OSError:
        ips = set()
    ips.discard("127.0.0.1")

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    LOG.info("Сервер запущен на порту %d", args.port)
    for ip in sorted(ips):
        LOG.info("  http://%s:%d/tts?text=Привет", ip, args.port)

    if ServiceInfo is not None:
        MdnsAdvertiser(args.port).start()
    else:
        LOG.warning("zeroconf не установлен: ESP32 не найдёт сервер автоматически")

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        LOG.info("Остановка")


if __name__ == "__main__":
    main()
