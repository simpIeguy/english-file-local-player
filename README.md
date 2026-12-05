# English File · Local Player

![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64%20%7C%20macOS%20%7C%20Linux-blue)
![Release](https://img.shields.io/badge/Release-v1.3.5-brightgreen)
![License](https://img.shields.io/badge/License-MIT-green)
![Offline](https://img.shields.io/badge/100%25-Offline-informational)

Независимая **оффлайновая интерактивная оболочка (Classroom Presentation Tool & Local Player)** для ваших собственных локальных материалов курса *English File 5th Edition* (PDF / MP3 / MP4).  
An independent **100% offline Classroom Presentation Tool & local web player** for your own local *English File 5th Edition* materials.

---

## Что нового в v1.3.5 / What's New in v1.3.5

- **Компактный повтор реплики `A–B` в аудиоплеере / Compact A–B Phrase Repeat:** одной кнопкой **`A–B`** прямо в шапке плеера можно отметить начало (`A`), конец (`B`) и снять границы без открытия редактора; цикл сбрасывается при переключении трека, уровня или закрытии плеера (`<audio preload="metadata">` ускоряет доступ к длительности записи).
- **Улучшение ввода пальцем и стилусом / Smooth Touch & Stylus Drawing:** в режиме рисования добавлено `touch-action: none` на слой разметки, чтобы жесты пальцем и пером рисовали штрихи вместо прокрутки страницы.
- **Регрессионный контроль качества / Synthetic OCR, Portable & Perf Test Suite:** добавлены автономные регрессионные тесты (`tests/test_ocr_regression.py` и `tests/test_portable_and_input.py`) на неавторских синтетических PDF/MP3 — смешиваемые номера, нестандартные поля и повороты `90°`/`270°`, touch/stylus-ввод, время до первого рендера и пиковая память при масштабировании.
- **Плюс всё из `v1.3.4`:** полная разметка пинами по всем 8 уровням, восстановление оффлайн-черновиков после закрытия вкладки, защита от конфликта двух устройств (`HTTP 409`) и атомарная переиндексация библиотеки.

[Подробный журнал изменений / Full changelog](docs/revision/CHANGELOG.md)

## Какой файл скачать / Quick Start

- **Windows 10/11 (64-bit, без установки Python и без интернета / Portable):**
  Скачайте **`EF_Local_Player_v1.3.5_Win64_Portable.zip`** из **[GitHub Releases](../../releases/latest)** → распакуйте → двойной клик по `Start_EF_Player.bat` (или `Start_LAN_Server.bat` для класса по Wi-Fi).
- **macOS / Linux / Headless NAS (требуется Python 3.11+):**
  Скачайте **`EF_Local_Player_v1.3.5_Mac_Linux.zip`** → распакуйте → выполните `sh setup_and_run.sh` (или `sh setup_and_run.sh --lan`).
- В **⚙ Library Setup** выберите папку своих локальных материалов и нажмите **Scan & Index Library**.

При обновлении остановите старый сервер, сделайте резервную копию папки `data/` и скопируйте её в новую распакованную папку перед первым запуском. / *Stop the old server and back up its `data/` folder before copying it into the new installation.*

---

## Скриншоты / Screenshots

### Основной режим на демонстрационной странице / Main view with demo content
![Main View](docs/preview_main.png)

### Split-View на демонстрационных страницах / Split view with demo content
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

### Локальная сборка (Windows x64) / Build a local Portable Bundle

```bash
.\.venv\Scripts\python.exe scripts/build_portable.py
```

Готовые архивы сохраняются в `dist/`:

- `EF_Local_Player_v1.3.4_Win64_Portable.zip` — «толстая» сборка для Windows x64 (со встроенным Python, без установки);
- `EF_Local_Player_v1.3.4_Mac_Linux.zip` — лёгкая сборка с исходниками и лаунчерами для macOS / Linux / Windows (без `runtime/`, требует Python 3.11+).

---

## Юридический дисклеймер / Legal Disclaimer

**RU:** Этот проект является независимым оффлайновым проигрывателем локальных файлов пользователя. Репозиторий и релизы содержат **только код приложения** и **не включают** никаких защищённых авторским правом учебников, аудиозаписей, видеофайлов, транскриптов или ключей ответов. Проект никак не связан с **Oxford University Press** и не аффилирован с ним.

**EN:** This project is an independent, offline local file player. This repository and its releases contain **application code only** and do **not** include or distribute any copyrighted textbooks, audio, video, transcripts, or answer keys. This project is not affiliated with or endorsed by **Oxford University Press**.

## License

The project's original source files are available under the [MIT License](LICENSE). The app uses PyMuPDF and MuPDF, available under their own [AGPL or commercial licensing terms](https://pymupdf.readthedocs.io/en/latest/about.html). The setup scripts in the light archive install third-party dependencies on the user's computer.
