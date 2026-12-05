# English File · Local Player

![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64%20%7C%20macOS%20%7C%20Linux-blue)
![Release](https://img.shields.io/badge/Release-v1.3.4-brightgreen)
![License](https://img.shields.io/badge/License-MIT-green)
![Offline](https://img.shields.io/badge/100%25-Offline-informational)

Независимая **оффлайновая интерактивная оболочка (Classroom Presentation Tool & Local Player)** для ваших собственных локальных материалов курса *English File 5th Edition* (PDF / MP3 / MP4).  
An independent **100% offline Classroom Presentation Tool & local web player** for your own local *English File 5th Edition* materials.

---

## Что нового в v1.3.4 / What's New in v1.3.4

- **Все 8 уровней полностью размечены медиапинами (+258 пинов сверх v1.3.3) / All 8 Levels Completed (+258 Verified Pins):** завершена проверка и привязка аудио, видео уроков, *Revise & Check* и *Colloquial English* across *Beginner*, *Elementary*, *Intermediate*, *Intermediate Plus*, *Upper-Intermediate*, *Advanced* и *Advanced Plus* (включая точечный перенос 8C на стр. 69 Elementary и субтитрированный ролик 2B Grammar в Intermediate с сохранением пользовательских правок при обновлении).
- **Восстановление оффлайн-черновиков после закрытия вкладки / Durable Local Draft Recovery:** при потере связи с сервером или закрытии вкладки штрихи сохраняются локально с привязкой к библиотеке, книге, странице и профилю; при повторном открытии предлагается восстановить черновик или сравнить его с серверной копией прямо на странице (`Compare Both / My Draft / Server`).
- **Защита от конфликта двух устройств в LAN / Two-Device Concurrency Protection (`409`):** оптимистический контроль ревизий (`base_revision`) предотвращает тихую перезапись правок другого устройства и даёт объединить обе версии (`Keep Both`) или выбрать нужную.
- **Атомарная смена и переиндексация библиотеки / Atomic Library Switching:** индексация собирает манифесты во временную папку и переключает активную библиотеку только после полного успеха, не повреждая текущие индексы и разметку при ошибке в середине сканирования.

[Подробный журнал изменений / Full changelog](docs/revision/CHANGELOG.md)

## Какой файл скачать / Quick Start

- **Windows 10/11 (64-bit, без установки Python и без интернета / Portable):**
  Скачайте **`EF_Local_Player_v1.3.4_Win64_Portable.zip`** из **[GitHub Releases](../../releases/latest)** → распакуйте → двойной клик по `Start_EF_Player.bat` (или `Start_LAN_Server.bat` для класса по Wi-Fi).
- **macOS / Linux / Headless NAS (требуется Python 3.11+):**
  Скачайте **`EF_Local_Player_v1.3.4_Mac_Linux.zip`** → распакуйте → выполните `sh setup_and_run.sh` (или `sh setup_and_run.sh --lan`).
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
