# Universal Video Converter & Repair

[**English**](#english) · [Русский](#возможности)

Convert videos to MP4, diagnose playback problems and recover damaged recordings offline on Windows.

Локальная конвертация, диагностика и восстановление видео для Windows x64. Интерфейс на русском языке. Программа работает без сетевых сервисов, отправки видео и телеметрии.

**[Руководство](GUIDE.md) · [Проверки](TESTS.md) · [Как участвовать](CONTRIBUTING.md) · [MIT](LICENSE)**

## Возможности

- Перетащите файлы в очередь и нажмите **«Восстановить всё»**. Образец с той же камеры можно добавить позднее.
- Перейдите в экспертный режим для проверки файла, пакетной обработки или конвертации в MP4 с H.264, H.265 либо переносом совместимых потоков. Поддерживаются NVENC, Quick Sync и AMF с переходом на процессор при ошибке.
- Adaptive Video Recovery Engine анализирует контейнер, ищет уцелевшие пакеты, проверяет несколько вариантов заголовков H.264 и при подходящей структуре восстанавливает разметку AAC. Результат проходит проверку декодированием и перемоткой.
- Исходные файлы открываются для чтения. Восстановленные копии получают суффикс `_repaired`. При конфликте имён добавляется номер.

Восстановление зависит от уцелевших данных. При утрате индекса возможны разрывы, приблизительная скорость воспроизведения, потеря звука и ошибки синхронизации. Перед работой с ценными записями сохраните отдельную резервную копию.

## Запуск из исходников

Понадобятся Windows x64, [Python 3.14](https://www.python.org/downloads/windows/) и [FFmpeg с FFprobe](https://ffmpeg.org/download.html#build-windows). Используйте полную сборку с протоколом `fd`, libx264 и libx265. Для отдельных вариантов восстановления с образцом доступен [Untrunc](https://github.com/anthwlock/untrunc/releases).

1. Склонируйте репозиторий или распакуйте архив исходников в локальную папку.
2. Создайте рядом с `source` папку `bin`. Скопируйте туда **ffmpeg.exe** и **ffprobe.exe**. При необходимости распакуйте **untrunc.exe** вместе с его DLL в `bin\untrunc`.
3. Откройте PowerShell в корне проекта и выполните команды ниже. Установка зависимостей через pip требует доступа к PyPI или локальным пакетам.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r source\requirements.txt
.\.venv\Scripts\python.exe source\suite.py
```

После подготовки зависимостей конвертация и восстановление работают офлайн. Пути к инструментам определяются относительно проекта. Добавлять их в PATH не нужно.

## Локальная сборка для Windows

Сначала проверьте запуск в окружении разработки. При успешной самопроверке код возврата равен 0.

```powershell
.\.venv\Scripts\python.exe source\suite.py --smart-test
if ($LASTEXITCODE -ne 0) { throw 'Проверка не прошла' }
.\.venv\Scripts\python.exe source\build.py
```

Откройте `dist\Universal Video Converter & Repair\Universal Video Converter & Repair.exe`. Для переноса сохраните папку целиком. Сборщик PyInstaller копирует локальную папку `bin` в результат. Используйте её только для необходимых инструментов. Повторная сборка требует свободной папки назначения.

## Конфиденциальность

Локальные журналы могут содержать пути, имена файлов и параметры медиа. История, решения и журналы хранятся в `%LOCALAPPDATA%\UniversalVideoConverterRepair`. Для обработки без облачной синхронизации выбирайте обычные локальные папки. Перед публикацией сообщения об ошибке проверьте все вложения и удалите личные данные.

## Лицензия

Код проекта опубликован под [MIT](LICENSE). В репозиторий не входят исполняемые файлы сторонних инструментов и библиотеки. У компонентов действуют собственные условия [FFmpeg](https://ffmpeg.org/legal.html), [Untrunc](https://github.com/anthwlock/untrunc), [Qt for Python](https://doc.qt.io/qtforpython-6/licenses.html), [Python](https://docs.python.org/3/license.html) и [PyInstaller](https://pyinstaller.org/en/stable/license.html). Перед распространением собранного комплекта проверьте лицензии конкретных версий и включённых кодеков.

---

## English

**Universal Video Converter & Repair** is a Windows x64 desktop app for converting videos to MP4, diagnosing playback problems and recovering damaged recordings. It processes files locally without uploads or telemetry. The app’s interface is in Russian.

### What you can do

- **Recover recordings.** Drag files into the queue and click **«Восстановить всё» (Recover all)**. Start with the damaged file alone. If needed, add a healthy reference clip recorded on the same device with similar settings.
- **Diagnose playback issues.** The app checks whether it can decode the video, detect an image and audio, and seek through the recording. It flags possible timing problems and distinguishes partial recovery from a clean result.
- **Convert in batches.** Open **«Экспертный режим» (Expert mode)** to encode MP4 with H.264 or H.265, or copy compatible streams without re-encoding. Supported hardware encoders include NVIDIA NVENC, Intel Quick Sync and AMD AMF, with CPU fallback.
- **Keep your originals.** The app opens source files for reading and saves recovered copies with the suffix `_repaired`. It adds a number if the destination filename already exists.

The Adaptive Video Recovery Engine examines the container, locates surviving packets and tests candidate H.264 headers. When the remaining data supports it, the engine also reconstructs AAC packet boundaries. It checks the output by decoding it and testing seeking.

Recovery depends on the data that survived. A missing index or lost timestamps can leave gaps, affect playback speed or cause audio loss or drift. Keep a separate backup of important recordings.

### Run from source

1. Install [Python 3.14 for Windows x64](https://www.python.org/downloads/windows/) and download a full [FFmpeg build with FFprobe](https://ffmpeg.org/download.html#build-windows) that supports the `fd` protocol, libx264 and libx265.
2. Clone this repository or extract the source archive to a local folder. Create a `bin` folder next to `source` and place **ffmpeg.exe** and **ffprobe.exe** inside it. For additional reference-based recovery methods, extract [Untrunc](https://github.com/anthwlock/untrunc/releases) and its DLLs into `bin\untrunc`.
3. Open PowerShell in the project root and run the following commands.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r source\requirements.txt
.\.venv\Scripts\python.exe source\suite.py
```

Installing dependencies requires access to PyPI or a local package cache. Once set up, the app works offline. You can leave your system PATH unchanged.

### Build for Windows

Run the self-test before building. A successful test returns exit code 0.

```powershell
.\.venv\Scripts\python.exe source\suite.py --smart-test
if ($LASTEXITCODE -ne 0) { throw 'Self-test failed' }
.\.venv\Scripts\python.exe source\build.py
```

Launch `dist\Universal Video Converter & Repair\Universal Video Converter & Repair.exe`. Keep the entire output folder together when moving the app. PyInstaller copies the contents of `bin` into the build, so keep only the required tools there. Use a fresh destination for each build.

### Privacy and licensing

The app stores local history, recovery profiles and logs in `%LOCALAPPDATA%\UniversalVideoConverterRepair`. Logs can include filenames, paths and media details. Check reports before sharing them and choose folders outside cloud sync services for local-only processing.

The project’s source code is available under the [MIT License](LICENSE). This repository does not include third-party binaries. Before redistributing a Windows build, review the terms for your versions of [FFmpeg](https://ffmpeg.org/legal.html), [Untrunc](https://github.com/anthwlock/untrunc), [Qt for Python](https://doc.qt.io/qtforpython-6/licenses.html), [Python](https://docs.python.org/3/license.html), [PyInstaller](https://pyinstaller.org/en/stable/license.html) and any bundled codecs.

[Русский](#возможности)
