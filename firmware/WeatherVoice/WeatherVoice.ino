// ============================================================================
// WeatherVoice.ino
// ============================================================================
// НАЗНАЧЕНИЕ:
//   Голосовой информатор погоды на ESP32 с выходом на MAX98357A (I2S).
//   Погода берётся с открытого API open-meteo.com (без ключа, бесплатно).
//   Синтез речи — Piper: локальный нейросетевой TTS, запущенный на компьютере
//   в той же сети. ESP32 запрашивает GET /tts?text=... и получает WAV
//   (22050 Гц, моно, 16 бит), который декодируется AudioGeneratorWAV.
//   Веб-интерфейс на порту 80 позволяет выбрать город, озвучить погоду,
//   настроить громкость, адрес TTS-сервера и автоматическое оповещение.
//
// АППАРАТУРА (ESP32 + MAX98357A):
//   ESP32 GPIO26 -> MAX98357A BCLK
//   ESP32 GPIO25 -> MAX98357A LRC
//   ESP32 GPIO33 -> MAX98357A DIN
//   3V3 -> VIN, GND -> GND, SD_MODE -> VDD (только левый канал)
//   GAIN не подключать (9 дБ). Динамик 4-8 Ом на клеммы + / -.
//
// ВЕРСИЯ: 1.0.0
// ДАТА:   2026-12-11
// ============================================================================

#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <WebServer.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <ArduinoJson.h>
#include <ESP8266Audio.h>
#include <ESPmDNS.h>
#include <math.h>

#define VERSION "1.2.0"

// Имя платы в сети: http://local_prm_host.local
// То же имя запрашивается у роутера по DHCP и регистрируется через mDNS.
#define HOST_NAME "local_prm_host"

// Максимальное цифровое усиление. При 0,9 плата уходила в brownout на 99 %
// громкости: MAX98357A от 3,3 В просаживал питание. 0,6 — громко и стабильно.
#define MAX_GAIN 0.60f

// ============================================================================
// ПИНЫ
// ============================================================================

#define I2S_BCLK_PIN 26
#define I2S_LRC_PIN  25
#define I2S_DIN_PIN  33

// Встроенный синий светодиод большинства плат ESP32 (активный LOW).
#define LED_PIN 2

// Кнопка BOOT (GPIO0). Короткое нажатие — озвучить погоду сразу.
#define BTN_PIN 0

// ============================================================================
// ГОРОДА
// ============================================================================
// spoken — форма с предлогом в предложном/винительном падеже, чтобы фраза
// звучала естественно: «Погода в Минеральных Водах». Склонять названия
// программно не требуется — форма задана вручную.

struct City {
    const char* name;    // подпись в веб-интерфейсе
    const char* spoken;  // как произносить
    float lat;
    float lon;
};

static const City CITIES[] = {
    {"Минеральные Воды",  "в Минеральных Водах",   44.2103f, 43.1353f},
    {"Пятигорск",         "в Пятигорске",          44.0486f, 43.0594f},
    {"Кисловодск",        "в Кисловодске",         43.9052f, 42.7168f},
    {"Ставрополь",        "в Ставрополе",          45.0428f, 41.9734f},
    {"Краснодар",         "в Краснодаре",          45.0355f, 38.9753f},
    {"Сочи",              "в Сочи",                43.5855f, 39.7231f},
    {"Ростов-на-Дону",    "в Ростове-на-Дону",     47.2357f, 39.7015f},
    {"Владикавказ",       "во Владикавказе",       43.0367f, 44.6678f},
    {"Нальчик",           "в Нальчике",            43.4981f, 43.6178f},
    {"Махачкала",         "в Махачкале",           42.9849f, 47.5047f},
    {"Москва",            "в Москве",              55.7558f, 37.6173f},
    {"Санкт-Петербург",   "в Санкт-Петербурге",    59.9343f, 30.3351f},
    {"Казань",            "в Казани",              55.7963f, 49.1088f},
    {"Самара",            "в Самаре",              53.1959f, 50.1002f},
    {"Екатеринбург",      "в Екатеринбурге",       56.8389f, 60.6057f},
    {"Новосибирск",       "в Новосибирске",        55.0084f, 82.9357f}
};
static const int CITY_COUNT = (int)(sizeof(CITIES) / sizeof(CITIES[0]));

// ============================================================================
// НАСТРОЙКИ Wi-Fi (3 сети, при старте выбирается лучшая доступная)
// ============================================================================

#define MAX_NETS 3
struct NetCfg { char ssid[33]; char pass[65]; };
NetCfg nets[MAX_NETS] = {
    {"MyWiFi", ""},          // сеть 1 — основная, там компьютер с Piper
    {"", ""},                // сеть 2 — резерв
    {"", ""}                 // сеть 3 — резерв
};
// Пароль первой сети задаётся ниже в loadCfg() по умолчанию (см. netDefaultPass).
static const char* NET_DEFAULT_PASS[MAX_NETS] = {"", "", ""};

// ============================================================================
// ПОГОДА (последний успешный ответ open-meteo)
// ============================================================================

struct Weather {
    bool  valid;
    int   cityIdx;
    float temp;       // °C
    float feels;      // °C
    float tmin;       // °C (день)
    float tmax;       // °C (день)
    int   hum;        // %
    int   press;      // мм рт. ст.
    int   code;       // WMO
    int   wind;       // м/с
    int   wdir;       // градусы
    unsigned long at; // millis() момента получения
};

Weather weather = {false, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0};

// ============================================================================
// СОСТОЯНИЕ
// ============================================================================

Preferences prefs;

int curCity    = 0;
int volumePct  = 70;
int intervalMin = 0;     // 0 = автооповещение выключено

// Адрес локального синтезатора Piper (компьютер в той же сети).
char ttsHost[32] = "192.168.1.100";
int  ttsPort     = 8088;

volatile bool refreshRequest  = false;
volatile bool announceRequest = false;
volatile bool stopRequest     = false;
volatile bool speakingNow     = false;
volatile bool wifiRestartReq  = false;
volatile bool rebootRequest   = false;   // перезагрузка по кнопке из интерфейса

// Кнопка BOOT используется, только если на старте линия была подтянута вверх.
// Иначе (плата без кнопки или занятая линия) кнопка отключается, чтобы не
// запускать озвучку сразу после каждой загрузки.
bool btnArmed = false;

static portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;

char statusBuf[96]   = "Запуск…";
char lastTextBuf[1536] = "";
volatile int lastHttpCode = 0;

TaskHandle_t audioTaskHandle = NULL;
unsigned long lastSpokenAt = 0;
unsigned long bootAt = 0;

AudioOutputI2S* audioOut = NULL;
WebServer server(80);

