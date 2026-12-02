"""Real recordings from real devices, checked three ways.

For every frame vsplit extracts, its time must equal both
  * ffprobe's timestamp for that frame, and
  * the timestamp computed by tests/rawtimes.py straight from the file's bytes
    (MP4 stts/ctts/elst tables or MPEG-TS PES headers), which does not use
    ffmpeg's file-reading code at all.

The files (~300 MB) are downloaded once into $VSPLIT_REAL_VIDEOS. Without that
variable these tests are skipped:

    VSPLIT_REAL_VIDEOS=~/.cache/vsplit-real pytest -m real
"""

import math
import os
import urllib.request
from pathlib import Path

import pytest

import rawtimes
from helpers import expected_name, ffprobe_times
from vsplit import UncertainTiming, VsplitError, split
from vsplit.ffmpeg_tools import ffmpeg_major_minor, probe

pytestmark = pytest.mark.real

AX = "https://raw.githubusercontent.com/androidx/media/main/libraries/test_data/src/test/assets/media/"
FS = "https://samples.ffmpeg.org/"

# name: (url, what it is)
FILES = {
    "pixel7.mp4": (AX + "mp4/pixel7_videoOnly_cleaned.mp4", "Google Pixel 7, 1080p, VFR"),
    "pixel_motion_photo.mp4": (AX + "mp4/pixel-motion-photo-2-hevc-tracks.mp4",
                               "Pixel motion photo, two HEVC tracks"),
    "android_slowmo.mp4": (AX + "mp4/sample_android_slow_motion.mp4", "Android slow motion"),
    "samsung_sef.mp4": (AX + "mp4/sample_sef_slow_motion.mp4", "Samsung slow motion (SEF)"),
    "samsung_sef_super.mp4": (AX + "mp4/sample_sef_super_slow_motion.mp4", "Samsung super slow motion"),
    "samsung_sef_hevc.mp4": (AX + "mp4/sample_sef_slow_motion_hevc.mp4", "Samsung slow motion HEVC"),
    "dolby_vision.mov": (AX + "mp4/dolbyVision-hdr.MOV", "Dolby Vision HDR .MOV, timescale 600"),
    "apple_spatial.mov": (AX + "mp4/water_180_mvhevc_5frames.mov", "Apple spatial video (MV-HEVC)"),
    "quicktime_1440.mov": (AX + "mp4/sample_with_original_quicktime_specification.mov",
                           "1920x1440 HEVC QuickTime, timescale 600"),
    "rotate_reflect.mp4": (AX + "mp4/sample_rotate_and_reflect.mp4", "rotated + mirrored"),
    "portrait_4k60.mp4": (AX + "mp4/portrait_4k60.mp4", "portrait 4K 60 fps, jittery frame gaps"),
    "edit_list.mp4": (AX + "mp4/sample_edit_list.mp4", "edit list"),
    "edit_list_no_sync.mp4": (AX + "mp4/sample_edit_list_no_sync_frame_before_edit.mp4",
                              "edit list starting mid-GOP"),
    "edit_list_shift.mp4": (AX + "mp4/edit_list_positive_shift.mp4", "edit list, positive shift"),
    "edit_list_ibb.mp4": (AX + "mp4/iibbibb_editlist_videoonly.mp4", "edit list + B-frames"),
    "edit_list_preroll.mp4": (AX + "mp4/sample_edit_list_only_preroll_sync_sample.mp4",
                              "edit list, pre-roll only"),
    "hdr10plus.mp4": (AX + "mp4/hdr10plus-color-test.mp4", "HDR10+ 4K"),
    "hevc_4k_bframes.mp4": (AX + "mp4/h265_4k_bframes_emulation_prevention.mp4", "4K HEVC B-frames"),
    "fragmented.mp4": (AX + "mp4/sample_fragmented_variable_length_sgpd.mp4", "fragmented MP4"),
    "fragmented_2.mp4": (AX + "mp4/sample_with_increasing_timestamps_320w_240h_fragmented.mp4",
                         "fragmented MP4"),
    "bt601.mov": (AX + "mp4/bt601.mov", "QuickTime, video is the 2nd stream"),
    "h264.ts": (AX + "ts/sample_h264.ts", "MPEG-TS H.264"),
    "h265.ts": (AX + "ts/sample_h265.ts", "MPEG-TS HEVC"),
    "iphone4.mov": (FS + "ffmpeg-bugs/trac/ticket2958/from_iphone4.MOV", "iPhone 4, VFR, timescale 600"),
    "iphone4_3g.mp4": (FS + "ffmpeg-bugs/trac/ticket5080/iPhone4_upload_via_3G.MP4", "iPhone 4 upload"),
    "gopro.mp4": (FS + "ffmpeg-bugs/trac/ticket5000/h264_gopro_ambarella.mp4", "GoPro (Ambarella) 59.94"),
    "canon_6d.mov": (FS + "mov/canon_6d/mvi_9112.mov", "Canon 6D"),
    "sony_avchd_3d.mts": (FS + "3D/SonyNX3D/00024.MTS", "Sony AVCHD .MTS (192-byte packets)"),
    "sony_avchd_1080i.mts": (FS + "V-codecs/h264/sony-hdr-cx6-avchd-interlaced-decoding-problem/"
                             "sony-hdr-cx-6-avchd-1080i-3-seconds.mts", "Sony AVCHD 1080i"),
    "panasonic.mts": (FS + "mplayer-bugs/bug1898/Panasonic.mts", "Panasonic AVCHD"),
    "panasonic_gh1.mts": (FS + "ffmpeg-bugs/roundup/issue2437/gh1-720p-50-6-seconds.mts", "Panasonic GH1"),
    "negative_stts.mp4": (FS + "mov/mp4-negative-stts-problem.mp4", "negative stts entries"),
    "edl_keyframe.mp4": (FS + "mov/editlist/mov_edl_kf_fix_1.mp4", "edit list keyframe fix"),
    "tkhd_matrix.mov": (FS + "mov/tkhd_matrix/white_zombie_scrunch.mov", "unusual track matrix"),
    # damaged on the server (cut off): vsplit must warn and still be exact
    "cut_off_vfr.mov": (FS + "mov/VFR-video-sync.mov", "cut off upload, VFR"),
    "cut_off.mp4": (FS + "mov/weirdedl.mp4", "cut off at 8 MiB"),
    # not a real MP4 (Hikvision DVR format): must be a clean error
    "hikvision_dvr.mp4": (FS + "camera-dvr/hikvision/ch01_20100903234832.mp4", "Hikvision DVR"),
}
CUT_OFF = {"cut_off_vfr.mov", "cut_off.mp4"}
NOT_A_VIDEO = {"hikvision_dvr.mp4"}
NEEDS_FFMPEG_7 = {"fragmented.mp4"}       # ffmpeg 4.2 cannot read its encryption boxes
ENCRYPTED = {"fragmented.mp4"}            # DRM-protected: decodes to garbage, must warn


