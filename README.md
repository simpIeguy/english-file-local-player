# English File · Local Player

![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64%20%7C%20Python%203.11%2B-blue)
![License](https://img.shields.io/badge/License-MIT-green)
![Offline](https://img.shields.io/badge/100%25-Offline-informational)

Независимая **оффлайновая интерактивная оболочка (Classroom Presentation Tool & Local Player)** для ваших собственных локальных материалов курса *English File 5th Edition* (PDF / MP3 / MP4).  
An independent **100% offline Classroom Presentation Tool & local web player** for your own local *English File 5th Edition* materials.

---

## Быстрый старт (Portable для Windows — без установки Python)

> **Для репетиторов и студентов:** вам не нужно устанавливать Python или настраивать окружение.
>
> 1. Перейдите в **[Releases](../../releases/latest)** и скачайте **`EF_Local_Player_v1.1_Win64_Portable.zip`**.
> 2. Распакуйте архив в любую папку и запустите **`Start_EF_Player.bat`**.
> 3. При первом запуске откроется окно **⚙ Library Setup** — нажмите **`Browse…`**, укажите корневую папку с вашими локальными файлами *English File 5th Edition* (поддерживается любое количество уровней от 1 до 8) и нажмите **`Scan & Index Library`**.

## Quick Start (Windows Portable — No Python Required)

> 1. Go to **[Releases](../../releases/latest)** and download **`EF_Local_Player_v1.1_Win64_Portable.zip`**.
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
| `Ctrl + Wheel` | Плавный масштаб (`75%–400%`) / Zoom |
| `⛶` | Полноэкранный режим / Fullscreen |

---

## Для разработчиков / For Developers

### Запуск из исходников / Run from Source

```bash
# Windows (автоматически создаст .venv и установит зависимости)
setup_and_run.bat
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

Готовый архив сохраняется в `dist/EF_Local_Player_v1.1_Win64_Portable.zip`.

---

## Юридический дисклеймер / Legal Disclaimer

**RU:** Этот проект является независимым оффлайновым проигрывателем локальных файлов пользователя. Репозиторий и релизы содержат **только код приложения** и **не включают** никаких защищённых авторским правом учебников, аудиозаписей, видеофайлов, транскриптов или ключей ответов. Проект никак не связан с **Oxford University Press** и не аффилирован с ним.

**EN:** This project is an independent, offline local file player. This repository and its releases contain **application code only** and do **not** include or distribute any copyrighted textbooks, audio, video, transcripts, or answer keys. This project is not affiliated with or endorsed by **Oxford University Press**.

## License

[MIT](LICENSE)
