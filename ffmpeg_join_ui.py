"""
Small Tkinter UI that wraps an ffmpeg command to mux a video file with a
separate audio file. Supports one‑off runs and batch pairing by filename.

Tested on Windows paths; should work anywhere ffmpeg is available. No
dependencies beyond the standard library.
"""

import json
import queue
import subprocess
import threading
import tkinter as tk
import re
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText


CONFIG_PATH = Path.home() / ".ffmpeg_join_ui.json"


@dataclass
class MergeOptions:
    ffmpeg_path: str
    use_gpu: bool
    extra_args: str
    overwrite: bool
    video_codec: str
    audio_codec: str


def build_command(video: Path, audio: Path, output: Path, opts: MergeOptions) -> list[str]:
    """Construct the ffmpeg command list for subprocess."""
    base_cmd = [opts.ffmpeg_path]
    if opts.overwrite:
        base_cmd.append("-y")

    if opts.use_gpu:
        base_cmd += ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]

    base_cmd += [
        "-i",
        str(video),
        "-i",
        str(audio),
        "-map",
        "0",
        "-map",
        "1",
    ]

    # Video codec selection
    if opts.video_codec == "copy":
        base_cmd += ["-c:v", "copy"]
    elif opts.video_codec == "h264_nvenc":
        base_cmd += ["-c:v", "h264_nvenc"]
    elif opts.video_codec == "libx264":
        base_cmd += ["-c:v", "libx264"]
    else:  # auto
        base_cmd += ["-c:v", "h264_nvenc" if opts.use_gpu else "libx264"]

    # Audio codec selection
    if opts.audio_codec == "copy":
        base_cmd += ["-c:a", "copy"]
    else:  # default to AAC
        base_cmd += ["-c:a", "aac"]

    if opts.extra_args.strip():
        base_cmd += opts.extra_args.strip().split()

    base_cmd.append(str(output))
    return base_cmd


