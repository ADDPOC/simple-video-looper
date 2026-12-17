"""Video Looper: repeat a video until it fills a chosen length, up to 6 hours.

Double-click to run. Needs Python 3 and FFmpeg (ffmpeg and ffprobe on PATH).
The clip is prepared once and then copied, however long the final video is.
"""

import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import tkinter as tk
import webbrowser
from contextlib import contextmanager
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

APP_NAME = "Video Looper"
MAX_SECONDS = 6 * 60 * 60
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
YOUTUBE_UPLOAD = "https://www.youtube.com/upload"
SETTINGS = Path.home() / ".video_looper.json"
BLEND_SECONDS = 1  # How long the end of a clip takes to dissolve into its start.
SAMPLE_RATE = 48000
VIDEO_TYPES = ("*.mp4 *.mov *.mkv *.webm *.avi *.wmv *.flv *.mpg *.mpeg *.m4v "
               "*.ts *.mts *.m2ts *.3gp")


class LoopError(Exception):
    """A problem to show to the user as is."""


class Cancelled(Exception):
    pass


@dataclass
class Format:
    """A file type to save as: what it can hold, and how to convert to it."""
    suffix: str
    video_codecs: tuple  # Empty means any.
    video_encoder: tuple
    audio_encoder: tuple


H264 = ("libx264", "-crf", "18", "-preset", "fast", "-pix_fmt", "yuv420p")
AAC = ("aac", "-b:a", "192k")
SAME = "Same as original"
FORMATS = {
    "MP4": Format(".mp4", ("h264", "hevc", "av1", "mpeg4"), H264, AAC),
    "MOV": Format(".mov", ("h264", "hevc", "mpeg4", "prores"), H264, AAC),
    "MKV": Format(".mkv", (), H264, AAC),
    "WebM": Format(".webm", ("vp8", "vp9", "av1"),
                   ("libvpx-vp9", "-crf", "24", "-b:v", "0", "-row-mt", "1",
                    "-deadline", "good", "-cpu-used", "4", "-pix_fmt", "yuv420p"),
                   ("libopus", "-b:a", "160k", "-ac", "2")),
    "AVI": Format(".avi", ("mpeg4", "mjpeg"),
                  ("mpeg4", "-q:v", "2", "-pix_fmt", "yuv420p"),
                  ("libmp3lame", "-b:a", "192k", "-ac", "2")),
    "WMV": Format(".wmv", ("wmv1", "wmv2", "wmv3", "vc1"),
                  ("wmv2", "-q:v", "2", "-pix_fmt", "yuv420p"),
                  ("wmav2", "-b:a", "192k", "-ar", "44100", "-ac", "2")),
    "FLV": Format(".flv", ("h264",), H264, AAC),
    "MPG": Format(".mpg", ("mpeg1video", "mpeg2video"),
                  ("mpeg2video", "-q:v", "2", "-maxrate", "15M", "-bufsize", "1835k",
                   "-pix_fmt", "yuv420p"),
                  ("mp2", "-b:a", "192k", "-ac", "2")),
}


@dataclass
class VideoInfo:
    seconds: float
    video_codec: str
    audio_codec: str | None
    audio_seconds: float | None  # Not every file says.

    def video_fits(self, target):
        """Return whether the picture can be kept as it is."""
        return not target.video_codecs or self.video_codec in target.video_codecs