// Предел размера одного MP3-куска (кусок речи ~15-20 с при 32 кбит/с).
#define TTS_MAX_BYTES (110 * 1024)

// ============================================================================
// ИСТОЧНИК ЗВУКА ИЗ ПАМЯТИ
// ============================================================================
// Сеть на объекте слабая (-85 дБм), и потоковое воспроизведение рвётся:
// HTTP-клиент библиотеки ждёт данные 5 секунд и сдаётся, музыка замолкает.
// Поэтому файл скачивается целиком в кучу и отдаётся декодеру из памяти —
// сетевые паузы больше не влияют на звук.

class AudioFileSourceRAM : public AudioFileSource {
public:
    AudioFileSourceRAM(uint8_t* data, size_t len) : buf(data), length(len), pos(0) {}

    uint32_t read(void* dst, uint32_t len) override {
        size_t left = length - pos;
        size_t n = (len < left) ? len : left;
        if (n) { memcpy(dst, buf + pos, n); pos += n; }
        return (uint32_t)n;
    }
    uint32_t readNonBlock(void* dst, uint32_t len) override { return read(dst, len); }

    bool seek(int32_t p, int dir) override {
        int64_t np = (dir == SEEK_SET) ? p : (dir == SEEK_CUR) ? (int64_t)pos + p
                                                              : (int64_t)length + p;
        if (np < 0) np = 0;
        if (np > (int64_t)length) np = length;
        pos = (size_t)np;
        return true;
    }
    bool close() override { return true; }
    bool isOpen() override { return true; }
    uint32_t getSize() override { return (uint32_t)length; }
    uint32_t getPos() override { return (uint32_t)pos; }

private:
    uint8_t* buf;
    size_t   length;
    size_t   pos;
};

// Прототипы
void setStatus(const char* s);
bool fetchWeatherOnce();
bool fetchWeather();
void speakChunked(const String& text);
void doAnnounce();
void warmTts(const String& text);
bool discoverTts();
void saveCfg();

// ============================================================================
// ВСПОМОГАТЕЛЬНОЕ: СТАТУС И ТЕКСТ (потокобезопасно)
// ============================================================================

// Копирование строки с обрезкой по границе UTF-8: иначе кириллица режется
// посередине символа и в интерфейсе появляется «ромбик» вместо буквы.
void copyUtf8(char* dst, size_t dstSize, const char* src) {
    size_t n = strlen(src);
    if (n >= dstSize) {
        n = dstSize - 1;
        while (n > 0 && ((unsigned char)src[n] & 0xC0) == 0x80) n--;
    }
    memcpy(dst, src, n);
    dst[n] = 0;
}

void setStatus(const char* s) {
    portENTER_CRITICAL(&mux);
    copyUtf8(statusBuf, sizeof(statusBuf), s);
    portEXIT_CRITICAL(&mux);
}

void setLastText(const String& s) {
    portENTER_CRITICAL(&mux);
    copyUtf8(lastTextBuf, sizeof(lastTextBuf), s.c_str());
    portEXIT_CRITICAL(&mux);
}

String getStatus() {
    char tmp[sizeof(statusBuf)];
    portENTER_CRITICAL(&mux);
    strcpy(tmp, statusBuf);
    portEXIT_CRITICAL(&mux);
    return String(tmp);
}

String getLastText() {
    char tmp[sizeof(lastTextBuf)];
    portENTER_CRITICAL(&mux);
    strcpy(tmp, lastTextBuf);
    portEXIT_CRITICAL(&mux);
    return String(tmp);
}

// ============================================================================
// РУССКИЕ ЧИСЛИТЕЛЬНЫЕ И СОГЛАСОВАНИЕ
// ============================================================================
// TTS читает цифры как «три», но род и падеж существительного выбрать не может.
// Поэтому число переводим в слова, а форму существительного подбираем по правилу
// «1 градус / 2-4 градуса / 5+ градусов» с учётом 11-14.

static const char* UNITS[] = {"ноль","один","два","три","четыре","пять",
                              "шесть","семь","восемь","девять"};
static const char* TEENS[] = {"десять","одиннадцать","двенадцать","тринадцать",
                              "четырнадцать","пятнадцать","шестнадцать",
                              "семнадцать","восемнадцать","девятнадцать"};
static const char* TENS[]  = {"","","двадцать","тридцать","сорок","пятьдесят",
                              "шестьдесят","семьдесят","восемьдесят","девяносто"};
static const char* HUNDREDS[] = {"","сто","двести","триста","четыреста","пятьсот",
                                 "шестьсот","семьсот","восемьсот","девятьсот"};

String numWord(int n) {
    if (n < 0) n = -n;
    if (n > 999) n = 999;
    if (n < 10) return String(UNITS[n]);
    if (n < 20) return String(TEENS[n - 10]);

    if (n >= 100) {
        int h = n / 100;
        int r = n % 100;
        String s = String(HUNDREDS[h]);
        if (r == 0) return s;
        if (r < 10) return s + " " + UNITS[r];
        if (r < 20) return s + " " + TEENS[r - 10];
        int t2 = r / 10, u2 = r % 10;
        if (u2 == 0) return s + " " + TENS[t2];
        return s + " " + TENS[t2] + " " + UNITS[u2];
    }

    int t = n / 10, u = n % 10;
    if (u == 0) return String(TENS[t]);
    return String(TENS[t]) + " " + UNITS[u];
}

// Родительный падеж: «от минус трёх до плюс пяти градусов».
static const char* GEN_UNITS[] = {"нуля","одного","двух","трёх","четырёх","пяти",
                                  "шести","семи","восьми","девяти"};
static const char* GEN_TEENS[] = {"десяти","одиннадцати","двенадцати","тринадцати",
                                  "четырнадцати","пятнадцати","шестнадцати",
                                  "семнадцати","восемнадцати","девятнадцати"};
static const char* GEN_TENS[]  = {"","","двадцати","тридцати","сорока","пятидесяти",
                                  "шестидесяти","семидесяти","восьмидесяти","девяноста"};

String genNumWord(int n) {
    if (n < 0) n = -n;
    if (n > 99) n = 99;
    if (n < 10) return String(GEN_UNITS[n]);
    if (n < 20) return String(GEN_TEENS[n - 10]);
    int t = n / 10, u = n % 10;
    if (u == 0) return String(GEN_TENS[t]);
    return String(GEN_TENS[t]) + " " + GEN_UNITS[u];
}

// «минус трёх» / «плюс пяти» — для диапазона дневных температур.
String tempRange(int v) {
    int r = (int)lroundf((float)v);
    String s = (r < 0) ? "минус " : "плюс ";
    s += genNumWord(abs(r));
    return s;
}

