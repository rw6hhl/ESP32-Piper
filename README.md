# ESP32 + Piper: голосовой информатор погоды

Два варианта одного проекта (данные — open-meteo.com, синтез — Piper):

1. **С ESP32** — плата в комнате получает погоду; синтезатор работает на
   Windows 10/11 или Linux (Orange Pi); звук выводит ESP32 через MAX98357A (I2S).
2. **Без ESP32** — всё на одной машине: погода, синтез и **звук прямо на её
   звуковую карту** (Windows — встроенная, Linux/Orange Pi — USB-карта CM108).
   Пакет — [`local-voice/`](local-voice/), веб-интерфейс на порту 8080.

```
Вариант с ESP32:
open-meteo.com ──HTTPS──► ESP32 ◄──mDNS-поиск── Синтезатор Piper:
                            │                   Windows 10/11 или Linux
                            │◄──── MP3 32 кбит/с ────┘
                            ▼
                    I2S ──► MAX98357A ──► динамик

Вариант без ESP32:
open-meteo.com ──► погода ──► текст ──► Piper (WAV) ──► звук машины
                                                        ├─ Windows 10/11: встроенная карта (winsound)
                                                        └─ Linux/Orange Pi: USB-карта CM108 (aplay/ALSA)
```

Версия прошивки ESP32: **1.2.0**. Версия варианта без ESP32: **3.0.0**.

## Вариант с ESP32: синтезатор на двух ОС

Сервер синтезатора `tts_server.py` одинаковый, обе версии объявляют себя в сети
по mDNS (`_weathertts._tcp`), поэтому **прошивка ESP32 не зависит от ОС** —
плата сама находит синтезатор. Выберите одну из папок:

| ОС | Папка | Установка | Запуск |
|---|---|---|---|
| **Windows 10 / 11** | [`windows/`](windows/) | `windows\install-server.cmd` | `windows\start-tts.cmd` |
| **Linux**: Armbian на Orange Pi Zero 3W (ARM64) | [`linux/`](linux/) | `sudo ./install.sh` | служба systemd `weather-tts` |

| | Windows 10/11 | Linux (Orange Pi / Armbian) |
|---|---|---|
| Python | 3.10+ | 3.11–3.13 |
| Архитектура | x64 | **aarch64** (64-бит) |
| Голос | `ru_RU-irina-medium`, 60 МБ | тот же |
| Порт и API | 8088, `/tts`, `/tts.mp3`, `/warm`, `/health` | те же |
| mDNS | `_weathertts._tcp` | `_weathertts._tcp` |
| Автозапуск | вручную / ярлык | служба `weather-tts` |
| Скорость первой фразы | 3–6 с | 20–40 с, далее кэш |

Одновременно держать оба сервера в одной сети не нужно: ESP32 выберет
первого ответившего. Подробности — [windows/README.md](windows/README.md) и
[linux/README.md](linux/README.md).

## Вариант без ESP32 (локальный звук)

Папка [`local-voice/`](local-voice/) — самостоятельное приложение: погода,
русский текст, синтез Piper и вывод звука прямо на звуковую карту машины.
Плата ESP32 не нужна; управление — веб-интерфейс на порту 8080.

| ОС | Звук | Установка | Запуск |
|---|---|---|---|
| **Windows 10 / 11** | встроенная карта, `winsound` (без внешних программ) | `local-voice\windows\install.cmd` | `local-voice\windows\start.cmd`, затем `http://127.0.0.1:8080` |
| **Linux**: Orange Pi Zero 3W (Armbian, ARM64) | USB-карта **CM108** через ALSA (`aplay`), авто-выбор по `aplay -l`, иначе `default` | `cd local-voice/linux && sudo ./install.sh` | служба systemd `weather-voice` |

- Один и тот же `weather_voice.py` работает на обеих ОС; настройки — в
  `~/.config/weather-voice/config.json`.
- Устройство вывода выбирается в интерфейсе (на Linux первый пункт —
  «Авто: USB CM108, иначе default»).
- Кнопки «Озвучить сейчас», «Обновить погоду», «Стоп» (отменяет и синтез, и
  речь), громкость, автооповещение 15/30/60/120 минут, озвучка при старте.
- Требования: Windows — Python 3.10+; Linux — Armbian 64-бит, Python 3.11–3.13,
  ОЗУ от 1 ГБ, карта CM108 в USB.
- Подробности и диагностика — [`local-voice/README.md`](local-voice/README.md).

### Как открыть страницу (режим без ESP32)

**Windows 10/11**, PowerShell, из папки `local-voice`:

```powershell
.\windows\install.cmd                    # один раз: окружение и голос 60 МБ
Start-Process ".\windows\start.cmd"      # запуск приложения
Start-Sleep -Seconds 10
Start-Process "http://127.0.0.1:8080"     # открыть страницу в браузере
```

