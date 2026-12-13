# IOSGram Uniquifier

IOSGram Uniquifier is a command-line tool for batch-processing photos and videos and assembling short clips. Choose a strength level, generate multiple variations of each source, or combine clips and still images with music, text, and stickers.

## Quick start on Windows

1. Install **Python 3.10 or later**, then clone or download this repository.
2. Open `start_en.bat` for English or `start_ru.bat` for Russian. The first run needs internet access. The launcher creates a local `.venv`, installs the Python packages, and checks for FFmpeg and FFprobe. If either tool is missing, it downloads the 64-bit Windows build, verifies the archive's SHA-256 checksum, and installs the missing executables in `bin/`. Later runs reuse this setup. [FFmpeg build used by the launcher](https://github.com/GyanD/codexffmpeg/releases/tag/9.1)
3. Put photos in `media/photo/input/` or videos in `media/video/input/`. Select **1** for photos or **2** for videos, then pick a strength level. Results appear in the corresponding `output/` folder. Press **0** to go back or exit.

### Manual setup

From the repository root in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

For the default video engine and `creator`, make `ffmpeg` and `ffprobe` available on `PATH`, or place both Windows executables in `bin/`. Use a build with the `libx264` encoder. The `legacy` engine can fall back to the FFmpeg executable supplied by `imageio-ffmpeg`.

## Command-line examples

Run these from the repository root in PowerShell. The examples use `sample.jpg` and `clip.mp4` in the indicated input folders. Both launchers forward arguments to `main.py`.

```powershell
# Create three variations of one photo.
.\start_en.bat --photos --engine reference --level 3 --copies 3 --input media/photo/input/sample.jpg

# Process a folder of videos at 720p.
.\start_en.bat --videos --engine reference --level 2 --copies 1 --quality fast --resolution 720p --input media/video/input

# Assemble a clip and a still image, with a short text overlay.
.\start_en.bat creator --seg media/video/input/clip.mp4 --seg media/photo/input/sample.jpg --text "Summer edit" --text-end 2 --copies 1 --out media/video/output

# Process photos with a fixed seed using the legacy engine.
.\start_en.bat --photos --engine legacy --level 2 --copies 1 --seed 42
```

Use `.\start_en.bat --help` for batch options and `.\start_en.bat creator --help` for assembly options. With a manual environment, use `.\.venv\Scripts\python.exe main.py` in place of the launcher.

### Engines and output

| Mode | Supported workflows |
| --- | --- |
| `reference` (default) | Batch photos and videos. `--input` accepts a file or folder, and `--out` sets the destination. Video output includes an H.264 MP4 and a JPG cover. |
| `legacy` | Batch processing in the standard folders, with custom templates, photo and video backgrounds, audio replacement or mixing, and fixed seeds. The `source` resolution option is available here. |
| `creator` | Assemble video and image segments in the order supplied. Add an optional intro, music, text variants, or stickers. Produces MP4 and JPG cover pairs. |

The built-in batch strength levels are **1** (light), **2** (medium), and **3** (strong). For standard video processing, `--quality` accepts `fast`, `balanced`, or `high`. The default video profile is 720 × 1280, H.264 via `libx264`, and AAC at 96 kbps.

Batch processing continues after individual files fail. It reports the number of results and errors, and returns exit code `1` if processing or manifest writing fails.

## Settings and presets

Choose **3** in the main menu to edit general settings or create and edit `legacy` templates. General settings are saved when you leave their menu. Use **Save template** in the template editor to keep template changes. Numeric ranges are entered as `min..max`, for example `0.01..0.03`.

Use these commands to inspect the built-in JSON configuration for the `reference` engine:

```powershell
.\start_en.bat reference-config photo --strength 3
.\start_en.bat reference-config video --strength 3
```

Save the fields you want to override in a JSON file. Pass it as `--config path/to/profile.json` with `--photos` or `--videos`, or set the profile path in the general settings to reuse it. An explicit batch configuration supplied with `--config` takes precedence over the saved profile path. The standalone `creator` command takes its settings through command-line options.

## Project folders

The app creates the input, output, background, and music folders when it starts. Settings and the batch manifest are created when written.

```text
media/
├── photo/
│   ├── input/
│   └── output/
├── video/
│   ├── input/
│   └── output/
├── bg/             # Images and clips used as backgrounds
├── music/          # Tracks for audio replacement or mixing
├── settings.json   # Local preferences and templates
└── manifest.json   # Batch inputs, outputs, levels, and checksums
```

Git ignores `media/`, `bin/`, and `.venv/`. Use `--out media/video/output` to keep standalone `creator` output there too. Its default destination is `batch/`.

## Tests

With the Python environment set up and FFmpeg and FFprobe available, run:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The suite creates synthetic images and clips in a temporary directory. See [AGENTS.md](AGENTS.md) for instructions on adjusting processing settings and verifying that changes persist.