def read_video(path):
    """Return the length and codecs of a video."""
    result = subprocess.run(
        ["ffprobe", "-v", "error",
         "-show_entries", "format=duration:stream=codec_type,codec_name,duration"
         ":stream_disposition=attached_pic", "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=NO_WINDOW,
    )
    try:
        info = json.loads(result.stdout)
        seconds = float(info["format"]["duration"])
    except (ValueError, KeyError):
        raise LoopError("That file could not be read as a video.") from None
    video = audio = audio_seconds = None
    for stream in info.get("streams", []):
        name = stream.get("codec_name", "unknown")
        if stream.get("codec_type") == "video":
            if not stream.get("disposition", {}).get("attached_pic"):
                video = video or name
        elif stream.get("codec_type") == "audio":
            if audio is None:
                audio = name
                if "duration" in stream:
                    audio_seconds = float(stream["duration"])
    if not video or seconds <= 0:
        raise LoopError("That file has no video in it.")
    return VideoInfo(seconds, video, audio, audio_seconds)


def estimated_size(source, source_seconds, target_seconds):
    return int(os.path.getsize(source) * target_seconds / source_seconds)


def check_request(source, output, source_seconds, target_seconds):
    if target_seconds <= 0:
        raise LoopError("Choose a length longer than zero.")
    if target_seconds > MAX_SECONDS:
        raise LoopError("The maximum length is 6 hours.")
    if target_seconds <= source_seconds:
        raise LoopError("The video is already that long. Choose a longer length.")
    if Path(source).resolve() == Path(output).resolve():
        raise LoopError("Save the looped video under a different name from the original.")


def check_disk_space(clip, clip_seconds, target_seconds, folder):
    needed = estimated_size(clip, clip_seconds, target_seconds)
    free = shutil.disk_usage(folder).free
    if needed > free:
        raise LoopError(
            f"Not enough disk space: this needs about {format_size(needed)}, "
            f"but only {format_size(free)} is free."
        )


@contextmanager
def working_file(folder, suffix):
    """Give a temporary path in `folder` that is gone afterwards unless moved.

    Working in a separate file means a failed or cancelled run never leaves a
    broken video behind.
    """
    handle, path = tempfile.mkstemp(prefix="looping-", suffix=suffix, dir=folder)
    os.close(handle)
    try:
        yield path
    finally:
        if os.path.exists(path):
            os.remove(path)


def run_ffmpeg(arguments, seconds, on_progress, cancel):
    """Run FFmpeg, reporting progress towards `seconds` of finished video."""
    command = ["ffmpeg", "-y", "-nostdin", "-v", "error", "-progress", "pipe:1", *arguments]
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=errors, text=True,
            creationflags=NO_WINDOW)
        try:
            with process.stdout:
                for line in process.stdout:
                    if cancel.is_set():
                        break
                    key, _, value = line.strip().partition("=")
                    if key == "out_time_us" and value.lstrip("-").isdigit():
                        on_progress(min(max(int(value) / 1_000_000 / seconds, 0), 1))
        finally:
            if cancel.is_set():
                process.kill()
            process.wait()
        if cancel.is_set():
            raise Cancelled
        if process.returncode != 0:
            errors.seek(0)
            lines = errors.read().decode("utf-8", "replace").strip().splitlines()
            raise LoopError("FFmpeg could not make this video.\n\n" + "\n".join(lines[-4:]))


def format_for(suffix):
    """Return the format to re-encode to when keeping a file's own type."""
    suffix = {".mpeg": ".mpg"}.get(suffix.lower(), suffix.lower())
    for target in FORMATS.values():
        if target.suffix == suffix:
            return target
    return FORMATS["MP4"]


def video_timing(path):
    """Return the exact length of a video's picture, and its frame rate."""
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries",
         "stream=avg_frame_rate,r_frame_rate:packet=pts_time,dts_time,duration_time",
         "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=NO_WINDOW,
    )
    info = json.loads(result.stdout or "{}")
    # Some AVI files only give the order frames are decoded in, which is close enough.
    frames = [(float(p.get("pts_time", p.get("dts_time"))), p.get("duration_time"))
              for p in info.get("packets", []) if "pts_time" in p or "dts_time" in p]
    rate = Fraction(0)
    for key in ("avg_frame_rate", "r_frame_rate"):
        top, _, bottom = info.get("streams", [{}])[0].get(key, "0/0").partition("/")
        if int(top) and int(bottom or 1):
            rate = Fraction(int(top), int(bottom or 1))
            break
    if not frames or not rate:
        raise LoopError("The timing of that video could not be read.")
    first, last = min(frames), max(frames)
    return last[0] - first[0] + float(last[1] or 1 / rate), rate