Быстрее — двойной щелчок по `windows\launcher.cmd`: приложение стартует
свёрнутым и само открывает http://127.0.0.1:8080. На рабочем столе достаточно
ярлыка «Погода (без ESP32).cmd», который вызывает этот лаунчер. С другого
устройства в той же сети — `http://<IP компьютера>:8080` (`ipconfig`).
Если порт 8080 занят: `windows\start.cmd --port 8081` → `http://127.0.0.1:8081`.

**Linux / Orange Pi**: после `sudo ./install.sh` служба уже работает —
откройте `http://<IP Orange Pi>:8080` (IP печатает установщик; `hostname -I`).
Ручной запуск — `./start.sh`, другой порт — `./start.sh 8081`.

## Возможности

- 16 городов России, выбор в веб-интерфейсе, настройки в NVS.
- Русский текст собирается словами: «минус семь градусов», «семьсот шестьдесят
  пять миллиметров», «юго-восточный, два метра в секунду».
- **Автопоиск синтезатора** по mDNS (`_weathertts._tcp`): ESP32 сам находит
  компьютер или Orange Pi, даже если тот перешёл в другую сеть и получил новый IP.
- Кнопки: «Озвучить сейчас», «Обновить погоду», «Стоп», «Перезагрузка».
- Громкость, автооповещение (15/30/60/120 минут), адрес сервера — в браузере.
- Три Wi-Fi сети с **жёстким приоритетом**: первая — основная, остальные резерв.
- Плата доступна по имени `http://local_prm_host` (mDNS), а не только по IP.
- MP3 скачивается целиком в память и играется из RAM — слабый Wi-Fi не рвёт речь.
- Устойчивость (1.2.0): 3 попытки запроса погоды, автоповтор каждые 30 с при
  ошибке, цифровое усиление ограничено ×0,6 — плата не уходит в brownout
  на полной громкости; в логе видна причина последнего сброса.

## Аппаратура

| MAX98357A | ESP32 | Примечание |
|---|---|---|
| LRC | GPIO 25 | WS / частота кадров |
| BCLK | GPIO 26 | битовая синхронизация |
| DIN | GPIO 33 | данные I2S |
| VIN | 3V3 | при 5 В громче, но нужен общий GND |
| GND | GND | |
| SD_MODE | VDD | только левый канал |
| GAIN | — | не подключать (9 дБ) |
| + / − | динамик 4–8 Ом | выход BTL, с землёй не соединять |

LED GPIO2: мигает в покое, горит во время речи. Кнопка BOOT (GPIO0): озвучить.

## Требования

**Прошивка ESP32**

| Компонент | Версия |
|---|---|
| Arduino IDE 2.x или arduino-cli | — |
| Ядро ESP32 | 3.3.12 (любое 3.x) |
| ESP8266Audio | 2.4.3 |
| ArduinoJson | 7.x |

Плата: «ESP32 Dev Module», 4 МБ флеша. Прошивка занимает 1 275 488 байт (97 %).

**Синтезатор (выберите одну ОС)**

| Компонент | Windows 10/11 | Linux (Orange Pi) |
|---|---|---|
| Python | 3.10+ | 3.11–3.13 |
| piper-tts | 1.9.1 | 1.9.1 |
| imageio-ffmpeg | 0.8.2 | 0.8.2 |
| zeroconf | 0.154 | 0.154 |
| ОЗУ | 2 ГБ | от 1 ГБ |
| Сеть | тот же роутер, что у ESP32 | тот же Wi-Fi, что у ESP32 |

## Установка (вариант с ESP32)

Подробно для Windows — [docs/INSTALL.md](docs/INSTALL.md),
для Orange Pi — [linux/README.md](linux/README.md).
Вариант без ESP32 — раздел выше и [local-voice/README.md](local-voice/README.md).

Кратко:

1. В `firmware/WeatherVoice/WeatherVoice.ino` укажите свои Wi-Fi сети
   (`nets` и `NET_DEFAULT_PASS`). Первая в списке — основная.
2. Соберите и прошейте:
   ```
   arduino-cli compile --fqbn esp32:esp32:esp32 firmware/WeatherVoice
   arduino-cli upload -p COM6 --fqbn esp32:esp32:esp32 firmware/WeatherVoice
   ```
3. Поднимите синтезатор — **любой из двух**:
   - **Windows 10/11**: `windows\install-server.cmd` (один раз), затем
     `windows\start-tts.cmd`;
   - **Linux / Orange Pi**: `cd linux && chmod +x install.sh start-tts.sh && sudo ./install.sh`.
4. Откройте `http://local_prm_host` (или IP из монитора порта) и нажмите
   «Озвучить сейчас». Адрес синтезатора находится автоматически; при
   необходимости — кнопка «Найти в сети» или ручной ввод IP и порта 8088.

## Как это работает

1. ESP32 получает текущую погоду с open-meteo (HTTPS).
2. Собирает фразу по-русски с правильными падежами и числительными.
3. Ищет в локальной сети сервис `_weathertts._tcp` и узнаёт IP/порт синтезатора.
4. Запрашивает `GET /warm?text=...` (синтез в кэш) и `GET /tts.mp3?text=...`.
5. Скачивает MP3 в кучу и декодирует из памяти, выводя звук по I2S.

