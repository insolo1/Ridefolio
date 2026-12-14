# Ridefolio Mobile (Android / iOS)

Локальный велокомпьютер на **Flet**: GPS-треки, продвинутая математика на лету,
графики и экспорт GPX/JSON — полностью офлайн, без серверов.

## Возможности

**Экран «На руле» (тёмный спортивный UI: #0D0D0D, стекло, неоновый лайм)**
- Глубокий угольный фон, полупрозрачные стеклянные карточки, контрастная
  типографика, неоновые переключатели.
- Текущая скорость, дистанция, **высота с общим изменением ↑набор/↓сброс**,
  elapsed/moving time, свободный ход, счётчик подъёмов, **калории**
  (оценка по мощности) и виджет пульса (появится при подключении датчика).
- **Своя цель по км**: поле «Дистанция, км» принимает любое число, плюс
  быстрые чипы 10/25/50/100/200 и слайдер.
- **Навигатор**: загрузите GPX-маршрут («Загрузить GPX» или поездка из
  истории) и нажмите «Навигатор» / «Старт» — откроется полноэкранная карта:
  неоновая линия маршрута с пройденной серой частью, стрелка текущей
  позиции, снизу — текущая и средняя скорость, время, дистанция, остаток
  маршрута и дельта призрака. Без GPS приложение само едет по линии
  маршрута (уклон влияет на скорость).
- **Онлайн-маршрут** (как в Google Maps): кнопка «Онлайн-маршрут», поля
  «Откуда», «Куда», «Через» — точки ищутся в OpenStreetMap (Nominatim),
  маршрут строит OSRM, а вдоль линии на карте подписываются города,
  районы и местность (обратное геокодирование). Нужен интернет только
  на время построения; дальше маршрут работает офлайн.
- **Подписи местности на картах**: названия городов/районов рисуются
  плашками прямо на карте — и в навигаторе, и на карте поездки в итогах
  (в фоне подтягиваются через обратное геокодирование и кэшируются;
  без интернета карта просто остаётся без подписей).
- **Мощность (Вт)**: физическая оценка без датчика — качение + аэродинамика
  + уклон + ускорение (вес райдера/велосипеда настраивается).
- **Скользящие рекорды**: быстрейший 1 / 5 / 10 км (обновляются на лету) +
  **свой рекорд**: вводите любую длину отрезка («Рекорд, км» → «Засечь»),
  на экране и в итогах подписывается «с какого по какой км» лучший отрезок
  и его средняя скорость. На графиках скорости и высоты этот отрезок
  подсвечивается прямо на линии с подписью.
- **Призраки (несколько режимов)**: «Из истории» открывает список тренировок
  с поиском (имя/дата/км) и мультивыбором; «Ручной» позволяет самому задать
  **длину заезда и среднюю скорость** и тоже добавляется кнопкой «Добавить» —
  так набирается сколько угодно соперников. Чипы под карточкой убираются по
  одному. «Запустить призраков» стартует гонку с текущей точки, под плашкой —
  дельта по каждому сопернику, голос — по самому опасному. Пейсмейкер —
  это и есть ручной призрак (длина + средняя скорость), отдельного
  переключателя больше нет.
- **Аудио-штурман (TTS)**: голос озвучивает статус гонки раз в каждый
  километр и по кнопке «Голос»: Time Delta («впереди на 45 секунд» /
  «отставание 30 секунд») и Distance Delta («до призрака 120 метров»).
- Мигающий красный индикатор записи, круговой прогресс-бар цели в км.
- WakeLock: экран не гаснет во время тренировки.
- Фоновый GPS: при выключенном экране трек продолжает записываться
  (Android — Foreground Service с постоянным уведомлением, iOS — background
  location updates).

**Математика в реальном времени (`mobile/engine.py`)**
- Детектор остановок: Moving Time при скорости > 2 км/ч, иначе Stopped Time.
- Скользящие рекорды: быстрейший 1/5/10 км (окно 12 км + бинарный поиск).
- Мощность: `P = Crr·m·g·v + ½·ρ·Cd·A·v³ + m·g·v·grade + m·v·a`,
  NP (Normalized Power, окно 30 с), средняя/максимальная мощность.
- Детектор подъёмов: набор > 20 м без спуска, градиент (%) и категория
  (Cat 4 / 3 / 2 / 1 / HC).
- Свободный ход: время, когда скорость падает на ровном/в подъёме.
- Зоны скорости и Suffer Score (оценка нагрузки без датчика пульса).
- Всё считается инкрементально, O(1)–O(log n) на точку: интерфейс не тормозит.

**После заезда**
- Графики (matplotlib, тёмная тема, лёгкий рендер для телефона):
  скорость+высота по дистанции, **кривая мощности**, **кривая калорий**,
  гистограмма уклонов (плоскач / тягуны / жёсткие горы).
- Итоги: средняя мощность, NP, калории, высота «+» и «−», рекорды
  1/5/10 км, список подъёмов с категориями, зоны скорости.
- Экспорт: `.gpx` (для Strava/Garmin) + `.json` (итоговый отчёт с power,
  np, records, zones, climbs, suffer score). Кнопки «Скачать GPX»,
  «Скачать JSON» (системный диалог → папка «Загрузки») и «Поделиться»
  (Share Sheet: мессенджер/облако).

## Запуск на ПК (окно-эмулятор)

```powershell
.venv\Scripts\flet run mobile\main.py
```

Автотест всего интерфейса (тренировка → финиш → summary → история →
графики → карта, маркер `OK`):

```powershell
$env:RIDEFOLIO_AUTOTEST = "1"
$env:RIDEFOLIO_AUTOTEST_MARKER = "C:\temp\marker.txt"
.venv\Scripts\flet run mobile\main.py
```

## Сборка APK и настройка доступов (Android)

Собирать нужно **из корня репозитория**: так в APK попадут оба пакета —
`mobile/` (интерфейс) и `app/` (общая математика/БД). Точка входа —
корневой шим `mobile_app.py` (`from mobile.main import start`): flet требует
плоский модуль в корне упакованного приложения, поэтому
`--module-name mobile.main` не работает. Зависимости для сборки берутся из
`pyproject.toml` в корне репозитория.

Расширение TTS (`ext/flet_tts`) ставится в venv как обычный pip-пакет, его
Dart-файлы попадают в `site-packages/flutter/flet_tts/` (serious_python
копирует их в сборку как Flutter-расширение):

```powershell
.venv\Scripts\python.exe -m pip install .\ext\flet_tts
# данные ставит в .venv\flutter\ — продублировать в site-packages (куда смотрит serious_python):
Copy-Item -Recurse -Force .venv\flutter\flet_tts .venv\Lib\site-packages\flutter\
```

Flet генерирует `AndroidManifest.xml` сам — права передаются флагом
`--android-permissions` при сборке. Полный набор для фонового GPS:

```powershell
.venv\Scripts\flet build apk . `
  --module-name mobile_app `
  --project trekker-mobile `
  -o mobile\build `
  --split-per-abi `
  --no-rich-output `
  --yes `
  --exclude .venv mobile\build tests .git ext `
  --android-permissions android.permission.ACCESS_FINE_LOCATION=true `
  --android-permissions android.permission.ACCESS_COARSE_LOCATION=true `
  --android-permissions android.permission.ACCESS_BACKGROUND_LOCATION=true `
  --android-permissions android.permission.POST_NOTIFICATIONS=true `
  --android-permissions android.permission.FOREGROUND_SERVICE=true `
  --android-permissions android.permission.FOREGROUND_SERVICE_LOCATION=true `
  --android-permissions android.permission.WAKE_LOCK=true
```

> Имя Android-пакета и APK пока `trekker-mobile` — это технический
> идентификатор, оставленный для совместимости с уже установленным
> приложением. Отображаемое имя — **Ridefolio**.

Примечания:

- `--no-rich-output` обязателен: без него rich-вывод падает с
  `UnicodeEncodeError: 'charmap' codec can't encode character` на
  cp1251-консоли Windows.
- `--exclude` держит пакет лёгким: без него в APK попадёт `.venv`.
- **Developer Mode (Windows)** обязателен для сборки с плагинами
  (`Building with plugins requires symlink support`) — включите
  `ms-settings:developers` или
  `Set-ItemProperty HKCU:\Software\Microsoft\Windows\CurrentVersion\AppModelUnlock -Name AllowDevelopmentWithoutDevLicense -Value 1`.
- `-o mobile\build` кладёт готовые APK прямо в `mobile\build\`
  (`trekker-mobile-<abi>.apk`).
- Если пишете из папки `mobile` — команда ломается: флет упаковывает только
  её и `import app.*` / `import mobile.*` не находится
  (`ModuleNotFoundError`).
- Первая сборка долгая (скачивает JDK/Android SDK/Gradle, ~20 мин),
  последующие — быстрее.

Что это даёт (в итоге эти записи окажутся в сгенерированном
`AndroidManifest.xml`):

```xml
<uses-permission android:name="android.permission.ACCESS_FINE_LOCATION"/>
<uses-permission android:name="android.permission.ACCESS_COARSE_LOCATION"/>
<uses-permission android:name="android.permission.ACCESS_BACKGROUND_LOCATION"/>
<uses-permission android:name="android.permission.POST_NOTIFICATIONS"/>
<uses-permission android:name="android.permission.FOREGROUND_SERVICE"/>
<uses-permission android:name="android.permission.FOREGROUND_SERVICE_LOCATION"/>
<uses-permission android:name="android.permission.WAKE_LOCK"/>
<uses-feature android:name="android.hardware.location.gps" android:required="true"/>
```

Пояснения:

| Право | Зачем |
|---|---|
| `ACCESS_BACKGROUND_LOCATION` | запись трека при свёрнутом приложении / выключенном экране |
| `FOREGROUND_SERVICE` + `FOREGROUND_SERVICE_LOCATION` | Android 8+/14+: foreground service с типом `location` (без него система убьёт процесс) |
| `POST_NOTIFICATIONS` | Android 13+: показать постоянное уведомление «Ridefolio записывает трек» |
| `WAKE_LOCK` | держать процесс активным при погашенном экране (используется сервисом геолокации) |

Пользовательские шаги на телефоне:
1. При первом запуске разрешить геолокацию — **«Разрешить всегда»**
   (без этого фоновый режим недоступен).
2. Уведомления — разрешить (видно «Ridefolio записывает трек»).
3. В настройках батареи исключить Ridefolio из оптимизации (необязательно,
   но надёжнее).

Готовый APK: `mobile\build\trekker-mobile-<abi>.apk` (arm64-v8a /
armeabi-v7a / x86_64 — выбирайте по телефону).

## Настройка iOS (Info.plist)

Сборка под iOS из Windows невозможна — нужен macOS + Xcode. В
сгенерированный `ios/Runner/Info.plist` добавьте:

```xml
<key>NSLocationWhenInUseUsageDescription</key>
<string>Ridefolio использует геолокацию для записи трека</string>
<key>NSLocationAlwaysAndWhenInUseUsageDescription</key>
<string>Ridefolio продолжает записывать трек в фоне</string>
<key>UIBackgroundModes</key>
<array>
    <string>location</string>
    <string>fetch</string>
</array>
```

Пояснения:
- `NSLocationAlwaysAndWhenInUseUsageDescription` — обязателен для фоновой
  геолокации (запись при свёрнутом приложении).
- `UIBackgroundModes = location` — iOS разрешает получать координаты в фоне
  (iOS показывает синий индикатор «фоновая геолокация» во время записи).
- `fetch` — дополнительно позволяет обновлять состояние при пробуждении.

## Структура кода

```
mobile/
├── main.py            # UI: экран «На руле», навигатор, призраки (история + ручные), голос, summary, история, графики, карта
├── theme.py           # тёмная палитра (#0D0D0D, стекло, неоновый лайм) для UI и рендера
├── engine.py          # инкрементальная математика: мощность, NP, калории, рекорды, подъёмы (чистый Python)
├── gps.py             # стрим геолокации + фоновый сервис (Android/iOS)
├── session.py         # обёртка: сессия, маршрут-навигатор (RouteFollower), несколько призраков, TTS-фразы
├── online_route.py    # онлайн-навигатор: Nominatim (поиск точек) + OSRM (маршрут) + подписи местности
├── tts.py             # аудио-штурман: контроль Tts + Announcer (безопасное «молчание» без нативного модуля)
├── exporter.py        # экспорт .gpx и .json
├── charts.py          # графики PNG (matplotlib, тёмная тема, лёгкий рендер)
├── pyproject.toml     # манифест мобильного приложения (для справки)
└── requirements.txt   # зависимости для разработки
```
В корне репозитория: `mobile_app.py` — точка входа сборки; `ext/flet_tts/`
— pip-пакет-«курьер» Dart-расширения (`flutter_tts` в Android-сборке).

Зависимости мобильной сборки живут в `pyproject.toml` **в корне репозитория**
(его читает `flet build`); `app/core/` — общая математика с десктопной версией.

## Тесты

```powershell
.venv\Scripts\python.exe tests\mobile_smoke.py   # логика: движок, сессия, БД, графики, экспорт
.venv\Scripts\python.exe tests\smoke_test.py     # настольная версия (не должна ломаться)
```

## Примечания

- Режимы тренировки: **GPS** (реальные координаты) и **симуляция**
  (виртуальный маршрут от точки «Дом» — для проверки без сигнала).
- Мощность — физическая оценка (Crr 0.004, Cd 0.9, фронт 0.45 м²).
  Вес райдера/велосипеда меняется в карточке «Соперник» (77 + 13 кг по
  умолчанию). С настоящим датчиком мощности — замените `_update_power` в
  `mobile/engine.py`.
- Suffer Score — оценка нагрузки по скорости и рельефу (TSS-подобная),
  без датчика пульса/мощности. С датчиком — замените формулу в
  `mobile/engine.py` (`_suffer_score`).
- Параметры фильтрации GPS-шума (точность, пороги подъёмов, EMA-сглаживание,
  коэффициенты мощности) — константы в начале `mobile/engine.py`.