def blend_filters(seconds, rate, has_audio):
    """Build filters that dissolve the end of a clip into its beginning.

    The result starts a moment into the clip and ends on the frame just before
    that, so repeating it shows no join. Returns the filters and new length.
    """
    if rate > 60:
        rate = Fraction(60)
    frames = int(seconds * rate) - 1
    fade = min(round(BLEND_SECONDS * rate), frames // 4)
    if fade < 2:
        raise LoopError("That video is too short to blend. Turn blending off and try again.")
    filters = [
        f"[0:V:0]setpts=PTS-STARTPTS,fps={rate},scale=trunc(iw/2)*2:trunc(ih/2)*2,"
        "setsar=1,split=3[v1][v2][v3]",
        f"[v1]trim=start_frame={fade}:end_frame={frames - fade},setpts=PTS-STARTPTS[body]",
        f"[v2]trim=start_frame={frames - fade}:end_frame={frames},setpts=PTS-STARTPTS[tail]",
        f"[v3]trim=end_frame={fade},setpts=PTS-STARTPTS[head]",
        f"[tail][head]blend=all_expr='A+(B-A)*(N+1)/{fade + 1}'[join]",
        "[body][join]concat=n=2:v=1:a=0[video]",
    ]
    if has_audio:
        end, start = round(frames / rate * SAMPLE_RATE), round(fade / rate * SAMPLE_RATE)
        filters += [
            f"[0:a:0]aresample={SAMPLE_RATE}:async=1:first_pts=0,apad,"
            f"atrim=end_sample={end},asplit=3[a1][a2][a3]",
            f"[a1]atrim=start_sample={start}:end_sample={end - start},"
            "asetpts=PTS-STARTPTS[abody]",
            f"[a2]atrim=start_sample={end - start},asetpts=PTS-STARTPTS[atail]",
            f"[a3]atrim=end_sample={start},asetpts=PTS-STARTPTS[ahead]",
            f"[atail][ahead]acrossfade=ns={start}:c1=qsin:c2=qsin[ajoin]",
            "[abody][ajoin]concat=n=2:v=0:a=1[audio]",
        ]
    return ";".join(filters), float((frames - fade) / rate)


def prepare_picture_and_sound(source, info, target, blend, picture, sound,
                              on_progress, cancel):
    """Split one pass of the clip into `picture` and `sound` files of equal length.

    Returns that length. The sound is kept uncompressed so that its copies can
    meet without the short silence compressed sound has at each end.
    """
    has_audio = info.audio_codec is not None
    if blend:
        seconds, rate = video_timing(source)
        if info.audio_seconds and 0 < seconds - info.audio_seconds < 0.5:
            seconds = info.audio_seconds  # Don't blend in silence left at the end.
        filters, length = blend_filters(seconds, rate, has_audio)
        arguments = ["-i", str(source), "-filter_complex", filters,
                     "-map", "[video]", "-c:v", *target.video_encoder, picture]
        if has_audio:
            arguments += ["-map", "[audio]", "-c:a", "pcm_s16le", sound]
        run_ffmpeg(arguments, length, on_progress, cancel)
        return length

    def convert(codec):
        run_ffmpeg(["-i", str(source), "-map", "0:V:0", "-c:v", *codec, picture],
                   info.seconds, on_progress, cancel)

    encoder = (*target.video_encoder, "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2")
    if info.video_fits(target):
        try:
            convert(("copy",))
        except LoopError:
            convert(encoder)  # Some files cannot be moved over as they are.
    else:
        convert(encoder)
    length, _ = video_timing(picture)
    if has_audio:
        samples = round(length * SAMPLE_RATE)
        run_ffmpeg(["-i", str(source), "-map", "0:a:0", "-af",
                    f"aresample={SAMPLE_RATE}:async=1:first_pts=0,apad,"
                    f"atrim=end_sample={samples}", "-c:a", "pcm_s16le", sound],
                   length, on_progress, cancel)
    return length


def loop_video(source, output, target_seconds, target=None, blend=True,
               on_progress=lambda stage, fraction: None, cancel=None):
    """Write `source`, repeated to last `target_seconds`, to `output`.

    The picture is prepared once and then copied, so a long video takes little
    more work than a short one. With `blend`, the end of the clip dissolves into
    its beginning. `target` is the format to save in, or None to keep the same.
    """
    output = Path(output)
    folder = output.resolve().parent
    cancel = cancel or threading.Event()
    info = read_video(source)
    check_request(source, output, info.seconds, target_seconds)
    if target is None or Path(source).suffix.lower() == target.suffix:
        target = format_for(output.suffix)
        if not blend:
            target = replace(target, video_codecs=())  # Keep the picture untouched.
    # Copying stops at a whole frame, which can land slightly past the request.
    # Aim a little short at the limit so the result never exceeds 6 hours.
    copy_seconds = min(target_seconds, MAX_SECONDS - 0.5)

    with (working_file(folder, ".nut") as picture, working_file(folder, ".w64") as sound,
          working_file(folder, ".txt") as playlist,
          working_file(folder, output.suffix) as partial):
        length = prepare_picture_and_sound(
            source, info, target, blend, picture, sound,
            lambda fraction: on_progress("Preparing the clip", fraction), cancel)
        check_disk_space(picture, length, target_seconds, folder)

        # Giving the exact length of each copy makes the next one start right on
        # time. FFmpeg's own repeat option holds the picture for an extra frame.
        entry = f"file '{Path(picture).name}'\nduration {length:.6f}\n"
        Path(playlist).write_text(
            "ffconcat version 1.0\n" + entry * (int(target_seconds / length) + 2),
            encoding="utf-8")
        arguments = ["-f", "concat", "-safe", "0", "-i", playlist]
        if info.audio_codec is not None:
            arguments += ["-stream_loop", "-1", "-i", sound,
                          "-map", "1:a:0", "-c:a", *target.audio_encoder]
        arguments += ["-map", "0:v:0", "-c:v", "copy"]
        if output.suffix.lower() in (".mp4", ".mov", ".m4v"):
            if read_video(picture).video_codec == "hevc":
                arguments += ["-tag:v", "hvc1"]  # Apple players need this label.
        run_ffmpeg([*arguments, "-t", str(copy_seconds), partial], target_seconds,
                   lambda fraction: on_progress("Creating the looped video", fraction),
                   cancel)
        os.replace(partial, output)


def load_settings():
    """Return the save folder, format and blending chosen last time, or the defaults."""
    try:
        saved = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):
        saved = {}
    folder = Path(str(saved.get("save_folder", "")))
    if not folder.is_absolute() or not folder.is_dir():
        videos = Path.home() / "Videos"
        folder = videos if videos.is_dir() else Path.home()
    chosen = saved.get("format")
    chosen = chosen if chosen in list(FORMATS) else SAME
    return folder, chosen, saved.get("blend") is not False