Piper на ESP32 не запускается: модель 60 МБ, нужен ONNX Runtime и десятки
мегабайт ОЗУ. Поэтому синтез выполняется на Windows-ПК или на Orange Pi,
а плата остаётся тонким клиентом.

## API платы

| Запрос | Назначение |
|---|---|
| `GET /` | веб-интерфейс |
| `GET /api/state` | погода, город, громкость, статус, IP |
| `GET /api/city?i=N` | выбрать город (0–15) |
| `GET /api/say` | озвучить сейчас |
| `GET /api/refresh` | обновить погоду |
| `GET /api/stop` | остановить речь |
| `GET /api/reboot` | перезагрузить плату |
| `GET /api/discover` | найти синтезатор в сети (mDNS) |
| `GET /api/volume?v=0..100` | громкость |
| `GET /api/interval?m=N` | автооповещение, минут (0 — выкл.) |
| `GET /api/wifi?s0=..&p0=..` | сохранить сети Wi-Fi |
| `GET /api/tts?host=..&port=..` | адрес синтезатора вручную |

## Сервер Piper

Один и тот же `tts_server.py` лежит в `windows/` и в `linux/`.

| Запрос | Ответ |
|---|---|
| `GET /tts?text=...` | WAV 22 050 Гц (проверка в браузере) |
| `GET /tts.mp3?text=...` | MP3 32 кбит/с, 16 кГц (для ESP32) |
| `GET /warm?text=...` | синтез в кэш без передачи файла |
| `GET /health` | `ok` |

Сервер объявляет себя в сети как `WeatherVoice Piper._weathertts._tcp.local`
и обновляет адрес при смене сети. Голоса (60 МБ) в репозиторий не входят —
их скачивает установочный скрипт выбранной ОС.

## Windows 10 / 11

Папка [`windows/`](windows/). Один раз — `install-server.cmd` (создаёт `.venv`,
ставит `piper-tts`, `imageio-ffmpeg`, `zeroconf`, качает голос). Запуск —
`start-tts.cmd`. Проверка: `http://127.0.0.1:8088/`.

## Linux: Orange Pi Zero 3W (Armbian)

Папка [`linux/`](linux/) — отдельный установочный пакет.

```
cd linux
chmod +x install.sh start-tts.sh
sudo ./install.sh
```

Скрипт создаёт `/opt/weather-tts`, окружение, скачивает голос, регистрирует
службу `weather-tts` (автозапуск и перезапуск при сбое) и открывает порт 8088.
Требования: Armbian **64-бит (aarch64)**, Python 3.11–3.13, ОЗУ от 1 ГБ.
Первая фраза синтезируется 20–40 с, далее из кэша. Подробности —
[linux/README.md](linux/README.md).

## Структура

```
README.md                                это описание
firmware/WeatherVoice/WeatherVoice.ino   прошивка ESP32 (общая для обеих ОС)

windows/                                 синтезатор для Windows 10/11
  tts_server.py                          сервер Piper + mDNS-объявление
  install-server.cmd                     установка окружения (Python, голос)
  start-tts.cmd                          запуск сервера
  requirements.txt                       зависимости Python
  README.md                              особенности Windows-варианта

linux/                                   синтезатор для Linux (Orange Pi, Armbian)
  tts_server.py                          сервер Piper (тот же)
  install.sh                             установка и служба systemd
  start-tts.sh                           ручной запуск
  requirements.txt                       зависимости Python
  README.md                              описание пакета и диагностика

local-voice/                             вариант БЕЗ ESP32 (звук на самой машине)
  weather_voice.py                       приложение: погода, Piper, звук, веб :8080
  requirements.txt                       зависимости Python
  windows/install.cmd, start.cmd         Windows 10/11 — встроенная звуковая карта
  windows/launcher.cmd                   запуск + открытие страницы (для ярлыка)
  linux/install.sh, start.sh             Linux/Orange Pi — USB-карта CM108 (ALSA)
  README.md                              описание, API, диагностика

docs/INSTALL.md                          подробная установка (Windows, вариант с ESP32)
docs/PUBLISH.md                          как выложить на GitHub
```

## Ограничения

- Без синтезатора в той же сети озвучки нет; погода и интерфейс работают.
- Первый синтез фразы: 3–6 с на Windows, 20–40 с на Orange Pi, дальше кэш.
- Максимальное усиление ограничено ×0,6 (`MAX_GAIN`): при питании усилителя
  от 3,3 В больший коэффициент вызывает просадку питания и перезагрузку ESP32.
  При питании MAX98357A от 5 В значение можно поднять.
- mDNS не проходит через разные подсети и гостевые сети с изоляцией клиентов.
- 16 городов заданы таблицей `CITIES`; добавляйте строки по образцу.
- Сервер синтеза работает по HTTP в локальной сети, без пароля.

## Публикация

См. [docs/PUBLISH.md](docs/PUBLISH.md).

## Лицензия

Не задана. Если планируете распространять — добавьте LICENSE (например, MIT).
