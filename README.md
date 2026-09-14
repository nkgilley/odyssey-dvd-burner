# Odyssey DVD Master 💿

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![Platform: macOS](https://img.shields.io/badge/platform-macOS-lightgrey.svg)](https://apple.com/macos)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Compatibility: Honda Odyssey](https://img.shields.io/badge/compatible-Honda%20Odyssey%20RES-success.svg)](#the-automotive-dvd-problem)

A specialized web application for macOS to browse your personal media library (NAS / SMB / local), select movies or TV show episodes, visualize real-time disc capacity and bitrate trade-offs, and author **strictly compliant DVD-Video discs guaranteed to play in picky automotive players** (like the Panasonic / Alpine Rear Entertainment Systems in Honda Odysseys).

---

## The Automotive DVD Problem

Most modern software tools (and macOS's native `hdiutil`) burn DVDs that work fine in computer optical drives or modern home Blu-ray players, but **fail completely in car DVD systems**—causing blank screens, "Bad Disc" errors, or freezing on an unclickable "Stop" button.

This application solves the four strict hardware firmware quirks of car players:

1. **Explicit First Play Command (`JumpTT 1`):** In-car firmware strictly requires a valid First Play Program Chain (`VMG_FP_PGC`) in `VIDEO_TS.IFO`. Without an explicit `JumpTT 1`, the player executes the chain, encounters no target, and immediately halts into a locked "Stop" state.
2. **Strict Physical Sector Padding (`mkisofs -dvd-video`):** The DVD-Video specification mandates a minimum 32 KB error-correction physical sector gap between `VIDEO_TS.IFO` and backup `VIDEO_TS.BUP`. Generic ISO creators (like `hdiutil makehybrid`) do not add this padding. This app uses `mkisofs -dvd-video` to enforce official sector ordering and physical padding.
3. **Automatic Aspect Ratio Normalization:** Modern theatrical movies (2.39:1 / 2.40:1) and classic TV shows (4:3) are automatically scaled with smart letterboxing/pillarboxing into standard 720×480 NTSC 16:9 frames so characters never look vertically stretched or squished on the car ceiling display.
4. **Automotive Jitter Reduction (4x Burn):** Portable USB drives burning at 8x produce shallow optical pits on DVD-R dye. Automotive laser pickups (which contend with road vibration and aged diodes) require the deeper, higher-reflectivity pits produced by a **4x write speed**.

---

## Features

* **Real-Time Disc Capacity & Quality Gauge:** 
  * Dynamically calculates runtime, optimal MPEG-2 bitrate, and estimated ISO size as you add or remove titles.
  * Color-coded quality tier recommendations:
    * 🟢 **Pristine Retail DVD Quality** (≤ 125 mins, ~5,000–6,500 kbps)
    * 🔵 **High Quality** (≤ 180 mins, ~3,500–4,500 kbps)
    * 🟡 **Medium Quality** (≤ 225 mins, ~2,500–3,500 kbps)
    * 🔴 **Exceeds Recommended Capacity** (> 225 mins)
* **Bulk Folder & Season Adding:** Add an entire TV season (e.g., 50+ episodes of *Bluey*) with a single click.
* **Human Natural Sorting:** Episodes and search results are sorted using natural alphanumeric ordering (`S01E01`, `S01E02`, `S01E10` rather than alphabetical order). Includes a **"Sort Episodes"** button in the queue.
* **Universal Format Ingestion:** Handles virtually any input video or audio format via FFmpeg (HEVC/H.265, H.264, AV1, 4K, 1080p, Atmos, TrueHD, DTS, EAC3, AAC, FLAC) and normalizes it to pristine NTSC DVD-Video with clear stereo dialogue.
* **Local Fast-Path Pipeline:** Video files are streamed to local NVMe storage one title at a time for maximum transcode speed, and source copies are deleted immediately after transcoding to protect local SSD space.
* **Live Web Dashboard:** Monitor copying, transcoding, authoring, and burning progress in real time via Server-Sent Events (SSE) with an auto-scrolling terminal console.

---

## Prerequisites

This app requires macOS and the following tools available via [Homebrew](https://brew.sh):

```bash
brew install ffmpeg dvdauthor cdrtools
```

* An external USB DVD burner (e.g. Optiarc, LG, Pioneer, Apple SuperDrive)
* Blank single-layer DVD-R media (DVD-5, 4.7 GB)

---

## Quick Start

1. **Clone the repository:**
   ```bash
   git clone https://github.com/nkgilley/odyssey-dvd-burner.git
   cd odyssey-dvd-burner
   ```

2. **Launch the application:**
   ```bash
   ./run.sh
   ```
   *The script will automatically create a Python virtual environment and install the minimal dependencies (`Flask`).*

3. **Open in browser:**
   Navigate to **[http://localhost:5055](http://localhost:5055)**.

---

## Running as a Background Service (macOS LaunchAgent)

To run the application silently in the background on your Mac—starting automatically at login with zero open terminal windows:

```bash
./install_service.sh
```

To stop and remove the background service:
```bash
./uninstall_service.sh
```

---

## Configuration

You can customize your media library paths and server port using environment variables or a `.env` file (see `.env.example`):

| Variable | Default | Description |
| :--- | :--- | :--- |
| `MOVIES_DIR` | `/Volumes/video/Movies` | Path to your Movies directory |
| `TV_DIR` | `/Volumes/video/TV Shows` | Path to your TV Shows directory |
| `PORT` | `5055` | Web server listening port |
| `HOST` | `0.0.0.0` | Web server bind address |
| `SCRATCH_DIR`| `/tmp/odyssey_burner` | Temporary local SSD staging directory |

---

## Pipeline Overview

```
[Unraid / NAS Video File]
          │
          ▼  (16 MB chunked streaming copy)
[Local Mac SSD (/tmp)]
          │
          ▼  (FFmpeg: NTSC 720x480, 16:9 letterbox pad, AC3 192k)
[Compliant MPEG-2 Stream]
          │
          ▼  (dvdauthor: JumpTT 1 First Play, 5-min chapter intervals)
[VIDEO_TS / AUDIO_TS Filesystem]
          │
          ▼  (mkisofs: -dvd-video 32 KB error-correction sector padding)
[Strict DVD-Video ISO Image]
          │
          ▼  (hdiutil: 4x write speed for high optical reflectivity)
[Finished Honda Odyssey DVD-R] 📀 (Auto-Ejected)
```

---

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.
