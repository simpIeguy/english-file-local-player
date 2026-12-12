# English File · Local Player

![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64%20%7C%20macOS%20%7C%20Linux-blue)
![Release](https://img.shields.io/badge/Release-v1.3.7-brightgreen)
![License](https://img.shields.io/badge/License-MIT-green)
![Offline](https://img.shields.io/badge/100%25-Offline-informational)

Независимая **оффлайновая интерактивная оболочка (Classroom Presentation Tool & Local Player)** для ваших собственных локальных материалов курса *English File 5th Edition* (PDF / MP3 / MP4).  
An independent **100% offline Classroom Presentation Tool & local web player** for your own local *English File 5th Edition* materials.

---

## Что нового в v1.3.7 / What's New in v1.3.7

- Прежняя библиотека восстанавливается после прерванной смены индекса. / Recover the previous library after an interrupted switch.
- Сохранение штрихов и сброс пинов устойчивее к конфликтам и ошибкам записи. / Safer drawing saves, conflict handling and pin resets.
- Удаление профилей в LAN доступно хосту и администратору после ввода PIN. / LAN profile deletion requires the host or a PIN-unlocked administrator.
- Split-View быстрее пересчитывает размеры, а на узком экране разделитель перемещается по вертикали. / Split-View coalesces layout updates and supports vertical dragging on narrow screens.

[Подробный журнал изменений / Full changelog](docs/revision/CHANGELOG.md)

## Какой файл скачать / Quick Start

- **Windows 10/11 (64-bit, без установки Python и без интернета / Portable):**
  Скачайте **`EF_Local_Player_v1.3.7_Win64_Portable.zip`** из **[GitHub Releases](../../releases/latest)** → распакуйте → двойной клик по `Start_EF_Player.bat` (или `Start_LAN_Server.bat` для класса по Wi-Fi).
- **macOS / Linux / Headless NAS (требуется Python 3.11+):**
  Скачайте **`EF_Local_Player_v1.3.7_Mac_Linux.zip`** → распакуйте → выполните `bash setup_and_run.sh` (или `bash setup_and_run.sh --lan`).
- В **⚙ Library Setup** выберите папку своих локальных материалов и нажмите **Scan & Index Library**.

**Профили в LAN.** Ученик может создавать и выбирать профили. Удалять их вместе с прогрессом можно на компьютере с сервером или после ввода Admin PIN в окне Profiles. PIN показан в консоли LAN-сервера. Профиль Default защищён от удаления. Параметр `EF_ALLOW_REMOTE_SETUP=1` разрешает удалённую настройку, но для удаления профиля с другого устройства всё равно нужен PIN. Профили разделяют прогресс, доступ к выбору профиля остаётся общим.

**Смена библиотеки.** Если существующая папка задана через `EF_SOURCE_ROOT`, для переключения на другую библиотеку измените или уберите эту переменную и перезапустите сервер. Пустое сканирование сохраняет предыдущий индекс. При ошибке чтения `data/app_settings.json` приложение блокирует изменение настроек и скрывает преподавательские материалы от удалённых клиентов. Проверьте доступ к файлу или восстановите его из резервной копии. Перед восстановлением остановите сервер и сохраните копию текущего файла.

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
bash setup_and_run.sh
```

Или вручную (Windows / Linux / macOS, Python 3.11+):

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python -m uvicorn src.server:app --host 127.0.0.1 --port 8765
```

### Тесты / Tests

Установите тестовые зависимости в активированную проектную `.venv` и запустите проверки из корня проекта.

```bash
python -m pip install -r requirements-test.txt
python -m unittest discover -s tests -v
```

Браузерные проверки используют Chrome, Chromium или Edge. Тест холодного старта Portable выполняется на Windows при наличии архива в `dist/`.

### Локальная сборка (Windows x64) / Build a local Portable Bundle

```bash
.\.venv\Scripts\python.exe scripts/build_portable.py
```

Готовые архивы сохраняются в `dist/`:

- `EF_Local_Player_v1.3.7_Win64_Portable.zip` — «толстая» сборка для Windows x64 (со встроенным Python, без установки);
- `EF_Local_Player_v1.3.7_Mac_Linux.zip` — лёгкая сборка с исходниками и лаунчерами для macOS / Linux / Windows (без `runtime/`, требует Python 3.11+).

---

## Юридический дисклеймер / Legal Disclaimer

**RU:** Этот проект является независимым оффлайновым проигрывателем локальных файлов пользователя. Репозиторий и релизы содержат **только код приложения** и **не включают** никаких защищённых авторским правом учебников, аудиозаписей, видеофайлов, транскриптов или ключей ответов. Проект никак не связан с **Oxford University Press** и не аффилирован с ним.

**EN:** This project is an independent, offline local file player. This repository and its releases contain **application code only** and do **not** include or distribute any copyrighted textbooks, audio, video, transcripts, or answer keys. This project is not affiliated with or endorsed by **Oxford University Press**.

## License

The project's original source files are available under the [MIT License](LICENSE). The app uses PyMuPDF and MuPDF, available under their own [AGPL or commercial licensing terms](https://pymupdf.readthedocs.io/en/latest/about.html). The setup scripts in the light archive install third-party dependencies on the user's computer.
