"""Command line: ``vsplit VIDEO [options]``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

from . import __version__
from .core import FORMATS, MAX_DECIMALS, ROTATIONS, split
from .errors import Cancelled, OutputConflict, UncertainTiming, VsplitError


def positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vsplit",
        description="Split a video into frames named by their exact time in seconds "
                    "since the first frame (e.g. 120.000.png = 2 minutes in).",
    )
    p.add_argument("video", type=Path, help="input video (mp4, mov, mkv, ts, avi, webm, ...)")
    p.add_argument("-o", "--out", type=Path, default=None,
                   help="output folder (default: <video name>_frames next to the video)")
    rate = p.add_mutually_exclusive_group()
    rate.add_argument("--fps", type=float, default=None,
                      help="keep every K-th frame, K chosen so the rate is closest to this "
                           "(frames keep their real times; default 6)")
    rate.add_argument("--every", type=positive_int, default=None, metavar="K",
                      help="keep every K-th frame")
    rate.add_argument("--all", action="store_true", help="keep every frame")
    p.add_argument("-r", "--rotate", type=int, choices=ROTATIONS, default=0,
                   help="extra clockwise rotation in degrees (default 0)")
    p.add_argument("-f", "--format", choices=sorted(FORMATS), default="png",
                   help="image format (default png; jpg is smaller, tiff is uncompressed-ish)")
    p.add_argument("-d", "--decimals", type=int, default=3, choices=range(0, MAX_DECIMALS + 1),
                   metavar=f"0-{MAX_DECIMALS}",
                   help="decimal places of seconds in file names (default 3 -> 120.000.png); "
                        "exact times always go to frame_times.csv")
    p.add_argument("--overwrite", action="store_true",
                   help="replace frames left in the output folder by an earlier run")
    p.add_argument("--allow-uncertain", action="store_true",
                   help="split even if some frame times cannot be trusted (estimated "
                        "timestamps, damaged file); the reasons are printed as warnings")
    p.add_argument("--no-autorotate", action="store_true",
                   help="ignore the rotation stored in the video's metadata")
    p.add_argument("-q", "--quiet", action="store_true", help="only print errors")
    p.add_argument("--json", action="store_true", help="print a JSON summary when done")
    p.add_argument("--version", action="version", version=f"vsplit {__version__}")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    fps = None if (args.every is not None or args.all) else (args.fps if args.fps is not None else 6.0)

    def log(msg: str) -> None:
        if not args.quiet and not args.json:
            print(msg, file=sys.stderr)

    last = [-1]

    def progress(done: int, total: Optional[int]) -> None:
        if args.quiet or args.json or not sys.stderr.isatty():
            return
        if done - last[0] >= 25 or (total and done >= total):
            last[0] = done
            suffix = f"/{total}" if total else ""
            print(f"\r  {done}{suffix} frames", end="", file=sys.stderr, flush=True)

    try:
        res = split(
            args.video, args.out, fps=fps, every=args.every, rotate=args.rotate,
            fmt=args.format, decimals=args.decimals, overwrite=args.overwrite,
            allow_uncertain=args.allow_uncertain,
            autorotate=not args.no_autorotate, progress=progress, log=log,
        )
    except OutputConflict as e:
        print(f"\nvsplit: {e} (use --overwrite or -o)", file=sys.stderr)
        return 1
    except UncertainTiming as e:
        print(f"\nvsplit: {e}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("\nvsplit: interrupted", file=sys.stderr)
        return 130
    except (VsplitError, Cancelled) as e:
        print(f"\nvsplit: error: {e}", file=sys.stderr)
        return 1
    except OSError as e:            # e.g. output folder not writable, disk full
        print(f"\nvsplit: error: {e.strerror or e}: {e.filename or ''}", file=sys.stderr)
        return 1
    if last[0] >= 0:
        print(file=sys.stderr)

    if args.json:
        print(json.dumps({
            "warnings": res.warnings,
            "out_dir": str(res.out_dir),
            "manifest": str(res.manifest),
            "frames": len(res.frames),
            "every": res.every,
            "source_fps": float(res.source_fps),
            "effective_fps": res.effective_fps,
            "first": res.frames[0].path.name,
            "last": res.frames[-1].path.name,
            "ffmpeg": res.ffmpeg_version,
        }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
