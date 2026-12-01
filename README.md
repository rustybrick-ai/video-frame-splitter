# video-frame-splitter

Split a video into image frames, optionally rotated, with each frame named by
its exact time in seconds since the first frame:

```
clip_frames/
  0.000.png
  0.167.png
  ...
  120.000.png      <- the frame 2 minutes in
  frame_times.csv  <- full-precision time of every frame
```

The only dependency is **ffmpeg** (with ffprobe). The Python code uses only
the standard library.

## Install

```bash
pip install git+https://github.com/rustybrick-ai/video-frame-splitter
```

ffmpeg must be on `PATH`, or point to it with `VSPLIT_FFMPEG` and
`VSPLIT_FFPROBE`. Use **ffmpeg 7 or newer**. vsplit also works with 4.2–6.x,
but those versions cannot read some fragmented MP4 files. Windows builds:
<https://www.gyan.dev/ffmpeg/builds/>.

## Use

Command line:

```bash
vsplit clip.mp4                       # ~6 fps, PNG, into clip_frames/
vsplit clip.mp4 --all                 # every frame
vsplit clip.mp4 --every 10 -r 90      # every 10th frame, rotated 90° clockwise
vsplit clip.mp4 --fps 1 -f jpg -o out # ~1 fps, JPEG, into out/
vsplit clip.mp4 -d 6                  # 6 decimals in names: 120.000000.png
```

Run `vsplit --help` for every option. Exit code is 0 on success, 1 on error,
2 for bad arguments.

Desktop window: `vsplit-gui`. It does the same thing and has a rotation preview.

Python:

```python
from vsplit import split

result = split("clip.mp4", "out", fps=6, rotate=90)
for frame in result.frames:
    print(frame.path.name, frame.time)   # frame.time is an exact Fraction
```

## How frames are named

- **Time zero is the first frame.** A file name is that frame's own
  presentation timestamp minus the first frame's, in seconds.
- **Names are real frame times, not a grid.** At 30 fps there is a frame at
  exactly 120.000 s. A 29.97 fps video has no frame at exactly 2:00, so the
  nearest names are `119.987` and `120.020`.
- **Names are rounded to the nearest value at `--decimals` places** (default
  3, i.e. milliseconds). Exact ties round up. `frame_times.csv` always has the
  time to 9 decimals, plus the raw `pts`, `time_base` and source frame number.
- **`--fps` never retimes frames.** It keeps every K-th decoded frame, with K
  chosen so the rate is as close as possible to the request (30 fps with
  `--fps 6` gives K = 5). In a variable-frame-rate video the spacing follows
  the video.
- **Rotation:** ffmpeg first applies the rotation stored in the file, as
  phones do. Use `--no-autorotate` to skip that. `--rotate` is then added on
  top, clockwise.

vsplit stops with an error rather than guess. That covers:

- two frames that would get the same name (the error says how many decimals
  are needed);
- duplicate timestamps, or timestamps that jump backwards (for example
  several recordings joined with `cat`);
- a video whose size or pixel format changes partway through (ffmpeg would
  stretch or misnumber the later frames);
- an output folder that already holds frames from an earlier run (use
  `--overwrite`, which removes only those frames).

vsplit also warns (`result.warnings`) when a file looks cut off, for example
an interrupted recording or an incomplete copy. That shows up as the file's
index listing far more frames, and a longer playback time, than could be
decoded.

Cover art and thumbnail streams are skipped: the largest real video stream is
used, as video players do. Raw `.h264`/`.hevc` dumps have no timestamps, so
their times assume a constant frame rate; vsplit warns when that happens
(`result.warnings`). Run one vsplit at a time per output folder.

### MPEG transport streams (.ts, .mts, .m2ts)

Broadcast, camcorder (AVCHD) and Blu-ray files work like any other: each
frame's time is the 90 kHz PTS stored in the file, including across the
33-bit clock wrap (every 26.5 hours of clock). Three things are specific to
these files:

- **Zeros or junk before the stream** (some recorders and recovered files)
  hide it from ffmpeg's format detection. vsplit then opens files named
  `.ts`/`.mts`/`.m2ts`/`.m2t`/`.tp`/`.trp` as transport streams anyway.
