"""Small desktop window: pick a video, choose rate/rotation/format, extract.

Run with ``vsplit-gui`` or ``python -m vsplit.gui``.
"""

from __future__ import annotations

import base64
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Optional

from .core import FORMATS, MAX_DECIMALS, ROTATIONS, default_out_dir, preview, split
from .errors import Cancelled, OutputConflict, UncertainTiming, VsplitError

VIDEO_TYPES = [("Video", "*.mp4 *.mov *.m4v *.mkv *.avi *.ts *.m2ts *.mts *.mpg *.mpeg *.webm"),
               ("All files", "*.*")]


class App:
    def __init__(self, root: tk.Tk, ask=messagebox) -> None:
        self.root = root
        self.ask = ask                      # replaceable in tests
        root.title("Video Frame Splitter")
        root.minsize(620, 420)

        self.var_video = tk.StringVar()
        self.var_out = tk.StringVar()
        self.var_mode = tk.StringVar(value="fps")       # fps | every | all
        self.var_fps = tk.StringVar(value="6")
        self.var_every = tk.StringVar(value="5")
        self.var_rotate = tk.StringVar(value="0")
        self.var_format = tk.StringVar(value="png")
        self.var_decimals = tk.StringVar(value="3")
        self.var_autorotate = tk.BooleanVar(value=True)
        self.var_status = tk.StringVar(value="Pick a video.")

        self._out_is_auto = True            # output follows the video until edited by hand
        self._setting_out = False
        self._events: "queue.Queue" = queue.Queue()
        self._cancel: Optional[threading.Event] = None
        self._worker: Optional[threading.Thread] = None
        self._preview_img: Optional[tk.PhotoImage] = None
        self._preview_gen = 0
        self.preview_size = None            # full size of the last preview frame
        self.last_result = None
        self.last_error: Optional[BaseException] = None

        self._build()
        self.var_video.trace_add("write", lambda *_: self._on_video_changed())
        self.var_out.trace_add("write", lambda *_: self._on_out_edited())
        self.var_mode.trace_add("write", lambda *_: self._sync_mode())
        self._sync_mode()
        root.after(50, self._poll)

    # ------------------------------------------------------------------ layout
    def _build(self) -> None:
        f = ttk.Frame(self.root, padding=10)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)

        ttk.Label(f, text="Video").grid(row=0, column=0, sticky="e", padx=4, pady=3)
        ttk.Entry(f, textvariable=self.var_video).grid(row=0, column=1, sticky="ew")
        ttk.Button(f, text="Browse…", command=self.browse_video).grid(row=0, column=2, padx=4)

        ttk.Label(f, text="Output folder").grid(row=1, column=0, sticky="e", padx=4, pady=3)
        ttk.Entry(f, textvariable=self.var_out).grid(row=1, column=1, sticky="ew")
        ttk.Button(f, text="Browse…", command=self.browse_out).grid(row=1, column=2, padx=4)

        opt = ttk.LabelFrame(f, text="Options", padding=8)
        opt.grid(row=2, column=0, columnspan=3, sticky="ew", pady=6)

        ttk.Radiobutton(opt, text="Target fps", value="fps", variable=self.var_mode).grid(row=0, column=0, sticky="w")
        self.ent_fps = ttk.Entry(opt, textvariable=self.var_fps, width=8)
        self.ent_fps.grid(row=0, column=1, sticky="w", padx=(2, 14))
        ttk.Radiobutton(opt, text="Every Nth frame", value="every", variable=self.var_mode).grid(row=0, column=2, sticky="w")
        self.ent_every = ttk.Entry(opt, textvariable=self.var_every, width=6)
        self.ent_every.grid(row=0, column=3, sticky="w", padx=(2, 14))
        ttk.Radiobutton(opt, text="All frames", value="all", variable=self.var_mode).grid(row=0, column=4, sticky="w")

        ttk.Label(opt, text="Rotate (clockwise)").grid(row=1, column=0, sticky="w", pady=(8, 0))
        cb_rot = ttk.Combobox(opt, textvariable=self.var_rotate, state="readonly", width=6,
                              values=[str(r) for r in ROTATIONS])
        cb_rot.grid(row=1, column=1, sticky="w", pady=(8, 0))
        cb_rot.bind("<<ComboboxSelected>>", lambda _e: self.refresh_preview())
        ttk.Label(opt, text="Format").grid(row=1, column=2, sticky="w", pady=(8, 0))
        ttk.Combobox(opt, textvariable=self.var_format, state="readonly", width=6,
                     values=sorted(FORMATS)).grid(row=1, column=3, sticky="w", pady=(8, 0))
        ttk.Label(opt, text="Name decimals").grid(row=1, column=4, sticky="w", pady=(8, 0))
        ttk.Spinbox(opt, textvariable=self.var_decimals, from_=0, to=MAX_DECIMALS,
                    width=4).grid(row=1, column=5, sticky="w", pady=(8, 0))
        ttk.Checkbutton(opt, text="Apply rotation stored in the video", variable=self.var_autorotate,
                        command=self.refresh_preview).grid(row=2, column=0, columnspan=4, sticky="w", pady=(8, 0))

        btns = ttk.Frame(f)
        btns.grid(row=3, column=0, columnspan=3, sticky="w", pady=4)
        self.btn_run = ttk.Button(btns, text="Extract frames", command=self.start)
        self.btn_run.pack(side="left")
        self.btn_cancel = ttk.Button(btns, text="Cancel", command=self.cancel, state="disabled")
        self.btn_cancel.pack(side="left", padx=6)
        ttk.Button(btns, text="Preview", command=self.refresh_preview).pack(side="left")

        self.progress = ttk.Progressbar(f, mode="determinate", maximum=100)
        self.progress.grid(row=4, column=0, columnspan=3, sticky="ew", pady=4)
        ttk.Label(f, textvariable=self.var_status).grid(row=5, column=0, columnspan=3, sticky="w")

        self.canvas = tk.Canvas(f, width=480, height=270, background="#222", highlightthickness=0)
        self.canvas.grid(row=6, column=0, columnspan=3, pady=6)
        f.rowconfigure(6, weight=1)

    # --------------------------------------------------------------- handlers
    def browse_video(self) -> None:
        p = filedialog.askopenfilename(filetypes=VIDEO_TYPES)
        if p:
            self.var_video.set(p)

    def browse_out(self) -> None:
        p = filedialog.askdirectory()
        if p:
            self.var_out.set(p)

    def _set_out(self, value: str) -> None:
        self._setting_out = True
        try:
            self.var_out.set(value)
        finally:
            self._setting_out = False

    def _on_out_edited(self) -> None:
        if not self._setting_out:
            self._out_is_auto = not self.var_out.get().strip()

    def _on_video_changed(self) -> None:
        p = Path(self.var_video.get().strip())
        if self.var_video.get().strip() and p.is_file():
            if self._out_is_auto:
                self._set_out(str(default_out_dir(p)))
            self.refresh_preview()

    def _sync_mode(self) -> None:
        mode = self.var_mode.get()
        self.ent_fps.configure(state="normal" if mode == "fps" else "disabled")
        self.ent_every.configure(state="normal" if mode == "every" else "disabled")

    def _options(self) -> dict:
        """Read and validate the form. Raises ValueError with a readable message."""
        video = Path(self.var_video.get().strip())
        if not self.var_video.get().strip() or not video.is_file():
            raise ValueError("Pick a video file that exists.")
        out = self.var_out.get().strip()
        if not out:
            raise ValueError("Pick an output folder.")
        mode = self.var_mode.get()
        fps = every = None
        if mode == "fps":
            try:
                fps = float(self.var_fps.get())
            except ValueError:
                raise ValueError("Target fps must be a number.") from None
            if not fps > 0:
                raise ValueError("Target fps must be greater than 0.")
        elif mode == "every":
            try:
                every = int(self.var_every.get())
            except ValueError:
                raise ValueError("Every Nth frame must be a whole number.") from None
            if every < 1:
                raise ValueError("Every Nth frame must be at least 1.")
        try:
            decimals = int(self.var_decimals.get())
        except ValueError:
            raise ValueError("Name decimals must be a whole number.") from None
        if not 0 <= decimals <= MAX_DECIMALS:
            raise ValueError(f"Name decimals must be between 0 and {MAX_DECIMALS}.")
        return dict(video=video, out_dir=Path(out), fps=fps, every=every,
                    rotate=int(self.var_rotate.get()), fmt=self.var_format.get(),
                    decimals=decimals, autorotate=bool(self.var_autorotate.get()))

    def start(self, overwrite: bool = False, allow_uncertain: bool = False) -> None:
        if self._worker is not None:
            return
        try:
            opts = self._options()
        except ValueError as e:
            self.ask.showerror("Check the form", str(e))
            return
        self.last_result = None
        self.last_error = None
        self._cancel = threading.Event()
        self.btn_run.configure(state="disabled")
        self.btn_cancel.configure(state="normal")
        self.progress.configure(value=0)
        self.var_status.set("Extracting…")
        cancel = self._cancel

        def work() -> None:
            try:
                res = split(**opts, overwrite=overwrite, allow_uncertain=allow_uncertain,
                            cancel=cancel,
                            progress=lambda d, t: self._events.put(("progress", d, t)))
                self._events.put(("done", res))
            except BaseException as e:  # reported on the Tk thread
                self._events.put(("error", e, overwrite, allow_uncertain))

        self._worker = threading.Thread(target=work, daemon=True)
        self._worker.start()

    def cancel(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
            self.var_status.set("Cancelling…")

    @property
    def busy(self) -> bool:
        return self._worker is not None

    def _poll(self) -> None:
        if not self.root.winfo_exists():
            return
        try:
            while True:
                ev = self._events.get_nowait()
                kind = ev[0]
                if kind == "progress":
                    _k, done, total = ev
                    if total:
                        self.progress.configure(value=min(100, done * 100 / total))
                    self.var_status.set(f"{done}{'/' + str(total) if total else ''} frames")
                elif kind == "done":
                    self._finish()
                    res = ev[1]
                    self.last_result = res
                    self.progress.configure(value=100)
                    self.var_status.set(
                        f"Done: {len(res.frames)} frames ({res.frames[0].path.name} … "
                        f"{res.frames[-1].path.name}) in {res.out_dir}")
                    if res.warnings:
                        self.ask.showwarning("Check the result", "\n\n".join(res.warnings))
                elif kind == "error":
                    self._finish()
                    _k, err, overwrite, allow_uncertain = ev
                    self.last_error = err
                    if isinstance(err, OutputConflict):
                        self.var_status.set("Output folder has frames from an earlier run.")
                        if self.ask.askyesno(
                                "Replace earlier frames?",
                                f"{err}\n\nReplace the {len(err.existing)} earlier file(s)? "
                                "Other files in the folder are not touched."):
                            self.start(overwrite=True, allow_uncertain=allow_uncertain)
                    elif isinstance(err, UncertainTiming):
                        self.var_status.set("Not split: some frame times cannot be trusted.")
                        if self.ask.askyesno(
                                "Frame times cannot be trusted",
                                "\n\n".join(err.reasons) + "\n\nNothing was written. "
                                "Split anyway? The file names may not be the true times."):
                            self.start(overwrite=overwrite, allow_uncertain=True)
                    elif isinstance(err, Cancelled):
                        self.var_status.set("Cancelled. Nothing was written.")
                    else:
                        self.var_status.set("Failed.")
                        self.ask.showerror("Extraction failed", str(err))
                elif kind == "preview":
                    _k, gen, data = ev
                    if gen == self._preview_gen:
                        self._show_preview(data)
        except queue.Empty:
            pass
        self.root.after(50, self._poll)

    def _finish(self) -> None:
        if self._worker is not None:
            self._worker.join(timeout=5)
        self._worker = None
        self._cancel = None
        self.btn_run.configure(state="normal")
        self.btn_cancel.configure(state="disabled")

    # ---------------------------------------------------------------- preview
    def refresh_preview(self) -> None:
        video = Path(self.var_video.get().strip())
        if not self.var_video.get().strip() or not video.is_file():
            return
        self._preview_gen += 1
        gen = self._preview_gen
        rotate = int(self.var_rotate.get())
        auto = bool(self.var_autorotate.get())

        def work() -> None:
            try:
                data = preview(video, rotate=rotate, autorotate=auto)
            except VsplitError as e:
                data = e
            self._events.put(("preview", gen, data))

        threading.Thread(target=work, daemon=True).start()

    def _show_preview(self, data) -> None:
        self.canvas.delete("all")
        cw, ch = int(self.canvas["width"]), int(self.canvas["height"])
        if isinstance(data, Exception):
            self.canvas.create_text(cw // 2, ch // 2, text=str(data), fill="#ccc", width=cw - 20)
            return
        img = tk.PhotoImage(data=base64.b64encode(data).decode("ascii"))
        sub = max(1, -(-img.width() // cw), -(-img.height() // ch))
        if sub > 1:
            img = img.subsample(sub, sub)
        self._preview_img = img
        self.preview_size = (img.width() * sub, img.height() * sub)
        self.canvas.create_image(cw // 2, ch // 2, image=img)


def main() -> int:
    root = tk.Tk()
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
