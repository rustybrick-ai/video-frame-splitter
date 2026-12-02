import json
import subprocess
import sys

import pytest

from helpers import make_video
from vsplit.cli import main


@pytest.fixture
def video(vids):
    return make_video(vids / "cli.mp4", rate="30", frames=90)


def test_default_is_6_fps(video, tmp_path, capsys):
    assert main([str(video), "-o", str(tmp_path / "out"), "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["every"] == 5 and info["frames"] == 18
    assert info["first"] == "0.000.png" and info["last"] == "2.833.png"


@pytest.mark.parametrize("args,count,first_two", [
    (["--all"], 90, ["0.000.png", "0.033.png"]),
    (["--every", "30"], 3, ["0.000.png", "1.000.png"]),
    (["--fps", "1", "-d", "6"], 3, ["0.000000.png", "1.000000.png"]),
    (["--every", "30", "-d", "0"], 3, ["0.png", "1.png"]),
    (["--every", "45", "-f", "jpg"], 2, ["0.000.jpg", "1.500.jpg"]),
    (["--every", "45", "-f", "tiff", "-r", "90"], 2, ["0.000.tiff", "1.500.tiff"]),
])
def test_options(args, count, first_two, video, tmp_path):
    out = tmp_path / "out"
    assert main([str(video), "-o", str(out), "-q", *args]) == 0
    names = sorted((p.name for p in out.iterdir() if p.name != "frame_times.csv"),
                   key=lambda n: float(n.rsplit(".", 1)[0]))
    assert len(names) == count and names[:2] == first_two


def test_conflict_exit_code_and_overwrite(video, tmp_path, capsys):
    out = str(tmp_path / "out")
    assert main([str(video), "-o", out, "-q"]) == 0
    assert main([str(video), "-o", out, "-q"]) == 1
    assert "--overwrite" in capsys.readouterr().err
    assert main([str(video), "-o", out, "-q", "--overwrite", "--every", "30"]) == 0


def test_errors_exit_1(tmp_path, capsys):
    assert main([str(tmp_path / "missing.mp4"), "-q"]) == 1
    assert "not found" in capsys.readouterr().err


@pytest.mark.parametrize("args", [["--fps", "5", "--every", "2"], ["--rotate", "45"],
                                  ["-d", "12"], ["--format", "gif"], ["--every", "0"]])
def test_usage_errors_exit_2(args, video):
    with pytest.raises(SystemExit) as e:
        main([str(video), *args])
    assert e.value.code == 2


def test_runs_as_module(video, tmp_path):
    p = subprocess.run([sys.executable, "-m", "vsplit", str(video), "-o", str(tmp_path / "o"),
                        "--every", "30", "--json"], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["frames"] == 3


def test_untrusted_times_exit_code_3_and_allow_flag(tmp_path, capsys):
    from helpers import ffmpeg_path, run
    from vsplit.cli import main
    raw = tmp_path / "dump.h264"
    run([ffmpeg_path(), "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x48:r=30",
         "-frames:v", "30", "-c:v", "libx264", "-f", "h264", str(raw)])
    assert main([str(raw), "-o", str(tmp_path / "a"), "--all", "-q"]) == 3
    assert "cannot be trusted" in capsys.readouterr().err
    assert not list((tmp_path / "a").glob("*.png"))
    assert main([str(raw), "-o", str(tmp_path / "b"), "--all", "-q", "--allow-uncertain"]) == 0
    assert len(list((tmp_path / "b").glob("*.png"))) == 30