- **Frames without a timestamp.** The standard lets a frame go without one;
  ffmpeg then estimates it. vsplit counts these and warns, because an
  estimated name can be wrong (on ffmpeg 4 it often is). If the estimates
  overlap, vsplit refuses the file. The same applies to MPEG program streams
  (`.mpg`, `.vob`), where most frames carry no timestamp.
- **Lost or damaged packets** (dropped signal, bad transfer). Every name is
  still a time the file stores, but the decoder may fill the gap with a
  smeared or older picture. vsplit warns when ffmpeg flags damaged packets
  (ffmpeg 7 or newer).

Frames are written to a hidden staging folder and moved into place only after
the whole run succeeds, so a failed or cancelled run leaves the output folder
as it was.

## Precision

Times are computed in exact integer/rational arithmetic, as `(pts - pts_first)
* time_base`. The `pts` and `time_base` come from ffmpeg's `showinfo` filter,
and ffmpeg runs with `-copyts` so it applies no start offset of its own.
Nothing goes through floating point, and nothing is parsed from ffmpeg's
rounded `pts_time` text. That text has only 6 significant digits before
ffmpeg 7, which would already be 5 ms off after 20 minutes.

## What real devices write

The real-device tests ran on recordings from a Pixel 7, Samsung slow motion,
iPhone 4, Dolby Vision `.MOV`, Apple spatial video, GoPro, Canon 6D, Sony and
Panasonic AVCHD, plus edit-list, fragmented and cut-off files. The timestamps
those files contain:

| Source | Time base (ticks per second) | Frame-to-frame spacing |
|---|---|---|
| Android (Pixel 7, Samsung) | 90000 | varies by up to ±0.1 ms (Pixel 7: 33.42-33.53 ms) |
| Android 4K60 portrait | 90000 | 16.06-17.24 ms |
| Apple QuickTime files | 600 (one tick = 1.67 ms) | iPhone 4: 33.3-43.3 ms |
| GoPro, Canon, Sony, Panasonic | 90000 / 25000 | constant |

So phone video is variable-frame-rate. Each frame's own timestamp matters, and
on Apple files no time is finer than 1/600 s. These are the times the device
*wrote*. How far they are from the moment each frame was exposed cannot be
read from any file; it has to be measured.

## Tests

```bash
pip install -e ".[test]"
pytest -n auto              # add -m "not slow" to skip the multi-hour videos
```

The tests generate their own videos. Each frame's index is drawn into its
pixels, and every extracted image is checked against two independent sources:

1. the frame number decoded from the image's pixels, which also proves
   orientation, and
2. ffprobe's own timestamp for that frame, compared as exact fractions.

Names are checked against a separate rounding implementation in `decimal`.

The cases include:

- **Frame rates:** 30 rates from 1 to 300 fps, including 23.976, 29.97, 59.94
  and 119.88.
- **Codecs:** H.264 (with and without B-frames), HEVC 8/10-bit, MPEG-4, VP8,
  VP9, AV1, MJPEG, ProRes and FFV1.
- **Containers:** MP4, MOV, MKV, WebM, MPEG-TS, M2TS, AVI and FLV.
- **MPEG-TS specifics:** MPEG-2 (progressive and interlaced), interlaced
  H.264, HEVC, Blu-ray M2TS, constant-bitrate padding, several programs, the
  33-bit clock wrapping mid-file with B-frames, and files picked up mid-stream,
  cut mid-packet, padded with zeros or junk, missing timestamps, losing
  0.1-5 % of packets, or repeating packets. Damaged files are made by editing
  the transport packets directly.
- **Timing edge cases:** variable frame rate, audio that starts before the
  video, and recordings up to 3 hours long.
- **Rotation:** every stored/requested combination.
- **Other:** odd frame sizes, unusual paths, cancellation, and output-folder
  safety.

CI runs the suite on Linux, macOS and Windows.

Real-device recordings (~300 MB, downloaded once) are checked against both
ffprobe and `tests/rawtimes.py`. That is an independent reader that parses
the MP4 and MPEG-TS timing tables straight from the bytes, without ffmpeg:

```bash
VSPLIT_REAL_VIDEOS=~/.cache/vsplit-real pytest -m real
```

## License

MIT
