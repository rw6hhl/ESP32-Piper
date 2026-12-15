#!/usr/bin/env python3
"""Голосовой информатор погоды без ESP32.

Всё работает на одной машине: open-meteo -> текст -> Piper -> WAV -> звук.
Голосовой запрос: «скажи погоду» -> «В каком городе?» -> город ->
«Готовлю сводку погоды» -> прогноз (офлайн-распознавание sherpa-onnx).
Вывод звука на саму машину:
  Windows 10/11        — встроенная звуковая карта (winsound, без внешних программ);
  Linux (Orange Pi)    — aplay по ALSA, по умолчанию USB-карта CM108 (авто-выбор).

Веб-интерфейс: http://<IP машины>:8080
"""

import argparse
import difflib
import io
import json
import os
import queue
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

import numpy as np
from piper import PiperVoice
from piper.voice import SynthesisConfig

try:
    import sounddevice as sd
except Exception:
    sd = None
try:
    import sherpa_onnx
except Exception:
    sherpa_onnx = None

if sys.platform == "win32":
    import winsound

VERSION = "3.1.0"
APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.expanduser("~/.config/weather-voice/config.json")

# ============================================================================
# ГОРОДА
# spoken — форма с предлогом, чтобы фраза звучала естественно.
# ============================================================================

CITIES = [
    {"name": "Минеральные Воды", "spoken": "в Минеральных Водах",  "lat": 44.2103, "lon": 43.1353},
    {"name": "Пятигорск",        "spoken": "в Пятигорске",         "lat": 44.0486, "lon": 43.0594},
    {"name": "Кисловодск",       "spoken": "в Кисловодске",        "lat": 43.9052, "lon": 42.7168},
    {"name": "Ставрополь",       "spoken": "в Ставрополе",         "lat": 45.0428, "lon": 41.9734},
    {"name": "Краснодар",        "spoken": "в Краснодаре",         "lat": 45.0355, "lon": 38.9753},
    {"name": "Сочи",             "spoken": "в Сочи",               "lat": 43.5855, "lon": 39.7231},
    {"name": "Ростов-на-Дону",   "spoken": "в Ростове-на-Дону",    "lat": 47.2357, "lon": 39.7015},
    {"name": "Владикавказ",      "spoken": "во Владикавказе",      "lat": 43.0367, "lon": 44.6678},
    {"name": "Нальчик",          "spoken": "в Нальчике",           "lat": 43.4981, "lon": 43.6178},
    {"name": "Махачкала",        "spoken": "в Махачкале",          "lat": 42.9849, "lon": 47.5047},
    {"name": "Москва",           "spoken": "в Москве",             "lat": 55.7558, "lon": 37.6173},
    {"name": "Санкт-Петербург",  "spoken": "в Санкт-Петербурге",   "lat": 59.9343, "lon": 30.3351},
    {"name": "Казань",           "spoken": "в Казани",             "lat": 55.7963, "lon": 49.1088},
    {"name": "Самара",           "spoken": "в Самаре",             "lat": 53.1959, "lon": 50.1002},
    {"name": "Екатеринбург",     "spoken": "в Екатеринбурге",      "lat": 56.8389, "lon": 60.6057},
    {"name": "Новосибирск",      "spoken": "в Новосибирске",       "lat": 55.0084, "lon": 82.9357},
]

# ============================================================================
# РУССКИЕ ЧИСЛИТЕЛЬНЫЕ
# ============================================================================

UNITS = ["ноль", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
TEENS = ["десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать",
         "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать"]
TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят",
        "шестьдесят", "семьдесят", "восемьдесят", "девяносто"]
HUNDREDS = ["", "сто", "двести", "триста", "четыреста", "пятьсот",
            "шестьсот", "семьсот", "восемьсот", "девятьсот"]

GEN_UNITS = ["нуля", "одного", "двух", "трёх", "четырёх", "пяти",
             "шести", "семи", "восьми", "девяти"]
GEN_TEENS = ["десяти", "одиннадцати", "двенадцати", "тринадцати", "четырнадцати",
             "пятнадцати", "шестнадцати", "семнадцати", "восемнадцати", "девятнадцати"]
GEN_TENS = ["", "", "двадцати", "тридцати", "сорока", "пятидесяти",
            "шестидесяти", "семидесяти", "восьмидесяти", "девяноста"]


def num_word(n: int) -> str:
    """Число словами: 765 -> «семьсот шестьдесят пять»."""
    n = abs(int(n))
    if n > 999:
        n = 999
    if n < 10:
        return UNITS[n]
    if n < 20:
        return TEENS[n - 10]
    if n >= 100:
        h, r = divmod(n, 100)
        s = HUNDREDS[h]
        if r == 0:
            return s
        if r < 10:
            return s + " " + UNITS[r]
        if r < 20:
            return s + " " + TEENS[r - 10]
        t, u = divmod(r, 10)
        return s + " " + TENS[t] + ("" if u == 0 else " " + UNITS[u])
    t, u = divmod(n, 10)
    return TENS[t] if u == 0 else TENS[t] + " " + UNITS[u]


def gen_num(n: int) -> str:
    """Родительный падеж: «трёх», «пяти», «сорока»."""
    n = abs(int(n))
    if n > 99:
        n = 99
    if n < 10:
        return GEN_UNITS[n]
    if n < 20:
        return GEN_TEENS[n - 10]
    t, u = divmod(n, 10)
    return GEN_TENS[t] if u == 0 else GEN_TENS[t] + " " + GEN_UNITS[u]


