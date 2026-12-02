"""Split a video into image frames named by their exact time in seconds.

How it works
------------
ffmpeg decodes the video and keeps every K-th decoded frame with
``select='not(mod(n,K))'``. Kept frames are **not** retimed: each one keeps its
original presentation timestamp (PTS). The ``showinfo`` filter reports every
kept frame's integer PTS and the stream time base, so the time of each frame is
computed *exactly* as ``pts * time_base`` (a rational number) — never from
ffmpeg's rounded ``pts_time`` text, which older ffmpeg prints with only six
significant digits (1296.295 s -> "1296.3").

Time zero is the first frame of the video: ``time = (pts - pts_of_first_frame)
* time_base``, all in exact integer/rational arithmetic. ffmpeg runs with
``-copyts`` so it does not shift timestamps by its own (microsecond-rounded)
start offset. A frame two minutes after the first is named ``120.000.png``.

Frames are written into a hidden staging folder first and only moved into the
output folder once the whole run has succeeded and been verified, so a failed
or cancelled run never leaves a half-written set of frames behind.
"""

from __future__ import annotations

import csv
import math
import os
import re
import shutil
import subprocess
import threading
import uuid
from collections import Counter, deque
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from .errors import Cancelled, OutputConflict, UncertainTiming, VsplitError
from .ffmpeg_tools import (
    _CREATIONFLAGS, encoder_clock_args, ffmpeg_path, ffmpeg_version, media_arg,
    passthrough_args, probe, stored_timestamps,
)

FORMATS = {
    # name: (extension, ffmpeg encoder args)
    "png": (".png", ["-c:v", "png"]),
    "jpg": (".jpg", ["-c:v", "mjpeg", "-q:v", "1", "-pix_fmt", "yuvj420p"]),
    "tiff": (".tiff", ["-c:v", "tiff"]),
}
ROTATIONS = (0, 90, 180, 270)
_ROTATE_VF = {0: [], 90: ["transpose=1"], 180: ["hflip", "vflip"], 270: ["transpose=2"]}

MANIFEST = "frame_times.csv"
MAX_DECIMALS = 9
_FRAME_NAME_RE = re.compile(r"^-?\d+(?:\.\d+)?\.(?:png|jpg|tiff)$", re.I)
_TB_RE = re.compile(r"Parsed_showinfo_\d+.*config in time_base:\s*(\d+)/(\d+)")
_FRAME_RE = re.compile(r"Parsed_showinfo_\d+.*\bn:\s*(\d+)\s+pts:\s*(\S+)\s+pts_time:\s*(\S+)")
_SIZE_RE = re.compile(r"\bs:(\d+x\d+)")
_LEVEL_RE = re.compile(r"\[(info|warning|error|fatal|panic)\] ")    # -loglevel level+info tags

ProgressFn = Callable[[int, Optional[int]], None]
LogFn = Callable[[str], None]


def format_seconds(t: Fraction, decimals: int) -> str:
    """Exact decimal text of ``t`` seconds, rounded to the nearest ``decimals`` place.

    Works on the exact rational value (no float error). Exact ties round away
    from zero (0.0125 -> '0.013'), the way people round by hand.

    >>> format_seconds(Fraction(120), 3)
    '120.000'
    >>> format_seconds(Fraction(1001, 30000), 6)
    '0.033367'
    >>> format_seconds(Fraction(1, 80), 3)
    '0.013'
    """
    decimals = int(decimals)
    t = Fraction(t)
    scaled = math.floor(abs(t) * 10 ** decimals + Fraction(1, 2))
    sign = "-" if t < 0 and scaled else ""
    whole, frac = divmod(scaled, 10 ** decimals)
    return f"{sign}{whole}.{frac:0{decimals}d}" if decimals else f"{sign}{whole}"


def decimation_factor(source_fps: Fraction, target_fps: float) -> int:
    """K such that keeping every K-th frame gives the rate closest to ``target_fps``.

    Rounds half up (60 fps -> 24 fps gives K=3, i.e. 20 fps, not K=2 / 30 fps).
    """
    if source_fps <= 0 or target_fps <= 0:
        return 1
    return max(1, int(Fraction(source_fps) / Fraction(target_fps) + Fraction(1, 2)))