def save_settings(folder, chosen_format, blend):
    try:
        SETTINGS.write_text(
            json.dumps({"save_folder": str(folder), "format": chosen_format,
                        "blend": blend}),
            encoding="utf-8")
    except OSError:
        pass  # The choices still apply until the app is closed.


def unused_path(folder, stem, suffix):
    """Return a name for the looped video that does not replace an existing file."""
    path = folder / f"{stem} looped{suffix}"
    number = 2
    while path.exists():
        path = folder / f"{stem} looped {number}{suffix}"
        number += 1
    return path


def shorten(text, limit=46):
    """Shorten text in the middle, so both ends of a path stay readable."""
    if len(text) <= limit:
        return text
    return text[:limit // 3] + "…" + text[-(limit - limit // 3 - 1):]


def format_time(seconds):
    seconds = round(seconds)
    return f"{seconds // 3600}:{seconds % 3600 // 60:02}:{seconds % 60:02}"


def format_size(size):
    if size >= 1024 ** 3:
        return f"{size / 1024 ** 3:.1f} GB"
    return f"{max(size / 1024 ** 2, 0.1):.1f} MB"


class App:
    def __init__(self, root):
        self.root = root
        self.source = None
        self.finished = None
        self.info = None
        self.save_folder, chosen_format, blend = load_settings()
        self.running = False
        self.closing = False
        self.cancel = threading.Event()
        self.messages = queue.Queue()

        root.title(APP_NAME)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.close)
        frame = ttk.Frame(root, padding=20)
        frame.grid()

        self.choose_button = ttk.Button(frame, text="Choose video…", command=self.choose)
        self.choose_button.grid(row=0, column=0, sticky="w")
        self.file_label = ttk.Label(frame, text="No video chosen", width=48)
        self.file_label.grid(row=0, column=1, padx=(12, 0), sticky="w")

        ttk.Label(frame, text="Final length").grid(row=1, column=0, pady=(16, 0), sticky="w")
        length = ttk.Frame(frame)
        length.grid(row=1, column=1, padx=(12, 0), pady=(16, 0), sticky="w")
        self.hours = tk.StringVar(value="6")
        self.minutes = tk.StringVar(value="0")
        self.hours_box = ttk.Spinbox(length, from_=0, to=6, width=4, textvariable=self.hours)
        self.minutes_box = ttk.Spinbox(length, from_=0, to=59, width=4, textvariable=self.minutes)
        self.hours_box.grid(row=0, column=0)
        ttk.Label(length, text="hours").grid(row=0, column=1, padx=(4, 12))
        self.minutes_box.grid(row=0, column=2)
        ttk.Label(length, text="minutes  (6 hours maximum)").grid(row=0, column=3, padx=4)
        self.hours.trace_add("write", self.update_summary)
        self.minutes.trace_add("write", self.update_summary)

        self.folder_button = ttk.Button(frame, text="Save to…", command=self.choose_folder)
        self.folder_button.grid(row=2, column=0, pady=16, sticky="ew")
        self.folder_label = ttk.Label(frame, text=shorten(str(self.save_folder)), width=48)
        self.folder_label.grid(row=2, column=1, padx=(12, 0), sticky="w")

        ttk.Label(frame, text="Format").grid(row=3, column=0, pady=(0, 16), sticky="w")
        self.format = tk.StringVar(value=chosen_format)
        self.format_box = ttk.Combobox(
            frame, textvariable=self.format, values=[SAME, *FORMATS],
            state="readonly", width=18)
        self.format_box.grid(row=3, column=1, padx=(12, 0), pady=(0, 16), sticky="w")
        self.format_box.bind("<<ComboboxSelected>>", self.change_option)

        self.blend = tk.BooleanVar(value=blend)
        self.blend_box = ttk.Checkbutton(
            frame, text="Blend the end into the start, so the join doesn't show",
            variable=self.blend, command=self.change_option)
        self.blend_box.grid(row=4, column=0, columnspan=2, pady=(0, 16), sticky="w")

        self.status = ttk.Label(frame, text="Choose a video to start.", wraplength=460)
        self.status.grid(row=5, column=0, columnspan=2, sticky="w")
        self.progress = ttk.Progressbar(frame, maximum=1)
        self.progress.grid(row=6, column=0, columnspan=2, pady=12, sticky="ew")

        buttons = ttk.Frame(frame)
        buttons.grid(row=7, column=0, columnspan=2, sticky="e")
        self.cancel_button = ttk.Button(buttons, text="Cancel", command=self.cancel.set)
        self.cancel_button.grid(row=0, column=0, padx=8)
        self.start_button = ttk.Button(buttons, text="Create looped video", command=self.start)
        self.start_button.grid(row=0, column=1)
        self.upload_button = ttk.Button(
            buttons, text="Upload to YouTube…", command=self.upload)
        self.upload_button.grid(row=0, column=2, padx=(8, 0))
        self.set_running(False)

    def set_running(self, running):
        self.running = running
        idle = "disabled" if running else "normal"
        for widget in (self.choose_button, self.folder_button,
                       self.hours_box, self.minutes_box, self.blend_box):
            widget.configure(state=idle)
        self.format_box.configure(state="disabled" if running else "readonly")
        self.start_button.configure(
            state="normal" if self.source and not running else "disabled")
        self.cancel_button.configure(state="normal" if running else "disabled")
        self.upload_button.configure(
            state="normal" if self.finished and not running else "disabled")

    def target_seconds(self):
        try:
            hours, minutes = int(self.hours.get() or 0), int(self.minutes.get() or 0)
        except ValueError:
            raise LoopError("Enter the length as whole numbers.") from None
        if hours < 0 or minutes < 0:
            raise LoopError("The length cannot be negative.")
        return hours * 3600 + minutes * 60

    def choose(self):
        path = filedialog.askopenfilename(
            title="Choose a video",
            filetypes=[("Videos", VIDEO_TYPES), ("All files", "*.*")])
        if path:
            self.load(path)

    def choose_folder(self):
        folder = filedialog.askdirectory(
            title="Choose where to save looped videos",
            initialdir=self.save_folder, mustexist=True)
        if folder:
            self.save_folder = Path(folder)
            self.folder_label.configure(text=shorten(str(self.save_folder)))
            self.remember()

    def remember(self):
        save_settings(self.save_folder, self.format.get(), self.blend.get())

    def change_option(self, *_):
        self.format_box.selection_clear()
        self.remember()
        self.update_summary()

    def target_format(self):
        return FORMATS.get(self.format.get())  # None keeps the original format.

    def load(self, path):
        try:
            info = read_video(path)
        except LoopError as error:
            messagebox.showerror(APP_NAME, str(error))
            return
        self.source, self.info = Path(path), info
        self.file_label.configure(text=shorten(self.source.name))
        self.finished = None
        self.progress["value"] = 0
        self.set_running(False)
        self.update_summary()

    def update_summary(self, *_):
        if not self.source or self.running:
            return
        try:
            target = self.target_seconds()
        except LoopError as error:
            self.status.configure(text=str(error))
            return
        if target > MAX_SECONDS:
            text = "The maximum length is 6 hours."
        elif target <= self.info.seconds:
            text = f"This video is {format_time(self.info.seconds)} long. Choose a longer length."
        else:
            text = (f"{format_time(self.info.seconds)} video, played about "
                    f"{target / self.info.seconds:.1f} times. ")
            target_format = self.target_format()
            if self.blend.get() or (target_format and not self.info.video_fits(target_format)):
                text += "The file size depends on the clip."
            else:
                size = estimated_size(self.source, self.info.seconds, target)
                text += f"The new file will be about {format_size(size)}."
        self.status.configure(text=text)

    def start(self):
        try:
            target = self.target_seconds()
            if target > MAX_SECONDS:
                raise LoopError("The maximum length is 6 hours.")
            if not self.save_folder.is_dir():
                raise LoopError("The save folder is not available. Choose another one.")
        except LoopError as error:
            messagebox.showerror(APP_NAME, str(error))
            return
        target_format = self.target_format()
        suffix = target_format.suffix if target_format else self.source.suffix
        self.run(unused_path(self.save_folder, self.source.stem, suffix),
                 target, target_format, self.blend.get())

    def run(self, output, target, target_format, blend):
        self.cancel.clear()
        self.finished = None
        self.progress["value"] = 0
        self.set_running(True)
        self.status.configure(text="Starting…")
        threading.Thread(target=self.work,
                         args=(output, target, target_format, blend), daemon=True).start()
        self.root.after(100, self.poll)

    def work(self, output, target, target_format, blend):
        try:
            loop_video(self.source, output, target, target_format, blend,
                       lambda *progress: self.messages.put(("progress", progress)),
                       self.cancel)
            self.messages.put(("done", output))
        except Cancelled:
            self.messages.put(("cancelled", None))
        except (LoopError, OSError) as error:
            self.messages.put(("error", str(error)))

    def poll(self):
        while not self.messages.empty():
            kind, value = self.messages.get()
            if kind == "progress":
                stage, fraction = value
                self.progress["value"] = fraction
                self.status.configure(text=f"{stage}… {fraction:.0%}")
                continue
            if kind == "done":
                self.finished = Path(value).resolve()
            self.set_running(False)
            if self.closing:
                self.root.destroy()
                return
            self.progress["value"] = 1 if kind == "done" else 0
            if kind == "done":
                self.status.configure(text=f"Done. Saved as {Path(value).name}")
            elif kind == "cancelled":
                self.status.configure(text="Cancelled. Nothing was saved.")
            else:
                self.status.configure(text="The looped video was not created.")
                messagebox.showerror(APP_NAME, value)
        if self.running:
            self.root.after(100, self.poll)

    def upload(self):
        """Open YouTube's upload page and show the finished file to drag onto it."""
        if not self.finished.exists():
            messagebox.showerror(APP_NAME, "The looped video has been moved or deleted.")
            return
        webbrowser.open(YOUTUBE_UPLOAD)
        subprocess.Popen(f'explorer /select,"{self.finished}"')
        self.status.configure(
            text=f"Drag {self.finished.name} from the folder onto the YouTube page.")

    def close(self):
        if self.running:
            self.closing = True
            self.cancel.set()
        else:
            self.root.destroy()


def main():
    root = tk.Tk()
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        root.withdraw()
        messagebox.showerror(
            APP_NAME,
            "FFmpeg is needed but was not found.\n\n"
            f"Install it by running this in PowerShell, then open {APP_NAME} again:\n\n"
            "winget install Gyan.FFmpeg")
        return
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
