"""Test-video generator and independent oracles.

Every generated test video has its own frame number drawn into the pixels as
BITS black/white columns (top half). The bottom half carries an orientation
marker: only the left-most column block is white. So for any extracted image
we can read back *which source frame it is* and *which way up it is*, without
trusting vsplit at all.

Two oracles are used against vsplit's output:

* pixel oracle  : frame number decoded from the image pixels
* ffprobe oracle: ffprobe's own per-frame timestamps (best_effort_timestamp,
                  the same field ffmpeg uses), turned into exact fractions

Expected names are computed with :mod:`decimal` (ROUND_HALF_UP), a separate
implementation from vsplit's integer arithmetic.
"""

from __future__ import annotations

import json
import os
import subprocess
from decimal import ROUND_HALF_UP, Decimal, localcontext
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

from PIL import Image

from vsplit.ffmpeg_tools import ffmpeg_path, ffmpeg_major_minor, ffprobe_path, media_arg

BITS = 20          # up to 1,048,575 frames
COL = 12           # px per bit column
W, H = BITS * COL, 64


def run(cmd: list) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(map(str, cmd))}\n{p.stderr[-3000:]}")
    return p


@lru_cache(maxsize=None)
def encoders() -> frozenset:
    out = run([ffmpeg_path(), "-hide_banner", "-encoders"]).stdout
    names = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 6 and parts[0][0] in "VAS":
            names.add(parts[1])
    return frozenset(names)


def passthrough() -> list:
    mm = ffmpeg_major_minor()
    return ["-vsync", "passthrough"] if mm is not None and mm < (5, 1) else ["-fps_mode", "passthrough"]


def geq(h: int) -> str:
    return (
        "geq=lum='if(lt(Y,{h2}),"
        "if(mod(floor(N/pow(2,floor(X/{col}))),2),235,16),"
        "if(lt(X,{col}),235,16))':cb=128:cr=128"
    ).format(h2=h // 2, col=COL)

CODECS = {
    # name: (encoder, args)
    "h264": ("libx264", ["-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-bf", "3", "-g", "24"]),
    "h264_nob": ("libx264", ["-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-bf", "0"]),
    "h264_bf": ("libx264", ["-c:v", "libx264", "-preset", "medium", "-crf", "8", "-bf", "4",
                            "-b_strategy", "2", "-g", "60"]),
    "hevc": ("libx265", ["-c:v", "libx265", "-preset", "ultrafast", "-x265-params",
                         "lossless=1:bframes=4:log-level=error"]),
    "hevc10": ("libx265", ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le",
                           "-x265-params", "lossless=1:log-level=error"]),
    "mpeg4": ("mpeg4", ["-c:v", "mpeg4", "-q:v", "1", "-bf", "2"]),
    "vp9": ("libvpx-vp9", ["-c:v", "libvpx-vp9", "-lossless", "1", "-deadline", "realtime", "-cpu-used", "8"]),
    "vp8": ("libvpx", ["-c:v", "libvpx", "-b:v", "4M", "-deadline", "realtime", "-cpu-used", "8"]),
    "av1": ("libaom-av1", ["-c:v", "libaom-av1", "-crf", "10", "-b:v", "0", "-cpu-used", "8",
                        "-strict", "experimental"]),
    "mjpeg": ("mjpeg", ["-c:v", "mjpeg", "-q:v", "2", "-pix_fmt", "yuvj420p"]),
    "prores": ("prores_ks", ["-c:v", "prores_ks", "-profile:v", "3"]),
    "ffv1": ("ffv1", ["-c:v", "ffv1"]),
    "mpeg2": ("mpeg2video", ["-c:v", "mpeg2video", "-q:v", "1", "-bf", "2"]),
}


def has_encoder(codec: str) -> bool:
    return CODECS[codec][0] in encoders()