@pytest.fixture(scope="session")
def real_dir():
    d = os.environ.get("VSPLIT_REAL_VIDEOS")
    if not d:
        pytest.skip("set VSPLIT_REAL_VIDEOS to a cache folder to run real-device tests")
    path = Path(d).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def fetch(real_dir: Path, name: str) -> Path:
    dest = real_dir / name
    if not dest.exists():
        tmp = dest.with_suffix(dest.suffix + ".part")
        urllib.request.urlretrieve(FILES[name][0], tmp)
        tmp.rename(dest)
    return dest


def byte_level_times(video: Path):
    if video.suffix.lower() in (".ts", ".mts", ".m2ts"):
        pts = sorted(rawtimes.ts_video_pts(video))
        return [rawtimes.Fraction(p - pts[0], 90000) for p in pts]
    track = max(rawtimes.mp4_tracks(video), key=lambda t: t["width"] * t["height"])
    times, why = rawtimes.mp4_presented(track)
    assert why is None, why
    return times


@pytest.mark.parametrize("name", sorted(FILES))
def test_real_device_file(name, real_dir, tmp_path):
    if name in NEEDS_FFMPEG_7 and (ffmpeg_major_minor() or (99, 0)) < (7, 0):
        pytest.skip("this ffmpeg is too old to read the file")
    video = fetch(real_dir, name)
    if name in NOT_A_VIDEO:
        with pytest.raises(VsplitError, match="Cannot read"):
            split(video, tmp_path / "out")
        return

    info = probe(video)
    if name in CUT_OFF | ENCRYPTED:
        # broken data is refused by default with nothing written (a cut-off
        # file only when ffmpeg reports the broken last frames; ffmpeg 4 may
        # not, and every frame it does give is checked exact below)
        try:
            split(video, tmp_path / "strict", every=1, fmt="jpg")
            assert name not in ENCRYPTED, "encrypted file was not refused"
        except UncertainTiming:
            assert not list((tmp_path / "strict").glob("*.jpg"))
    res = split(video, tmp_path / "out", every=1, fmt="jpg", decimals=6,
                allow_uncertain=name in CUT_OFF | ENCRYPTED)
    times = [f.time for f in res.frames]

    assert times == sorted(ffprobe_times(video, str(info.index)))
    raw = byte_level_times(video)
    if name in CUT_OFF:
        assert any("could be decoded" in w for w in res.warnings)
        # frames near the cut may not decode, but every one that does is exact
        assert set(times) <= set(raw) and len(times) > 100
    else:
        assert times == raw
    if name in ENCRYPTED:
        assert any("problems decoding" in w for w in res.warnings)
    elif name not in CUT_OFF:
        assert res.warnings == []          # healthy recordings: no false alarms
    for f in res.frames:
        assert f.path.name == expected_name(f.time, 6) + ".jpg"

    # --fps must pick K from the real rate: one of the two whole numbers
    # nearest rate / 5 (header rates like 90000/1 or 59.94-for-29.97 fail this)
    if len(times) > 1 and name not in CUT_OFF:
        assert split(video, tmp_path / "fps", fps=5,
                     allow_uncertain=name in ENCRYPTED).every in sane_k(times, 5)


