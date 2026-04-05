# FFmpeg Video+Audio Joiner (Tk GUI)

Small cross‑platform Tkinter wrapper that muxes (merges) a separate video file with an audio file using ffmpeg. Includes single‑file mode and a batch pairing dialog with manual overrides.

## Features
- Single run: pick video, pick audio, choose output, run.
- Batch: match video/audio by filename stem; optionally hand‑pick pairs, custom output names, and per‑item inclusion.
- GPU/CPU toggle: CUDA (h264_cuvid + h264_nvenc) or CPU (libx264).
- Codec choices: auto/NVENC/libx264/copy for video; AAC/copy for audio.
- Extra ffmpeg args field for power users; overwrite checkbox (`-y`).
- Live log plus per‑file progress bar (parses `time=` from ffmpeg output; falls back to indeterminate when duration unknown).
- UTF‑8 tolerant logging to avoid crashes with non‑ASCII paths.
- Cancel button to stop the current run; summary of successes/failures after batch.
- Remembers last-used settings and pairings between sessions (stored at `~/.ffmpeg_join_ui.json`).

## Prerequisites
- Python 3.9+ (tested with 3.10+).
- ffmpeg build with ffprobe available on PATH or a known location (e.g., gyan.dev Windows build).
- Optional NVIDIA GPU + NVENC/NVDEC drivers for CUDA path.

## Quick start
```bash
python ffmpeg_join_ui.py
```
or (under windows 11 on powershell, it does that sometimes)
```bash
py -3 .\ffmpeg_join_ui.py
```
- Set the `ffmpeg.exe` path in the top field (or Browse).
- Choose Single or Batch tab.
- For Batch, set video/audio/output folders, adjust extension filters, and (optionally) open **Set pairs…** to confirm matches, custom names, and which items to process.
- Click **Run**.

## Notes
- Output naming: defaults to `<video_stem><suffix><video_ext>`; in pairing dialog you can override per‑file (extension optional; video extension is used if omitted).
- Progress: estimated from `time=` lines vs input duration from ffprobe; if parsing fails, the bar shows a spinner.
- Encoding: logs are forced to UTF‑8 with replacement to survive mixed encodings on Windows consoles.
- Progress requires ffprobe on PATH (or next to ffmpeg); otherwise the bar runs indeterminate.
- Logs are trimmed to keep memory use bounded in long runs.
- Vibe-coded using GPT-5.1-Codex-Max on High reasoning
- Overwrite: toggle `Overwrite output files (-y)` in the FFmpeg section to allow replacing existing outputs; otherwise ffmpeg will stop on existing files.
- Progress requires ffprobe on PATH (or alongside ffmpeg); without it, progress shows as indeterminate.

## Packaging (optional)
- Windows: `powershell -ExecutionPolicy Bypass -File build_win.ps1` → `dist/ffmpeg-join-gui.exe`
- Linux (Ubuntu/Debian): ensure Tk is installed (`sudo apt install python3-tk tk-dev`), then `./build_linux.sh` → `dist/ffmpeg-join-gui`
- Both scripts create a one-file build via PyInstaller; add `--icon your.ico` to the command inside the script if you want a custom icon.

## Roadmap ideas
- Drag‑and‑drop for Single tab.
- Persist last‑used paths and settings.
- Smarter duration/progress parsing across concat/complex filters.

## License
MIT — see [LICENSE](LICENSE).
