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

ffmpeg 4.2 or newer must be on `PATH`, or point to it with `VSPLIT_FFMPEG` and
`VSPLIT_FFPROBE`. Windows builds: <https://www.gyan.dev/ffmpeg/builds/>.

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

Cover art and thumbnail streams are skipped: the largest real video stream is
used, as video players do. Raw `.h264`/`.hevc` dumps have no timestamps, so
their times assume a constant frame rate; vsplit warns when that happens
(`result.warnings`). Run one vsplit at a time per output folder.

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
- **Timing edge cases:** variable frame rate, audio that starts before the
  video, and recordings up to 3 hours long.
- **Rotation:** every stored/requested combination.
- **Other:** odd frame sizes, unusual paths, cancellation, and output-folder
  safety.

CI runs the suite on Linux, macOS and Windows.

## License

MIT
