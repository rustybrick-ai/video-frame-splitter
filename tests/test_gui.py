"""Drive the real Tk window (hidden) end to end."""

import os
import sys
import time
from fractions import Fraction

import pytest

tk = pytest.importorskip("tkinter")
if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
    pytest.skip("no display", allow_module_level=True)

from helpers import make_video, verify  # noqa: E402
from vsplit.gui import App  # noqa: E402

# All GUI tests share one Tk root in one worker: starting Tk over and over in
# parallel processes is flaky on Windows CI.
pytestmark = [pytest.mark.gui, pytest.mark.xdist_group("gui")]


class FakeDialogs:
    def __init__(self, answer=True):
        self.answer = answer
        self.errors, self.questions = [], []

    def showerror(self, title, msg):
        self.errors.append(msg)

    def showwarning(self, title, msg):
        self.errors.append(msg)

    def askyesno(self, title, msg):
        self.questions.append(msg)
        return self.answer


@pytest.fixture(scope="module")
def tk_root():
    root = tk.Tk()
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def app(tk_root):
    window = tk.Toplevel(tk_root)
    window.withdraw()
    dialogs = FakeDialogs()
    a = App(window, ask=dialogs)
    a.dialogs = dialogs
    yield a
    window.destroy()


def pump(app, until, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        app.root.update()
        if until():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


@pytest.fixture
def video(vids):
    return make_video(vids / "gui.mp4", rate="30", frames=90)


def test_output_folder_follows_video_until_edited(app, vids, tmp_path):
    a = make_video(vids / "gui_a.mp4", rate="30", frames=10)
    b = make_video(vids / "gui_b.mp4", rate="30", frames=10)
    app.var_video.set(str(a))
    assert app.var_out.get() == str(a.with_name("gui_a_frames"))
    app.var_video.set(str(b))                       # switching video moves the output too
    assert app.var_out.get() == str(b.with_name("gui_b_frames"))
    app.var_out.set(str(tmp_path / "mine"))         # typed by hand: now it stays
    app.var_video.set(str(a))
    assert app.var_out.get() == str(tmp_path / "mine")
    assert not (tmp_path / "mine").exists()         # typing does not create folders


def test_extract_and_verify(app, video, tmp_path):
    app.var_video.set(str(video))
    app.var_out.set(str(tmp_path / "out"))
    app.var_mode.set("every")
    app.var_every.set("10")
    app.var_rotate.set("90")
    app.start()
    pump(app, lambda: not app.busy and (app.last_result or app.last_error))
    assert app.last_error is None, app.last_error
    verify(app.last_result, video, cw=90, nominal_rate=Fraction(30))
    assert "Done: 9 frames" in app.var_status.get()


def test_conflict_asks_then_overwrites(app, video, tmp_path):
    app.var_video.set(str(video))
    app.var_out.set(str(tmp_path / "out"))
    app.var_mode.set("all")
    app.start()
    pump(app, lambda: app.last_result is not None)
    app.var_mode.set("every")
    app.var_every.set("30")
    app.start()
    pump(app, lambda: app.dialogs.questions and app.last_result is not None
         and len(app.last_result.frames) == 3)
    assert len(list((tmp_path / "out").glob("*.png"))) == 3


def test_conflict_declined_keeps_files(app, video, tmp_path):
    app.dialogs.answer = False
    app.var_video.set(str(video))
    app.var_out.set(str(tmp_path / "out"))
    app.var_mode.set("every")
    app.var_every.set("30")
    app.start()
    pump(app, lambda: app.last_result is not None)
    app.var_every.set("10")
    app.start()
    pump(app, lambda: bool(app.dialogs.questions) and not app.busy)
    assert len(list((tmp_path / "out").glob("*.png"))) == 3


@pytest.mark.parametrize("field,value,msg", [
    ("var_fps", "abc", "number"), ("var_fps", "0", "greater"), ("var_decimals", "x", "whole"),
    ("var_decimals", "12", "between"), ("var_video", "", "video"), ("var_out", "", "output"),
])
def test_form_validation(app, video, tmp_path, field, value, msg):
    app.var_video.set(str(video))
    app.var_out.set(str(tmp_path / "out"))
    getattr(app, field).set(value)
    app.start()
    assert app.dialogs.errors and msg in app.dialogs.errors[-1].lower()
    assert not app.busy


def test_cancel(app, vids, tmp_path):
    long = make_video(vids / "cancel.mp4", rate="30", frames=900)
    app.var_video.set(str(long))
    app.var_out.set(str(tmp_path / "out"))
    app.var_mode.set("all")
    app.start()
    app.cancel()
    pump(app, lambda: not app.busy)
    assert app.last_result is None
    assert "Cancelled" in app.var_status.get()
    assert not list((tmp_path / "out").glob("*.png"))


@pytest.mark.parametrize("rotate,size", [("0", (240, 64)), ("90", (64, 240))])
def test_preview_shows_rotation(app, video, rotate, size):
    app.var_video.set(str(video))
    app.var_rotate.set(rotate)
    app.preview_size = None
    app.refresh_preview()
    pump(app, lambda: getattr(app, "preview_size", None) == size)


@pytest.mark.parametrize("answer", [False, True])
def test_untrusted_times_ask_before_splitting(app, tmp_path, answer):
    from helpers import ffmpeg_path, run
    raw = tmp_path / "dump.h264"           # stores no timestamps
    run([ffmpeg_path(), "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x48:r=30",
         "-frames:v", "30", "-c:v", "libx264", "-f", "h264", str(raw)])
    app.dialogs.answer = answer
    app.var_video.set(str(raw))
    app.var_out.set(str(tmp_path / "out"))
    app.var_mode.set("all")
    app.start()
    if answer:
        pump(app, lambda: app.last_result is not None)
        assert len(app.last_result.frames) == 30 and app.last_result.warnings
    else:
        pump(app, lambda: bool(app.dialogs.questions) and not app.busy)
        assert not list((tmp_path / "out").glob("*.png"))
    assert "no timestamps" in app.dialogs.questions[0]
