"""'2 minutes in, the frame is called 120.000' — checked on real videos."""

from fractions import Fraction

import pytest

from helpers import make_video, read_frame, verify
from vsplit import split


@pytest.mark.parametrize("rate,n_at_120", [("30", 3600), ("25", 3000), ("24", 2880),
                                            ("60", 7200), ("50", 6000)])
def test_frame_two_minutes_in_is_named_120_000(rate, n_at_120, vids, tmp_path):
    video = make_video(vids / f"two_min_{rate}.mp4", rate=rate, frames=n_at_120 + 31)
    res = split(video, tmp_path / "out", fps=1)
    img = res.out_dir / "120.000.png"
    assert img.is_file()
    assert read_frame(img) == n_at_120          # it really is the frame 2:00 in
    verify(res, video, nominal_rate=Fraction(rate))


@pytest.mark.parametrize("rate,before,after", [
    ("30000/1001", "119.987", "120.020"),   # 29.97 has no frame at exactly 2:00
    ("24000/1001", "119.995", "120.037"),
    ("60000/1001", "119.987", "120.003"),
])
def test_ntsc_rates_use_the_real_frame_times(rate, before, after, vids, tmp_path):
    r = Fraction(rate)
    video = make_video(vids / f"two_min_{rate.replace('/', '_')}.mp4", rate=rate,
                       frames=int(121 * r))
    res = split(video, tmp_path / "out", every=1)
    names = {f.path.stem: f for f in res.frames}
    assert "120.000" not in names
    assert before in names and after in names
    nb, na = names[before].source_index, names[after].source_index
    assert na == nb + 1
    assert Fraction(nb) / r < 120 < Fraction(na) / r
    assert read_frame(names[after].path) == na
    verify(res, video, nominal_rate=r)