def make_video(
    path: Path,
    *,
    rate: str = "30",
    frames: int = 90,
    codec: str = "h264",
    setpts: Optional[str] = None,
    rotate_tag: int = 0,
    audio: bool = False,
    video_delay: Optional[float] = None,
    size: Optional[tuple] = None,
    extra_out: Optional[list] = None,
) -> Path:
    """Encode a frame-numbered test video. Returns ``path``.

    ``setpts``: expression for exact custom timestamps (seconds, may use N);
    ``video_delay``: video starts this many seconds after the audio.
    """
    path = Path(path)
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = size or (W, H)
    pix = "yuv420p" if (w % 2 == 0 and h % 2 == 0) else "yuv444p"
    src = f"color=c=black:s={w}x{h}:r={rate},format={pix},{geq(h)}"
    if setpts:
        # fine time base end to end, or the encoder snaps times to 1/rate
        src += f",settb=1/90000,setpts='({setpts})/TB'"
    if video_delay:
        plain = make_video(path.with_name(path.stem + ".noaudio" + path.suffix), rate=rate,
                           frames=frames, codec=codec, size=size)
        tmp = path.with_name(f"{path.stem}.tmp{os.getpid()}{path.suffix}")
        dur = float(Fraction(frames) / Fraction(rate)) + video_delay
        run([ffmpeg_path(), "-hide_banner", "-v", "error", "-y",
             "-f", "lavfi", "-t", f"{dur:.3f}", "-i", "sine=frequency=440:sample_rate=48000",
             "-itsoffset", str(video_delay), "-i", str(plain),
             "-map", "1:v", "-map", "0:a", "-c:v", "copy", "-c:a", "aac", str(tmp)])
        _publish(tmp, path)
        return path
    cmd = [ffmpeg_path(), "-hide_banner", "-v", "error", "-y"]
    cmd += ["-f", "lavfi", "-i", src]
    if audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
    cmd += ["-map", "0:v"]
    if audio:
        cmd += ["-map", "1:a", "-c:a", "aac", "-shortest"]
    cmd += ["-frames:v", str(frames)]
    cmd += CODECS[codec][1]
    if setpts:
        cmd += passthrough() + ["-enc_time_base:v", "1/90000"]
    else:
        cmd += ["-r", rate]
    if path.suffix in (".mp4", ".mov") and setpts:
        cmd += ["-video_track_timescale", "90000"]
    cmd += list(extra_out or [])
    tmp = path.with_name(f"{path.stem}.tmp{os.getpid()}{path.suffix}")
    cmd.append(str(tmp))
    run(cmd)
    if rotate_tag:
        tagged = path.with_name(f"{path.stem}.rot{os.getpid()}{path.suffix}")
        _set_rotation(tmp, tagged, rotate_tag)
        tmp.unlink()
        tmp = tagged
    if not setpts:
        from vsplit.ffmpeg_tools import probe
        got = probe(tmp).r_fps
        if got != Fraction(rate):
            tmp.unlink()
            raise RuntimeError(f"generator made {got} fps instead of {rate} for {path.name}")
    _publish(tmp, path)
    return path


def _publish(tmp: Path, path: Path) -> None:
    """Move a finished test video into place. Parallel test workers may build
    the same video at once; on Windows the loser cannot replace a file the
    winner has open, so it just keeps the winner's (identical) file."""
    try:
        os.replace(tmp, path)
    except PermissionError:
        if not path.exists():
            raise
        tmp.unlink()


def _set_rotation(src: Path, dst: Path, cw: int) -> None:
    """Store a clockwise display rotation, using whichever method this ffmpeg supports."""
    from vsplit.ffmpeg_tools import probe

    # ffmpeg versions disagree on which way the written tag turns the video, so
    # try both senses and keep the one ffmpeg reads back as ``cw``. The pixel
    # oracle then independently proves the frames really are turned ``cw``.
    attempts = []
    for v in (-cw, cw):
        attempts.append([ffmpeg_path(), "-hide_banner", "-v", "error", "-y",
                         "-display_rotation:v:0", str(v), "-i", str(src), "-c", "copy", str(dst)])
    for v in (cw, (360 - cw) % 360):
        attempts.append([ffmpeg_path(), "-hide_banner", "-v", "error", "-y", "-i", str(src),
                         "-c", "copy", "-metadata:s:v:0", f"rotate={v}", str(dst)])
    for cmd in attempts:
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode == 0 and probe(dst).rotation == cw % 360:
            return
    raise RuntimeError(f"could not store rotation {cw} with this ffmpeg")


# ------------------------------------------------------------------ oracles
def ffprobe_times(video: Path, stream: str = "v:0") -> List[Optional[Fraction]]:
    """Exact time of every decoded frame (display order), relative to the first.

    None where ffprobe reports no timestamp at all for a frame (happens for the
    last frame of AVI files with packed B-frames).
    """
    out = run([
        ffprobe_path(), "-v", "error", "-select_streams", stream,
        "-show_entries", "frame=best_effort_timestamp,pts,pkt_pts,pkt_dts:stream=time_base",
        "-of", "json", media_arg(video),
    ]).stdout
    data = json.loads(out)
    tb = Fraction(data["streams"][0]["time_base"])
    ts = []
    for f in data["frames"]:
        for key in ("best_effort_timestamp", "pts", "pkt_pts", "pkt_dts"):
            if key in f:
                ts.append(int(f[key]))
                break
        else:
            ts.append(None)
    assert ts and ts[0] is not None, f"ffprobe gives no timestamp for the first frame of {video}"
    return [None if t is None else (t - ts[0]) * tb for t in ts]