def sane_k(times, target):
    rate = (len(times) - 1) / (times[-1] - times[0])
    return {max(1, math.floor(rate / target)), max(1, math.ceil(rate / target))}


PHONES = ["pixel7.mp4", "portrait_4k60.mp4", "iphone4.mov", "android_slowmo.mp4"]


@pytest.mark.parametrize("name", PHONES)
def test_phone_video_remuxed_to_mpegts(name, real_dir, tmp_path):
    # remuxing keeps every timestamp, but the TS has no average rate and a
    # 90 kHz clock as r_frame_rate
    from helpers import run
    from vsplit.ffmpeg_tools import ffmpeg_path, ffprobe_path
    src = fetch(real_dir, name)
    codec = run([ffprobe_path(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                 "stream=codec_name", "-of", "csv=p=0", str(src)]).stdout.strip().strip(",")
    ts = tmp_path / "remux.ts"
    run([ffmpeg_path(), "-v", "error", "-i", str(src), "-map", "0:v:0", "-c", "copy",
         "-bsf:v", f"{codec}_mp4toannexb", str(ts)])
    a = split(src, tmp_path / "mp4", every=1, decimals=6)
    b = split(ts, tmp_path / "ts", every=1, decimals=6)
    assert [f.time for f in b.frames] == [f.time for f in a.frames]
    assert [f.path.name for f in b.frames] == [f.path.name for f in a.frames]
    assert split(ts, tmp_path / "ts5", fps=5).every in sane_k([f.time for f in a.frames], 5)

