# Синтезатор Piper для Linux (Orange Pi / Armbian)

Отдельный установочный пакет, который переносит **синтезатор речи** на Orange Pi.
Вариант для Windows 10/11 лежит в [`../windows/`](../windows/README.md);
прошивка ESP32 для обеих ОС одинаковая и не затрагивается.

На плате запускается тот же самый `tts_server.py`:

```
ESP32 ──mDNS _weathertts._tcp──► Orange Pi: tts_server.py (Piper)
   ▲                                        │
   └──────────── MP3 32 кбит/с ─────────────┘
```

- тот же голос `ru_RU-irina-medium`, та же нормализация громкости;
- те же адреса: `/tts`, `/tts.mp3`, `/warm`, `/health`, порт **8088**;
- то же mDNS-объявление `_weathertts._tcp` — **ESP32 находит Orange Pi сама**,
  в прошивке ничего менять не нужно;
- тот же кэш фраз: первый синтез медленнее, повтор мгновенный.

## Что нужно

| Компонент | Требование |
|---|---|
| Плата | Orange Pi Zero 3W (H618) или другая с Armbian |
| Система | Armbian 64-бит (**aarch64**), Debian 12/13 |
| Python | 3.11–3.13 (готовые колёса piper-tts и onnxruntime под ARM64) |
| ОЗУ | от 1 ГБ (модель с рантаймом занимает ~300–400 МБ) |
| Сеть | тот же Wi-Fi/роутер, что и ESP32; без изоляции клиентов (AP isolation) |
| Диск | ~600 МБ (окружение + голос 60 МБ) |

## Установка

Скопируйте папку `linux` на плату (USB-флешка, `scp`, Samba — любым
способом) и выполните:

```
cd linux
chmod +x install.sh start-tts.sh
sudo ./install.sh
```

Скрипт:
1. ставит `python3-venv`, `pip`, `curl`;
2. создаёт `/opt/weather-tts/.venv` и ставит `piper-tts`, `imageio-ffmpeg`, `zeroconf`;
3. скачивает голос `ru_RU-irina-medium` (60 МБ) с HuggingFace;
4. регистрирует сервис `weather-tts` (автозапуск, перезапуск при сбое);
5. открывает порт 8088 в `ufw`, если он включён;
6. печатает IP и состояние сервиса.

## Проверка

```
curl http://127.0.0.1:8088/health        # -> ok
```

В браузере: `http://<IP Orange Pi>:8088/` — кнопка «Синтезировать WAV».
В логе сервиса должны появиться строки:

```
Модель загружена за ... с
Сервер запущен на порту 8088
mDNS: _weathertts._tcp -> 192.168.x.x:8088
```

## Со стороны ESP32

Ничего не меняется. Плата ищет `_weathertts._tcp` в своей сети (при старте,
при ошибке загрузки и по кнопке «Найти в сети»). Убедитесь, что **сервер Piper
на компьютере остановлен** — иначе в сети будет два responders и ESP32 может
выбрать компьютер.

Если ESP32 уже работал с компьютером, его сохранённый адрес перезапишется
найденным автоматически; в интерфейсе платы кнопка «Найти в сети» покажет
новый адрес Orange Pi.

## Управление

```
sudo systemctl status weather-tts      # состояние
sudo systemctl restart weather-tts     # перезапуск
sudo systemctl stop weather-tts        # остановить
journalctl -u weather-tts -f           # логи
```

Ручной запуск без systemd: `./start-tts.sh` (или `./start-tts.sh 9000`).

## Удаление

```
sudo systemctl disable --now weather-tts
sudo rm -f /etc/systemd/system/weather-tts.service
sudo rm -rf /opt/weather-tts
sudo systemctl daemon-reload
```

## Производительность

Orange Pi Zero 3W (4×Cortex-A53 1,5 ГГц) синтезирует заметно медленнее
ноутбука: первая фраза ~20–40 с, повтор из кэша — мгновенно. Это не мешает:
ESP32 ждёт `/warm` до 30 с, затем забирает готовый MP3.

## Файлы пакета

```
tts_server.py      сервер Piper (копия рабочего, без изменений)
install.sh         установка и сервис systemd
start-tts.sh       ручной запуск для диагностики
requirements.txt   зависимости Python
README.md          это описание
```

## Диагностика

| Симптом | Что проверить |
|---|---|
| `pip` не находит колёса | архитектура `uname -m` должна быть `aarch64`; Python 3.11–3.13 |
| Сервис не стартует | `journalctl -u weather-tts -n 50` |
| `/health` не отвечает | `systemctl status weather-tts`, порт 8088 не занят |
| ESP32 не находит | сервер на ПК остановлен; плата и Orange Pi в одной сети; в логе есть строка `mDNS:` |
| Синтез очень долгий | норма для H618 на первой фразе; последующие — из кэша |
| Нет места | `df -h` — нужно ~600 МБ |