def safe_mkdir(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def probe_duration(ffmpeg_path: str, media_path: Path) -> float | None:
    """Return duration in seconds using ffprobe; None on failure."""
    ffmpeg = Path(ffmpeg_path)
    ffprobe = ffmpeg.with_name("ffprobe.exe") if ffmpeg.suffix.lower() == ".exe" else ffmpeg.with_name("ffprobe")
    candidates = [str(ffprobe), str(ffmpeg.parent / "ffprobe"), "ffprobe"]
    for exe in candidates:
        try:
            out = subprocess.check_output(
                [exe, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(media_path)],
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            return float(out.strip())
        except Exception:
            continue
    return None


time_re = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")


def parse_ffmpeg_time(line: str) -> float | None:
    """Extract elapsed seconds from an ffmpeg progress line."""
    m = time_re.search(line)
    if not m:
        return None
    h, mnt, s = m.groups()
    return int(h) * 3600 + int(mnt) * 60 + float(s)


class FFMpegUI(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("FFmpeg Video+Audio Joiner")
        self.geometry("860x640")

        self.queue: queue.Queue = queue.Queue()
        self.running = False
        self.worker_thread: threading.Thread | None = None
        self.manual_pairs: dict[Path, tuple[Path | None, str | None, bool]] = {}
        self.manual_pairs_dirs: tuple[Path, Path] | None = None
        self.progress_var = tk.DoubleVar(value=0)
        self.progress_label = tk.StringVar(value="Idle")
        self.overwrite = tk.BooleanVar(value=False)
        self.video_codec = tk.StringVar(value="auto")
        self.audio_codec = tk.StringVar(value="aac")
        self.cleanup_on_cancel = tk.BooleanVar(value=True)
        self.cancel_requested = False
        self.current_process: subprocess.Popen | None = None
        self.current_output: Path | None = None
        self.max_log_lines = 4000

        self._build_ui()
        self.after(100, self._poll_queue)
        self._load_config()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        notebook = ttk.Notebook(self)
        notebook.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        self.single_tab = ttk.Frame(notebook)
        self.batch_tab = ttk.Frame(notebook)
        notebook.add(self.single_tab, text="Single")
        notebook.add(self.batch_tab, text="Batch")

        self._build_common_controls()
        self._build_single_tab()
        self._build_batch_tab()
        self._build_log()
        self._build_progress()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_common_controls(self) -> None:
        frm = ttk.LabelFrame(self, text="FFmpeg")
        frm.pack(fill=tk.X, padx=8, pady=(8, 0))

        ttk.Label(frm, text="ffmpeg.exe path:").grid(row=0, column=0, padx=6, pady=6, sticky="w")
        self.ffmpeg_path = tk.StringVar(value="")
        entry = ttk.Entry(frm, textvariable=self.ffmpeg_path, width=90)
        entry.grid(row=0, column=1, padx=6, pady=6, sticky="we")
        ttk.Button(frm, text="Browse", command=self._pick_ffmpeg).grid(row=0, column=2, padx=6, pady=6)
        ttk.Button(frm, text="Detect", command=self._detect_ffmpeg).grid(row=0, column=3, padx=6, pady=6)

        self.use_gpu = tk.BooleanVar(value=True)
        ttk.Checkbutton(frm, text="Use NVIDIA GPU (cuvid + nvenc)", variable=self.use_gpu).grid(
            row=1, column=1, sticky="w", padx=6
        )

        ttk.Checkbutton(frm, text="Overwrite output files (-y)", variable=self.overwrite).grid(
            row=1, column=2, sticky="w", padx=6
        )

        ttk.Checkbutton(frm, text="Delete partial file on cancel", variable=self.cleanup_on_cancel).grid(
            row=1, column=3, sticky="w", padx=6
        )

        ttk.Label(frm, text="Extra ffmpeg args (optional):").grid(row=2, column=0, padx=6, pady=6, sticky="w")
        self.extra_args = tk.StringVar(value="")
        ttk.Entry(frm, textvariable=self.extra_args, width=90).grid(row=2, column=1, padx=6, pady=6, sticky="we")

        ttk.Label(frm, text="Video codec:").grid(row=3, column=0, padx=6, pady=6, sticky="w")
        ttk.Combobox(
            frm,
            textvariable=self.video_codec,
            values=["auto", "h264_nvenc", "libx264", "copy"],
            state="readonly",
            width=18,
        ).grid(row=3, column=1, sticky="w", padx=6, pady=6)

        ttk.Label(frm, text="Audio codec:").grid(row=3, column=2, padx=6, pady=6, sticky="w")
        ttk.Combobox(
            frm,
            textvariable=self.audio_codec,
            values=["aac", "copy"],
            state="readonly",
            width=10,
        ).grid(row=3, column=3, sticky="w", padx=6, pady=6)

        frm.columnconfigure(1, weight=1)

    def _build_single_tab(self) -> None:
        frm = ttk.Frame(self.single_tab, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)

        self.single_video = tk.StringVar()
        self.single_audio = tk.StringVar()
        self.single_output = tk.StringVar()

        self._row_with_browse(frm, "Video file:", self.single_video, 0, self._pick_video)
        self._row_with_browse(frm, "Audio file:", self.single_audio, 1, self._pick_audio)
        self._row_with_browse(frm, "Output file:", self.single_output, 2, self._pick_output)

        ttk.Button(frm, text="Run", command=self._run_single).grid(row=3, column=1, sticky="e", pady=(10, 0))
        frm.columnconfigure(1, weight=1)

    def _build_batch_tab(self) -> None:
        frm = ttk.Frame(self.batch_tab, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)

        self.batch_video_dir = tk.StringVar()
        self.batch_audio_dir = tk.StringVar()
        self.batch_output_dir = tk.StringVar()
        self.batch_video_exts = tk.StringVar(value=".mp4,.mkv")
        self.batch_audio_exts = tk.StringVar(value=".weba,.m4a,.aac,.mp3")
        self.batch_suffix = tk.StringVar(value="")

        self._row_with_browse(frm, "Video folder:", self.batch_video_dir, 0, self._pick_video_dir)
        self._row_with_browse(frm, "Audio folder:", self.batch_audio_dir, 1, self._pick_audio_dir)
        self._row_with_browse(frm, "Output folder:", self.batch_output_dir, 2, self._pick_output_dir)

        ttk.Label(frm, text="Video extensions (comma separated):").grid(row=3, column=0, sticky="w", pady=6)
        ttk.Entry(frm, textvariable=self.batch_video_exts).grid(row=3, column=1, sticky="we", pady=6)

        ttk.Label(frm, text="Audio extensions (comma separated):").grid(row=4, column=0, sticky="w", pady=6)
        ttk.Entry(frm, textvariable=self.batch_audio_exts).grid(row=4, column=1, sticky="we", pady=6)

        ttk.Label(frm, text="Output suffix (optional):").grid(row=5, column=0, sticky="w", pady=6)
        ttk.Entry(frm, textvariable=self.batch_suffix).grid(row=5, column=1, sticky="we", pady=6)

        btns = ttk.Frame(frm)
        btns.grid(row=6, column=1, sticky="e", pady=(10, 0))
        ttk.Button(btns, text="Set pairs…", command=self._open_pairing_dialog).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Run Batch", command=self._run_batch).pack(side=tk.LEFT)
        frm.columnconfigure(1, weight=1)

    def _build_log(self) -> None:
        frm = ttk.LabelFrame(self, text="Log")
        frm.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)
        self.log = ScrolledText(frm, height=12, state="disabled")
        self.log.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

    def _build_progress(self) -> None:
        frm = ttk.LabelFrame(self, text="Progress")
        frm.pack(fill=tk.X, padx=8, pady=(0, 8))
        ttk.Label(frm, textvariable=self.progress_label).pack(anchor="w", padx=8, pady=4)
        self.progress = ttk.Progressbar(frm, variable=self.progress_var, maximum=100, mode="determinate")
        self.progress.pack(fill=tk.X, padx=8, pady=(0, 4))
        self.cancel_btn = ttk.Button(frm, text="Cancel current", command=self._cancel_run, state="disabled")
        self.cancel_btn.pack(anchor="e", padx=8, pady=(0, 8))

    # ----------------------------------------------------------------- Helpers
    def _row_with_browse(self, parent, label, var, row, command):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=6)
        ttk.Entry(parent, textvariable=var).grid(row=row, column=1, sticky="we", padx=6, pady=6)
        ttk.Button(parent, text="Browse", command=command).grid(row=row, column=2, padx=6, pady=6)

    def _pick_ffmpeg(self):
        path = filedialog.askopenfilename(title="Select ffmpeg executable", filetypes=[["ffmpeg", "ffmpeg*"], ["All", "*"]])
        if path:
            self.ffmpeg_path.set(path)

    def _detect_ffmpeg(self):
        import shutil

        found = shutil.which("ffmpeg")
        if found:
            self.ffmpeg_path.set(found)
            self._log(f"Detected ffmpeg at {found}")
        else:
            messagebox.showinfo("Not found", "ffmpeg not found on PATH. Please Browse to select it.")

    def _pick_video(self):
        path = filedialog.askopenfilename(title="Select video file")
        if path:
            self.single_video.set(path)

    def _pick_audio(self):
        path = filedialog.askopenfilename(title="Select audio file")
        if path:
            self.single_audio.set(path)

    def _pick_output(self):
        path = filedialog.asksaveasfilename(title="Save output", defaultextension=".mp4")
        if path:
            self.single_output.set(path)

    def _pick_video_dir(self):
        path = filedialog.askdirectory(title="Select video folder")
        if path:
            self.batch_video_dir.set(path)

    def _pick_audio_dir(self):
        path = filedialog.askdirectory(title="Select audio folder")
        if path:
            self.batch_audio_dir.set(path)

    def _pick_output_dir(self):
        path = filedialog.askdirectory(title="Select output folder")
        if path:
            self.batch_output_dir.set(path)

    # ---------------------------------------------------------------- Validation
    def _validate_ffmpeg(self) -> bool:
        path_str = self.ffmpeg_path.get().strip()
        if not path_str:
            self._detect_ffmpeg()
            path_str = self.ffmpeg_path.get().strip()
        path = Path(path_str)
        if not path.exists():
            messagebox.showerror("Missing ffmpeg", f"ffmpeg not found at:\n{path}")
            return False
        return True

    def _check_running(self) -> bool:
        if self.running:
            messagebox.showinfo("Busy", "A merge is already running. Please wait.")
            return True
        return False

    def _cancel_run(self):
        if not self.running:
            return
        self.cancel_requested = True
        self.progress_label.set("Cancelling…")
        if self.current_process and self.current_process.poll() is None:
            try:
                self.current_process.terminate()
            except Exception:
                pass

    # ---------------------------------------------------------------- Single
    def _run_single(self):
        if self._check_running() or not self._validate_ffmpeg():
            return

        video = Path(self.single_video.get())
        audio = Path(self.single_audio.get())
        output = Path(self.single_output.get())

        if not video.exists() or not audio.exists():
            messagebox.showerror("Missing file", "Please select valid video and audio files.")
            return
        if not output:
            messagebox.showerror("Output required", "Please choose an output file.")
            return

        opts = MergeOptions(
            self.ffmpeg_path.get(),
            self.use_gpu.get(),
            self.extra_args.get(),
            self.overwrite.get(),
            self.video_codec.get(),
            self.audio_codec.get(),
        )
        cmd = build_command(video, audio, output, opts)
        safe_mkdir(output)
        self._start_worker([(video, audio, output, cmd)])

    # ---------------------------------------------------------------- Batch
    def _run_batch(self):
        if self._check_running() or not self._validate_ffmpeg():
            return

        vdir, adir, odir, video_exts, audio_exts, suffix = self._gather_batch_inputs()
        if not vdir:
            messagebox.showerror("Missing paths", "Please select video, audio, and output folders.")
            return

        videos, audio_index, audio_list = self._collect_files(vdir, adir, video_exts, audio_exts)
        tasks = self._build_tasks(videos, audio_index, audio_list, odir, suffix)
        if not tasks:
            messagebox.showinfo("Nothing to do", "No video/audio pairs were selected or matched.")
            return

        self._start_worker(tasks)

    # --------------------------------------------------------------- Worker loop
    def _start_worker(self, tasks: list[tuple[Path, Path, Path, list[str]]]):
        self.running = True
        self.cancel_requested = False
        self._log("Starting…")
        self.cancel_btn.state(["!disabled"])

        def runner():
            total = len(tasks)
            failures = []
            successes = 0
            warned_no_probe = False
            for idx, (video, audio, output, cmd) in enumerate(tasks, start=1):
                if self.cancel_requested:
                    self.queue.put("✖ Cancelled by user.")
                    break
                if output.exists() and not self.overwrite.get():
                    self.queue.put(f"Skip: {output.name} exists (overwrite off).")
                    continue
                self.current_output = output
                self.queue.put(f"\n=== ({idx}/{total}) {video.name} + {audio.name} -> {output.name} ===")
                self.queue.put("Command: " + " ".join(cmd))
                duration = probe_duration(self.ffmpeg_path.get(), video)
                if duration is None and not warned_no_probe:
                    self.queue.put("ffprobe not available; progress will be indeterminate.")
                    warned_no_probe = True
                self.queue.put(("PROGRESS_RESET", f"{output.name} ({idx}/{total})", duration))
                try:
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",  # avoid crash on mixed encodings
                        bufsize=1,
                    )
                    self.current_process = proc
                    for line in proc.stdout:  # type: ignore[union-attr]
                        line = line.rstrip()
                        self.queue.put(line)
                        if self.cancel_requested:
                            proc.terminate()
                            break
                        if duration:
                            t = parse_ffmpeg_time(line)
                            if t is not None and duration > 0:
                                pct = min(100.0, (t / duration) * 100)
                                self.queue.put(("PROGRESS", pct, None))
                    proc.wait()
                    self.current_process = None
                    if self.cancel_requested and self.cleanup_on_cancel.get() and self.current_output and self.current_output.exists():
                        try:
                            self.current_output.unlink()
                            self.queue.put(f"Deleted partial output {self.current_output.name}")
                        except Exception:
                            self.queue.put(f"Could not delete partial output {self.current_output.name}")
                    if self.cancel_requested:
                        self.queue.put("✖ Cancelled by user.")
                        break
                    if proc.returncode == 0:
                        self.queue.put("✔ Done")
                        self.queue.put(("PROGRESS", 100.0, None))
                        successes += 1
                    else:
                        msg = f"{output.name} failed (code {proc.returncode})"
                        failures.append(msg)
                        self.queue.put(f"✖ {msg}")
                        # continue to next file
                except FileNotFoundError:
                    self.queue.put("ffmpeg executable not found. Check the path above.")
                    failures.append("ffmpeg not found")
                    break
                except Exception as exc:  # pragma: no cover - broad guard for UI usage
                    failures.append(str(exc))
                    self.queue.put(f"Unexpected error: {exc}")
                    break

            self.current_process = None
            self.current_output = None
            summary = f"Batch summary: {successes} succeeded, {len(failures)} failed"
            if self.cancel_requested:
                summary += " (cancelled)."
            self.queue.put(summary)
            for f in failures:
                self.queue.put(f" - {f}")

            self.queue.put("__DONE__")

        self.worker_thread = threading.Thread(target=runner, daemon=True)
        self.worker_thread.start()

    def _poll_queue(self):
        try:
            while True:
                msg = self.queue.get_nowait()
                if msg == "__DONE__":
                    self.running = False
                    self._set_progress(0, "Idle")
                    self.cancel_btn.state(["disabled"])
                    break
                if isinstance(msg, tuple):
                    kind = msg[0]
                    if kind == "PROGRESS_RESET":
                        label, duration = msg[1], msg[2]
                        self._set_progress(0 if duration else None, label)
                    elif kind == "PROGRESS":
                        self._set_progress(msg[1], None)
                else:
                    self._log(msg)
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    def _log(self, text: str):
        self.log.configure(state="normal")
        self.log.insert(tk.END, text + "\n")
        # Trim log to avoid unbounded growth
        lines = int(self.log.index("end-1c").split(".")[0])
        if lines > self.max_log_lines:
            self.log.delete("1.0", f"{lines - self.max_log_lines}.0")
        self.log.see(tk.END)
        self.log.configure(state="disabled")

    def _set_progress(self, value: float | None, label: str | None):
        if label:
            self.progress_label.set(label)
        if value is None:
            self.progress.config(mode="indeterminate")
            self.progress.start(50)
        else:
            if self.progress["mode"] != "determinate":
                self.progress.stop()
                self.progress.config(mode="determinate")
            self.progress_var.set(value)
        self.update_idletasks()

    # ----------------------------------------------------------- Config
    def _load_config(self):
        if not CONFIG_PATH.exists():
            return
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return

        self.ffmpeg_path.set(data.get("ffmpeg_path", self.ffmpeg_path.get()))
        self.use_gpu.set(data.get("use_gpu", self.use_gpu.get()))
        self.overwrite.set(data.get("overwrite", self.overwrite.get()))
        self.extra_args.set(data.get("extra_args", ""))
        self.video_codec.set(data.get("video_codec", "auto"))
        self.audio_codec.set(data.get("audio_codec", "aac"))
        self.cleanup_on_cancel.set(data.get("cleanup_on_cancel", self.cleanup_on_cancel.get()))

        single = data.get("single", {})
        self.single_video.set(single.get("video", ""))
        self.single_audio.set(single.get("audio", ""))
        self.single_output.set(single.get("output", ""))

        batch = data.get("batch", {})
        self.batch_video_dir.set(batch.get("video_dir", ""))
        self.batch_audio_dir.set(batch.get("audio_dir", ""))
        self.batch_output_dir.set(batch.get("output_dir", ""))
        self.batch_video_exts.set(batch.get("video_exts", self.batch_video_exts.get()))
        self.batch_audio_exts.set(batch.get("audio_exts", self.batch_audio_exts.get()))
        self.batch_suffix.set(batch.get("suffix", self.batch_suffix.get()))

        pairs = data.get("manual_pairs", [])
        if pairs and batch.get("video_dir") and batch.get("audio_dir"):
            vdir = Path(batch["video_dir"])
            adir = Path(batch["audio_dir"])
            mp: dict[Path, tuple[Path | None, str | None, bool]] = {}
            for item in pairs:
                video_path = Path(item["video"])
                audio_str = item.get("audio")
                audio_path = Path(audio_str) if audio_str else None
                mp[video_path] = (
                    audio_path,
                    item.get("output_name"),
                    bool(item.get("enabled", True)),
                )
            self.manual_pairs = mp
            self.manual_pairs_dirs = (vdir, adir)

    def _save_config(self):
        data = {
            "ffmpeg_path": self.ffmpeg_path.get(),
            "use_gpu": self.use_gpu.get(),
            "overwrite": self.overwrite.get(),
            "extra_args": self.extra_args.get(),
            "video_codec": self.video_codec.get(),
            "audio_codec": self.audio_codec.get(),
            "cleanup_on_cancel": self.cleanup_on_cancel.get(),
            "single": {
                "video": self.single_video.get(),
                "audio": self.single_audio.get(),
                "output": self.single_output.get(),
            },
            "batch": {
                "video_dir": self.batch_video_dir.get(),
                "audio_dir": self.batch_audio_dir.get(),
                "output_dir": self.batch_output_dir.get(),
                "video_exts": self.batch_video_exts.get(),
                "audio_exts": self.batch_audio_exts.get(),
                "suffix": self.batch_suffix.get(),
            },
            "manual_pairs": [],
        }

        if self.manual_pairs and self.manual_pairs_dirs:
            pairs_list = []
            for video, (audio, name, enabled) in self.manual_pairs.items():
                pairs_list.append(
                    {
                        "video": str(video),
                        "audio": str(audio) if audio else None,
                        "output_name": name,
                        "enabled": enabled,
                    }
                )
            data["manual_pairs"] = pairs_list

        try:
            CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _on_close(self):
        self._save_config()
        self.destroy()

    # ----------------------------------------------------------- Pairing helpers
    def _gather_batch_inputs(self):
        vdir = Path(self.batch_video_dir.get())
        adir = Path(self.batch_audio_dir.get())
        odir = Path(self.batch_output_dir.get())
        if not (vdir.exists() and adir.exists() and odir):
            return None, None, None, None, None, None
        video_exts = {e.strip().lower() for e in self.batch_video_exts.get().split(",") if e.strip()}
        audio_exts = {e.strip().lower() for e in self.batch_audio_exts.get().split(",") if e.strip()}
        suffix = self.batch_suffix.get().strip()
        return vdir, adir, odir, video_exts, audio_exts, suffix

    def _collect_files(self, vdir: Path, adir: Path, video_exts: set[str], audio_exts: set[str]):
        videos = [p for p in vdir.iterdir() if p.suffix.lower() in video_exts]
        audio_list = [p for p in adir.iterdir() if p.suffix.lower() in audio_exts]
        audio_index = {p.stem.lower(): p for p in audio_list}
        return videos, audio_index, audio_list

    def _build_tasks(self, videos, audio_index, audio_list, odir: Path, suffix: str):
        tasks = []
        using_manual = self.manual_pairs and self.manual_pairs_dirs == (
            Path(self.batch_video_dir.get()),
            Path(self.batch_audio_dir.get()),
        )

        if using_manual:
            self._log("Using manual pairs.")
            pair_source = self.manual_pairs
        else:
            pair_source = None

        for video in videos:
            if pair_source is not None:
                audio, custom_name, enabled = pair_source.get(video, (None, None, True))
                if not enabled:
                    self._log(f"Skip: unchecked {video.name}")
                    continue
                if audio is None:
                    self._log(f"Skip: no audio selected for {video.name}")
                    continue
            else:
                audio = audio_index.get(video.stem.lower())
                custom_name = None
                if not audio:
                    self._log(f"Skip: no audio for {video.name}")
                    continue

            if custom_name:
                out_name = Path(custom_name).name
                if not Path(out_name).suffix:
                    # If user omitted extension, keep original video extension.
                    out_name = out_name + video.suffix
            else:
                out_name = f"{video.stem}{suffix}{video.suffix}"
            output = odir / out_name
            opts = MergeOptions(
                self.ffmpeg_path.get(),
                self.use_gpu.get(),
                self.extra_args.get(),
                self.overwrite.get(),
                self.video_codec.get(),
                self.audio_codec.get(),
            )
            cmd = build_command(video, audio, output, opts)
            safe_mkdir(output)
            tasks.append((video, audio, output, cmd))

        return tasks

    def _open_pairing_dialog(self):
        vdir, adir, _, video_exts, audio_exts, _ = self._gather_batch_inputs()
        if not vdir:
            messagebox.showerror("Missing paths", "Select video and audio folders first.")
            return

        videos, audio_index, audio_list = self._collect_files(vdir, adir, video_exts, audio_exts)
        if not videos or not audio_list:
            messagebox.showinfo("Nothing to pair", "Need at least one video and one audio file.")
            return

        dlg = tk.Toplevel(self)
        dlg.title("Pair videos to audio")
        dlg.geometry("650x400")
        dlg.grab_set()

        control_bar = ttk.Frame(dlg)
        control_bar.pack(fill="x", padx=10, pady=6)

        canvas = tk.Canvas(dlg, borderwidth=0)
        frame = ttk.Frame(canvas)
        vsb = ttk.Scrollbar(dlg, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)

        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.create_window((0, 0), window=frame, anchor="nw")

        def on_frame_configure(_event):
            canvas.configure(scrollregion=canvas.bbox("all"))

        frame.bind("<Configure>", on_frame_configure)

        ttk.Label(frame, text="Use").grid(row=0, column=0, sticky="w", padx=6, pady=6)
        ttk.Label(frame, text="Video").grid(row=0, column=1, sticky="w", padx=6, pady=6)
        ttk.Label(frame, text="Audio").grid(row=0, column=2, sticky="w", padx=6, pady=6)
        ttk.Label(frame, text="Output name").grid(row=0, column=3, sticky="w", padx=6, pady=6)

        audio_names = [p.name for p in audio_list]
        audio_vars: dict[Path, tk.StringVar] = {}
        name_vars: dict[Path, tk.StringVar] = {}
        use_vars: dict[Path, tk.BooleanVar] = {}

        for idx, video in enumerate(videos, start=1):
            prior = self.manual_pairs.get(video) if self.manual_pairs_dirs == (vdir, adir) else None
            use_default = True if prior is None else prior[2]

            use_var = tk.BooleanVar(value=use_default)
            use_vars[video] = use_var
            ttk.Checkbutton(frame, variable=use_var).grid(row=idx, column=0, padx=6, pady=4, sticky="w")

            ttk.Label(frame, text=video.name).grid(row=idx, column=1, sticky="w", padx=6, pady=4)
            var = tk.StringVar()
            default_audio = audio_index.get(video.stem.lower())
            if prior and prior[0]:
                var.set(prior[0].name)
            elif default_audio:
                var.set(default_audio.name)
            audio_vars[video] = var
            cb = ttk.Combobox(frame, textvariable=var, values=["(skip)"] + audio_names, state="readonly", width=50)
            if not var.get():
                cb.set("(skip)")
            cb.grid(row=idx, column=2, sticky="we", padx=6, pady=4)

            name_var = tk.StringVar()
            # Prefill with default output naming.
            if prior and prior[1]:
                name_var.set(prior[1])
            else:
                name_var.set(f"{video.stem}{self.batch_suffix.get().strip()}{video.suffix}")
            name_vars[video] = name_var
            ttk.Entry(frame, textvariable=name_var, width=38).grid(row=idx, column=3, sticky="we", padx=6, pady=4)

        def check_all():
            for var in use_vars.values():
                var.set(True)

        def uncheck_all():
            for var in use_vars.values():
                var.set(False)

        ttk.Button(control_bar, text="Check all", command=check_all).pack(side="left", padx=(0, 6))
        ttk.Button(control_bar, text="Uncheck all", command=uncheck_all).pack(side="left")

        def save_pairs():
            selected = {}
            audio_by_name = {p.name: p for p in audio_list}
            for video, var in audio_vars.items():
                name = var.get()
                custom_out = name_vars[video].get().strip()
                enabled = use_vars[video].get()
                if not enabled:
                    selected[video] = (None, custom_out or None, False)
                    continue
                if not name or name == "(skip)":
                    selected[video] = (None, custom_out or None, True)
                    continue
                audio_path = audio_by_name.get(name)
                if audio_path:
                    selected[video] = (audio_path, custom_out or None, True)
            self.manual_pairs = selected
            self.manual_pairs_dirs = (vdir, adir)
            paired_count = sum(1 for a, _, enabled in selected.values() if a and enabled)
            self._log(f"Saved {paired_count} manual pairs.")
            dlg.destroy()

        ttk.Button(dlg, text="Save", command=save_pairs).pack(side="right", padx=10, pady=10)


def main():
    app = FFMpegUI()
    app.mainloop()


if __name__ == "__main__":
    main()
