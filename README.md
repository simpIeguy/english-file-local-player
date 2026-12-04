# English File · Local Player

![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64%20%7C%20macOS%20%7C%20Linux-blue)
![Release](https://img.shields.io/badge/Release-v1.3.2-brightgreen)
![License](https://img.shields.io/badge/License-MIT-green)
![Offline](https://img.shields.io/badge/100%25-Offline-informational)

Независимая **оффлайновая интерактивная оболочка (Classroom Presentation Tool & Local Player)** для ваших собственных локальных материалов курса *English File 5th Edition* (PDF / MP3 / MP4).  
An independent **100% offline Classroom Presentation Tool & local web player** for your own local *English File 5th Edition* materials.

---

## Что нового в v1.3.2 / What's New in v1.3.2

- **Умный поиск папки библиотеки (Windows / macOS / Linux):** автоматическое распознавание вложенных папок торрента (до 2 уровней вложенности), папок уровней без числовых префиксов (`Upper Intermediate`, `Intermediate Plus`) и прямого выбора папки одного уровня (`single_level`), без ложного срабатывания на соседние файлы / *Smart library folder detection: auto-unwraps nested torrent folders (depth 1–2), matches unprefixed level names, and supports selecting a single level folder directly.*
- **Чистый интерфейс без плавающих язычков (Gate 16B):** кнопка переключения сайдбара перенесена в верхнюю панель, все 6 кнопок скорости аудио-плеера умещаются в одну строку и плеер сворачивается в компактную полоску `36px` / *Removed floating edge tabs, added topbar sidebar toggle, single-row audio speed controls with 36px minimize mode, and recovered +270 bank/writing jump pins.*
- **Headless NAS / Docker & Web Folder Picker:** удалённая настройка библиотеки с другого ПК через 6-значный **Admin PIN** (печатается в консоли/логах LAN-сервера или задаётся через `EF_ADMIN_PIN`; `EF_ALLOW_REMOTE_SETUP=1` открывает настройку без PIN) и встроенный серверный выбор папок (`Server Folders…`) / *Remote library setup via 6-digit Admin PIN and built-in Web Folder Picker for headless servers without GUI.*
- **Фикс авто-открытия браузера в Windows Portable (`Start_EF_Player.bat`) & ссылка на GitHub Releases:** исправлена ошибка кавычек при запуске браузера, в интерфейсе отображается версия `v1.3.2` и прямая ссылка на GitHub Releases (100% оффлайн, без каких-либо сетевых запросов) / *Fixed Windows launcher browser auto-open, added in-app version `v1.3.2` and GitHub Releases link (100% offline, zero network requests).*
- **LAN Classroom & Teacher Lock (`Start_LAN_Server.bat` / `--lan`):** совместный доступ для студентов по Wi-Fi на ноутбуках, планшетах и смартфонах с адаптивным выдвижным сайдбаром и режимом скрытия ответов (`Teacher Lock`) / *Classroom LAN sharing with responsive mobile/tablet layout and optional Teacher Lock.*
- **Multi-Profile & Global Bookmarks (`★ Saved`):** отдельные профили (в т.ч. с кириллицей) и единый список закладок с комментариями, поиском и фильтром по уровням / *Isolated user profiles and searchable global bookmarks.*
- **Jump-Pins & Grammar Bank Answers:** кликабельные переходы `[↪ p.XXX]` между уроками и Grammar/Vocabulary Bank, кнопка возврата `↩ Back` и встроенные ключи Grammar Bank / *Clickable cross-reference jump pins and folded Grammar Bank keys.*
- **Pre-pinned Audio & Video across all 8 levels + Zero-config calibration:** все 8 уровней (SB, WB и TG) предкалиброваны из коробки (`src/default_offsets.json`, `src/default_pins.json`) / *All 8 levels pre-pinned and pre-calibrated out of the box.*
- **Cross-platform macOS & Linux support:** лёгкая сборка `EF_Local_Player_v1.3.2_Mac_Linux.zip` с авто-лаунчером `setup_and_run.sh` (включая `--lan`).

---

## Для macOS и Linux

> **Лёгкая сборка (без встроенного Python):** нужен установленный **Python 3.11+**.
>
> 1. Скачайте **`EF_Local_Player_v1.3.2_Mac_Linux.zip`** из **[Releases](../../releases/latest)**.
> 2. Распакуйте архив и откройте терминал в этой папке.
> 3. Выполните **`sh setup_and_run.sh`** — скрипт сам создаст `.venv`, установит зависимости и откроет браузер.
>
> Требуется установленный **Python 3.11+**.

## Быстрый старт (Portable для Windows — без установки Python)

> **Для репетиторов и студентов:** вам не нужно устанавливать Python или настраивать окружение.
>
> 1. Перейдите в **[Releases](../../releases/latest)** и скачайте **`EF_Local_Player_v1.3.2_Win64_Portable.zip`**.
> 2. Распакуйте архив в любую папку и запустите **`Start_EF_Player.bat`**.
> 3. При первом запуске откроется окно **⚙ Library Setup** — нажмите **`Browse…`**, укажите корневую папку с вашими локальными файлами *English File 5th Edition* (поддерживается любое количество уровней от 1 до 8) и нажмите **`Scan & Index Library`**.

## Quick Start (Windows Portable — No Python Required)

> 1. Go to **[Releases](../../releases/latest)** and download **`EF_Local_Player_v1.3.2_Win64_Portable.zip`**.
> 2. Extract the archive to any folder and run **`Start_EF_Player.bat`**.
> 3. On first run, open **⚙ Library Setup** → **`Browse…`**, select the root folder containing your local *English File 5th Edition* level folders (any subset of levels 1–8 is supported), and click **`Scan & Index Library`**.

---

## Скриншоты / Screenshots

### Основной режим: страница, маркеры, клик-пины и аудиоскрипты / Main View
![Main View](docs/preview_main.png)

### Split-View (SB + Teacher's Guide) и спойлер-ключи ответов / Split-View & Answer Keys
![Split-View](docs/preview_split.png)

---

## Возможности / Features

- **Все 8 уровней (`01. Beginner` … `08. Advanced Plus`)**: работает напрямую поверх локальной структуры папок без изменения исходных файлов.
- **Мгновенный рендер страниц**: *Student's Book*, *Workbook* и *Teacher's Guide* (`1P`, `2P Spread`, `Fit`, `Width`, зум `75%–400%`).
- **Аудио + официальные скрипты**: автоматическая привязка SB/WB-аудио к открытому юниту, плеер (`0.75×–1.25×`, `−5s / +5s`), транскрипты с подсветкой спикеров и IPA-фонетики.
- **Видео + субтитры `_sub`**: встроенный видеоплеер с переключением субтитров (`Subtitles: ON/OFF`) при наличии файлов `*_sub.mp4`.
- **Спойлер-ключи ответов (`Keys & TG`)**: ключи *Student's Book* и *Workbook* скрыты до нажатия, чтобы не показывать ответы ученику на экране.
- **Инструменты разметки**: `Pen`, `Highlighter`, `Eraser` и ввод текста `Text (T)` прямо на странице в масштабе шрифта учебника.
- **Перетаскиваемые клик-пины (`📌`)**: закрепляйте нужные аудио- и видеодорожки прямо на упражнениях страницы.
- **Режим `Split-View`**: параллельный просмотр *Student's Book* рядом с *Teacher's Guide* или *Workbook* с авто-синхронизацией по текущему юниту.
- **100% оффлайн и авто-сохранение**: прогресс страниц, калибровка, рисунки, текст и пины сохраняются локально в SQLite (`data/user_state.db`).

---

## Горячие клавиши / Hotkeys

| Клавиша / Key | Действие / Action |
| --- | --- |
| `V` | Курсор (выделение / перетаскивание пинов и текста) / Cursor |
| `P` | Перо / Pen |
| `H` | Маркер / Highlighter |
| `E` | Ластик / Eraser |
| `T` | Текстовая заметка на странице / Text box |
| `Ctrl + Z` | Отменить последний штрих / Undo last stroke |
| `Esc` | Закрыть окно / отменить режим / завершить ввод текста |
| `←` / `→` | Предыдущая / следующая страница / Previous / Next page |
| `Space` | Пауза / воспроизведение текущего аудио / Play / Pause active audio |
| `?` | Справка по горячим клавишам / Shortcuts cheatsheet |
| `Ctrl + Wheel` | Плавный масштаб (`75%–400%`) / Zoom |
| `⛶` | Полноэкранный режим / Fullscreen |

---

## Для разработчиков / For Developers

### Запуск из исходников / Run from Source

```bash
# Windows (автоматически создаст .venv и установит зависимости)
setup_and_run.bat

# macOS / Linux (создаст .venv, поставит зависимости и откроет браузер)
sh setup_and_run.sh
```

Или вручную (Windows / Linux / macOS, Python 3.11+):

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python -m uvicorn src.server:app --host 127.0.0.1 --port 8765
```

### Сборка Portable-версии (Windows x64) / Build Portable Bundle

```bash
.\.venv\Scripts\python.exe scripts/build_portable.py
```

Готовые архивы сохраняются в `dist/`:

- `EF_Local_Player_v1.3.2_Win64_Portable.zip` — «толстая» сборка для Windows x64 (со встроенным Python, без установки);
- `EF_Local_Player_v1.3.2_Mac_Linux.zip` — лёгкая сборка только с исходниками для macOS / Linux (без `runtime/`, требует Python 3.11+).

---

## Юридический дисклеймер / Legal Disclaimer

**RU:** Этот проект является независимым оффлайновым проигрывателем локальных файлов пользователя. Репозиторий и релизы содержат **только код приложения** и **не включают** никаких защищённых авторским правом учебников, аудиозаписей, видеофайлов, транскриптов или ключей ответов. Проект никак не связан с **Oxford University Press** и не аффилирован с ним.

**EN:** This project is an independent, offline local file player. This repository and its releases contain **application code only** and do **not** include or distribute any copyrighted textbooks, audio, video, transcripts, or answer keys. This project is not affiliated with or endorsed by **Oxford University Press**.

## License

[MIT](LICENSE)
