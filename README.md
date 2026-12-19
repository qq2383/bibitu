# Bibitu

<p align="center">
  <img src="assets/bibitu-logo-transparent.png" alt="Bibitu" width="150">
</p>

<p align="center"><b>Screenshot. Screen recording. Image annotation. Video frame grab.</b><br>
One desktop tool for the whole capture-to-annotation workflow — on Windows and macOS.</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/Qt-PySide6-41CD52?logo=qt&logoColor=white" alt="PySide6">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS-4E5866" alt="Windows / macOS">
  <img src="https://img.shields.io/badge/license-Apache%202.0-1f6feb" alt="Apache 2.0">
</p>

<p align="center">
  <img src="docs/screenshots/gallery.png" alt="Bibitu gallery" width="760">
</p>

[中文说明](README.zh-CN.md)

## What it does

**Screenshots** `Alt+Q` — full-screen overlay for region capture; click to grab an entire window, even when another window covers it; `Alt+Shift+Q` for a 3-second delay. Full annotation toolkit: rectangle, ellipse, arrow, brush, mosaic, text, numbered steps, text extraction, pin-to-screen and undo. Everything lands in the gallery automatically. **Pin** keeps a capture on top of everything else so you can copy from it without switching windows.

**Screen recording** `Alt+W` — select a region, confirm, record MP4 (H.264 / 30 fps / 10-min cap), and it goes into the same gallery. Press the hotkey again to stop. All three global hotkeys are remappable in settings; conflicts are rejected up front instead of failing silently.

**Gallery** — a thumbnail wall of captures and recordings. Filter by All / Images / Videos or by folder (archive, Desktop, Downloads, Pictures, plus folders you add). Six sort orders × direction and three thumbnail sizes, all persisted. Double-click an image to annotate, a video to play, or right-click for annotate / reveal / copy path / move to trash.

**Image viewer** — opens straight into annotation mode. Zoom follows the cursor; drag with Space + left click, middle click or the empty area; rotate ±90° with annotations intact; `←/→` walks the folder; `Ctrl+0` fits to the window and `Ctrl+1` returns to 1:1. Small images stay at 1:1 — scaling up only interpolates pixels, it adds no detail.

**Video, where it belongs** — double-click a video in the gallery and it plays in a window with frame stepping, speed control, progress memory and a local relay for `.m3u8` streams (segment cache plus six prefetch threads; the grey band on the seek bar shows what is cached). `Ctrl+E` grabs the current frame, saves a PNG into the archive and opens it in the annotation window.

**The shell provides** — four themes (dark, light, cream, pink-white; the Windows title bar follows), English and Simplified Chinese (English is the source language — drop in a `lang/*.json` to add another), system tray, single-instance activation, global hotkeys and plugin fault isolation — a broken plugin is rolled back without killing the others.

## Plugins

Bibitu supports plugins. A plugin is an independent, optional extension loaded from the `plugins/` directory beside the app — it is not part of Bibitu itself. The app provides the loading mechanism and a stable API; a plugin's features, availability and terms are set by its own provider.

## Shortcuts

| Key | Action |
|---|---|
| `Alt+Q` | Screenshot (region) |
| `Alt+Shift+Q` | Delayed screenshot (3 s) |
| `Alt+W` | Start / stop recording |
| `Ctrl+D` | Pin image on top |
| `Ctrl+0` / `Ctrl+1` | Viewer: fit to window / actual size |
| `←` `→` | Browse images |
| `Ctrl+E` | Grab the current video frame and open it for annotation |
| Space + drag / middle drag | Pan a zoomed image |

## Run it

The only hard dependency is PySide6 (`pip install pyside6`). `winsdk` is optional — without it only text extraction refuses to run. On macOS, install `pyobjc-framework-Quartz pyobjc-framework-Cocoa` for window picking and permission probing; capture, hotkeys and recording call system frameworks directly and work without PyObjC.

```bat
run.bat
```

With a console for debugging:

```bat
py -3.12 apps\bibitu\main.py
```

Developed on Python 3.12.10 / PySide6 6.12.0. QtMultimedia uses the FFmpeg backend, which is required for frame stepping; no external ffmpeg binary is needed.

Portable build (onedir: `apps/`, `plugins/`, `lang/` and `assets/` sit next to the exe, so plugins can be dropped in without rebuilding). Each run picks an empty output directory and never overwrites a previous build:

```bat
py -3.12 scripts\build_windows.py
rem output: dist\release<N>\Bibitu\ and the matching zip
```

## Config and data

Everything writable lives under `data/bibitu/`: `settings.json` (theme, language, window geometry), `capture/capture.json` (screenshot settings, archive folder, gallery folders, sort and thumbnail size), `media/media.json`, `media/playpos.json`, `media/plist.json` and `media/recent.json`. Stream cache is outside the project at `%LOCALAPPDATA%\Bibitu\stream\`, capped at 2 GB.

## Status

The shell and plugin system are in daily use on Windows. On macOS, hotkeys, whole-window capture, screen recording, window picking and trash are wired up; window picking and permission probing require PyObjC. Subtitles, audio-track switching and DRM are not implemented. [中文说明](README.zh-CN.md).

## License

Apache License 2.0 — see [LICENSE](LICENSE). Commercial use, modification and redistribution are allowed as long as the copyright notice and license text are retained.