String plural(int n, const char* one, const char* few, const char* many) {
    int a = abs(n) % 100;
    int b = abs(n) % 10;
    if (a > 10 && a < 20) return String(many);
    if (b == 1) return String(one);
    if (b >= 2 && b <= 4) return String(few);
    return String(many);
}

// «минус три градуса»
String tempPhrase(float v) {
    int r = (int)lroundf(v);
    int a = abs(r);
    String s;
    if (r < 0) s = "минус ";
    s += numWord(a);
    s += " ";
    s += plural(a, "градус", "градуса", "градусов");
    return s;
}

// Код WMO -> русское описание
String weatherRu(int c) {
    switch (c) {
        case 0:  return "ясно";
        case 1:  return "преимущественно ясно";
        case 2:  return "переменная облачность";
        case 3:  return "пасмурно";
        case 45: case 48: return "туман";
        case 51: return "слабая морось";
        case 53: return "морось";
        case 55: return "сильная морось";
        case 56: case 57: return "ледяная морось";
        case 61: return "небольшой дождь";
        case 63: return "дождь";
        case 65: return "сильный дождь";
        case 66: case 67: return "ледяной дождь";
        case 71: return "небольшой снег";
        case 73: return "снег";
        case 75: return "сильный снег";
        case 77: return "снежная крупа";
        case 80: return "небольшой ливень";
        case 81: return "ливень";
        case 82: return "сильный ливень";
        case 85: case 86: return "снегопад";
        case 95: return "гроза";
        case 96: case 99: return "гроза с градом";
        default: return "без осадков";
    }
}

// Направление ветра по 8 румбам
String windDirRu(int deg) {
    static const char* dirs[] = {"северный","северо-восточный","восточный",
                                 "юго-восточный","южный","юго-западный",
                                 "западный","северо-западный"};
    int i = (int)((deg + 22) / 45) % 8;
    if (i < 0) i += 8;
    return String(dirs[i]);
}

// ============================================================================
// URL-КОДИРОВАНИЕ (UTF-8 -> %XX)
// ============================================================================

String urlEncode(const String& s) {
    static const char* hex = "0123456789ABCDEF";
    String out;
    out.reserve(s.length() * 3);
    const uint8_t* p = (const uint8_t*)s.c_str();
    for (size_t i = 0; i < s.length(); i++) {
        uint8_t c = p[i];
        if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
            (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.' || c == '~') {
            out += (char)c;
        } else {
            out += '%';
            out += hex[c >> 4];
            out += hex[c & 0x0F];
        }
    }
    return out;
}

// ============================================================================
// ЗАГРУЗКА ПОГОДЫ (open-meteo, HTTPS)
// ============================================================================
// TLS нужен только на время запроса; после http.end() и client.stop()
// память освобождается, и она снова доступна MP3-декодеру.

// Один запрос к open-meteo. Может упасть: сервис изредка отвечает 503
// или обрывает TLS-соединение — поэтому вызывается через fetchWeather().
bool fetchWeatherOnce() {
    setStatus("Запрос погоды…");

    float lat = CITIES[curCity].lat;
    float lon = CITIES[curCity].lon;

    String url = "https://api.open-meteo.com/v1/forecast?latitude=";
    url += String(lat, 4);
    url += "&longitude=";
    url += String(lon, 4);
    url += "&current=temperature_2m,apparent_temperature,relative_humidity_2m,"
           "precipitation,weather_code,wind_speed_10m,wind_direction_10m,pressure_msl";
    url += "&daily=temperature_2m_max,temperature_2m_min";
    url += "&timezone=Europe%2FMoscow&wind_speed_unit=ms&forecast_days=1";

    WiFiClientSecure client;
    client.setInsecure();          // сертификат не проверяем: нужен только прогноз
    client.setTimeout(9);

    HTTPClient http;
    http.setTimeout(9000);
    http.setConnectTimeout(9000);
    http.setReuse(false);

    if (!http.begin(client, url)) {
        setStatus("HTTP: нет соединения");
        return false;
    }

    int code = http.GET();
    lastHttpCode = code;
    if (code != 200) {
        http.end();
        client.stop();
        Serial.printf("Погода: HTTP %d\n", code);
        setStatus("Погода: ошибка сети");
        return false;
    }

    String payload = http.getString();
    http.end();
    client.stop();

    JsonDocument doc;
    DeserializationError err = deserializeJson(doc, payload);
    if (err) {
        Serial.printf("Погода: JSON %s\n", err.c_str());
        setStatus("Погода: ошибка данных");
        return false;
    }

    JsonObject cur = doc["current"];
    if (cur.isNull()) {
        setStatus("Погода: пустой ответ");
        return false;
    }

    Weather w;
    w.valid    = true;
    w.cityIdx  = curCity;
    w.temp     = cur["temperature_2m"] | 0.0f;
    w.feels    = cur["apparent_temperature"] | 0.0f;
    w.hum      = cur["relative_humidity_2m"] | 0;
    w.code     = cur["weather_code"] | 3;
    w.wind     = (int)lroundf(cur["wind_speed_10m"] | 0.0f);
    w.wdir     = cur["wind_direction_10m"] | 0;
    w.press    = (int)lroundf((cur["pressure_msl"] | 1013.0f) * 0.750062f);
    w.tmin     = doc["daily"]["temperature_2m_min"][0] | w.temp;
    w.tmax     = doc["daily"]["temperature_2m_max"][0] | w.temp;
    w.at       = millis();

    weather = w;

    Serial.printf("Погода: %s %.1f C, %s, ветер %d м/с %s, %d%%, %d мм\n",
                  CITIES[curCity].name, w.temp, weatherRu(w.code).c_str(),
                  w.wind, windDirRu(w.wdir).c_str(), w.hum, w.press);

    setStatus("Погода получена");
    return true;
}

// До трёх попыток подряд: одна неудача больше не оставляет плату
// в состоянии «ошибка сети» — она повторяет запрос через 1,5 с.
bool fetchWeather() {
    for (int attempt = 1; attempt <= 3; attempt++) {
        if (fetchWeatherOnce()) return true;
        if (attempt < 3) {
            Serial.printf("Погода: повтор %d из 3\n", attempt + 1);
            setStatus("Погода: повтор…");
            delay(1500);
        }
    }
    setStatus("Погода: ошибка сети");
    return false;
}

// ============================================================================
// ТЕКСТ ДЛЯ ОЗВУЧКИ
// ============================================================================