@dataclass(frozen=True)
class Frame:
    path: Path
    time: Fraction          # exact seconds since the first frame
    pts: int                # raw presentation timestamp, in time_base units
    source_index: int       # 0-based index among all decoded frames


@dataclass
class SplitResult:
    out_dir: Path
    manifest: Path
    frames: List[Frame]     # sorted by time
    every: int              # kept every K-th frame
    source_fps: Fraction
    decimals: int
    time_base: Fraction
    ffmpeg_version: str
    warnings: List[str]     # things the caller should know, e.g. estimated timestamps

    @property
    def effective_fps(self) -> float:
        return float(self.source_fps / self.every) if self.source_fps else 0.0


def default_out_dir(video: Path) -> Path:
    video = Path(video)
    return video.with_name(f"{video.stem}_frames")


def find_previous_output(out_dir: Path) -> List[Path]:
    """Files in ``out_dir`` that an earlier vsplit run created (frames + manifest)."""
    out_dir = Path(out_dir)
    if not out_dir.is_dir():
        return []
    found = []
    for p in out_dir.iterdir():
        if p.is_file() and (p.name == MANIFEST or _FRAME_NAME_RE.match(p.name)):
            found.append(p)
    return sorted(found)


def _validate(fps, every, rotate, fmt, decimals) -> None:
    if fps is not None and every is not None:
        raise VsplitError("Give either fps or every, not both.")
    if fps is not None and not (float(fps) > 0):
        raise VsplitError(f"fps must be greater than 0 (got {fps}).")
    if every is not None and (int(every) != every or every < 1):
        raise VsplitError(f"every must be a whole number >= 1 (got {every}).")
    if rotate not in ROTATIONS:
        raise VsplitError(f"rotate must be one of {ROTATIONS} (got {rotate}).")
    if fmt not in FORMATS:
        raise VsplitError(f"format must be one of {sorted(FORMATS)} (got {fmt!r}).")
    if int(decimals) != decimals or not 0 <= decimals <= MAX_DECIMALS:
        raise VsplitError(f"decimals must be 0..{MAX_DECIMALS} (got {decimals}).")


