# Ridefolio

**Твои поездки. Твои дороги. Твои данные.**

Ridefolio — локальный велокомпьютер и аналитический дашборд для велосипедистов. Работает офлайн на ПК и Android: пишет GPS/GPX-треки, ведёт по маршруту, считает мощность, калории, рекорды и подъёмы, показывает карту и графики, а после заезда экспортирует GPX/JSON. Без облака и аккаунтов — история поездок хранится в SQLite на вашем устройстве.

## Возможности

### Велокомпьютер
- Экран «На руле»: скорость, дистанция, время, набор высоты, мощность, калории и прогресс до цели.
- Своя цель по дистанции и быстрые пресеты 10/25/50/100/200 км.
- Призраки и пейсмейкеры: сравнение с прошлыми поездками и ручными соперниками, дельта по времени и дистанции.
- Голосовой штурман (TTS): объявления раз в километр и по кнопке.
- Фоновая запись GPS: экран можно выключить, трек продолжает писаться.
- WakeLock: экран не гаснет во время тренировки.

### Навигация и карты
- GPX-маршруты: загрузка, линия маршрута, пройденная часть и текущая позиция.
- Онлайн-маршрут: поиск точек через Nominatim, построение через OSRM; дальше маршрут работает офлайн.
- Подписи городов, районов и местности прямо на карте.
- Тепловая карта всех поездок и карта отдельного заезда.

### Аналитика
- Графики скорости, высоты, мощности и калорий.
- Скользящие рекорды 1/5/10 км и свой отрезок любой длины.
- Детектор подъёмов с градиентом и категориями Cat 4–HC.
- Зоны скорости, Normalized Power и Suffer Score.
- История поездок в SQLite, итоги и сравнение заездов.

### Экспорт
- GPX для Strava/Garmin, JSON-отчёт и Share Sheet.
- Всё считается на устройстве: без серверов, аккаунтов и подписок.

## Платформы

| Платформа | Стек | Запуск |
|---|---|---|
| Десктоп (Windows/Linux/macOS) | PyQt5 + matplotlib + folium | `python main.py` |
| Android | Flet + flet-geolocator | `flet run mobile\main.py` |

Мобильная версия — основной клиент: экран «На руле», навигатор, призраки, TTS, фоновая запись и экспорт. Подробности и сборка APK — в [`mobile/README.md`](mobile/README.md).

## Установка

Требуется Python 3.10+ (рекомендуется 3.11–3.12).

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
```

Для мобильной разработки:

```powershell
pip install flet==0.86.5 flet-geolocator==0.86.5 matplotlib numpy gpxpy folium
```

Если pip ругается на SSL за корпоративным прокси:

```powershell
pip install --trusted-host pypi.org --trusted-host files.pythonhosted.org -r requirements.txt
```

## Запуск

Десктоп:

```powershell
python main.py
```

Мобильное приложение в окне-эмуляторе:

```powershell
.venv\Scripts\flet run mobile\main.py
```

## Структура проекта

```text
ridefolio/
├── main.py                  # десктопная точка входа
├── mobile_app.py            # точка входа для сборки APK
├── requirements.txt         # зависимости десктопа
├── pyproject.toml           # манифест мобильной сборки
├── app/
│   ├── core/                # общая логика: модели, GPX, SQLite, карты
│   └── ui/                  # PyQt5-интерфейс
├── mobile/
│   ├── main.py              # Flet-интерфейс
│   ├── engine.py            # математика тренировки
│   ├── gps.py               # GPS и фоновый сервис
│   ├── session.py           # сессия, маршрут, призраки
│   ├── charts.py            # графики
│   ├── exporter.py          # GPX/JSON
│   ├── online_route.py      # Nominatim + OSRM
│   ├── tiles.py             # тайлы карты
│   ├── tts.py               # голосовой штурман
│   └── README.md            # сборка Android/iOS
├── ext/flet_tts/            # Dart-расширение TTS
├── tests/                   # smoke-тесты
└── data/                    # создаётся автоматически: rides.db, карты
```

## Проверка

```powershell
.venv\Scripts\python.exe tests\smoke_test.py
.venv\Scripts\python.exe tests\mobile_smoke.py
.venv\Scripts\python.exe tests\map_zoom_test.py
```

## Сборка Android

Кратко: сборка выполняется из корня репозитория, точка входа — `mobile_app.py`. Полная инструкция с правами, foreground service и настройкой iOS — в [`mobile/README.md`](mobile/README.md).

```powershell
.venv\Scripts\flet build apk . `
  --module-name mobile_app `
  --project trekker-mobile `
  -o mobile\build `
  --split-per-abi `
  --no-rich-output `
  --yes `
  --exclude .venv mobile\build tests .git ext
```

> Имя Android-пакета `trekker-mobile` и файлы `trekker-mobile-*.apk` пока сохранены для совместимости с уже установленным приложением. Витрина и интерфейс используют имя Ridefolio.

## Примечания

- «Дом» для виртуального маршрута — `HOME` в `app/core/config.py`.
- Параметры мощности, GPS-фильтрации и порогов подъёмов — константы в `mobile/engine.py`.
- Экспортированный `heatmap.html` — самодостаточный Leaflet без обращений в интернет.
