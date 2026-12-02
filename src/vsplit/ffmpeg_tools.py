"""Locate ffmpeg/ffprobe and probe videos."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Optional

from .errors import FFmpegNotFound, VsplitError

# Hide console windows for child processes on Windows (GUI use).
_CREATIONFLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _find(tool: str) -> str:
    env = os.environ.get(f"VSPLIT_{tool.upper()}", "").strip()
    if env:
        if not Path(env).is_file():
            raise FFmpegNotFound(f"VSPLIT_{tool.upper()} points to a missing file: {env}")
        return env
    found = shutil.which(tool)
    if found:
        return found
    raise FFmpegNotFound(
        f"{tool} not found. Install ffmpeg (https://ffmpeg.org/download.html) and put it "
        f"on your PATH, or set VSPLIT_{tool.upper()} to the full path of {tool}."
    )


def ffmpeg_path() -> str:
    return _find("ffmpeg")


def ffprobe_path() -> str:
    return _find("ffprobe")


def run_tool(cmd: list, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=_CREATIONFLAGS, **kw,
    )


@lru_cache(maxsize=None)
def _version_of(exe: str) -> str:
    out = run_tool([exe, "-hide_banner", "-version"]).stdout
    first = out.splitlines()[0] if out else ""
    m = re.match(r"ffmpeg version (\S+)", first)
    return m.group(1) if m else "unknown"


def ffmpeg_version() -> str:
    return _version_of(ffmpeg_path())


def ffmpeg_major_minor() -> Optional[tuple]:
    """(major, minor) of ffmpeg, or None for git/unknown builds (treated as new)."""
    m = re.match(r"n?(\d+)\.(\d+)", ffmpeg_version())
    return (int(m.group(1)), int(m.group(2))) if m else None


def passthrough_args() -> list:
    """Arguments that make ffmpeg output every frame unchanged (no dup/drop).

    ``-fps_mode`` replaced ``-vsync`` in ffmpeg 5.1; older builds only know
    ``-vsync``.
    """
    mm = ffmpeg_major_minor()
    if mm is not None and mm < (5, 1):
        return ["-vsync", "passthrough"]
    return ["-fps_mode", "passthrough"]


def encoder_clock_args() -> list:
    """Make the image encoder use the video's own clock.

    By default ffmpeg's encoder ticks at 1/average-fps. In a variable-frame-rate
    video, frames closer together than that land on the same tick, and the JPEG
    encoder then aborts ("Invalid pts"). The option is spelled ``-1`` before
    ffmpeg 7 and ``demux`` from 7 on.
    """
    mm = ffmpeg_major_minor()
    return ["-enc_time_base:v", "-1" if mm is not None and mm < (7, 0) else "demux"]


def media_arg(path: Path) -> str:
    """Path as an ffmpeg URL that is never mistaken for an option or protocol.

    A name like ``clip:1.mp4`` or ``-x.mp4`` would otherwise be parsed as a
    protocol / option. ``file:`` forces the file protocol. Windows drive paths
    (``C:\\...``) are already recognised by ffmpeg, and absolute paths never
    start with ``-``.
    """
    p = str(Path(path).resolve())
    if sys.platform == "win32":
        return p
    return "file:" + p


def _float_or_none(s) -> Optional[float]:
    try:
        return float(s) if s not in (None, "N/A") else None
    except ValueError:
        return None


def _frac(s: Optional[str]) -> Fraction:
    try:
        f = Fraction(s or "0")
    except (ValueError, ZeroDivisionError):
        return Fraction(0)
    return f if f > 0 else Fraction(0)


# Containers that are bare codec streams: they carry no timestamps, so ffmpeg
# invents them from the nominal frame rate.
RAW_STREAM_FORMATS = {"h264", "hevc", "m4v", "mpegvideo", "mjpeg", "rawvideo", "obu",
                      "vc1", "cavsvideo", "dirac", "ivf"}


@dataclass(frozen=True)
class VideoInfo:
    index: int               # stream index in the file (what ffmpeg -map 0:<index> uses)
    container: str           # ffprobe format name, e.g. "mov,mp4,m4a,3gp,3g2,mj2"
    width: int
    height: int
    codec: str
    avg_fps: Fraction        # average frame rate; measured if the file states none; 0 if unknown
    r_fps: Fraction          # ffprobe's r_frame_rate; often a clock tick, not a rate
    nb_frames: Optional[int]
    duration: Optional[float]
    file_duration: Optional[float]   # playback length of the whole file (honours edit lists)
    rotation: int            # display rotation ffmpeg auto-applies (clockwise, 0/90/180/270)
    forced_format: Optional[str] = None   # set when the file had to be opened with -f

    @property
    def input_args(self) -> list:
        """ffmpeg/ffprobe options that go before ``-i`` to open this file."""
        return ["-f", self.forced_format] if self.forced_format else []

    @property
    def has_real_timestamps(self) -> bool:
        # image pipes (jpeg_pipe, png_pipe, ...) and image2 sequences have none either
        c = self.container
        return not (c in RAW_STREAM_FORMATS or c.endswith("_pipe") or c == "image2")

    @property
    def fps(self) -> Fraction:
        """Average frame rate, used to pick K for a target fps.

        r_frame_rate is never used: for variable-frame-rate video it is a
        guess, and in transport streams often the 90 kHz clock (90000/1).
        """
        return self.avg_fps


def _rotation_from_stream(stream: dict) -> int:
    rot: Optional[float] = None
    for sd in stream.get("side_data_list") or []:
        if "rotation" in sd:
            rot = float(sd["rotation"])
            break
    if rot is None:
        tag = (stream.get("tags") or {}).get("rotate")
        if tag is not None:
            try:
                # The legacy ``rotate`` tag is clockwise; display-matrix
                # ``rotation`` is counter-clockwise.
                rot = -float(tag)
            except ValueError:
                rot = None
    if rot is None:
        return 0
    # Counter-clockwise display rotation -> clockwise rotation ffmpeg applies.
    return int(round(-rot)) % 360


# MPEG transport stream file names. ffmpeg recognises a transport stream by
# its first few KB; a recorder that leaves zeros or junk at the start of the
# file hides it, so these are retried with the TS reader forced.
TS_SUFFIXES = {".ts", ".mts", ".m2ts", ".m2t", ".tp", ".trp"}


def probe(video: Path) -> VideoInfo:
    video = Path(video)
    if not video.is_file():
        raise VsplitError(f"Video not found: {video}")
    forced = None
    cmd = [ffprobe_path(), "-v", "error", "-select_streams", "v",
           "-show_streams", "-show_format", "-of", "json"]
    proc = run_tool(cmd + [media_arg(video)])
    if proc.returncode != 0 and video.suffix.lower() in TS_SUFFIXES:
        retry = run_tool(cmd + ["-f", "mpegts", media_arg(video)])
        if retry.returncode == 0:
            proc, forced = retry, "mpegts"
    if proc.returncode != 0:
        msg = (proc.stderr.strip().splitlines() or ["unknown error"])[-1]
        msg = msg.replace(media_arg(video) + ": ", "")
        raise VsplitError(f"Cannot read {video.name}: {msg}")
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError:
        data = {}
    # Skip cover art / thumbnails; of the real video streams take the largest,
    # the same choice ffmpeg and video players make.
    streams = [s for s in data.get("streams") or []
               if not (s.get("disposition") or {}).get("attached_pic")]
    if not streams:
        raise VsplitError(f"{video.name} has no video stream.")
    s = max(streams, key=lambda s: (int(s.get("width") or 0) * int(s.get("height") or 0),
                                    -int(s["index"])))
    container = str((data.get("format") or {}).get("format_name") or "?")
    # In MPEG transport/program streams ffprobe's average rate comes from a
    # short look at the start and can count fields as frames (interlaced
    # AVCHD: 59.94 for 29.97 fps video), or be missing for variable-frame-rate
    # video. Measure decoded frames instead.
    avg_fps = _frac(s.get("avg_frame_rate"))
    if container in ("mpegts", "mpeg") or not avg_fps:
        avg_fps = measure_fps(video, int(s["index"]), ["-f", forced] if forced else []) or avg_fps
    nb = s.get("nb_frames")
    fmt_dur = (data.get("format") or {}).get("duration")
    duration = _float_or_none(s.get("duration") or fmt_dur)
    return VideoInfo(
        index=int(s["index"]),
        container=container,
        width=int(s.get("width") or 0),
        height=int(s.get("height") or 0),
        codec=str(s.get("codec_name") or "?"),
        avg_fps=avg_fps,
        r_fps=_frac(s.get("r_frame_rate")),
        nb_frames=int(nb) if nb and str(nb).isdigit() and int(nb) > 0 else None,
        duration=duration,
        file_duration=_float_or_none(fmt_dur),
        rotation=_rotation_from_stream(s),
        forced_format=forced,
    )


def measure_fps(video: Path, index: int, input_args: list, seconds: int = 10) -> Fraction:
    """Average frame rate of the first ``seconds`` of decoded video, or 0.

    For files that state no average rate, e.g. variable-frame-rate phone
    video remuxed to MPEG-TS. Frames, not packets, are counted: interlaced
    video can store each field in its own packet.
    """
    proc = run_tool([ffprobe_path(), "-v", "error", *input_args, "-i", media_arg(video),
                     "-select_streams", str(index), "-read_intervals", f"%+{seconds}",
                     "-show_entries", "stream=time_base:frame=best_effort_timestamp",
                     "-of", "json"])
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError:
        return Fraction(0)
    ts = sorted(int(f["best_effort_timestamp"]) for f in data.get("frames") or []
                if "best_effort_timestamp" in f)
    tb = _frac((data.get("streams") or [{}])[0].get("time_base"))
    if len(ts) < 2 or ts[-1] == ts[0] or not tb:
        return Fraction(0)
    return Fraction(len(ts) - 1) / ((ts[-1] - ts[0]) * tb)


def stored_timestamps(video: Path, info: VideoInfo) -> set:
    """Every presentation timestamp the file stores for the video stream.

    A decoded frame whose timestamp is not in this set got it from ffmpeg:
    estimated because the file has none for it (allowed in MPEG transport
    and program streams) or because damage destroyed it.
    """
    proc = run_tool([ffprobe_path(), "-v", "error", *info.input_args, "-i", media_arg(video),
                     "-select_streams", str(info.index),
                     "-show_entries", "packet=pts", "-of", "csv=p=0"])
    stored = set()
    for line in proc.stdout.splitlines():
        pts = line.strip().rstrip(",")       # newer ffprobe adds a trailing ","
        if pts.lstrip("-").isdigit():
            stored.add(int(pts))
    return stored