def plural(n: int, one: str, few: str, many: str) -> str:
    a, b = abs(int(n)) % 100, abs(int(n)) % 10
    if 10 < a < 20:
        return many
    if b == 1:
        return one
    if 2 <= b <= 4:
        return few
    return many


def temp_phrase(v: float) -> str:
    r = int(round(v))
    a = abs(r)
    return ("минус " if r < 0 else "") + num_word(a) + " " + plural(a, "градус", "градуса", "градусов")


def temp_range(v: float) -> str:
    r = int(round(v))
    if r == 0:
        return "нуля"
    return ("минус " if r < 0 else "плюс ") + gen_num(abs(r))


WEATHER_RU = {
    0: "ясно", 1: "преимущественно ясно", 2: "переменная облачность", 3: "пасмурно",
    45: "туман", 48: "туман", 51: "слабая морось", 53: "морось", 55: "сильная морось",
    56: "ледяная морось", 57: "ледяная морось", 61: "небольшой дождь", 63: "дождь",
    65: "сильный дождь", 66: "ледяной дождь", 67: "ледяной дождь", 71: "небольшой снег",
    73: "снег", 75: "сильный снег", 77: "снежная крупа", 80: "небольшой ливень",
    81: "ливень", 82: "сильный ливень", 85: "снегопад", 86: "снегопад",
    95: "гроза", 96: "гроза с градом", 99: "гроза с градом",
}

WIND_DIRS = ["северный", "северо-восточный", "восточный", "юго-восточный",
             "южный", "юго-западный", "западный", "северо-западный"]