def split(
    video,
    out_dir=None,
    *,
    fps: Optional[float] = None,
    every: Optional[int] = None,
    rotate: int = 0,
    fmt: str = "png",
    decimals: int = 3,
    overwrite: bool = False,
    allow_uncertain: bool = False,
    autorotate: bool = True,
    progress: Optional[ProgressFn] = None,
    cancel: Optional[threading.Event] = None,
    log: Optional[LogFn] = None,
) -> SplitResult:
    """Split ``video`` into frames in ``out_dir`` (default ``<video>_frames``).

    * ``fps``: keep every K-th frame, K chosen so the rate is closest to ``fps``.
    * ``every``: keep every ``every``-th frame. With neither, keep all frames.
    * ``rotate``: extra clockwise rotation (0/90/180/270), applied after
      ffmpeg's automatic rotation from the file's metadata (``autorotate``).
    * ``decimals``: decimal places of seconds in file names (3 -> ``120.000.png``).
      Exact times are always written to ``frame_times.csv``.
    * ``overwrite``: replace frames from an earlier run in ``out_dir``. Without
      it, such leftovers raise :class:`OutputConflict`. Other files are never
      touched.
    * ``allow_uncertain``: by default, if any frame time cannot be trusted
      (the file stores no timestamp for it, or ffmpeg reports damage), nothing
      is written and :class:`UncertainTiming` is raised. With True the frames
      are written and the reasons returned in ``warnings``.
    """
    say = log or (lambda _m: None)
    _validate(fps, every, rotate, fmt, decimals)
    video = Path(video)
    info = probe(video)
    out_dir = Path(out_dir) if out_dir is not None else default_out_dir(video)
    if out_dir.exists() and not out_dir.is_dir():
        raise VsplitError(f"Output path exists and is not a folder: {out_dir}")

    previous = find_previous_output(out_dir)
    if previous and not overwrite:
        raise OutputConflict(
            f"{out_dir} already contains {len(previous)} file(s) from an earlier run. "
            "Choose another folder or allow overwriting.",
            previous,
        )

    if every is not None:
        K = int(every)
    elif fps is not None:
        K = decimation_factor(info.fps, float(fps))
    else:
        K = 1
    ext, enc_args = FORMATS[fmt]

    vf = []
    if K > 1:
        vf.append(f"select='not(mod(n\\,{K}))'")
    vf += _ROTATE_VF[rotate]
    vf.append("showinfo")

    out_dir.mkdir(parents=True, exist_ok=True)
    staging = out_dir / f".vsplit-staging-{uuid.uuid4().hex[:12]}"
    staging.mkdir()
    # image2 treats '%' as a pattern character; a literal '%' must be '%%'.
    pattern = media_arg(staging).replace("%", "%%") + os.sep + "%09d" + ext
    cmd = [
        ffmpeg_path(), "-hide_banner", "-nostdin", "-loglevel", "level+info",
        *([] if autorotate else ["-noautorotate"]),
        "-copyts",
        *info.input_args, "-i", media_arg(video),
        "-map", f"0:{info.index}", "-an", "-sn", "-dn",
        "-vf", ",".join(vf),
        *passthrough_args(),
        *encoder_clock_args(),
        *enc_args,
        "-f", "image2", pattern,
    ]
    total = None
    if info.nb_frames:
        total = -(-info.nb_frames // K)
    elif info.duration and info.fps:
        total = max(1, int(info.duration * float(info.fps) / K + 0.5))
    say(f"source: {info.width}x{info.height} {info.codec} {float(info.fps):.4f} fps; "
        f"keeping every {K} frame(s); rotate={rotate}; format={fmt}")

    try:
        times, time_base, damage = _run_ffmpeg(cmd, progress, total, cancel)
        written = sorted(staging.iterdir())
        if not written:
            raise VsplitError("No frames were decoded from the video.")
        if len(written) != len(times):
            raise VsplitError(
                f"ffmpeg wrote {len(written)} images but reported {len(times)} frames; "
                "refusing to guess which time belongs to which image."
            )

        # If the stream's format changes mid-video, ffmpeg rebuilds its filters:
        # the frame counter (and so the every-K selection) restarts, and the
        # image encoder stretches later frames to the first frame's size.
        # Either way the output would be wrong, so refuse.
        for i, (n, _pts, size) in enumerate(times):
            if size != times[0][2]:
                raise VsplitError(
                    f"The video changes size at source frame {i * K} ({times[0][2]} -> {size}). "
                    "Later frames would be stretched; split the file at that point first.")
            if n != i:
                raise VsplitError(
                    f"The video's format changes at source frame {i * K}, which restarts "
                    "ffmpeg's frame count; split the file at that point first.")

        # Frames whose timestamp the file does not store were given one by
        # ffmpeg (missing in the file, or destroyed by damage). AVI stores no
        # presentation times at all: a frame's time is its position / rate.
        check = info.has_real_timestamps and info.container != "avi"
        stored = stored_timestamps(video, info) if check else set()
        estimated = sum(1 for _n, pts, _size in times if pts not in stored) if stored else 0

        # Image i on disk is the i-th frame showinfo reported. Frame n=0 is
        # always kept, so times[0] is the first frame of the video.
        pts0 = times[0][1]
        frames = []
        for n, pts, _size in times:
            t = (pts - pts0) * time_base
            frames.append(Frame(out_dir / (format_seconds(t, decimals) + ext), t, pts, n * K))

        if estimated:
            cause = (f"{estimated} frames have no timestamp of their own in the file and "
                     "ffmpeg's estimates for them do not fit.")
        elif damage:
            cause = f"The file is damaged (ffmpeg reported {damage} problems decoding it)."
        else:
            cause = "The file looks like several recordings joined together; split it first."
        _check_timeline(frames, cause)
        clashes = [name for name, c in Counter(f.path.name for f in frames).items() if c > 1]
        if clashes:
            need = next((d for d in range(decimals + 1, MAX_DECIMALS + 1)
                         if len({format_seconds(f.time, d) for f in frames}) == len(frames)),
                        None)
            raise VsplitError(f"{len(clashes)} file name(s) collide at {decimals} decimals "
                              f"(e.g. {clashes[0]}). Use {need} or more decimals.")
        uncertain = []           # reasons some frame times cannot be trusted
        if not info.has_real_timestamps and len(frames) > 1:
            uncertain.append(
                f"{video.name} is a raw '{info.container}' stream with no timestamps of its "
                f"own; frame times would assume a constant {float(info.fps):g} fps.")
        if estimated:
            uncertain.append(
                f"{estimated} of the {len(frames)} frames have no timestamp of their own in "
                "the file; ffmpeg estimated their times.")
        if damage:
            uncertain.append(
                f"ffmpeg reported {damage} problems decoding the file (lost or broken data). "
                "A frame whose timestamp was destroyed gets an estimated one, and images "
                "near the damage can show a smeared or wrong picture.")
        if uncertain and not allow_uncertain:
            raise _uncertain(video, uncertain)
        if cancel is not None and cancel.is_set():
            raise Cancelled("Cancelled.")

        for p in previous:          # only non-empty when overwrite=True
            p.unlink()
        for img, frame in zip(written, frames):
            os.replace(img, frame.path)
        frames.sort(key=lambda f: f.time)
        manifest = out_dir / MANIFEST
        _write_manifest(manifest, frames, time_base)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    warnings = []
    if fps is not None and not info.fps:
        warnings.append("The video does not state its frame rate, so every frame was kept "
                        "instead of the requested fps; use every=K to choose.")
    # A cut-off file (recording interrupted, copy incomplete) still carries its
    # full index. Warn only when both the frame count and the playback length
    # say frames are missing; edit lists and still-image tracks trip just one.
    decoded_at_most = len(times) * K
    few_frames = bool(info.nb_frames) and \
        info.nb_frames - decoded_at_most > max(10, info.nb_frames // 20)
    short = bool(info.file_duration) and \
        info.file_duration - float(frames[-1].time) > max(1.0, info.file_duration / 20)
    if few_frames and short:
        warnings.append(
            f"The file's index lists {info.nb_frames} frames but only about {decoded_at_most} "
            "could be decoded. The file may be cut off or damaged (or an edit list hides "
            "part of it).")
    gap = _largest_gap(frames)
    if gap:
        warnings.append(gap)
    warnings += uncertain     # only reached with allow_uncertain=True
    for w in warnings:
        say(f"warning: {w}")
    say(f"wrote {len(frames)} frames to {out_dir}")
    return SplitResult(
        out_dir=out_dir, manifest=manifest, frames=frames, every=K, source_fps=info.fps,
        decimals=decimals, time_base=time_base, ffmpeg_version=ffmpeg_version(),
        warnings=warnings,
    )


def _uncertain(video: Path, reasons: List[str]) -> UncertainTiming:
    return UncertainTiming(
        f"Not splitting {video.name}: some frame times cannot be trusted.\n"
        + "".join(f"- {r}\n" for r in reasons)
        + "Nothing was written. Use allow_uncertain=True (CLI: --allow-uncertain) to split "
        "anyway.", reasons)


def _check_timeline(frames: List[Frame], cause: str) -> None:
    """Refuse a timeline that does not move strictly forward.

    Frames arrive in display order, so each must be later than the one before.
    A repeat or a step back means the timestamps cannot identify frames, e.g.
    several recordings joined into one file. ``cause`` is the likely reason,
    added to the error.
    """
    for i in range(1, len(frames)):
        a, b = frames[i - 1], frames[i]
        if b.time == a.time:
            raise VsplitError(
                f"Source frames {a.source_index} and {b.source_index} have the same "
                f"timestamp ({format_seconds(a.time, 6)} s), so they cannot be named by time. "
                + cause)
        if b.time < a.time:
            raise VsplitError(
                f"Timestamps jump backwards at source frame {b.source_index} "
                f"({format_seconds(a.time, 6)} s -> {format_seconds(b.time, 6)} s). " + cause)


def _largest_gap(frames: List[Frame]) -> Optional[str]:
    """Describe the largest hole in the timeline if it is far beyond normal.

    Healthy recordings, variable frame rate included, stay within a few times
    their usual frame spacing. A hole of over 1 s and 10x the usual spacing
    means frames are missing: undecodable data, or a recording that paused.
    """
    gaps = sorted(((b.time - a.time, a, b) for a, b in zip(frames, frames[1:])),
                  key=lambda g: g[0])
    if len(gaps) < 2:
        return None
    usual = gaps[len(gaps) // 2][0]
    size, a, b = gaps[-1]
    if size <= 1 or size <= 10 * usual:
        return None
    return (f"No frames between {format_seconds(a.time, 3)} s and {format_seconds(b.time, 3)} s "
            f"({float(size):.1f} s; frames are usually {float(usual) * 1000:.0f} ms apart). "
            "Unless the recording paused, the file is damaged there.")


def _write_manifest(path: Path, frames: List[Frame], time_base: Fraction) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["file", "time_s", "pts", "time_base", "source_frame"])
        for fr in frames:
            w.writerow([fr.path.name, format_seconds(fr.time, 9), fr.pts,
                        f"{time_base.numerator}/{time_base.denominator}", fr.source_index])


def _run_ffmpeg(cmd, progress, total, cancel) -> Tuple[List[Tuple[int, int, str]], Fraction, int]:
    """Run ffmpeg; return the showinfo (n, pts, size) per kept frame, the time
    base, and how many damage reports ffmpeg logged: corrupt packets anywhere,
    errors once frames were coming out. Errors before the first frame are the
    decoder skipping to a keyframe (a recording picked up mid-stream); those
    frames are never output."""
    proc = subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", creationflags=_CREATIONFLAGS,
    )
    stop_watch = threading.Event()
    if cancel is not None:
        def watch() -> None:
            while not stop_watch.wait(0.1):
                if cancel.is_set():
                    proc.kill()
                    return
        threading.Thread(target=watch, daemon=True).start()

    tail: deque = deque(maxlen=40)       # last stderr lines, for error messages
    times: List[Tuple[int, int, str]] = []   # (n, pts, "WxH") per kept frame
    time_base: Optional[Fraction] = None
    errors = 0
    try:
        for line in proc.stderr:  # type: ignore[union-attr]
            level = _LEVEL_RE.search(line)
            if level:
                line = line[:level.start()] + line[level.end():]
            if "Parsed_showinfo" not in line:
                tail.append(line)       # keep ffmpeg's own messages for error reports
                if "Packet corrupt" in line or (
                        times and level and level.group(1) in ("error", "fatal", "panic")):
                    errors += 1
            if time_base is None:
                m = _TB_RE.search(line)
                if m and int(m.group(2)):
                    time_base = Fraction(int(m.group(1)), int(m.group(2)))
                    continue
            m = _FRAME_RE.search(line)
            if m:
                if time_base is None or not re.fullmatch(r"-?\d+", m.group(2)):
                    proc.kill()
                    raise VsplitError(
                        "A frame has no usable timestamp (NOPTS or unknown time base); "
                        "cannot name frames by time."
                    )
                size = _SIZE_RE.search(line)
                times.append((int(m.group(1)), int(m.group(2)), size.group(1) if size else ""))
                if progress:
                    progress(len(times), total)
        proc.wait()
    finally:
        stop_watch.set()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    if cancel is not None and cancel.is_set():
        raise Cancelled("Cancelled.")
    if proc.returncode != 0:
        raise VsplitError(f"ffmpeg failed (exit {proc.returncode}):\n{''.join(tail).strip()}")
    return times, time_base or Fraction(1), errors


def preview(video, *, rotate: int = 0, autorotate: bool = True,
            at: Optional[float] = None) -> bytes:
    """PNG bytes of one frame with ``rotate`` applied (for a rotation preview).

    ``at`` defaults to 5 s, or the middle of the video if it is shorter.
    Falls back to the first frame if seeking yields nothing.
    """
    if rotate not in ROTATIONS:
        raise VsplitError(f"rotate must be one of {ROTATIONS} (got {rotate}).")
    info = probe(Path(video))
    if at is None:
        at = 5.0 if not info.duration or info.duration > 10 else info.duration / 2
    for t in (at, 0.0):
        cmd = [ffmpeg_path(), "-hide_banner", "-nostdin", "-loglevel", "error",
               *([] if autorotate else ["-noautorotate"]),
               "-ss", f"{t:.3f}", *info.input_args, "-i", media_arg(Path(video)),
               "-map", f"0:{info.index}", "-frames:v", "1"]
        if _ROTATE_VF[rotate]:
            cmd += ["-vf", ",".join(_ROTATE_VF[rotate])]
        cmd += ["-c:v", "png", "-f", "image2pipe", "-"]
        proc = subprocess.run(cmd, capture_output=True, creationflags=_CREATIONFLAGS)
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
    raise VsplitError(f"Could not decode a preview frame from {Path(video).name}.")