def _map(x: int, y: int, w: int, h: int, cw: int) -> tuple:
    """Source pixel (x, y) -> position after rotating the w x h image ``cw`` deg clockwise."""
    cw %= 360
    if cw == 0:
        return x, y
    if cw == 90:
        return h - 1 - y, x
    if cw == 180:
        return w - 1 - x, h - 1 - y
    return y, w - 1 - x


def read_frame(img_path: Path, cw: int = 0, size: Optional[tuple] = None) -> int:
    """Decode the frame number from an extracted image, checking orientation.

    ``cw`` is the total clockwise rotation the image should have relative to
    the encoded pixels. Raises AssertionError if the image is not oriented
    that way.
    """
    w, h = size or (W, H)
    with Image.open(img_path) as im:
        g = im.convert("L")
        ow, oh = g.size
        exp = (w, h) if cw % 180 == 0 else (h, w)
        assert (ow, oh) == exp, f"{img_path.name}: size {ow}x{oh}, expected {exp[0]}x{exp[1]} for cw={cw}"
        px = g.load()

        def white(x: int, y: int) -> bool:
            return px[_map(x, y, w, h, cw)] > 128

        cy = h // 2 + h // 4
        assert white(COL // 2, cy), f"{img_path.name}: orientation marker missing (cw={cw})"
        for b in (1, BITS // 2, BITS - 1):
            assert not white(b * COL + COL // 2, cy), f"{img_path.name}: bad orientation (cw={cw})"
        n = 0
        for b in range(BITS):
            if white(b * COL + COL // 2, h // 4):
                n |= 1 << b
        return n


def expected_name(t: Fraction, decimals: int) -> str:
    """Reference formatter, independent of vsplit (decimal, ROUND_HALF_UP)."""
    with localcontext() as ctx:
        ctx.prec = 80
        d = Decimal(t.numerator) / Decimal(t.denominator)
        q = Decimal(1).scaleb(-decimals)
        r = d.quantize(q, rounding=ROUND_HALF_UP)
        s = f"{r:f}"
        if s.startswith("-") and Decimal(s) == 0:
            s = s[1:]
        return s


def read_manifest(path: Path) -> list:
    import csv
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def verify(res, video: Path, *, cw: int = 0, nominal_rate: Optional[Fraction] = None,
           size: Optional[tuple] = None) -> List[Fraction]:
    """Check every extracted frame against both oracles. Returns the oracle times.

    For every image on disk:
      * pixels say it is source frame n, and n is exactly a multiple of ``every``
      * the set of n is exactly {0, K, 2K, ...} up to the last frame (none lost)
      * its time equals ffprobe's time for frame n, exactly (Fraction equality)
      * the file name equals the reference rounding of that time
      * the manifest row agrees (file, source_frame, time to 9 dp)
      * if ``nominal_rate`` is given, time == n / rate exactly (CFR container)
    """
    oracle = ffprobe_times(video)
    K = res.every
    on_disk = sorted(p for p in res.out_dir.iterdir()
                     if p.is_file() and p.name != "frame_times.csv")
    assert len(on_disk) == len(res.frames), "stray or missing files in output folder"
    expected_ns = list(range(0, len(oracle), K))
    seen = []
    rows = {r["file"]: r for r in read_manifest(res.manifest)}
    assert len(rows) == len(res.frames)
    for fr in res.frames:
        n = read_frame(fr.path, cw, size)
        seen.append(n)
        assert n == fr.source_index, f"{fr.path.name}: pixels say frame {n}, vsplit says {fr.source_index}"
        if oracle[n] is None:
            assert nominal_rate is not None, f"frame {n}: no ffprobe timestamp and no nominal rate"
            oracle[n] = Fraction(n) / nominal_rate
        assert fr.time == oracle[n], f"{fr.path.name}: time {fr.time} != ffprobe {oracle[n]} (frame {n})"
        if nominal_rate is not None:
            assert fr.time == Fraction(n) / nominal_rate, f"frame {n}: {fr.time} != {n}/{nominal_rate}"
        stem = fr.path.name.rsplit(".", 1)[0]
        assert stem == expected_name(oracle[n], res.decimals), (
            f"frame {n}: named {fr.path.name}, expected {expected_name(oracle[n], res.decimals)}")
        row = rows[fr.path.name]
        assert int(row["source_frame"]) == n
        assert row["time_s"] == expected_name(oracle[n], 9)
        assert Fraction(int(row["pts"])) * Fraction(row["time_base"]) is not None
    assert sorted(seen) == expected_ns, (
        f"kept frames {sorted(seen)[:8]}... != expected {expected_ns[:8]}... "
        f"({len(seen)} vs {len(expected_ns)})")
    times = [fr.time for fr in res.frames]
    assert times == sorted(times) and len(set(times)) == len(times)
    return oracle