String buildSpeechText() {
    String s = "Погода ";
    s += CITIES[weather.cityIdx].spoken;
    s += ". Сейчас ";
    s += tempPhrase(weather.temp);
    s += ", ";
    s += weatherRu(weather.code);
    s += ". Ощущается как ";
    s += tempPhrase(weather.feels);
    s += ". Ветер ";
    s += windDirRu(weather.wdir);
    s += ", ";
    s += numWord(weather.wind);
    s += " ";
    s += plural(weather.wind, "метр", "метра", "метров");
    s += " в секунду. Влажность ";
    s += numWord(weather.hum);
    s += " ";
    s += plural(weather.hum, "процент", "процента", "процентов");
    s += ". Давление ";
    s += numWord(weather.press);
    s += " ";
    s += plural(weather.press, "миллиметр", "миллиметра", "миллиметров");
    s += " ртутного столба. Днём от ";
    s += tempRange((int)lroundf(weather.tmin));
    s += " до ";
    s += tempRange((int)lroundf(weather.tmax));
    s += " ";
    s += plural((int)lroundf(weather.tmax), "градуса", "градусов", "градусов");
    s += ".";
    return s;
}

// ============================================================================
// СИНТЕЗ И ВОСПРОИЗВЕДЕНИЕ
// ============================================================================
// Piper работает на компьютере и отдаёт готовый WAV по HTTP:
//   GET http://<IP>:<порт>/tts?text=<фраза>
// ESP32 только запрашивает файл и проигрывает его через I2S. Длинную фразу
// делим на куски, чтобы не переполнять буфер и укладываться в лимит сервера.

String ttsUrl(const String& text) {
    String u = "http://";
    u += ttsHost;
    u += ":";
    u += String(ttsPort);
    u += "/tts.mp3?text=";
    u += urlEncode(text);
    return u;
}

// Скачивание файла целиком в кучу. Возвращает буфер (освобождать free())
// или nullptr. Длинный таймаут: первый синтез на компьютере занимает секунды.
uint8_t* ttsDownload(const String& url, size_t* outLen) {
    WiFiClient c;
    HTTPClient http;
    http.setTimeout(25000);
    http.setConnectTimeout(10000);
    http.setReuse(false);

    if (!http.begin(c, url)) {
        Serial.println("TTS: begin() не удался");
        return nullptr;
    }

    int code = http.GET();
    if (code != 200) {
        Serial.printf("TTS: HTTP %d\n", code);
        http.end();
        c.stop();
        return nullptr;
    }

    int len = http.getSize();
    if (len <= 0 || len > TTS_MAX_BYTES) {
        Serial.printf("TTS: размер %d не подходит\n", len);
        http.end();
        c.stop();
        return nullptr;
    }
    if (ESP.getFreeHeap() < (size_t)len + 45000) {
        Serial.println("TTS: мало памяти под файл");
        http.end();
        c.stop();
        return nullptr;
    }

    uint8_t* buf = (uint8_t*)malloc(len);
    if (!buf) { http.end(); c.stop(); return nullptr; }

    WiFiClient* s = http.getStreamPtr();
    size_t got = 0;
    unsigned long lastData = millis();

    while (got < (size_t)len) {
        int avail = s->available();
        if (avail > 0) {
            int n = (int)min((size_t)avail, (size_t)len - got);
            int r = s->read(buf + got, n);
            if (r > 0) { got += r; lastData = millis(); }
        } else {
            if (!s->connected()) break;
            if (millis() - lastData > 15000UL) break;
            delay(2);
        }
    }

    http.end();
    c.stop();

    if (got != (size_t)len) {
        Serial.printf("TTS: недокачано %u из %d\n", (unsigned)got, len);
        free(buf);
        return nullptr;
    }

    *outLen = got;
    return buf;
}

// Поиск синтезатора Piper в локальной сети через mDNS.
// Компьютер объявляет сервис _weathertts._tcp и сам сообщает свой адрес,
// поэтому ESP32 не зависит от того, какой IP выдан компьютеру в этой сети.
bool discoverTts() {
    int n = MDNS.queryService("weathertts", "tcp");
    if (n <= 0) {
        Serial.println("Поиск Piper: не найден");
        return false;
    }

    IPAddress ip = MDNS.address(0);
    uint16_t port = MDNS.port(0);
    if (ip == IPAddress(0, 0, 0, 0)) {
        Serial.println("Поиск Piper: пустой адрес");
        return false;
    }

    String s = ip.toString();
    strncpy(ttsHost, s.c_str(), sizeof(ttsHost) - 1);
    ttsHost[sizeof(ttsHost) - 1] = 0;
    ttsPort = port ? port : 8088;
    saveCfg();

    Serial.printf("Поиск Piper: найден %s:%d\n", ttsHost, ttsPort);
    return true;
}

bool speakOne(const String& text) {
    warmTts(text);                       // синтез в кэш сервера (короткий ответ)
    String url = ttsUrl(text);
    Serial.printf("TTS(%u): MP3 %s\n", (unsigned)text.length(), url.c_str());

    size_t len = 0;
    uint8_t* data = ttsDownload(url, &len);
    if (!data) {
        // Сервер мог переехать в другую сеть вместе с компьютером — ищем заново.
        Serial.println("TTS: файл не получен, ищу Piper в сети");
        if (discoverTts()) {
            url = ttsUrl(text);
            Serial.printf("TTS: повтор на %s:%d\n", ttsHost, ttsPort);
            warmTts(text);
            data = ttsDownload(url, &len);
        }
    }
    if (!data) {
        Serial.println("TTS: файл не получен");
        return false;
    }
    Serial.printf("TTS: %u байт, свободно %u\n", (unsigned)len, (unsigned)ESP.getFreeHeap());

    AudioFileSourceRAM src(data, len);
    AudioGeneratorMP3 mp3;

    if (!mp3.begin(&src, audioOut)) {
        Serial.println("TTS: MP3 не распознан");
        mp3.stop();
        free(data);
        return false;
    }

    setStatus("Озвучка…");
    while (mp3.isRunning()) {
        if (stopRequest) break;
        if (!mp3.loop()) mp3.stop();
        delay(1);              // отдаём такт IDLE, иначе срабатывает watchdog
    }
    mp3.stop();

    free(data);
    return true;
}

// Прогрев кэша на стороне Piper: сервер синтезирует фразу и запоминает её.
// Нужен потому, что HTTP-клиент библиотеки ждёт ответ 5 секунд, а первый
// синтез длинной фразы занимает больше. После прогрева WAV отдаётся сразу.
void warmTts(const String& text) {
    WiFiClient c;
    HTTPClient http;
    http.setTimeout(30000);
    http.setConnectTimeout(8000);

    String u = "http://";
    u += ttsHost;
    u += ":";
    u += String(ttsPort);
    u += "/warm?text=";
    u += urlEncode(text);

    if (!http.begin(c, u)) return;
    int code = http.GET();
    http.end();
    c.stop();
    Serial.printf("TTS warm: HTTP %d\n", code);
}