def wind_dir(deg: float) -> str:
    return WIND_DIRS[int((deg + 22) % 360 // 45)]


# ============================================================================
# СОСТОЯНИЕ
# ============================================================================

class State:
    def __init__(self):
        self.lock = threading.RLock()
        self.city = 0
        self.volume = 80
        self.interval = 0          # минуты, 0 = выключено
        self.device = "auto"       # auto (CM108 на Linux), default или plughw:N,M
        self.weather = None
        self.status = "Запуск…"
        self.said = ""
        self.speaking = False
        self.last_spoken = 0.0
        self.voice_on = True       # голосовой запрос погоды (микрофон)
        self.mic = "default"       # устройство ввода: default или индекс
        self.voice_phase = "выкл"  # слушаю / жду город / выкл
        self.voice_heard = ""      # последняя распознанная фраза


def local_ip() -> str:
    """Адрес платы в локальной сети (для подписи в интерфейсе)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


S = State()
VOICE = None
VOICE_LOCK = threading.Lock()
SYN_CFG = SynthesisConfig(length_scale=1.0, sentence_silence=0.15)
AUDIO_Q = queue.Queue()
PLAYER = {"proc": None}
VOICEC = {"ready": False, "error": ""}
RECOG = None


def set_status(text: str):
    with S.lock:
        S.status = text


# ============================================================================
# НАСТРОЙКИ
# ============================================================================

def load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return
    with S.lock:
        S.city = int(cfg.get("city", 0)) % len(CITIES)
        S.volume = max(0, min(100, int(cfg.get("volume", 80))))
        S.interval = max(0, int(cfg.get("interval", 0)))
        S.device = str(cfg.get("device", "default")) or "default"
        S.voice_on = bool(cfg.get("voice", True))
        S.mic = str(cfg.get("mic", "default")) or "default"


def save_config():
    with S.lock:
        cfg = {"city": S.city, "volume": S.volume,
               "interval": S.interval, "device": S.device,
               "voice": bool(S.voice_on), "mic": S.mic}
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


# ============================================================================
# ПОГОДА
# ============================================================================

def fetch_weather():
    with S.lock:
        city = CITIES[S.city]

    url = (
        "https://api.open-meteo.com/v1/forecast?latitude=%.4f&longitude=%.4f"
        "&current=temperature_2m,apparent_temperature,relative_humidity_2m,"
        "weather_code,wind_speed_10m,wind_direction_10m,pressure_msl"
        "&daily=temperature_2m_max,temperature_2m_min"
        "&timezone=Europe%%2FMoscow&wind_speed_unit=ms&forecast_days=1"
        % (city["lat"], city["lon"])
    )

    set_status("Запрос погоды…")
    req = Request(url, headers={"User-Agent": "WeatherVoice/2.0"})
    with urlopen(req, timeout=20) as resp:
        data = json.load(resp)

    cur = data["current"]
    daily = data["daily"]
    w = {
        "valid": True,
        "city": S.city,
        "temp": float(cur["temperature_2m"]),
        "feels": float(cur["apparent_temperature"]),
        "hum": int(cur["relative_humidity_2m"]),
        "code": int(cur["weather_code"]),
        "wind": int(round(float(cur["wind_speed_10m"]))),
        "wdir": float(cur["wind_direction_10m"]),
        "press": int(round(float(cur["pressure_msl"]) * 0.750062)),
        "tmin": float(daily["temperature_2m_min"][0]),
        "tmax": float(daily["temperature_2m_max"][0]),
        "at": time.time(),
    }
    with S.lock:
        S.weather = w
    set_status("Погода получена")
    print("Погода: %s %.1f C, %s, %d м/с, %d%%, %d мм" % (
        city["name"], w["temp"], WEATHER_RU.get(w["code"], "без осадков"),
        w["wind"], w["hum"], w["press"]), flush=True)
    return w


def build_text(w: dict) -> str:
    tmax = int(round(w["tmax"]))
    parts = [
        "Погода " + CITIES[w["city"]]["spoken"] + ".",
        "Сейчас " + temp_phrase(w["temp"]) + ", " + WEATHER_RU.get(w["code"], "без осадков") + ".",
        "Ощущается как " + temp_phrase(w["feels"]) + ".",
        "Ветер " + wind_dir(w["wdir"]) + ", " + num_word(w["wind"]) + " " +
        plural(w["wind"], "метр", "метра", "метров") + " в секунду.",
        "Влажность " + num_word(w["hum"]) + " " + plural(w["hum"], "процент", "процента", "процентов") + ".",
        "Давление " + num_word(w["press"]) + " " +
        plural(w["press"], "миллиметр", "миллиметра", "миллиметров") + " ртутного столба.",
        "Днём от " + temp_range(w["tmin"]) + " до " + temp_range(w["tmax"]) + " " +
        plural(abs(tmax), "градуса", "градусов", "градусов") + ".",
    ]
    return " ".join(parts)


# ============================================================================
# СИНТЕЗ И ВОСПРОИЗВЕДЕНИЕ
# ============================================================================

def synthesize(text: str) -> bytes:
    buf = io.BytesIO()
    with VOICE_LOCK:
        with wave.open(buf, "wb") as w:
            VOICE.synthesize_wav(text, w, syn_config=SYN_CFG)
    return buf.getvalue()


def apply_gain(wav_bytes: bytes, gain: float) -> bytes:
    if gain >= 0.999:
        return wav_bytes
    with wave.open(io.BytesIO(wav_bytes), "rb") as src:
        params = src.getparams()
        frames = src.readframes(src.getnframes())
    a = np.frombuffer(frames, dtype=np.int16).astype(np.float32) * gain
    np.clip(a, -32768, 32767, out=a)
    out = io.BytesIO()
    with wave.open(out, "wb") as dst:
        dst.setparams(params)
        dst.writeframes(a.astype(np.int16).tobytes())
    return out.getvalue()


def wav_duration(data: bytes) -> float:
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.getnframes() / float(w.getframerate())


DEV_CACHE = {"at": 0.0, "list": []}


def list_audio_devices():
    """Устройства вывода звука этой машины.

    Windows — только встроенный звук (winsound играет на устройстве по умолчанию).
    Linux   — список из `aplay -l`: каждый пункт даёт идентификатор plughw:N,M,
              который можно передать в aplay -D.
    """
    if sys.platform == "win32":
        return [{"id": "default", "name": "Встроенный звук Windows"}]
    out = []
    try:
        r = subprocess.run(["aplay", "-l"], capture_output=True, text=True, timeout=5)
        for line in r.stdout.splitlines():
            m = re.match(r"card (\d+): \S+ \[([^\]]+)\], device (\d+): ([^\[]+)\[([^\]]*)\]", line)
            if m:
                card, cardname, dev, devname = m.group(1), m.group(2), m.group(3), m.group(4).strip()
                ident = "plughw:%s,%s" % (card, dev)
                out.append({"id": ident, "name": "%s — %s (%s)" % (cardname, devname, ident)})
    except Exception:
        pass
    return out


def get_devices(force: bool = False):
    """Список устройств с кэшем на 30 секунд: aplay -l не дёргается на каждый опрос."""
    now = time.time()
    if force or now - DEV_CACHE["at"] > 30 or not DEV_CACHE["list"]:
        DEV_CACHE["list"] = list_audio_devices()
        DEV_CACHE["at"] = now
    return DEV_CACHE["list"]


def resolve_device() -> str:
    """Какому устройству реально отдавать звук.

    Linux: 'auto' — USB-карта CM108 / C-Media / USB PnP Sound, если она есть,
    иначе ALSA-устройство 'default'. Windows: всегда 'default' (встроенный звук).
    """
    if sys.platform == "win32":
        return "default"
    with S.lock:
        dev = S.device
    if dev and dev not in ("auto", "default"):
        return dev
    if dev in ("auto", "", None):
        for d in get_devices():
            n = d["name"].lower()
            if ("cm108" in n or "c-media" in n or "pnp sound" in n
                    or "usb pnp" in n or "usb audio" in n):
                return d["id"]
    return "default"


def stop_playback():
    """Немедленно остановить воспроизведение (кнопка «Стоп»)."""
    PLAYER["stop"] = True
    if sys.platform == "win32":
        try:
            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass
        return
    proc = PLAYER.get("proc")
    if proc and proc.poll() is None:
        proc.terminate()


def play_wav(data: bytes, no_play: bool = False) -> bool:
    """Выводит WAV на звуковое устройство этой машины."""
    dur = wav_duration(data)
    if PLAYER.get("stop"):
        return True                 # «Стоп» нажали во время синтеза — не играем

    if no_play:
        time.sleep(min(dur, 3.0))
        return False

    if sys.platform == "win32":
        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        tmp.write(data)
        tmp.close()
        try:
            winsound.PlaySound(tmp.name,
                               winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            t0 = time.time()
            while time.time() - t0 < dur + 0.6:
                if PLAYER["stop"]:
                    break
                time.sleep(0.05)
            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception as exc:
            print("winsound: %s" % exc, file=sys.stderr)
            set_status("Ошибка звука")
            return False
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass
        return not PLAYER["stop"]

    device = resolve_device()
    try:
        proc = subprocess.Popen(["aplay", "-q", "-D", device, "-"],
                                stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE)
    except FileNotFoundError:
        set_status("aplay не установлен")
        print("Ошибка: нет aplay (установите alsa-utils)", file=sys.stderr)
        return False

    PLAYER["proc"] = proc
    try:
        _, err = proc.communicate(data, timeout=600)
    except subprocess.TimeoutExpired:
        proc.kill()
        return False
    finally:
        PLAYER["proc"] = None

    if proc.returncode != 0:
        msg = (err or b"").decode("utf-8", "replace").strip()
        print("aplay (%s): %s" % (device, msg), file=sys.stderr)
        set_status("Ошибка звука (%s)" % device)
        return False
    return True


def speak(text: str, no_play: bool) -> bool:
    PLAYER["stop"] = False          # сбрасываем «Стоп» в начале новой фразы
    set_status("Синтез речи…")
    t0 = time.time()
    try:
        wav = synthesize(text)
    except Exception as exc:                     # синтез не должен ронять сервис
        print("Ошибка синтеза: %s" % exc, file=sys.stderr)
        set_status("Ошибка синтеза")
        return False

    with S.lock:
        gain = S.volume / 100.0
    wav = apply_gain(wav, gain)

    dur = wav_duration(wav)
    print("Синтез %.2f с, звук %.1f с, усиление %.2f: %s" % (
        time.time() - t0, dur, gain, text[:60]), flush=True)

    set_status("Озвучка…")
    ok = play_wav(wav, no_play)
    return ok


def announce(no_play: bool = False, force: bool = False):
    """Озвучивает погоду текущего города. Повторные вызовы игнорируются."""
    with S.lock:
        if S.speaking:
            return False
        S.speaking = True
    try:
        with S.lock:
            w = S.weather
            need = force or w is None or w["city"] != S.city or (time.time() - w["at"] > 300)
        if need:
            try:
                w = fetch_weather()
            except Exception as exc:
                print("Ошибка погоды: %s" % exc, file=sys.stderr)
                set_status("Нет данных о погоде")
                return False

        text = build_text(w)
        with S.lock:
            S.said = text
        speak(text, no_play)
        set_status("Готово")
        with S.lock:
            S.last_spoken = time.time()
        return True
    finally:
        with S.lock:
            S.speaking = False


# ============================================================================
# ГОЛОСОВОЙ ЗАПРОС (распознавание речи с микрофона)
# ============================================================================
# Офлайн-распознавание sherpa-onnx (модель Zipformer2 ru, ONNX) + sounddevice.
# Диалог: «скажи погоду» -> «В каком городе?» -> название города ->
# «Готовлю сводку погоды» -> прогноз. Если движок, модель или микрофон
# недоступны, приложение работает как обычно, а в интерфейсе видна причина.

WAKE_RE = re.compile(r"\b(скажи|расскажи|узнай|какая|какова|спроси|хочу)\b.*\bпогод", re.I)

CITY_ALIASES = {
    "питер": 11, "спб": 11, "петербург": 11,
    "минералка": 0, "ростов": 6, "мск": 10,
}


def norm_text(t: str) -> str:
    t = (t or "").lower().replace("ё", "е")
    t = re.sub(r"[^a-zа-я0-9\s]", " ", t)
    return " ".join(t.split())


def match_city(text: str):
    """Название города из распознанной фразы -> индекс в CITIES или None."""
    t = norm_text(text)
    if not t:
        return None
    for k, v in CITY_ALIASES.items():
        if k in t:
            return v
    best, best_score = None, 0.0
    for i, c in enumerate(CITIES):
        name = norm_text(c["name"])
        if name and (name in t or (len(t) >= 4 and t in name)):
            return i
        words = [w for w in name.split() if len(w) >= 3]
        if not words:
            continue
        toks = t.split()
        hit = 0
        for w in words:
            for tk in toks:
                if len(tk) >= 4 and (w.startswith(tk) or tk.startswith(w)
                                     or (len(w) >= 5 and w[:5] in tk)):
                    hit += 1
                    break
        score = hit / len(words)
        score = max(score, difflib.SequenceMatcher(None, name, t).ratio())
        if score > best_score:
            best_score, best = score, i
    return best if best_score >= 0.6 else None


def list_input_devices():
    """Устройства ввода (микрофоны). Пусто, если движок звука не установлен."""
    if sd is None:
        return []
    out = []
    try:
        for i, d in enumerate(sd.query_devices()):
            if d.get("max_input_channels", 0) > 0:
                out.append({"id": str(i), "name": d["name"]})
    except Exception:
        pass
    return out


def resolve_mic():
    """Индекс микрофона или None (устройство по умолчанию)."""
    if sd is None:
        return None
    with S.lock:
        mic = S.mic
    if not mic or mic in ("default", "auto"):
        return None
    try:
        devs = list_input_devices()
        for d in devs:
            if d["id"] == mic:
                return int(mic)
        low = mic.lower()
        for d in devs:
            if low in d["name"].lower():
                return int(d["id"])
    except Exception:
        pass
    return None


def voice_say(text: str, no_play: bool = False) -> bool:
    """Короткая реплика диалога: помечает «говорит», чтобы не слушать себя."""
    with S.lock:
        if S.speaking:
            return False
        S.speaking = True
    try:
        with S.lock:
            S.said = text
        speak(text, no_play)
        return True
    finally:
        with S.lock:
            S.speaking = False


def init_recognizer(model_dir: str):
    """Загружает модель sherpa-onnx. Возвращает текст ошибки или ''."""
    global RECOG
    if sherpa_onnx is None:
        return "модуль sherpa-onnx не установлен"
    paths = [os.path.join(model_dir, f) for f in
             ("encoder.int8.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt")]
    if not all(os.path.isfile(p) for p in paths):
        return "нет модели распознавания в %s" % model_dir
    RECOG = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=paths[0], decoder=paths[1], joiner=paths[2], tokens=paths[3],
        num_threads=2, sample_rate=16000, decoding_method="greedy_search")
    return ""


def recognize(audio_f32) -> str:
    stream = RECOG.create_stream()
    stream.accept_waveform(16000, audio_f32)
    RECOG.decode_stream(stream)
    return (stream.result.text or "").strip()


def _set_phase(phase: str):
    with S.lock:
        S.voice_phase = phase


def _set_heard(text: str):
    with S.lock:
        S.voice_heard = text


def voice_loop(model_dir: str, no_play: bool):
    """Слушает микрофон и ведёт диалог запроса погоды."""
    if sd is None:
        VOICEC["error"] = "модуль sounddevice не установлен"
        _set_phase("выкл")
        print("Голосовой запрос недоступен: %s" % VOICEC["error"], flush=True)
        return
    err = init_recognizer(model_dir)
    if err:
        VOICEC["error"] = err
        _set_phase("выкл")
        print("Голосовой запрос недоступен: %s" % err, flush=True)
        return

    RATE = 16000
    q = queue.Queue()

    def cb(indata, frames, time_info, status):
        q.put(bytes(indata))

    try:
        stream = sd.RawInputStream(samplerate=RATE, blocksize=1600, dtype="int16",
                                   channels=1, device=resolve_mic(), callback=cb)
        stream.start()
    except Exception as exc:
        VOICEC["error"] = "микрофон недоступен: %s" % exc
        _set_phase("выкл")
        print("Голосовой запрос: %s" % VOICEC["error"], flush=True)
        return

    VOICEC["ready"] = True
    _set_phase("слушаю")
    print("Голосовой запрос: микрофон слушается", flush=True)

    def flush():
        time.sleep(0.25)
        while not q.empty():
            try:
                q.get_nowait()
            except queue.Empty:
                break

    buf = bytearray()
    silent = 0
    phase = "idle"
    deadline = 0.0
    tries = 0

    while True:
        try:
            block = q.get(timeout=0.4)
        except queue.Empty:
            block = None
        now = time.time()

        with S.lock:
            on = S.voice_on
            speaking = S.speaking

        if not on:
            buf.clear()
            silent = 0
            phase = "idle"
            tries = 0
            while not q.empty():
                try:
                    q.get_nowait()
                except queue.Empty:
                    break
            _set_phase("выкл")
            time.sleep(0.1)
            continue

        if speaking:
            buf.clear()
            silent = 0
            while not q.empty():
                try:
                    q.get_nowait()
                except queue.Empty:
                    break
            time.sleep(0.05)
            continue

        if phase == "idle":
            _set_phase("слушаю")
        elif phase == "city":
            _set_phase("жду город")
            if now > deadline:
                phase = "idle"
                voice_say("Город не услышан. Скажите: скажи погоду.", no_play)
                flush()

        if block is None:
            continue

        x = np.frombuffer(block, dtype=np.int16).astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(x * x) + 1e-12))
        if rms > 0.012:
            buf.extend(block)
            silent = 0
        elif buf:
            silent += 1
            buf.extend(block)

        if not buf or silent < 7:        # тишина ~0.7 с завершает фразу
            continue

        audio = np.frombuffer(bytes(buf), dtype=np.int16).astype(np.float32) / 32768.0
        buf.clear()
        silent = 0
        if len(audio) < RATE * 0.35:
            continue
        if len(audio) > RATE * 12:
            audio = audio[:RATE * 12]

        text = recognize(audio)
        if not text:
            continue
        _set_heard(text)
        t = norm_text(text)
        print("Услышано: %s" % text, flush=True)

        if WAKE_RE.search(t) or t in ("погода", "погоду"):
            phase = "city"
            tries = 0
            deadline = time.time() + 12
            voice_say("В каком городе?", no_play)
            flush()
            continue

        if phase == "city":
            idx = match_city(t)
            if idx is not None:
                phase = "idle"
                voice_say("Готовлю сводку погоды", no_play)
                with S.lock:
                    S.city = idx
                    S.weather = None
                save_config()
                flush()
                announce(no_play)
                flush()
            else:
                tries += 1
                if tries < 2:
                    deadline = time.time() + 12
                    voice_say("Не расслышал город. Повторите, пожалуйста.", no_play)
                    flush()
                else:
                    phase = "idle"
                    voice_say("Город не услышан. Скажите: скажи погоду.", no_play)
                    flush()


def worker_loop(no_play: bool):
    while True:
        announce(no_play)
        time.sleep(2)


def scheduler_loop():
    while True:
        time.sleep(5)
        with S.lock:
            interval = S.interval
            speaking = S.speaking
            last = S.last_spoken
        if interval > 0 and not speaking and last and (time.time() - last) >= interval * 60:
            AUDIO_Q.put("announce")


# ============================================================================
# ВЕБ-ИНТЕРФЕЙС
# ============================================================================

INDEX_HTML = """<!DOCTYPE html>
<html lang="ru"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Погода · локальный голос</title>
<style>
:root{--bg:#0d1117;--line:#243040;--txt:#e6edf3;--dim:#8b98a9}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1100px 560px at 20% -10%,#17263a 0,#0d1117 60%);color:var(--txt);font:15px/1.45 system-ui,"Segoe UI",Roboto,Arial,sans-serif}
.wrap{max-width:900px;margin:0 auto;padding:18px 16px 40px}
header{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:14px;flex-wrap:wrap}
.brand{font-weight:700;letter-spacing:.08em;font-size:15px}
.brand small{color:var(--dim);font-weight:400;letter-spacing:0;margin-left:6px}
.pills{display:flex;gap:8px;flex-wrap:wrap}
.pill{background:#12202e;border:1px solid var(--line);color:var(--dim);padding:4px 10px;border-radius:999px;font-size:12px}
.card{background:linear-gradient(180deg,#161d27,#131922);border:1px solid var(--line);border-radius:16px;padding:16px;margin-bottom:14px}
.hero{background:linear-gradient(160deg,#17324a,#141b26 62%)}
.hero-top{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}
.city{font-size:24px;font-weight:650}
.desc{color:var(--dim);margin-top:2px}
.temp{font-size:52px;font-weight:700;line-height:1;white-space:nowrap}
.temp .deg{font-size:22px;color:var(--dim);font-weight:500;margin-left:2px}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:14px}
.cell{background:#101823;border:1px solid var(--line);border-radius:12px;padding:8px 10px}
.cell .lbl{display:block;color:var(--dim);font-size:11px;text-transform:uppercase;letter-spacing:.06em}
.cell b{font-size:15px}
.actions{display:flex;gap:8px;margin-top:14px;flex-wrap:wrap}
.btn{background:#1d2733;color:var(--txt);border:1px solid var(--line);border-radius:12px;padding:10px 14px;font-size:14px;cursor:pointer;font-family:inherit}
.btn:hover{border-color:#38506b}
.btn.primary{background:linear-gradient(180deg,#2b7fd4,#1f62a8);border-color:#3a8fe0;font-weight:600}
.btn.ghost{background:transparent}
.said{color:var(--dim);font-size:12px;margin-top:10px;min-height:16px}
h3{margin:0 0 10px;font-size:12px;text-transform:uppercase;letter-spacing:.1em;color:var(--dim)}
.chips{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.chip{background:#101823;border:1px solid var(--line);border-radius:10px;padding:9px 8px;font-size:13px;color:var(--txt);cursor:pointer;text-align:center;font-family:inherit}
.chip.on{background:#123a55;border-color:#2f86c9;color:#bfe6ff}
.row{display:flex;justify-content:space-between;align-items:center;gap:12px;margin:10px 0}
label{color:var(--dim);font-size:13px}
input[type=range]{width:55%;accent-color:#2b7fd4}
select,input[type=text]{background:#101823;color:var(--txt);border:1px solid var(--line);border-radius:10px;padding:8px;font-family:inherit;font-size:13px}
footer{color:var(--dim);font-size:12px;text-align:center;margin-top:6px}
@media(max-width:640px){.grid{grid-template-columns:repeat(2,1fr)}.chips{grid-template-columns:repeat(2,1fr)}.temp{font-size:44px}}
</style></head><body>
<div class="wrap">
<header>
  <div class="brand">ПОГОДА<small>Piper · звук на этой машине</small></div>
  <div class="pills"><span class="pill" id="pStatus">—</span><span class="pill" id="pUp">—</span></div>
</header>

<section class="card hero">
  <div class="hero-top">
    <div><div class="city" id="cityName">—</div><div class="desc" id="desc">—</div></div>
    <div class="temp"><span id="temp">—</span><span class="deg">°C</span></div>
  </div>
  <div class="grid">
    <div class="cell"><span class="lbl">Ощущается</span><b id="feels">—</b></div>
    <div class="cell"><span class="lbl">Ветер</span><b id="wind">—</b></div>
    <div class="cell"><span class="lbl">Влажность</span><b id="hum">—</b></div>
    <div class="cell"><span class="lbl">Давление</span><b id="press">—</b></div>
    <div class="cell"><span class="lbl">Днём</span><b id="day">—</b></div>
    <div class="cell"><span class="lbl">Состояние</span><b id="state">—</b></div>
  </div>
  <div class="actions">
    <button class="btn primary" onclick="say()">Озвучить сейчас</button>
    <button class="btn" onclick="refresh()">Обновить погоду</button>
    <button class="btn ghost" onclick="stopAll()">Стоп</button>
  </div>
  <div class="said" id="said"></div>
</section>

<section class="card"><h3>Город</h3><div class="chips" id="chips"></div></section>

<section class="card"><h3>Озвучка</h3>
  <div class="row"><label>Громкость <b id="volv">80%</b></label>
    <input type="range" min="0" max="100" id="vol" oninput="setVol(this.value)"></div>
  <div class="row"><label>Автооповещение</label>
    <select id="iv" onchange="setIv(this.value)">
      <option value="0">выключено</option>
      <option value="15">каждые 15 минут</option>
      <option value="30">каждые 30 минут</option>
      <option value="60">каждый час</option>
      <option value="120">каждые 2 часа</option>
    </select></div>
  <div class="row"><label>Устройство вывода</label>
    <select id="dev" onchange="setDev(this.value)"></select></div>
</section>

<section class="card"><h3>Голосовой запрос</h3>
  <div class="row"><label>Распознавание речи</label>
    <select id="von" onchange="setVoice(this.value)">
      <option value="1">включено</option>
      <option value="0">выключено</option>
    </select></div>
  <div class="row"><label>Микрофон</label>
    <select id="mic" onchange="setMic(this.value)"></select></div>
  <div class="said" id="vinfo">—</div>
  <div class="said">Скажите: «скажи погоду» → «в каком городе?» → название города.</div>
</section>

<footer>Локальный синтез · <span id="fIp">—</span> · v<span id="fVer">—</span> · работает <span id="fUp">—</span></footer>
</div>
<script>
var chipsBuilt=false, devBuilt=false, micBuilt=false;
function q(id){return document.getElementById(id)}
function fmt(s){if(s<60)return s+" с";if(s<3600)return Math.floor(s/60)+" мин";return Math.floor(s/3600)+" ч "+Math.floor((s%3600)/60)+" мин"}
async function load(){
 try{
  var r=await fetch("/api/state",{cache:"no-store"}); var s=await r.json();
  q("cityName").textContent=s.city;
  q("desc").textContent=s.valid?s.desc:"нет данных";
  q("temp").textContent=s.valid?Math.round(s.temp):"—";
  q("feels").textContent=s.valid?(Math.round(s.feels)+" °C"):"—";
  q("wind").textContent=s.valid?(s.wdir+", "+s.wind+" м/с"):"—";
  q("hum").textContent=s.valid?(s.hum+" %"):"—";
  q("press").textContent=s.valid?(s.press+" мм"):"—";
  q("day").textContent=s.valid?("от "+Math.round(s.tmin)+" до "+Math.round(s.tmax)+" °C"):"—";
  q("state").textContent=s.status;
  q("said").textContent=s.said?("«"+s.said+"»"):"";
  q("pStatus").textContent=s.speaking?"говорит":"готова";
  q("pUp").textContent="uptime "+fmt(s.up);
  q("fIp").textContent=s.ip; q("fVer").textContent=s.ver; q("fUp").textContent=fmt(s.up);
  q("volv").textContent=s.vol+"%";
  if(document.activeElement!==q("vol")) q("vol").value=s.vol;
  q("iv").value=String(s.iv);
  if(!devBuilt){ buildDev(s.devices, s.dev, s.os); devBuilt=true; }
  if(document.activeElement!==q("dev")) q("dev").value=s.dev;
  q("von").value = s.voice_on ? "1" : "0";
  if(!micBuilt){ buildMic(s.mics, s.mic); micBuilt=true; }
  if(document.activeElement!==q("mic")) q("mic").value=s.mic;
  var vi = "Состояние: " + (s.voice_phase||"—");
  if(s.voice_heard) vi += " · услышано: «" + s.voice_heard + "»";
  if(s.voice_err) vi += " · " + s.voice_err;
  q("vinfo").textContent = vi;
  if(!chipsBuilt){ build(s.cities,s.idx); chipsBuilt=true; }
  else { var cs=document.querySelectorAll(".chip"); for(var i=0;i<cs.length;i++) cs[i].classList.toggle("on", +cs[i].dataset.i===s.idx); }
 }catch(e){ q("state").textContent="нет связи"; }
}
function build(list,idx){var box=q("chips");box.innerHTML="";list.forEach(function(c){
 var b=document.createElement("button");b.className="chip"+(c.i===idx?" on":"");b.dataset.i=c.i;
 b.textContent=c.n;b.onclick=function(){pick(c.i)};box.appendChild(b);});}
async function pick(i){
 var cs=document.querySelectorAll(".chip"); for(var k=0;k<cs.length;k++) cs[k].classList.remove("on");
 var b=document.querySelector('.chip[data-i="'+i+'"]'); if(b) b.classList.add("on");
 q("state").textContent="выбор города…"; await fetch("/api/city?i="+i); load();
}
async function say(){ q("state").textContent="озвучивание…"; await fetch("/api/say"); load(); }
async function refresh(){ q("state").textContent="обновление…"; await fetch("/api/refresh"); setTimeout(load,1500); }
async function stopAll(){ await fetch("/api/stop"); load(); }
var vt;
function setVol(v){ q("volv").textContent=v+"%"; clearTimeout(vt); vt=setTimeout(function(){fetch("/api/volume?v="+v)},250); }
function setIv(v){ fetch("/api/interval?m="+v); }
function buildDev(list, cur, os){
 var sel=q("dev"); sel.innerHTML="";
 if(os==="linux"){ var o=document.createElement("option"); o.value="auto";
   o.textContent="Авто: USB CM108, иначе default"; sel.appendChild(o); }
 (list||[]).forEach(function(d){ var o=document.createElement("option");
   o.value=d.id; o.textContent=d.name; sel.appendChild(o); });
 sel.value=cur;
}
function setDev(v){ fetch("/api/device?d="+encodeURIComponent(v)).then(function(){ load(); }); }
function buildMic(list, cur){
 var sel=q("mic"); sel.innerHTML="";
 var o0=document.createElement("option"); o0.value="default"; o0.textContent="По умолчанию"; sel.appendChild(o0);
 (list||[]).forEach(function(d){ var o=document.createElement("option"); o.value=d.id; o.textContent=d.name; sel.appendChild(o); });
 sel.value = cur || "default";
}
function setVoice(v){ fetch("/api/voice?v="+v).then(function(){ load(); }); }
function setMic(v){ fetch("/api/mic?d="+encodeURIComponent(v)).then(function(){ load(); }); }
setInterval(load,2500); load();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "WeatherVoice/3.1"
    BOOT = time.time()

    def log_message(self, fmt, *args):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _text(self, s, code=200, ctype="text/plain; charset=utf-8"):
        body = s.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)

        if u.path == "/":
            self._text(INDEX_HTML, ctype="text/html; charset=utf-8")
            return

        if u.path == "/api/state":
            with S.lock:
                w = S.weather or {}
                cities = [{"i": i, "n": c["name"]} for i, c in enumerate(CITIES)]
                ip = local_ip()
                data = {
                    "city": CITIES[S.city]["name"],
                    "idx": S.city,
                    "valid": bool(S.weather),
                    "temp": w.get("temp", 0),
                    "feels": w.get("feels", 0),
                    "tmin": w.get("tmin", 0),
                    "tmax": w.get("tmax", 0),
                    "hum": w.get("hum", 0),
                    "press": w.get("press", 0),
                    "wind": w.get("wind", 0),
                    "wdir": wind_dir(w["wdir"]) if w else "",
                    "desc": WEATHER_RU.get(w.get("code", 0), "") if w else "",
                    "vol": S.volume,
                    "iv": S.interval,
                    "dev": S.device,
                    "dev_eff": resolve_device(),
                    "devices": get_devices(),
                    "voice_on": bool(S.voice_on),
                    "voice_phase": S.voice_phase,
                    "voice_heard": S.voice_heard,
                    "voice_err": VOICEC.get("error", ""),
                    "mic": S.mic,
                    "mics": list_input_devices(),
                    "os": "win" if sys.platform == "win32" else "linux",
                    "status": S.status,
                    "said": S.said,
                    "speaking": S.speaking,
                    "ip": ip,
                    "up": int(time.time() - Handler.BOOT),
                    "ver": VERSION,
                    "cities": cities,
                }
            self._json(data)
            return

        if u.path == "/api/city":
            i = int(qs.get("i", ["0"])[0])
            if 0 <= i < len(CITIES):
                with S.lock:
                    S.city = i
                    S.weather = None
                save_config()
                AUDIO_Q.put("announce")
            self._json({"ok": 1})
            return

        if u.path == "/api/say":
            AUDIO_Q.put("announce")
            self._json({"ok": 1})
            return

        if u.path == "/api/refresh":
            AUDIO_Q.put("refresh")
            self._json({"ok": 1})
            return

        if u.path == "/api/stop":
            stop_playback()
            with S.lock:
                S.status = "Остановлено"
            self._json({"ok": 1})
            return

        if u.path == "/api/volume":
            v = max(0, min(100, int(qs.get("v", ["80"])[0])))
            with S.lock:
                S.volume = v
            save_config()
            self._json({"ok": 1})
            return

        if u.path == "/api/interval":
            m = max(0, int(qs.get("m", ["0"])[0]))
            with S.lock:
                S.interval = m
                S.last_spoken = time.time()
            save_config()
            self._json({"ok": 1})
            return

        if u.path == "/api/device":
            d = (qs.get("d", ["auto"])[0] or "auto").strip()[:40]
            if d == "refresh":
                get_devices(force=True)
                d = "auto"
            with S.lock:
                S.device = d
            save_config()
            self._json({"ok": 1})
            return

        if u.path == "/api/voice":
            v = (qs.get("v", ["1"])[0] or "1").lower()
            with S.lock:
                S.voice_on = v not in ("0", "off", "false")
            save_config()
            self._json({"ok": 1, "on": bool(S.voice_on)})
            return

        if u.path == "/api/mic":
            d = (qs.get("d", ["default"])[0] or "default").strip()[:60]
            with S.lock:
                S.mic = d
            save_config()
            self._json({"ok": 1})
            return

        if u.path == "/health":
            self._text("ok")
            return

        self._text("Не найдено", 404)


def loop_worker(no_play: bool):
    """Обрабатывает очередь команд и озвучивает по расписанию."""
    while True:
        try:
            cmd = AUDIO_Q.get(timeout=1.0)
        except queue.Empty:
            cmd = None

        if cmd == "refresh":
            try:
                fetch_weather()
            except Exception as exc:
                print("Ошибка погоды: %s" % exc, file=sys.stderr)
            continue

        with S.lock:
            interval = S.interval
            speaking = S.speaking
            last = S.last_spoken

        due = interval > 0 and not speaking and last and (time.time() - last) >= interval * 60
        if cmd == "announce" or due:
            announce(no_play)


def main():
    global VOICE

    ap = argparse.ArgumentParser(description="Голосовой информатор погоды (локальный синтез и звук)")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--model", default=os.path.join(APP_DIR, "models", "ru_RU-irina-medium.onnx"))
    ap.add_argument("--device", default=None, help="Linux: auto, default или plughw:N,M; Windows: не используется")
    ap.add_argument("--no-play", action="store_true", help="без звука (для проверки)")
    ap.add_argument("--announce-on-start", action="store_true", default=True)
    ap.add_argument("--no-voice", action="store_true", help="отключить голосовой запрос (микрофон)")
    ap.add_argument("--voice-model", default=os.path.join(APP_DIR, "models", "sherpa-ru"),
                    help="папка модели распознавания речи")
    args = ap.parse_args()

    load_config()
    if sys.platform == "win32" and S.device in ("auto", ""):
        S.device = "default"
    if args.device:
        with S.lock:
            S.device = args.device

    model = os.path.abspath(args.model)
    if not os.path.isfile(model):
        print("Модель не найдена: %s" % model, file=sys.stderr)
        sys.exit(1)

    print("Загрузка модели %s" % model, flush=True)
    t0 = time.time()
    VOICE = PiperVoice.load(model)
    print("Модель загружена за %.1f с" % (time.time() - t0), flush=True)

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print("Веб-интерфейс: http://%s:%d" % (args.host, args.port), flush=True)

    # Первая озвучка после старта: устройство обычно включают ради прогноза.
    if args.announce_on_start:
        threading.Thread(target=lambda: (time.sleep(5), AUDIO_Q.put("announce")),
                         daemon=True).start()

    threading.Thread(target=loop_worker, args=(args.no_play,), daemon=True).start()

    if args.no_voice:
        VOICEC["error"] = "отключено ключом --no-voice"
        with S.lock:
            S.voice_on = False
    else:
        threading.Thread(target=voice_loop, args=(args.voice_model, args.no_play),
                         daemon=True).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("Остановка", flush=True)


if __name__ == "__main__":
    main()
