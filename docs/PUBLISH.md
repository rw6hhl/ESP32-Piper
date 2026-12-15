# Публикация на GitHub

Проект уже инициализирован как git-репозиторий (ветка `main`, первый коммит).
Осталось авторизоваться и отправить его в аккаунт `rw6hhl`.

## Вариант 1. GitHub CLI (быстрее всего)

Один раз войти:

```
gh auth login
```

Выберите: `GitHub.com` → `HTTPS` → `Login with a web browser`, введите код
с экрана. Затем из папки проекта:

```
cd "D:\ESP32 погода\GitHub\weather-voice-esp32"
```

```
gh repo create weather-voice-esp32 --public --description "Погода голосом на ESP32 + локальный синтез Piper" --source=. --remote=origin --push
```

Для закрытого репозитория замените `--public` на `--private`.

## Вариант 2. Через сайт GitHub

1. Откройте https://github.com/new
2. Имя: `weather-voice-esp32`, видимость на выбор, **без** README и .gitignore
   (они уже есть в проекте).
3. Выполните в папке проекта:

```
git remote add origin https://github.com/rw6hhl/weather-voice-esp32.git
git push -u origin main
```

При первом пуше Git попросит логин; в поле пароля введите Personal Access Token
(Settings → Developer settings → Personal access tokens → Fine-grained tokens,
право `Contents: Read and write` для этого репозитория).

## Что уже сделано перед публикацией

- Пароли и SSID Wi-Fi заменены на `MyWiFi` / пустые;
- адрес сервера по умолчанию — `192.168.1.100`;
- модели голосов (60 МБ каждая) не входят и перечислены в `.gitignore`;
- `.venv`, логи, `test.wav`, собранные `.bin` исключены через `.gitignore`.

Проверить, что приватное не попало в индекс:

```
git ls-files
```

В списке должны быть только: `.gitignore`, `README.md`, `docs/*.md`,
`firmware/WeatherVoice/WeatherVoice.ino`, `windows/*`, `linux/*`.

## Обновление после правок

```
git add -A
git commit -m "что изменено"
git push
```

## Пометки

- Коммиты подписаны тем адресом, что указан в `git config user.email`
  (`rw6hhl@mail.ru`). Если не хотите публиковать почту, выполните в папке:
  `git config user.email "rw6hhl@users.noreply.github.com"`.
- Лицензия не добавлена. Для открытого проекта добавьте файл `LICENSE`
  (например, MIT) и укажите его в README.