// Режем текст на куски <= 150 символов по последнему знаку препинания.
void speakChunked(const String& text) {
    const int MAXLEN = 250;
    int pos = 0;
    int total = (int)text.length();

    while (pos < total) {
        if (stopRequest) break;

        int remain = total - pos;
        int len = (remain > MAXLEN) ? MAXLEN : remain;

        if (len < remain) {
            int cut = -1;
            for (int k = pos + len; k > pos + 30; k--) {
                char c = text.charAt(k);
                if (c == '.' || c == ',' || c == '!' || c == '?' || c == ';' || c == ':') {
                    cut = k;
                    break;
                }
            }
            if (cut < 0) {
                for (int k = pos + len; k > pos + 30; k--) {
                    if (text.charAt(k) == ' ') { cut = k; break; }
                }
            }
            if (cut > pos) len = cut - pos + 1;
        }

        String part = text.substring(pos, pos + len);
        part.trim();
        pos += len;
        if (part.length() < 2) continue;

        setStatus("Синтез речи…");
        if (!speakOne(part)) {
            delay(600);
            if (!stopRequest && !speakOne(part)) {
                setStatus("TTS недоступен");
                Serial.println("TTS: два запроса подряд не удались");
                return;
            }
        }
    }
}

void doAnnounce() {
    if (WiFi.status() != WL_CONNECTED) {
        setStatus("Нет Wi-Fi");
        return;
    }

    speakingNow = true;
    stopRequest = false;

    bool needFetch = !weather.valid ||
                     weather.cityIdx != curCity ||
                     (millis() - weather.at > 300000UL);

    if (needFetch) {
        if (!fetchWeather()) {
            speakingNow = false;
            return;
        }
    }

    String text = buildSpeechText();
    setLastText(text);
    Serial.printf("Фраза: %s\n", text.c_str());

    speakChunked(text);

    if (!stopRequest) setStatus("Готово");
    stopRequest = false;
    speakingNow = false;
    lastSpokenAt = millis();
}

// ============================================================================
// ЗАДАЧА ЗВУКА (ядро 0) — сеть, синтез, декодирование
// ============================================================================
// Всё, что блокирует (TLS-запрос погоды, HTTP-стрим TTS, декодирование MP3),
// выполняется здесь, чтобы веб-сервер в loop() оставался отзывчивым.

void taskAudio(void* param) {
    for (;;) {
        if (wifiRestartReq) {
            wifiRestartReq = false;
            WiFi.disconnect(true);
            delay(500);
            WiFi.begin(nets[0].ssid, nets[0].pass);
        }

        if (refreshRequest && !speakingNow) {
            refreshRequest = false;
            fetchWeather();
        }

        if (announceRequest && !speakingNow) {
            announceRequest = false;
            doAnnounce();
        }

        // Автооповещение по интервалу.
        if (intervalMin > 0 && !speakingNow && WiFi.status() == WL_CONNECTED) {
            unsigned long iv = (unsigned long)intervalMin * 60000UL;
            if (lastSpokenAt != 0 && millis() - lastSpokenAt >= iv) {
                announceRequest = true;
            }
        }

        // Если погоду получить не удалось, повторяем раз в 30 секунд,
        // пока не появится связь или пользователь не сменит город.
        static unsigned long lastAutoFetch = 0;
        if (!weather.valid && !speakingNow && !refreshRequest &&
            WiFi.status() == WL_CONNECTED && millis() - lastAutoFetch > 30000UL) {
            lastAutoFetch = millis();
            refreshRequest = true;
        }

        vTaskDelay(pdMS_TO_TICKS(50));
    }
}

// ============================================================================
// НАСТРОЙКИ (NVS)
// ============================================================================

void saveCfg() {
    prefs.putInt("city", curCity);
    prefs.putInt("vol", volumePct);
    prefs.putInt("iv", intervalMin);
    prefs.putString("thost", ttsHost);
    prefs.putInt("tport", ttsPort);
    for (int i = 0; i < MAX_NETS; i++) {
        prefs.putString((String("s") + i).c_str(), nets[i].ssid);
        prefs.putString((String("p") + i).c_str(), nets[i].pass);
    }
}

void loadCfg() {
    prefs.begin("weather", false);
    curCity     = prefs.getInt("city", 0);
    volumePct   = prefs.getInt("vol", 70);
    intervalMin = prefs.getInt("iv", 0);

    String th = prefs.getString("thost", ttsHost);
    strncpy(ttsHost, th.c_str(), sizeof(ttsHost) - 1);
    ttsHost[sizeof(ttsHost) - 1] = 0;
    ttsPort = prefs.getInt("tport", 8088);

    for (int i = 0; i < MAX_NETS; i++) {
        String ds = String("s") + i;
        String dp = String("p") + i;
        String s = prefs.getString(ds.c_str(), nets[i].ssid);
        String p = prefs.getString(dp.c_str(), NET_DEFAULT_PASS[i]);
        strncpy(nets[i].ssid, s.c_str(), sizeof(nets[i].ssid) - 1);
        strncpy(nets[i].pass, p.c_str(), sizeof(nets[i].pass) - 1);
    }

    if (curCity < 0 || curCity >= CITY_COUNT) curCity = 0;
    if (volumePct < 0) volumePct = 0;
    if (volumePct > 100) volumePct = 100;
}

// ============================================================================
// WI-FI
// ============================================================================

bool tryConnect(const char* ssid, const char* pass, unsigned long timeoutMs) {
    Serial.printf("Wi-Fi: %s ... ", ssid);
    WiFi.begin(ssid, pass);
    unsigned long t0 = millis();
    while (millis() - t0 < timeoutMs) {
        if (WiFi.status() == WL_CONNECTED) return true;
        delay(200);
    }
    return false;
}

void connectWiFi() {
    WiFi.mode(WIFI_STA);
    WiFi.setHostname(HOST_NAME);       // имя платы в сети (DHCP + mDNS)
    WiFi.setSleep(false);
    WiFi.disconnect(true);
    delay(200);

    // Жёсткий порядок: сеть №1 — основная (там стоит компьютер с Piper),
    // остальные только как резерв. Раньше выбиралась самая сильная по RSSI,
    // из-за чего плата уходила в соседнюю сеть без доступа к серверу.
    for (int i = 0; i < MAX_NETS; i++) {
        if (strlen(nets[i].ssid) == 0) continue;
        if (tryConnect(nets[i].ssid, nets[i].pass, 15000)) {
            Serial.printf("OK, IP %s, %d dBm\n", WiFi.localIP().toString().c_str(), WiFi.RSSI());
            return;
        }
        Serial.println("не удалось");
        WiFi.disconnect(true);
        delay(300);
    }

    // Резерв: точка доступа, чтобы интерфейс оставался доступен.
    Serial.println("Wi-Fi: сетей нет, поднимаю точку доступа");
    WiFi.mode(WIFI_AP);
    WiFi.softAP("WeatherESP32", "12345678");
    setStatus("Точка доступа WeatherESP32");
}

// ============================================================================
// ВЕБ-ИНТЕРФЕЙС
// ============================================================================

static const char INDEX_HTML[] PROGMEM = R"rawliteral(<!DOCTYPE html>
<html lang="ru"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Погода · ESP32</title>
<style>
:root{--bg:#0d1117;--card:#161d27;--line:#243040;--txt:#e6edf3;--dim:#8b98a9;--acc:#4cc2ff}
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
select{background:#101823;color:var(--txt);border:1px solid var(--line);border-radius:10px;padding:8px;font-family:inherit}
.wifi{display:grid;grid-template-columns:1fr 1fr auto;gap:8px;margin-top:6px}
.wifi input{background:#101823;color:var(--txt);border:1px solid var(--line);border-radius:10px;padding:8px 10px;font-family:inherit;font-size:13px;width:100%}
.ttsrow{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.ttsrow input{background:#101823;color:var(--txt);border:1px solid var(--line);border-radius:10px;padding:8px 10px;font-family:inherit;font-size:13px}
.ttsrow .ip{width:150px}.ttsrow .pt{width:80px}
footer{color:var(--dim);font-size:12px;text-align:center;margin-top:6px}
@media(max-width:640px){.grid{grid-template-columns:repeat(2,1fr)}.chips{grid-template-columns:repeat(2,1fr)}.temp{font-size:44px}.wifi{grid-template-columns:1fr 1fr}}
</style></head><body>
<div class="wrap">
<header>
  <div class="brand">ПОГОДА<small>ESP32 · голос</small></div>
  <div class="pills"><span class="pill" id="pRssi">Wi-Fi</span><span class="pill" id="pHeap">HEAP</span></div>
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
    <div class="cell"><span class="lbl">Состояние</span><b id="status">—</b></div>
  </div>
  <div class="actions">
    <button class="btn primary" onclick="say()">Озвучить сейчас</button>
    <button class="btn" onclick="refresh()">Обновить погоду</button>
    <button class="btn ghost" onclick="stopAll()">Стоп</button>
    <button class="btn ghost" onclick="reboot()">Перезагрузка</button>
  </div>
  <div class="said" id="said"></div>
</section>

<section class="card"><h3>Город</h3><div class="chips" id="chips"></div></section>

<section class="card"><h3>Озвучка</h3>
  <div class="row"><label>Громкость <b id="volv">70%</b></label>
    <input type="range" min="0" max="100" id="vol" oninput="setVol(this.value)"></div>
  <div class="row"><label>Автооповещение</label>
    <select id="iv" onchange="setIv(this.value)">
      <option value="0">выключено</option>
      <option value="15">каждые 15 минут</option>
      <option value="30">каждые 30 минут</option>
      <option value="60">каждый час</option>
      <option value="120">каждые 2 часа</option>
    </select></div>
</section>

<section class="card"><h3>Сервер синтеза (Piper на компьютере)</h3>
  <div class="ttsrow">
    <input class="ip" id="thost" placeholder="192.168.1.10">
    <input class="pt" id="tport" placeholder="8088">
    <button class="btn" onclick="saveTts()">Сохранить</button>
    <button class="btn ghost" onclick="findTts()">Найти в сети</button>
    <button class="btn ghost" onclick="testTts()">Проверить звук</button>
  </div>
  <div class="said">Синтезатор ищется в сети автоматически (mDNS). Запуск на ПК: tts-server\start-tts.cmd</div>
</section>

<section class="card"><h3>Wi-Fi сети (по приоритету)</h3>
  <div id="wifi"></div>
  <div class="actions"><button class="btn" onclick="saveWifi()">Сохранить и переподключиться</button></div>
</section>

<footer>ESP32 · <span id="fIp">—</span> · v<span id="fVer">—</span> · работает <span id="fUp">—</span></footer>
</div>
<script>
var chipsBuilt=false, nets=[];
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
  q("status").textContent=s.status;
  q("said").textContent=s.said?("«"+s.said+"»"):"";
  q("pRssi").textContent="Wi-Fi "+s.rssi+" dBm";
  q("pHeap").textContent="HEAP "+Math.round(s.heap/1024)+" КБ";
  q("fIp").textContent=s.ip; q("fVer").textContent=s.ver; q("fUp").textContent=fmt(s.up);
  q("volv").textContent=s.vol+"%";
  if(document.activeElement!==q("vol")) q("vol").value=s.vol;
  q("iv").value=String(s.iv);
  if(document.activeElement!==q("thost")) q("thost").value=s.thost;
  if(document.activeElement!==q("tport")) q("tport").value=s.tport;
  if(!chipsBuilt){ build(s.cities,s.idx); chipsBuilt=true;
    nets=s.nets; var w=q("wifi"); w.innerHTML="";
    nets.forEach(function(n,i){
      var a=document.createElement("input"); a.value=n.s; a.placeholder="SSID "+i; a.id="ws"+i;
      var b=document.createElement("input"); b.type="password"; b.placeholder="пароль"; b.id="wp"+i;
      w.appendChild(a); w.appendChild(b);
    });
  } else {
    var cs=document.querySelectorAll(".chip");
    for(var i=0;i<cs.length;i++) cs[i].classList.toggle("on", +cs[i].dataset.i===s.idx);
  }
 }catch(e){ q("status").textContent="нет связи"; }
}
function build(list,idx){var box=q("chips");box.innerHTML="";list.forEach(function(c){
 var b=document.createElement("button");b.className="chip"+(c.i===idx?" on":"");b.dataset.i=c.i;
 b.textContent=c.n;b.onclick=function(){pick(c.i)};box.appendChild(b);});}
async function pick(i){
 var cs=document.querySelectorAll(".chip");
 for(var k=0;k<cs.length;k++) cs[k].classList.remove("on");
 var b=document.querySelector('.chip[data-i="'+i+'"]'); if(b) b.classList.add("on");
 q("status").textContent="выбор города…";
 await fetch("/api/city?i="+i); load();
}
async function say(){ q("status").textContent="озвучивание…"; await fetch("/api/say"); load(); }
async function refresh(){ q("status").textContent="обновление…"; await fetch("/api/refresh"); setTimeout(load,1500); }
async function stopAll(){ await fetch("/api/stop"); load(); }
async function reboot(){
 if(!confirm("Перезагрузить плату? Озвучка прервётся примерно на 20 секунд.")) return;
 q("state").textContent="перезагрузка…";
 try { await fetch("/api/reboot"); } catch(e) {}
 setTimeout(load, 20000);
}
var vt;
function setVol(v){ q("volv").textContent=v+"%"; clearTimeout(vt); vt=setTimeout(function(){fetch("/api/volume?v="+v)},250); }
function setIv(v){ fetch("/api/interval?m="+v); }
function saveTts(){
 q("status").textContent="сохранение адреса Piper…";
 fetch("/api/tts?host="+encodeURIComponent(q("thost").value)+"&port="+encodeURIComponent(q("tport").value))
   .then(function(){ q("status").textContent="адрес сохранён"; load(); });
}
function testTts(){ q("status").textContent="проверка звука…"; fetch("/api/say"); setTimeout(load,2500); }
async function findTts(){
 q("status").textContent="поиск синтезатора…";
 try{
   var r=await fetch("/api/discover"); var j=await r.json();
   q("thost").value=j.host; q("tport").value=j.port;
   q("status").textContent = j.ok ? ("найден " + j.host + ":" + j.port) : "синтезатор не найден";
 }catch(e){ q("status").textContent="ошибка поиска"; }
 load();
}
function saveWifi(){
 var u="/api/wifi";
 for(var i=0;i<3;i++){ u+="&s"+i+"="+encodeURIComponent(q("ws"+i).value)+"&p"+i+"="+encodeURIComponent(q("wp"+i).value); }
 q("status").textContent="сохранение Wi-Fi…";
 fetch(u).then(function(){setTimeout(load,3000)});
}
setInterval(load,2500); load();
</script></body></html>)rawliteral";

void handleRoot() {
    server.send_P(200, "text/html; charset=utf-8", INDEX_HTML);
}

void handleState() {
    JsonDocument d;
    d["city"]  = CITIES[curCity].name;
    d["idx"]   = curCity;
    d["valid"] = weather.valid;
    d["temp"]  = weather.valid ? weather.temp  : 0;
    d["feels"] = weather.valid ? weather.feels : 0;
    d["tmin"]  = weather.valid ? weather.tmin  : 0;
    d["tmax"]  = weather.valid ? weather.tmax  : 0;
    d["hum"]   = weather.valid ? weather.hum   : 0;
    d["press"] = weather.valid ? weather.press : 0;
    d["wind"]  = weather.valid ? weather.wind  : 0;
    d["wdir"]  = weather.valid ? windDirRu(weather.wdir) : "";
    d["desc"]  = weather.valid ? weatherRu(weather.code) : "";
    d["vol"]   = volumePct;
    d["iv"]    = intervalMin;
    d["status"] = getStatus();
    d["said"]  = getLastText();
    d["speaking"] = speakingNow ? 1 : 0;
    d["ip"]    = WiFi.isConnected() ? WiFi.localIP().toString()
                                    : WiFi.softAPIP().toString();
    d["rssi"]  = WiFi.isConnected() ? WiFi.RSSI() : 0;
    d["heap"]  = ESP.getFreeHeap();
    d["up"]    = (millis() - bootAt) / 1000;
    d["ver"]   = VERSION;
    d["thost"] = ttsHost;
    d["tport"] = ttsPort;

    JsonArray arr = d["cities"].to<JsonArray>();
    for (int i = 0; i < CITY_COUNT; i++) {
        JsonObject o = arr.add<JsonObject>();
        o["i"] = i;
        o["n"] = CITIES[i].name;
    }

    JsonArray wn = d["nets"].to<JsonArray>();
    for (int i = 0; i < MAX_NETS; i++) {
        JsonObject o = wn.add<JsonObject>();
        o["s"] = nets[i].ssid;
    }

    String out;
    serializeJson(d, out);
    server.send(200, "application/json; charset=utf-8", out);
}

void handleCity() {
    if (server.hasArg("i")) {
        int i = server.arg("i").toInt();
        if (i >= 0 && i < CITY_COUNT && i != curCity) {
            curCity = i;
            weather.valid = false;
            saveCfg();
            refreshRequest = true;
        }
    }
    server.send(200, "application/json", "{\"ok\":1}");
}

void handleSay() {
    announceRequest = true;
    server.send(200, "application/json", "{\"ok\":1}");
}

void handleRefresh() {
    refreshRequest = true;
    server.send(200, "application/json", "{\"ok\":1}");
}

void handleStop() {
    stopRequest = true;
    server.send(200, "application/json", "{\"ok\":1}");
}

// Перезагрузка по кнопке. Ответ отправляется сразу, сама перезагрузка
// выполняется в loop() через паузу — так браузер успевает получить ответ.
void handleReboot() {
    server.send(200, "application/json", "{\"ok\":1}");
    rebootRequest = true;
}

void handleVolume() {
    if (server.hasArg("v")) {
        int v = server.arg("v").toInt();
        if (v < 0) v = 0;
        if (v > 100) v = 100;
        volumePct = v;
        if (audioOut) audioOut->SetGain((float)volumePct / 100.0f * MAX_GAIN);
        saveCfg();
    }
    server.send(200, "application/json", "{\"ok\":1}");
}

void handleInterval() {
    if (server.hasArg("m")) {
        int m = server.arg("m").toInt();
        if (m < 0) m = 0;
        intervalMin = m;
        lastSpokenAt = millis();
        saveCfg();
    }
    server.send(200, "application/json", "{\"ok\":1}");
}

void handleWifi() {
    for (int i = 0; i < MAX_NETS; i++) {
        String ks = String("s") + i;
        String kp = String("p") + i;
        if (server.hasArg(ks)) {
            String s = server.arg(ks);
            s.trim();
            if (s.length() > 0) {
                strncpy(nets[i].ssid, s.c_str(), sizeof(nets[i].ssid) - 1);
                nets[i].ssid[sizeof(nets[i].ssid) - 1] = 0;
            }
        }
        if (server.hasArg(kp)) {
            String p = server.arg(kp);
            if (p.length() > 0) {
                strncpy(nets[i].pass, p.c_str(), sizeof(nets[i].pass) - 1);
                nets[i].pass[sizeof(nets[i].pass) - 1] = 0;
            }
        }
    }
    saveCfg();
    server.send(200, "application/json", "{\"ok\":1}");
}

void handleTts() {
    if (server.hasArg("host")) {
        String h = server.arg("host");
        h.trim();
        if (h.length() > 0) {
            strncpy(ttsHost, h.c_str(), sizeof(ttsHost) - 1);
            ttsHost[sizeof(ttsHost) - 1] = 0;
        }
    }
    if (server.hasArg("port")) {
        int p = server.arg("port").toInt();
        if (p > 0 && p < 65536) ttsPort = p;
    }
    saveCfg();
    server.send(200, "application/json", "{\"ok\":1}");
}

// Ручной поиск синтезатора из интерфейса.
void handleDiscover() {
    bool ok = discoverTts();
    String out = "{\"ok\":";
    out += ok ? "1" : "0";
    out += ",\"host\":\"";
    out += ttsHost;
    out += "\",\"port\":";
    out += String(ttsPort);
    out += "}";
    server.send(200, "application/json", out);
}

void handleNotFound() {
    server.send(404, "text/plain; charset=utf-8", "Не найдено");
}

void setupWebServer() {
    server.on("/", handleRoot);
    server.on("/api/state", handleState);
    server.on("/api/city", handleCity);
    server.on("/api/say", handleSay);
    server.on("/api/refresh", handleRefresh);
    server.on("/api/stop", handleStop);
    server.on("/api/reboot", handleReboot);
    server.on("/api/volume", handleVolume);
    server.on("/api/interval", handleInterval);
    server.on("/api/wifi", handleWifi);
    server.on("/api/tts", handleTts);
    server.on("/api/discover", handleDiscover);
    server.on("/favicon.ico", []() { server.send(204, "text/plain", ""); });
    server.onNotFound(handleNotFound);
    server.begin();
    Serial.println("Веб-сервер: порт 80");
}

// ============================================================================
// SETUP / LOOP
// ============================================================================

void setup() {
    Serial.begin(115200);
    delay(300);
    bootAt = millis();

    Serial.println();
    Serial.println("=== WeatherVoice v" VERSION " ===");

    // Причина предыдущего сброса: brownout означает просадку питания
    // (громкий звук при слабом БП), panic — ошибку программы.
    esp_reset_reason_t reason = esp_reset_reason();
    const char* reasonText = "неизвестно";
    switch (reason) {
        case ESP_RST_POWERON:  reasonText = "включение питания"; break;
        case ESP_RST_EXT:      reasonText = "внешний сброс"; break;
        case ESP_RST_SW:       reasonText = "перезагрузка по команде"; break;
        case ESP_RST_PANIC:    reasonText = "сбой программы"; break;
        case ESP_RST_INT_WDT:  reasonText = "watchdog прерываний"; break;
        case ESP_RST_TASK_WDT: reasonText = "watchdog задачи"; break;
        case ESP_RST_WDT:      reasonText = "watchdog"; break;
        case ESP_RST_DEEPSLEEP:reasonText = "выход из сна"; break;
        case ESP_RST_BROWNOUT: reasonText = "просадка питания"; break;
        default: break;
    }
    Serial.printf("Причина сброса: %d (%s)\n", (int)reason, reasonText);
    Serial.printf("Free heap: %d\n", ESP.getFreeHeap());

    pinMode(LED_PIN, OUTPUT);
    digitalWrite(LED_PIN, HIGH);       // активный LOW — погашен

    pinMode(BTN_PIN, INPUT_PULLUP);
    delay(5);
    btnArmed = (digitalRead(BTN_PIN) == HIGH);
    Serial.printf("Кнопка BOOT (GPIO0): %s\n", btnArmed ? "активна" : "отключена");

    loadCfg();
    Serial.printf("Город: %s, громкость: %d%%, интервал: %d мин\n",
                  CITIES[curCity].name, volumePct, intervalMin);

    // Звук: MAX98357A на GPIO26 (BCLK), GPIO25 (LRC), GPIO33 (DIN).
    audioOut = new AudioOutputI2S();
    audioOut->SetPinout(I2S_BCLK_PIN, I2S_LRC_PIN, I2S_DIN_PIN);
    audioOut->SetBuffers(8, 256);
    audioOut->SetGain((float)volumePct / 100.0f * MAX_GAIN);
    Serial.println("I2S: MAX98357A, BCK=26 LRC=25 DIN=33");
    Serial.printf("TTS: http://%s:%d/tts\n", ttsHost, ttsPort);

    connectWiFi();

    setupWebServer();

    // Имя в локальной сети: http://local_prm_host.local
    if (MDNS.begin(HOST_NAME)) {
        MDNS.addService("http", "tcp", 80);
        Serial.printf("mDNS: http://%s.local\n", HOST_NAME);
    } else {
        Serial.println("mDNS: не запустился");
    }

    // Ищем синтезатор в сети: адрес компьютера может быть любым.
    // Сразу после подключения mDNS иногда ещё не отвечает — пробуем дважды.
    if (WiFi.status() == WL_CONNECTED) {
        if (!discoverTts()) {
            delay(1500);
            discoverTts();
        }
    }

    if (WiFi.status() == WL_CONNECTED) {
        Serial.printf("Откройте http://%s\n", WiFi.localIP().toString().c_str());
    } else {
        Serial.printf("Откройте http://%s (точка доступа)\n", WiFi.softAPIP().toString().c_str());
    }

    // Задача звука: 16 КБ стека — запас под TLS-рукопожатие open-meteo.
    xTaskCreatePinnedToCore(taskAudio, "audio", 16384, NULL, 5, &audioTaskHandle, 0);

    refreshRequest = true;   // первая загрузка погоды сразу после старта
}

void loop() {
    server.handleClient();

    // Кнопка BOOT — озвучить по нажатию (антидребезг 60 мс).
    static bool btnPrev = HIGH;
    static bool btnInit = false;
    static unsigned long btnAt = 0;
    bool btn = digitalRead(BTN_PIN);
    if (!btnInit) { btnPrev = btn; btnInit = true; }   // стартовое состояние не считаем нажатием
    if (btnArmed && btn == LOW && btnPrev == HIGH && millis() - btnAt > 400) {
        btnAt = millis();
        announceRequest = true;
    }
    btnPrev = btn;

    // Светодиод: во время речи горит, в покое медленно мигает.
    static unsigned long ledAt = 0;
    static bool ledOn = false;
    if (speakingNow) {
        digitalWrite(LED_PIN, LOW);
        ledOn = true;
    } else if (millis() - ledAt > 700) {
        ledAt = millis();
        ledOn = !ledOn;
        digitalWrite(LED_PIN, ledOn ? LOW : HIGH);
    }

    // Перезагрузка по кнопке: даём браузеру получить ответ и уходим в рестарт.
    if (rebootRequest) {
        rebootRequest = false;
        stopRequest = true;
        delay(400);
        Serial.println("Перезагрузка по команде из интерфейса");
        ESP.restart();
    }

    delay(2);
}
