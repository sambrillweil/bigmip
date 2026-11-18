"""bigmip app: one window for everything -- pick an image, fill in its histology notes, make the MIP, make the
metadata report, rename files; and the Batch tab: MIPs or reports of many images in one go. The metadata report (with
the notes) is remade in the image's output folder after every action: notes saved, MIP or zoom made, renamed.

  py -m bigmip.gui [IMAGE]          (or double-click start_bigmip.bat / start_bigmip.command)

The MIP and the metadata report are made by running the same command-line tools (`py -m bigmip ...`) in the
background; the exact command is shown in the window, so anything done here can be repeated from a terminal.
"""
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk

from .notes import OUTSIDE, changes_path, check, completeness, find_notes, load, notes_path_for, track
from .batch import expand_inputs, mip_files
from .metadata import report_path
from .notes_gui import (GREEN, GRAY, ORANGE, RED, NotesForm, ScrollFrame, _dpi_aware, apply_style, open_path,
                        report_in_background)
from .output import default_outdir


def kill_tree(proc):
    """End a run and everything it started (its parallel workers too, which proc.terminate() would leave behind)."""
    if proc is None or proc.poll() is not None:
        return
    if sys.platform.startswith("win"):
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, creationflags=0x08000000)
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)          # the run is started in its own process group
        except OSError:
            proc.terminate()

SETTINGS = os.path.join(os.path.expanduser("~"), ".bigmip_settings.json")


def load_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_settings(d):
    try:
        with open(SETTINGS, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    except OSError:
        pass


def find_fiji():
    home = os.path.expanduser("~")
    cands = [r"C:\Fiji.app\ImageJ-win64.exe", os.path.join(home, "Fiji.app", "ImageJ-win64.exe"),
             os.path.join(home, "Documents", "Fiji.app", "ImageJ-win64.exe"),
             os.path.join(home, "Desktop", "Fiji.app", "ImageJ-win64.exe"),
             os.path.join(home, "Downloads", "Fiji.app", "ImageJ-win64.exe"),
             "/Applications/Fiji.app", os.path.join(home, "Applications", "Fiji.app")]
    return next((c for c in cands if os.path.exists(c)), "")


def python_exe():
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):                # pythonw has no console output; use python.exe
        alt = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.exists(alt):
            return alt
    return exe


def hexcolor(rgb):
    return "#%02x%02x%02x" % tuple(int(round(255 * max(0, min(1, v)))) for v in rgb)


class App:
    def __init__(self, root, image=None):
        self.root = root
        self.settings = load_settings()
        self.meta = None
        self.proc = None
        self.q = queue.Queue()
        self.notes_form = None
        self.outputs = []
        self.image = None
        root.title("bigmip")
        root.geometry("1120x900")
        root.minsize(900, 680)
        apply_style(root)
        self._build()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(100, self._poll)
        if image:
            self.set_image(image)

    def close(self):
        """Closing the window ends a running MIP (and its workers) and offers to save unsaved notes."""
        if self.proc and not messagebox.askyesno("bigmip", f"'{self.what}' is still running. Stop it and close?",
                                                 icon="warning", parent=self.root):
            return
        if not self._notes_saved_or_dropped():
            return
        kill_tree(self.proc)
        self.root.destroy()

    def _notes_saved_or_dropped(self):
        """Unsaved notes: save them, drop them, or cancel (returns False)."""
        if not (self.notes_form and self.notes_form.dirty):
            return True
        ans = messagebox.askyesnocancel("bigmip", "Save the changes to the histology notes?", parent=self.root)
        return ans is not None and (not ans or self.notes_form.save())

    # ================================================================== layout
    def _build(self):
        r = self.root
        head = ttk.Frame(r, padding=(16, 12, 16, 4))
        head.pack(fill="x")
        ttk.Label(head, text="bigmip", style="Head.TLabel").pack(side="left")
        ttk.Label(head, text="   max projections of large stacks, with histology notes and metadata",
                  style="Sub.TLabel").pack(side="left", pady=(6, 0))

        pick = ttk.Frame(r, padding=(16, 4))
        pick.pack(fill="x")
        ttk.Label(pick, text="Image", font=("Segoe UI", 10, "bold")).pack(side="left")
        self.image_var = tk.StringVar()
        e = ttk.Entry(pick, textvariable=self.image_var)
        e.pack(side="left", fill="x", expand=True, padx=8)
        e.bind("<Return>", lambda ev: self.set_image(self.image_var.get()))
        ttk.Button(pick, text="Choose...", command=self.choose_image).pack(side="left")
        ttk.Button(pick, text="Open folder", command=lambda: self.image and open_path(os.path.dirname(self.image))
                   ).pack(side="left", padx=(6, 0))

        self.info = ttk.Label(r, text="Choose an .ims or .tif file to start.", style="Sub.TLabel",
                              padding=(16, 2), justify="left")
        self.info.pack(fill="x")
        self.badge = ttk.Label(r, text="", padding=(16, 0, 16, 4), font=("Segoe UI", 10, "bold"))
        self.badge.pack(fill="x")

        pw = ttk.PanedWindow(r, orient="vertical")
        pw.pack(fill="both", expand=True, padx=12, pady=(2, 0))
        self.nb = ttk.Notebook(pw)
        pw.add(self.nb, weight=4)
        self.tab_notes = ttk.Frame(self.nb, padding=4)
        self.tab_mip = ttk.Frame(self.nb)
        self.tab_zoom = ttk.Frame(self.nb, padding=(8, 6))
        self.tab_meta = ttk.Frame(self.nb, padding=8)
        self.tab_rename = ttk.Frame(self.nb, padding=8)
        self.tab_batch = ttk.Frame(self.nb, padding=8)
        self.nb.add(self.tab_notes, text="1  Histology notes")
        self.nb.add(self.tab_mip, text="2  Make MIP")
        self.nb.add(self.tab_zoom, text="3  Zoom")
        self.nb.add(self.tab_meta, text="4  Metadata report")
        self.nb.add(self.tab_rename, text="5  Rename")
        self.nb.add(self.tab_batch, text="6  Batch")
        ttk.Label(self.tab_notes, text="Choose an image first.", style="Sub.TLabel").pack(pady=40)
        self._build_mip()
        self._build_zoom()
        self._build_meta()
        self._build_rename()
        self._build_batch()
        self.nb.bind("<<NotebookTabChanged>>", lambda e: self._zoom_tab_shown())

        logf = ttk.Frame(pw)
        pw.add(logf, weight=1)
        bar = ttk.Frame(logf)
        bar.pack(fill="x", pady=(4, 2))
        self.prog = ttk.Progressbar(bar, maximum=1000, length=300)
        self.prog.pack(side="left")
        self.prog_label = ttk.Label(bar, text="", style="Sub.TLabel")
        self.prog_label.pack(side="left", padx=10)
        self.log = tk.Text(logf, height=6, wrap="none", font=("Consolas", 9), relief="solid", borderwidth=1,
                           background="#fafafa")
        sb = ttk.Scrollbar(logf, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(fill="both", expand=True)
        self.log.configure(state="disabled")

    # ---------------------------------------------------------------- MIP tab
    def _build_mip(self):
        go = ttk.Frame(self.tab_mip, padding=(14, 8))
        go.pack(side="bottom", fill="x")                 # buttons stay visible; the options above scroll
        sf = ScrollFrame(self.tab_mip)
        sf.pack(fill="both", expand=True)
        f = sf.inner
        box = ttk.LabelFrame(f, text="What to project", padding=10, style="Section.TLabelframe")
        box.pack(fill="x", pady=(0, 10))
        row = ttk.Frame(box)
        row.pack(fill="x")
        ttk.Label(row, text="Resolution").pack(side="left")
        self.level_var = tk.StringVar()
        self.level_box = ttk.Combobox(row, textvariable=self.level_var, state="readonly", width=34)
        self.level_box.pack(side="left", padx=(8, 20))
        ttk.Label(row, text="Planes").pack(side="left")
        self.z0_var, self.z1_var = tk.StringVar(), tk.StringVar()
        self.z0 = ttk.Spinbox(row, from_=1, to=1, width=6, textvariable=self.z0_var)
        self.z0.pack(side="left", padx=(8, 4))
        ttk.Label(row, text="to").pack(side="left")
        self.z1 = ttk.Spinbox(row, from_=1, to=1, width=6, textvariable=self.z1_var)
        self.z1.pack(side="left", padx=(4, 4))
        self.zinfo = ttk.Label(row, text="", style="Hint.TLabel")
        self.zinfo.pack(side="left", padx=6)

        self.chan_box = ttk.LabelFrame(f, text="Channels: include, color, contrast", padding=10,
                                       style="Section.TLabelframe")
        self.chan_box.pack(fill="x", pady=(0, 10))
        self.chan_rows = []

        out = ttk.LabelFrame(f, text="Outputs", padding=10, style="Section.TLabelframe")
        out.pack(fill="x", pady=(0, 10))
        r1 = ttk.Frame(out)
        r1.pack(fill="x", pady=2)
        ttk.Label(r1, text="Sizes to write:").pack(side="left")
        self.full_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(r1, text="full size", variable=self.full_var, command=self.update_command).pack(side="left",
                                                                                                        padx=6)
        self.ds = {k: tk.BooleanVar(value=(k == 2)) for k in (2, 4, 8)}
        for k, v in self.ds.items():
            ttk.Checkbutton(r1, text=f"{k}x smaller", variable=v, command=self.update_command).pack(side="left",
                                                                                                    padx=6)
        ttk.Label(out, text="Smaller copies are made from the full-resolution projection (brightest pixel of each "
                            "block, so thin processes survive). Untick 'full size' to keep only them; the pictures are "
                            "then made from the largest copy. For a quick look, lower 'Resolution' above instead.",
                  style="Hint.TLabel", wraplength=900,
                  justify="left").pack(anchor="w", pady=(0, 4))
        r2 = ttk.Frame(out)
        r2.pack(fill="x", pady=2)
        self.rgb_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(r2, text="Color picture for slides (RGB TIFF + PNG)", variable=self.rgb_var,
                        command=self.update_command).pack(side="left")
        ttk.Label(r2, text="   scale bar (um, 0 = none)").pack(side="left")
        self.bar_var = tk.StringVar(value="0")
        ttk.Entry(r2, textvariable=self.bar_var, width=7).pack(side="left", padx=6)
        self.prev_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(r2, text="Small preview picture", variable=self.prev_var,
                        command=self.update_command).pack(side="left", padx=(18, 0))
        r5 = ttk.Frame(out)
        r5.pack(fill="x", pady=2)
        self.notes_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(r5, text="Include the histology notes", variable=self.notes_var,
                        command=self.update_command).pack(side="left")
        ttk.Label(r5, text="channel names in Fiji, the notes inside the TIFF (Image > Show Info) and a copy of the "
                           "notes file", style="Hint.TLabel").pack(side="left", padx=8)
        r3 = ttk.Frame(out)
        r3.pack(fill="x", pady=2)
        ttk.Label(r3, text="Save to").pack(side="left")
        self.out_var = tk.StringVar()
        ttk.Entry(r3, textvariable=self.out_var).pack(side="left", fill="x", expand=True, padx=8)
        ttk.Button(r3, text="Choose...", command=self.choose_outdir).pack(side="left")
        r4 = ttk.Frame(out)
        r4.pack(fill="x", pady=2)
        ttk.Label(r4, text="Parallel workers (.ims)").pack(side="left")
        self.workers_var = tk.StringVar(value=str(max(1, min(8, (os.cpu_count() or 2) - 2))))
        ttk.Spinbox(r4, from_=1, to=max(1, os.cpu_count() or 1), width=5, textvariable=self.workers_var
                    ).pack(side="left", padx=8)
        ttk.Label(r4, text="lower this if the computer runs out of memory", style="Hint.TLabel").pack(side="left")

        cmdbox = ttk.LabelFrame(f, text="The same, as a command (to run in a terminal)", padding=8,
                                style="Section.TLabelframe")
        cmdbox.pack(fill="x", pady=(0, 10))
        self.cmd_text = tk.Text(cmdbox, height=3, wrap="word", font=("Consolas", 9), relief="flat",
                                background="#f3f3f3")
        self.cmd_text.pack(fill="x")
        ttk.Button(cmdbox, text="Copy", command=self.copy_command).pack(anchor="e", pady=(4, 0))

        self.go_btn = ttk.Button(go, text="Make MIP", style="Big.TButton", command=self.make_mip)
        self.go_btn.pack(side="left")
        self.stop_btn = ttk.Button(go, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=8)
        ttk.Button(go, text="Open output folder", command=self.open_outdir).pack(side="left", padx=8)
        self.fiji_btn = ttk.Button(go, text="Open MIP in Fiji", command=self.open_in_fiji, state="disabled")
        self.fiji_btn.pack(side="left", padx=8)
        fj = ttk.LabelFrame(f, text="Fiji (for the 'Open MIP in Fiji' button)", padding=8,
                            style="Section.TLabelframe")
        fj.pack(fill="x", pady=(4, 0))
        self.fiji_var = tk.StringVar(value=self.settings.get("fiji") or find_fiji())
        ttk.Entry(fj, textvariable=self.fiji_var, width=60).pack(side="left", padx=8)
        ttk.Button(fj, text="Choose Fiji...", command=self.choose_fiji).pack(side="left")
        for v in (self.level_var, self.z0_var, self.z1_var, self.bar_var, self.out_var, self.workers_var):
            v.trace_add("write", lambda *a: self.update_command())

    def _build_channel_rows(self):
        for w in self.chan_box.winfo_children():
            w.destroy()
        self.chan_rows = []
        m = self.meta
        hdr = ttk.Frame(self.chan_box)
        hdr.pack(fill="x")
        for text, w in (("use", 4), ("channel", 30), ("color", 8), ("contrast", 12), ("low", 7), ("high", 7),
                        ("gamma (for pictures)", 20)):
            ttk.Label(hdr, text=text, style="Hint.TLabel", width=w).pack(side="left", padx=3)
        for c, name in enumerate(m["names"]):
            row = ttk.Frame(self.chan_box)
            row.pack(fill="x", pady=2)
            d = {"use": tk.BooleanVar(value=True), "color": hexcolor(m["colors"][c] or (1, 1, 1)),
                 "file_color": hexcolor(m["colors"][c] or (1, 1, 1)), "mode": tk.StringVar(),
                 "lo": tk.StringVar(), "hi": tk.StringVar(), "gamma": tk.StringVar(value="1")}
            ttk.Checkbutton(row, variable=d["use"], command=self.update_command, width=2).pack(side="left", padx=3)
            ttk.Label(row, text=name, width=30).pack(side="left", padx=3)
            btn = tk.Button(row, width=6, relief="solid", borderwidth=1, background=d["color"],
                            activebackground=d["color"])
            btn.configure(command=lambda d=d, b=btn: self.pick_color(d, b))
            btn.pack(side="left", padx=(3, 10))
            stored = m["ranges"][c]
            modes = (["from file"] if stored else []) + ["auto", "custom"]
            d["mode"].set(modes[0])
            cb = ttk.Combobox(row, textvariable=d["mode"], values=modes, state="readonly", width=10)
            cb.pack(side="left", padx=3)
            if stored:
                d["lo"].set(f"{stored[0]:g}"); d["hi"].set(f"{stored[1]:g}")
            for k in ("lo", "hi"):
                ttk.Entry(row, textvariable=d[k], width=8).pack(side="left", padx=3)
            ttk.Entry(row, textvariable=d["gamma"], width=6).pack(side="left", padx=(3, 16))
            for k in ("mode", "lo", "hi", "gamma"):
                d[k].trace_add("write", lambda *a: self.update_command())
            self.chan_rows.append(d)

    def pick_color(self, d, btn):
        res = colorchooser.askcolor(color=d["color"], parent=self.root, title="Channel color")
        if res and res[1]:
            d["color"] = res[1]
            btn.configure(background=res[1], activebackground=res[1])
            self.update_command()

    # ---------------------------------------------------------------- zoom tab
    def _build_zoom(self):
        """Pick regions on an overview of the image (click = a box of the chosen size, drag = any box); each becomes
        a full-resolution MIP of just that region (NAME_zoom_LABEL.tif + a PNG with a scale bar)."""
        f = self.tab_zoom
        self.zoom_boxes, self.zoom_prev, self.zoom_ov, self.zoom_img, self._zoom_drag = [], [], None, None, None
        top = ttk.Frame(f)
        top.pack(fill="x")
        self.zoom_unit = ttk.Label(top, text="Box size (um)")
        self.zoom_unit.pack(side="left")
        self.zoom_size = tk.StringVar(value="250")
        ttk.Spinbox(top, from_=10, to=20000, increment=50, width=7, textvariable=self.zoom_size).pack(side="left",
                                                                                                      padx=6)
        ttk.Label(top, text="Label").pack(side="left", padx=(14, 0))
        self.zoom_label = tk.StringVar(value="peripheral")
        ttk.Combobox(top, textvariable=self.zoom_label, values=["peripheral", "ONH", "nerve", "example"], width=12
                     ).pack(side="left", padx=6)
        ttk.Button(top, text="Remove last", command=self.zoom_remove_last).pack(side="left", padx=(14, 4))
        ttk.Button(top, text="Clear", command=self.zoom_clear).pack(side="left", padx=4)
        ttk.Button(top, text="Refresh overview", command=lambda: self._zoom_load(force=True)).pack(side="left",
                                                                                                   padx=4)
        ttk.Label(f, text="Click to place a box of this size, or drag to draw one; right-click a box to remove it. "
                          "Mark the optic nerve head with a box labelled ONH: every other box then shows (and its "
                          "files are named with) its distance from it, along the tissue. Zoomed MIPs are always full "
                          "resolution and use the channels, colors, contrast and planes set in the Make MIP tab. "
                          "Grey boxes = made before.", style="Hint.TLabel", wraplength=1000,
                  justify="left").pack(anchor="w", pady=(4, 4))
        go = ttk.Frame(f)
        go.pack(side="bottom", fill="x", pady=(6, 0))
        self.zoom_btn = ttk.Button(go, text="Make zoomed MIPs", style="Big.TButton", command=self.make_zoom)
        self.zoom_btn.pack(side="left")
        ttk.Button(go, text="Open output folder", command=self.open_outdir).pack(side="left", padx=8)
        body = ttk.Frame(f)
        body.pack(fill="both", expand=True)
        self.zoom_tree = ttk.Treeview(body, columns=("label", "x", "y", "w", "h", "onh"), show="headings", height=8)
        for c, t, w in (("label", "label", 90), ("x", "x", 60), ("y", "y", 60), ("w", "width", 55),
                        ("h", "height", 55), ("onh", "from ONH", 110)):
            self.zoom_tree.heading(c, text=t)
            self.zoom_tree.column(c, width=w, anchor="w" if c == "label" else "e")
        self.zoom_tree.pack(side="right", fill="y", padx=(8, 0))
        self.zoom_canvas = tk.Canvas(body, background="#111111", highlightthickness=0, cursor="crosshair")
        self.zoom_canvas.pack(side="left", fill="both", expand=True)
        cv = self.zoom_canvas
        cv.bind("<Configure>", lambda e: self._zoom_draw())
        cv.bind("<ButtonPress-1>", self._zoom_press)
        cv.bind("<B1-Motion>", self._zoom_motion)
        cv.bind("<ButtonRelease-1>", self._zoom_release)
        cv.bind("<Button-3>", self._zoom_right_click)

    def _zoom_scale(self):
        """(um per full-resolution pixel x, y), or (1, 1) when the file stores no pixel size (boxes are in pixels)."""
        px = self.meta["pixel_um"] if self.meta else (None, None)
        return (px[0] or 1.0), (px[1] or px[0] or 1.0)

    def _zoom_reset(self):
        """New image: no boxes, no overview yet; previous regions are read back from NAME_zoom_boxes.json."""
        self.zoom_boxes, self.zoom_ov, self.zoom_img, self._zoom_dist = [], None, None, None
        self.zoom_unit.configure(text="Box size (um)" if self.meta["pixel_um"][0] else "Box size (px)")
        self._zoom_read_prev()
        self._zoom_list()
        self._zoom_draw()
        if self.nb.select() == str(self.tab_zoom):
            self._zoom_load()

    def _zoom_read_prev(self):
        import json
        stem = os.path.splitext(os.path.basename(self.image))[0]
        outdir = self.out_var.get() or default_outdir(self.image)
        try:
            with open(os.path.join(outdir, f"{stem}_zoom_boxes.json"), encoding="utf-8") as fh:
                self.zoom_prev = [dict(x=r["x_um"], y=r["y_um"], w=r["w_um"], h=r["h_um"], label=r["label"])
                                  for r in json.load(fh)]
        except (OSError, ValueError, KeyError, TypeError):
            self.zoom_prev = []

    def _zoom_tab_shown(self):
        if self.image and self.nb.select() == str(self.tab_zoom):
            self._zoom_load()

    def _zoom_load(self, force=False):
        """Make the overview in the background (seconds; a TIFF needs a MIP made first)."""
        if not self.image or (self.zoom_ov is not None and not force) or getattr(self, "_zoom_loading", False):
            return
        self._zoom_loading, image, result = True, self.image, {}
        self.zoom_canvas.delete("all")
        self.zoom_canvas.create_text(20, 20, anchor="nw", fill="#cccccc", text="Making the overview...")

        def work():
            from .readers import overview
            try:
                result["ov"] = overview(image)
            except Exception as e:                      # shown in the canvas, never crashes the app
                result["err"] = str(e)

        def done():
            if "ov" not in result and "err" not in result:
                self.root.after(150, done)
                return
            self._zoom_loading = False
            if image != self.image:                     # another image was opened meanwhile
                return self._zoom_load()
            if result.get("ov") is None:
                self.zoom_canvas.delete("all")
                self.zoom_canvas.create_text(20, 20, anchor="nw", fill="#cccccc", width=600, text=(
                    result.get("err") or "No overview yet: a TIFF has no small version inside it. Make the MIP "
                                         "first (tab 2), then come back here."))
                return
            self.zoom_small, self.zoom_f = result["ov"]
            self.zoom_ov = self._zoom_render(self.zoom_small)
            self._zoom_list()
            self._zoom_draw()
        threading.Thread(target=work, daemon=True).start()
        self.root.after(150, done)

    def _zoom_render(self, small):
        """The overview in the colors and contrast of the Make MIP tab (contrast 'auto' / no stored range: from it)."""
        from .output import auto_range, render_rgb
        colors, ranges = [], []
        for i, d in enumerate(self.chan_rows[:small.shape[0]]):
            colors.append(tuple(int(d["color"][k:k + 2], 16) / 255 for k in (1, 3, 5)) if d["use"].get() else (0, 0, 0))
            stored, mode = self.meta["ranges"][i], d["mode"].get()
            try:
                rng = (float(d["lo"].get()), float(d["hi"].get())) if mode == "custom" else \
                    (stored if mode == "from file" and stored else auto_range(small[i]))
            except ValueError:
                rng = auto_range(small[i])
            ranges.append(rng)
        return render_rgb(small, colors, ranges)

    def _zoom_geom(self):
        """(scale, x offset, y offset) of the overview drawn in the canvas."""
        oy, ox = self.zoom_ov.shape[:2]
        cw, ch = max(10, self.zoom_canvas.winfo_width()), max(10, self.zoom_canvas.winfo_height())
        s = min(cw / ox, ch / oy)
        return s, (cw - ox * s) / 2, (ch - oy * s) / 2

    def _zoom_to_canvas(self, b):
        s, dx, dy = self._zoom_geom()
        (ux, uy), (fy, fx) = self._zoom_scale(), self.zoom_f
        k = lambda v, u, f: v / u / f * s  # noqa: E731    um -> canvas pixels
        return (dx + k(b["x"], ux, fx), dy + k(b["y"], uy, fy), dx + k(b["x"] + b["w"], ux, fx),
                dy + k(b["y"] + b["h"], uy, fy))

    def _zoom_from_canvas(self, cx, cy):
        s, dx, dy = self._zoom_geom()
        (ux, uy), (fy, fx) = self._zoom_scale(), self.zoom_f
        return (cx - dx) / s * fx * ux, (cy - dy) / s * fy * uy

    def _zoom_draw(self):
        cv = self.zoom_canvas
        if self.zoom_ov is None:
            return
        from PIL import Image, ImageTk
        cv.delete("all")
        s, dx, dy = self._zoom_geom()
        oy, ox = self.zoom_ov.shape[:2]
        img = Image.fromarray(self.zoom_ov).resize((max(1, int(ox * s)), max(1, int(oy * s))), Image.BILINEAR)
        self.zoom_img = ImageTk.PhotoImage(img)
        cv.create_image(dx, dy, anchor="nw", image=self.zoom_img)
        for b, color, dash in [(b, "#9e9e9e", (3, 3)) for b in self.zoom_prev] + \
                              [(b, "#ffeb3b", None) for b in self.zoom_boxes]:
            x0, y0, x1, y1 = self._zoom_to_canvas(b)
            cv.create_rectangle(x0, y0, x1, y1, outline=color, width=2, dash=dash)
            cv.create_text(x0 + 3, y0 - 2, anchor="sw", text=b["label"], fill=color, font=("Segoe UI", 9, "bold"))

    def _zoom_onh_distance(self):
        """Distance-from-ONH function for the current ONH box (or one made before), or None."""
        from .zoom import OnhDistance, is_onh
        onh = next((b for b in self.zoom_boxes if is_onh(b["label"])), None) or             next((b for b in reversed(self.zoom_prev) if is_onh(b["label"])), None)
        if onh is None or self.zoom_ov is None:
            return None
        center = (onh["x"] + onh["w"] / 2, onh["y"] + onh["h"] / 2)
        if getattr(self, "_zoom_dist", None) is None or self._zoom_dist.onh != center:
            self._zoom_dist = OnhDistance(self.zoom_small, self.zoom_f, self._zoom_scale(), center)
        return self._zoom_dist

    def _zoom_list(self):
        from .zoom import is_onh
        dist = self._zoom_onh_distance()
        unit = "um" if self.meta and self.meta["pixel_um"][0] else "px"
        self.zoom_tree.delete(*self.zoom_tree.get_children())
        for b in self.zoom_boxes:
            far = ""
            if dist and not is_onh(b["label"]):
                straight, along = dist((b["x"] + b["w"] / 2, b["y"] + b["h"] / 2))
                far = f"{along:.0f} {unit}" if along is not None else f"{straight:.0f} {unit} (straight)"
            self.zoom_tree.insert("", "end", values=(b["label"], f"{b['x']:.0f}", f"{b['y']:.0f}", f"{b['w']:.0f}",
                                                     f"{b['h']:.0f}", far))

    def _zoom_press(self, e):
        if self.zoom_ov is not None:
            self._zoom_drag = (e.x, e.y)

    def _zoom_motion(self, e):
        if self._zoom_drag:
            self.zoom_canvas.delete("rubber")
            self.zoom_canvas.create_rectangle(*self._zoom_drag, e.x, e.y, outline="#ffeb3b", dash=(4, 2),
                                              tags="rubber")

    def _zoom_release(self, e):
        if not self._zoom_drag:
            return
        (x0, y0), self._zoom_drag = self._zoom_drag, None
        self.zoom_canvas.delete("rubber")
        label = self.zoom_label.get().strip() or "peripheral"
        if abs(e.x - x0) < 6 and abs(e.y - y0) < 6:            # a click: a box of the chosen size around it
            try:
                size = max(1.0, float(self.zoom_size.get()))
            except ValueError:
                size = 250.0
            cx, cy = self._zoom_from_canvas(e.x, e.y)
            box = dict(x=cx - size / 2, y=cy - size / 2, w=size, h=size, label=label)
        else:                                                   # a drag: that rectangle
            ax, ay = self._zoom_from_canvas(min(x0, e.x), min(y0, e.y))
            bx, by = self._zoom_from_canvas(max(x0, e.x), max(y0, e.y))
            box = dict(x=ax, y=ay, w=bx - ax, h=by - ay, label=label)
        ux, uy = self._zoom_scale()                             # keep it inside the image
        W, H = self.meta["shape"][2] * ux, self.meta["shape"][1] * uy
        box["x"], box["y"] = min(max(0.0, box["x"]), max(0.0, W - box["w"])), min(max(0.0, box["y"]),
                                                                                  max(0.0, H - box["h"]))
        box["w"], box["h"] = min(box["w"], W), min(box["h"], H)
        self.zoom_boxes.append(box)
        self._zoom_list()
        self._zoom_draw()

    def _zoom_right_click(self, e):
        for i in range(len(self.zoom_boxes) - 1, -1, -1):
            x0, y0, x1, y1 = self._zoom_to_canvas(self.zoom_boxes[i])
            if x0 <= e.x <= x1 and y0 <= e.y <= y1:
                del self.zoom_boxes[i]
                break
        self._zoom_list()
        self._zoom_draw()

    def zoom_remove_last(self):
        if self.zoom_boxes:
            self.zoom_boxes.pop()
        self._zoom_list()
        self._zoom_draw()

    def zoom_clear(self):
        self.zoom_boxes = []
        self._zoom_list()
        self._zoom_draw()

    def make_zoom(self):
        if not getattr(self, "image", None):
            messagebox.showinfo("bigmip", "Choose an image first.", parent=self.root)
            return
        if not self.zoom_boxes:
            messagebox.showinfo("bigmip", "Place at least one box on the overview first.", parent=self.root)
            return
        self.outputs = []
        self.run_tool(["-m", "bigmip"] + self.mip_args(zoom=self.zoom_boxes), "Making zoomed MIPs")

    # ---------------------------------------------------------------- metadata tab
    def _build_meta(self):
        top = ttk.Frame(self.tab_meta)
        top.pack(fill="x")
        self.meta_btn = ttk.Button(top, text="Update report now", style="Big.TButton", command=self.make_meta)
        self.meta_btn.pack(side="left")
        ttk.Button(top, text="Open report", command=lambda: self._open_meta("_metadata.md")).pack(side="left",
                                                                                                padx=8)
        ttk.Button(top, text="Open all settings (Excel)",
                   command=lambda: self._open_meta("_acquisition_settings.csv")).pack(side="left")
        ttk.Label(self.tab_meta, text="Image, channels, exposure, lasers, objective, camera, Z-scan (.ims; for a TIFF "
                                      "the basics) and the histology notes, as a readable report in the image's output "
                                      "folder. It is remade automatically whenever you save the notes, make a MIP or "
                                      "zoom, or rename.",
                  style="Sub.TLabel").pack(anchor="w", pady=(6, 4))
        self.meta_view = tk.Text(self.tab_meta, wrap="none", font=("Consolas", 9), relief="solid", borderwidth=1)
        self.meta_view.pack(fill="both", expand=True)

    def _open_meta(self, suffix):
        if not self.image:
            return
        p = report_path(self.image, suffix)
        if os.path.exists(p):
            open_path(p)
        elif suffix == "_acquisition_settings.csv" and os.path.exists(report_path(self.image)):
            messagebox.showinfo("bigmip", "A TIFF stores no acquisition settings; they are in the original .ims file.",
                                parent=self.root)
        else:
            messagebox.showinfo("bigmip", "No report yet: it is made when you save the notes, make a MIP or zoom, or "
                                          "press Update report now.", parent=self.root)

    # ---------------------------------------------------------------- rename tab
    def _build_rename(self):
        f = self.tab_rename
        ttk.Label(f, text="Rename the image and every file made from it (notes, MIPs, reports). The image data "
                          "itself is not changed.", style="Sub.TLabel").pack(anchor="w")
        g = ttk.Frame(f, padding=(0, 8))
        g.pack(fill="x")
        self.rn_mode = tk.StringVar(value="new")
        ttk.Radiobutton(g, text="New name", variable=self.rn_mode, value="new").grid(row=0, column=0, sticky="w")
        self.rn_new = tk.StringVar()
        ttk.Entry(g, textvariable=self.rn_new, width=70).grid(row=0, column=1, columnspan=3, sticky="ew", padx=8)
        ttk.Radiobutton(g, text="Replace", variable=self.rn_mode, value="replace").grid(row=1, column=0,
                                                                                        sticky="w", pady=4)
        self.rn_a, self.rn_b = tk.StringVar(), tk.StringVar()
        ttk.Entry(g, textvariable=self.rn_a, width=18).grid(row=1, column=1, sticky="w", padx=8)
        ttk.Label(g, text="with").grid(row=1, column=2, sticky="w")
        ttk.Entry(g, textvariable=self.rn_b, width=18).grid(row=1, column=3, sticky="w", padx=8)
        b = ttk.Frame(f)
        b.pack(fill="x", pady=4)
        ttk.Button(b, text="Preview", command=self.rename_preview).pack(side="left")
        ttk.Button(b, text="Rename", style="Big.TButton", command=self.rename_do).pack(side="left", padx=8)
        ttk.Button(b, text="Undo last rename", command=self.rename_undo).pack(side="left", padx=8)
        self.rn_tree = ttk.Treeview(f, columns=("old", "new"), show="headings", height=12)
        self.rn_tree.heading("old", text="current file (in the image's folder)")
        self.rn_tree.heading("new", text="new name")
        self.rn_tree.column("old", width=520)
        self.rn_tree.column("new", width=420)
        self.rn_tree.pack(fill="both", expand=True, pady=6)

    # ---------------------------------------------------------------- batch tab
    def _build_batch(self):
        """MIPs (or metadata reports) of many images in one go: one image after the other (each MIP already reads in
        parallel), each with its own channels, colors, contrast and notes, into its own output folder."""
        f = self.tab_batch
        self.batch_items, self.batch_pos, self.batch_log = {}, None, None     # normcase(path) -> tree item
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Button(top, text="Add folder...", command=self.batch_add_folder).pack(side="left")
        self.b_recursive = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="with its subfolders", variable=self.b_recursive).pack(side="left", padx=(6, 16))
        ttk.Button(top, text="Add images...", command=self.batch_add_files).pack(side="left")
        ttk.Button(top, text="Remove selected", command=self.batch_remove).pack(side="left", padx=(16, 4))
        ttk.Button(top, text="Clear", command=self.batch_clear).pack(side="left", padx=4)
        self.b_count = ttk.Label(top, text="", style="Hint.TLabel")
        self.b_count.pack(side="right")

        go = ttk.Frame(f)
        go.pack(side="bottom", fill="x", pady=(6, 0))
        self.batch_btn = ttk.Button(go, text="Make MIPs", style="Big.TButton", command=self.batch_start)
        self.batch_btn.pack(side="left")
        self.batch_stop_btn = ttk.Button(go, text="Stop", command=self.stop, state="disabled")
        self.batch_stop_btn.pack(side="left", padx=8)
        self.batch_meta_btn = ttk.Button(go, text="Metadata reports only", command=self.batch_reports)
        self.batch_meta_btn.pack(side="left", padx=8)
        ttk.Button(go, text="Open batch log", command=self.batch_open_log).pack(side="left", padx=8)

        lut = ttk.LabelFrame(f, text="Colors and contrast (LUTs)", padding=8, style="Section.TLabelframe")
        lut.pack(side="bottom", fill="x", pady=(6, 0))
        self.b_lut = tk.StringVar(value="own")
        r = ttk.Frame(lut)
        r.pack(fill="x")
        ttk.Radiobutton(r, text="Each image's own: colors and contrast as stored in the file (red channels red, far red "
                                "magenta)", variable=self.b_lut, value="own", command=self._batch_lut_mode
                        ).pack(side="left")
        r = ttk.Frame(lut)
        r.pack(fill="x", pady=(2, 0))
        ttk.Radiobutton(r, text="The same for every image, per channel:", variable=self.b_lut, value="same",
                        command=self._batch_lut_mode).pack(side="left")
        ttk.Button(r, text="Copy from the open image", command=self.batch_lut_from_open).pack(side="left", padx=(8, 4))
        ttk.Button(r, text="Take from the first image in the list", command=self.batch_lut_from_first
                   ).pack(side="left", padx=4)
        self.b_chan_box = ttk.Frame(lut)
        self.b_chan_box.pack(fill="x", pady=(4, 0))
        self.b_chans = []
        ttk.Label(lut, text="Matched in every image by the start of the channel name (e.g. 405, 638). Contrast 'fixed' "
                            "= the same range in every image (pictures compare); 'auto' = each image's own; 'from file' "
                            "= what the microscope software saved. The TIFFs keep the raw values; gamma changes only "
                            "the pictures.",
                  style="Hint.TLabel", wraplength=1000, justify="left").pack(anchor="w", pady=(4, 0))

        opts = ttk.LabelFrame(f, text="For every image", padding=8, style="Section.TLabelframe")
        opts.pack(side="bottom", fill="x", pady=(6, 0))
        r1 = ttk.Frame(opts)
        r1.pack(fill="x", pady=2)
        ttk.Label(r1, text="Sizes to write:").pack(side="left")
        self.b_full = tk.BooleanVar(value=True)
        ttk.Checkbutton(r1, text="full size", variable=self.b_full).pack(side="left", padx=6)
        self.b_ds = {k: tk.BooleanVar(value=(k == 2)) for k in (2, 4, 8)}
        for k, v in self.b_ds.items():
            ttk.Checkbutton(r1, text=f"{k}x smaller", variable=v).pack(side="left", padx=6)
        self.b_prev = tk.BooleanVar(value=True)
        ttk.Checkbutton(r1, text="small preview picture", variable=self.b_prev).pack(side="left", padx=(18, 0))
        r2 = ttk.Frame(opts)
        r2.pack(fill="x", pady=2)
        self.b_rgb = tk.BooleanVar(value=False)
        ttk.Checkbutton(r2, text="Color picture for slides (RGB TIFF + PNG)", variable=self.b_rgb).pack(side="left")
        ttk.Label(r2, text="   scale bar (um, 0 = none)").pack(side="left")
        self.b_bar = tk.StringVar(value="0")
        ttk.Entry(r2, textvariable=self.b_bar, width=7).pack(side="left", padx=6)
        self.b_notes = tk.BooleanVar(value=True)
        ttk.Checkbutton(r2, text="Include the histology notes", variable=self.b_notes).pack(side="left",
                                                                                            padx=(18, 0))
        r3 = ttk.Frame(opts)
        r3.pack(fill="x", pady=2)
        self.b_skip = tk.BooleanVar(value=True)
        ttk.Checkbutton(r3, text="Skip images that already have a MIP", variable=self.b_skip).pack(side="left")
        ttk.Label(r3, text="   parallel workers (.ims)").pack(side="left")
        self.b_workers = tk.StringVar(value=str(max(1, min(8, (os.cpu_count() or 2) - 2))))
        ttk.Spinbox(r3, from_=1, to=max(1, os.cpu_count() or 1), width=5, textvariable=self.b_workers
                    ).pack(side="left", padx=6)
        ttk.Label(opts, text="All planes and channels at full resolution, with each image's notes, into its own output "
                             "folder (report remade). One image after the other; a failed one is listed and the rest go "
                             "on. The other tabs stay usable meanwhile.",
                  style="Hint.TLabel", wraplength=1000, justify="left").pack(anchor="w", pady=(4, 0))

        cols = (("file", "image", 330), ("folder", "folder", 300), ("size", "GB", 60), ("notes", "notes", 80),
                ("mip", "MIP", 60), ("status", "status", 170))
        holder = ttk.Frame(f)
        holder.pack(fill="both", expand=True, pady=(6, 0))
        self.b_tree = ttk.Treeview(holder, columns=[c[0] for c in cols], show="headings", selectmode="extended")
        for key, title, w in cols:
            self.b_tree.heading(key, text=title)
            self.b_tree.column(key, width=w, anchor="w" if key in ("file", "folder", "status") else "center")
        sb = ttk.Scrollbar(holder, orient="vertical", command=self.b_tree.yview)
        self.b_tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.b_tree.pack(fill="both", expand=True)
        self.b_tree.tag_configure("failed", foreground=RED)
        self.b_tree.tag_configure("done", foreground=GREEN)
        self.b_tree.tag_configure("skipped", foreground=GRAY)
        self.b_tree.bind("<Double-1>", lambda e: self.b_tree.focus() and self.set_image(self.b_tree.focus()))
        self._batch_count()

    # LUTs for the batch: one row per channel, matched in every image by the start of the channel name
    @staticmethod
    def channel_key(name):
        """'405_DAPI_CF40_Zyla' -> '405' (the laser line); a name without one is used whole."""
        import re
        m = re.match(r"\d+", name.strip())
        return m.group(0) if m else name.strip()

    def _batch_lut_rows(self, rows):
        for w in self.b_chan_box.winfo_children():
            w.destroy()
        self.b_chans = []
        if not rows:
            return
        keys = [self.channel_key(r["name"]) for r in rows]
        hdr = ttk.Frame(self.b_chan_box)
        hdr.pack(fill="x")
        for text, w in (("channel (name starts with)", 34), ("color", 8), ("contrast", 12), ("low", 7), ("high", 7),
                        ("gamma", 8)):
            ttk.Label(hdr, text=text, style="Hint.TLabel", width=w).pack(side="left", padx=3)
        for r, key in zip(rows, keys):
            if keys.count(key) > 1:              # two channels on one laser line: match each by its whole name
                key = r["name"]
            d = {"key": key, "color": r["color"], "mode": tk.StringVar(value=r["mode"]), "lo": tk.StringVar(value=r["lo"]),
                 "hi": tk.StringVar(value=r["hi"]), "gamma": tk.StringVar(value=r["gamma"])}
            row = ttk.Frame(self.b_chan_box)
            row.pack(fill="x", pady=1)
            ttk.Label(row, text=f"{key}" + (f"   ({r['name']})" if r["name"] != key else ""), width=34
                      ).pack(side="left", padx=3)
            btn = tk.Button(row, width=6, relief="solid", borderwidth=1, background=d["color"],
                            activebackground=d["color"])
            btn.configure(command=lambda d=d, b=btn: self.pick_color(d, b))
            btn.pack(side="left", padx=(3, 10))
            ttk.Combobox(row, textvariable=d["mode"], values=["from file", "auto", "fixed"], state="readonly",
                         width=10).pack(side="left", padx=3)
            for k in ("lo", "hi"):
                ttk.Entry(row, textvariable=d[k], width=8).pack(side="left", padx=3)
            ttk.Entry(row, textvariable=d["gamma"], width=6).pack(side="left", padx=3)
            self.b_chans.append(d)

    def batch_lut_from_open(self):
        """The Make MIP tab's colors, contrast and gamma of the open image, for every image of the batch."""
        if not (getattr(self, "image", None) and self.meta and self.chan_rows):
            messagebox.showinfo("bigmip", "Open an image first (its settings in the Make MIP tab are copied).",
                                parent=self.root)
            return
        rows = []
        for i, d in enumerate(self.chan_rows):
            mode = d["mode"].get()
            rows.append(dict(name=self.meta["names"][i], color=d["color"], mode="fixed" if mode == "custom" else mode,
                             lo=d["lo"].get(), hi=d["hi"].get(), gamma=d["gamma"].get().strip() or "1"))
        self.b_lut.set("same")
        self._batch_lut_rows(rows)

    def batch_lut_from_first(self):
        """The colors and contrast stored in the first image of the list, as a starting point."""
        paths = list(self.batch_items.values())
        if not paths:
            messagebox.showinfo("bigmip", "Add images first.", parent=self.root)
            return
        from .readers import open_stack
        try:
            st = open_stack(paths[0])
            m = st.meta
            st.close()
        except Exception as e:                   # noqa: BLE001
            messagebox.showerror("bigmip", f"Could not read {os.path.basename(paths[0])}:\n{e}", parent=self.root)
            return
        rows = [dict(name=n, color=hexcolor(m["colors"][c] or (1, 1, 1)), mode="from file" if m["ranges"][c] else "auto",
                     lo=f"{m['ranges'][c][0]:g}" if m["ranges"][c] else "", hi=f"{m['ranges'][c][1]:g}"
                     if m["ranges"][c] else "", gamma="1") for c, n in enumerate(m["names"])]
        self.b_lut.set("same")
        self._batch_lut_rows(rows)

    def _batch_lut_mode(self):
        if self.b_lut.get() == "same" and not self.b_chans:
            if getattr(self, "image", None) and self.chan_rows:
                self.batch_lut_from_open()
            elif self.batch_items:
                self.batch_lut_from_first()

    def _batch_lut_problem(self):
        if self.b_lut.get() != "same":
            return None
        if not self.b_chans:
            return "Set the channels' colors and contrast first (Copy from the open image, or Take from the first image)."
        for d in self.b_chans:
            if d["mode"].get() == "fixed":
                try:
                    lo, hi = float(d["lo"].get()), float(d["hi"].get())
                except ValueError:
                    return f"Channel {d['key']}: 'fixed' contrast needs a low and a high number."
                if hi <= lo:
                    return f"Channel {d['key']}: the high value must be above the low value."
            try:
                float(d["gamma"].get() or 1)
            except ValueError:
                return f"Channel {d['key']}: gamma must be a number (1 = none)."
        return None

    @staticmethod
    def _notes_word(image):
        """The image's notes in one word, for the batch list (no change log written)."""
        p = find_notes(image)
        if not p:
            return "none"
        try:
            return {"ok": "yes", "sparse": "sparse"}.get(completeness(load(p))[0], "none")
        except SystemExit:
            return "unreadable"

    def batch_add(self, paths):
        for p in paths:
            k = os.path.normcase(os.path.abspath(p))
            if k in self.batch_items:
                continue
            try:
                gb = f"{os.path.getsize(p) / 1e9:.1f}"
            except OSError:
                gb = "?"
            self.b_tree.insert("", "end", iid=p, values=(os.path.basename(p), os.path.dirname(p), gb,
                                                          self._notes_word(p), "yes" if mip_files(p) else "", ""))
            self.batch_items[k] = p
        self._batch_count()

    def _batch_count(self):
        paths = list(self.batch_items.values())
        n_mip = sum(1 for p in paths if self.b_tree.set(p, "mip") == "yes")
        self.b_count.configure(text=f"{len(paths)} image(s)" + (f", {n_mip} with a MIP already" if n_mip else "")
                               if paths else "Add a folder or images.")

    def batch_add_folder(self):
        d = filedialog.askdirectory(parent=self.root, title="Folder with images",
                                    initialdir=self.settings.get("last_dir") or os.path.expanduser("~"))
        if not d:
            return
        self.root.configure(cursor="watch")
        self.root.update()
        paths, problems = expand_inputs([d], self.b_recursive.get())
        self.root.configure(cursor="")
        if problems and not paths:
            messagebox.showinfo("bigmip", "\n".join(problems), parent=self.root)
        self.batch_add(paths)

    def batch_add_files(self):
        ps = filedialog.askopenfilenames(parent=self.root, title="Images",
                                         initialdir=self.settings.get("last_dir") or os.path.expanduser("~"),
                                         filetypes=[("Images", "*.ims *.tif *.tiff"), ("All files", "*.*")])
        self.batch_add([os.path.abspath(p) for p in ps])

    def batch_remove(self):
        if self.proc and self.what.startswith("Batch"):
            return
        for it in self.b_tree.selection():
            self.b_tree.delete(it)
            self.batch_items.pop(os.path.normcase(os.path.abspath(it)), None)
        self._batch_count()

    def batch_clear(self):
        if self.proc and self.what.startswith("Batch"):
            return
        self.b_tree.delete(*self.b_tree.get_children())
        self.batch_items.clear()
        self._batch_count()

    def batch_args(self):
        """The command for the batch: the images, then the options from 'For every image'."""
        a = list(self.batch_items.values())
        if sum(len(x) + 3 for x in a) > 20000:       # a very long list goes in a file (Windows command-line limit)
            import tempfile
            lst = os.path.join(tempfile.gettempdir(), "bigmip_batch_list.txt")
            with open(lst, "w", encoding="utf-8") as fh:
                fh.write("\n".join(a) + "\n")
            a = ["--list", lst]
        ks = [str(k) for k, v in self.b_ds.items() if v.get()]
        if ks:
            a += ["--downsample"] + ks
        if not self.b_full.get():
            a.append("--no-full")
        if self.b_rgb.get():
            a.append("--rgb")
        try:
            if float(self.b_bar.get() or 0) > 0:
                a += ["--scalebar", self.b_bar.get().strip()]
        except ValueError:
            pass
        if not self.b_prev.get():
            a.append("--no-preview")
        if not self.b_notes.get():
            a.append("--skip-notes")
        if self.b_skip.get():
            a.append("--skip-done")
        if self.b_lut.get() == "same" and self.b_chans:      # by channel name, so they fit every image
            a += ["--colors", ",".join(f"{d['key']}={d['color']}" for d in self.b_chans)]
            rng = [f"{d['key']}=" + ("auto" if d["mode"].get() == "auto" else
                                     f"{d['lo'].get().strip()}-{d['hi'].get().strip()}")
                   for d in self.b_chans if d["mode"].get() != "from file"]
            if rng:
                a += ["--ranges", ",".join(rng)]
            gam = [f"{d['key']}={d['gamma'].get().strip()}" for d in self.b_chans
                   if d["gamma"].get().strip() not in ("", "1", "1.0")]
            if gam:
                a += ["--gamma", ",".join(gam)]
        a += ["--workers", self.b_workers.get().strip() or "1"]
        return a

    def _batch_ready(self):
        if self.proc:
            messagebox.showinfo("bigmip", f"Wait until '{self.what}' has finished (or Stop it).", parent=self.root)
            return None
        paths = list(self.batch_items.values())
        if not paths:
            messagebox.showinfo("bigmip", "Add a folder or images first.", parent=self.root)
            return None
        if self.notes_form and self.notes_form.dirty and self.image in paths and messagebox.askyesno(
                "bigmip", "Save the histology notes of the open image first (so its MIP includes them)?",
                parent=self.root):
            self.notes_form.save()
        for p in paths:
            self.b_tree.set(p, "status", "waiting")
            self.b_tree.item(p, tags=())
        self.batch_pos, self.batch_log = None, None
        return paths

    def batch_start(self):
        if not self.b_full.get() and not any(v.get() for v in self.b_ds.values()):
            messagebox.showinfo("bigmip", "Tick at least one size to write (full size, or a smaller copy).",
                                parent=self.root)
            return
        problem = self._batch_lut_problem()
        if problem:
            messagebox.showinfo("bigmip", problem, parent=self.root)
            return
        paths = self._batch_ready()
        if not paths:
            return
        have = [p for p in paths if self.b_tree.set(p, "mip") == "yes"] if self.b_skip.get() else []
        todo = [p for p in paths if p not in have]
        no_notes = [p for p in todo if self.b_tree.set(p, "notes") in ("none", "sparse", "unreadable")]
        if not todo:
            messagebox.showinfo("bigmip", "Every image in the list already has a MIP. Untick 'Skip images that "
                                          "already have a MIP' to make them again.", parent=self.root)
            return
        msg = f"Make MIPs of {len(todo)} image(s), one after the other"
        msg += f", skipping {len(have)} that already have one." if have else "."
        if self.b_lut.get() == "same":
            fixed = [d["key"] for d in self.b_chans if d["mode"].get() == "fixed"]
            msg += ("\n\nThe same colors for every image" + (f", and the same contrast for channel(s) "
                                                              f"{', '.join(fixed)}." if fixed else "."))
        if no_notes and self.b_notes.get():
            msg += (f"\n\n{len(no_notes)} of them have no or few histology notes (optional, but their MIPs then "
                    "carry no record of the staining).")
        if not messagebox.askyesno("bigmip", msg + "\n\nStart?", parent=self.root):
            return
        self.nb.select(self.tab_batch)
        self.run_tool(["-m", "bigmip"] + self.batch_args(), "Batch MIPs")

    def batch_reports(self):
        paths = self._batch_ready()
        if paths:
            self.run_tool(["-m", "bigmip.metadata"] + paths, "Batch metadata reports")

    def batch_open_log(self):
        if self.batch_log and os.path.exists(self.batch_log):
            open_path(self.batch_log)
        else:
            messagebox.showinfo("bigmip", "No batch log yet: it is written next to the images (bigmip_batch_... .csv) "
                                          "when a batch runs.", parent=self.root)

    def _batch_line(self, val):
        """'@@batch i n state path' from a running batch: show where it is and how each image went."""
        _, i, n, state, path = val.split(" ", 4)
        self.batch_pos = (int(i), int(n))
        p = self.batch_items.get(os.path.normcase(os.path.abspath(path)))
        if not p:
            return
        words = {"running": "running...", "done": "done", "skipped": "skipped (has a MIP)", "failed": "FAILED (see log)",
                 "stopped": "stopped"}
        if self.what.startswith("Batch metadata"):
            words["done"] = "report made"
        self.b_tree.set(p, "status", words.get(state, state))
        self.b_tree.item(p, tags=(state,) if state in ("done", "failed", "skipped") else ())
        if state == "running":
            self.b_tree.see(p)
        if state == "done" and not self.what.startswith("Batch metadata"):
            self.b_tree.set(p, "mip", "yes" if mip_files(p) else "")
            self._batch_count()

    def _batch_finished(self):
        """(summary, stopped): how the batch went; images it never reached are marked."""
        st = [self.b_tree.set(p, "status") for p in self.batch_items.values()]
        done = sum(s in ("done", "report made") for s in st)
        failed = sum(s.startswith("FAILED") for s in st)
        skipped = sum(s.startswith("skipped") for s in st)
        left = [p for p in self.batch_items.values() if self.b_tree.set(p, "status") in ("waiting", "running...")]
        for p in left:
            self.b_tree.set(p, "status", "not done (stopped)")
        return f"{done} done, {skipped} skipped, {failed} failed" + (f", {len(left)} not done" if left else ""), \
            bool(left)

    # ================================================================== image
    def choose_image(self):
        p = filedialog.askopenfilename(parent=self.root, title="Choose an image",
                                       initialdir=self.settings.get("last_dir") or os.path.expanduser("~"),
                                       filetypes=[("Images", "*.ims *.tif *.tiff"), ("All files", "*.*")])
        if p:
            self.set_image(p)

    def set_image(self, p):
        """Open an image. Everything from the previous image is reset: options, progress, log, rename fields."""
        p = os.path.abspath(p.strip().strip('"'))
        if not os.path.isfile(p):
            messagebox.showerror("bigmip", f"File not found:\n{p}", parent=self.root)
            return
        batch = bool(self.proc) and self.what.startswith("Batch")      # a batch goes on while other images are opened
        if self.proc and not batch:
            if not messagebox.askyesno("bigmip", f"'{self.what}' is still running for\n{self.image}\n\nStop it and "
                                                 "open the new file?", icon="warning", parent=self.root):
                return
            self._end_run("stopped (another file was opened)")
        if self.image and os.path.abspath(self.image) != p and not self._notes_saved_or_dropped():
            return
        from .readers import open_stack
        self.root.configure(cursor="watch")
        self.root.update()
        try:
            st = open_stack(p)
            self.meta = dict(st.meta)
            st.close()
        except Exception as e:
            self.root.configure(cursor="")
            messagebox.showerror("bigmip", f"Could not read this file:\n{e}", parent=self.root)
            return
        self.root.configure(cursor="")
        self.image = p
        self.image_var.set(p)
        self.settings["last_dir"] = os.path.dirname(p)
        save_settings(self.settings)
        m = self.meta
        Z, Y, X = m["shape"]
        px = m["pixel_um"][0]
        gb = os.path.getsize(p) / 1e9
        parts = [f"{X} x {Y} px, {Z} planes, {len(m['names'])} channels, {m['dtype']}"]
        if px:
            parts.append(f"pixel {px:.4g} um" + (f", plane step {m['z_um']:.3g} um" if m["z_um"] else "")
                         + f",  field {X * px / 1000:.2f} x {Y * px / 1000:.2f} mm")
        parts.append(f"file {gb:.1f} GB")
        self.info.configure(text="    ".join(parts))
        levels = m["levels"]
        self.level_box.configure(values=[f"{'Full resolution' if l == 0 else f'1/{2 ** l} size'} (level {l}): "
                                         f"{max(1, X // 2 ** l)} x {max(1, Y // 2 ** l)} px" for l in levels])
        self.level_box.current(0)
        self.level_box.configure(state="readonly" if len(levels) > 1 else "disabled")
        for sp in (self.z0, self.z1):
            sp.configure(to=Z)
        self.z0_var.set("1")
        self.z1_var.set(str(Z))
        self.zinfo.configure(text=f"of {Z}")
        self.out_var.set(default_outdir(p))          # one output folder per image
        for k, v in self.ds.items():                 # options back to their defaults (Fiji path and workers stay)
            v.set(k == 2)
        for var, val in ((self.full_var, True), (self.rgb_var, False), (self.bar_var, "0"), (self.prev_var, True),
                         (self.notes_var, True), (self.rn_mode, "new"), (self.rn_a, ""), (self.rn_b, "")):
            var.set(val)
        self._build_channel_rows()
        self.rn_new.set(os.path.splitext(os.path.basename(p))[0])
        self.rn_tree.delete(*self.rn_tree.get_children())
        if not batch:
            self.prog.configure(value=0)
            self.prog_label.configure(text="", foreground="")
            self.log.configure(state="normal")
            self.log.delete("1.0", "end")
            self.log.configure(state="disabled")
        self._load_notes()
        self._zoom_reset()
        self.fiji_btn.configure(state="disabled")
        self.outputs = []
        self.update_command()
        self._show_existing_report()
        self.log_line(f"--- {p}")

    def _load_notes(self):
        for w in self.tab_notes.winfo_children():
            w.destroy()
        path = find_notes(self.image) or notes_path_for(self.image)
        holder = ttk.Frame(self.tab_notes)
        holder.pack(fill="both", expand=True)
        self.notes_form = None
        try:
            self.notes_form = NotesForm(holder, self.image, path, list(self.meta["names"]), embedded=True,
                                        on_saved=self.refresh_badge, on_report=self._show_existing_report)
        except SystemExit as e:                      # a hand-edited notes file that is not valid TOML
            ttk.Label(holder, text=str(e).strip(), style="Sub.TLabel", justify="left", wraplength=900
                      ).pack(anchor="w", pady=(20, 8))
            ttk.Button(holder, text="Open the notes file in a text editor", command=lambda: open_path(path)
                       ).pack(anchor="w")
            ttk.Button(holder, text="Reload", command=self._load_notes).pack(anchor="w", pady=6)
        self.refresh_badge()

    def notes_state(self):
        """(state, level, message, n_odd): state = 'none' | 'saved' | 'unreadable'; level = notes.completeness()'s
        'none' | 'sparse' | 'ok'. Notes are optional, but missing / largely missing ones are flagged."""
        p = find_notes(self.image)
        if not p:
            return "none", "none", "histology notes: none yet", 0
        logged = track(p)                            # edits made outside bigmip go into the change log
        if logged and logged[0][2] == OUTSIDE:
            self.log_line(f"{len(logged)} change(s) made outside bigmip added to the change log {changes_path(p)}")
        try:
            d = load(p)
        except SystemExit:
            return "unreadable", "none", "histology notes: the notes file could not be read (see tab 1)", 0
        issues, sugg = check(d, list(self.meta["names"]))
        level, msg = completeness(d)
        return "saved", level, msg, len(issues) + len(sugg)

    def refresh_badge(self):
        s, level, msg, odd = self.notes_state()
        txt = msg[0].upper() + msg[1:]
        if level == "none":
            txt, col = txt + ". Optional, but the MIP will carry no staining record (fill them in on tab 1)", RED
        elif level == "sparse":
            col = ORANGE
        else:
            col = ORANGE if (odd or "nothing yet" in msg) else GREEN
        if odd:
            txt += f"; {odd} thing(s) to look at (tab 1, Check)"
        self.badge.configure(text=txt, foreground=col)

    def _show_existing_report(self):
        if not getattr(self, "image", None):
            return
        self.meta_view.delete("1.0", "end")
        p = report_path(self.image)
        try:
            with open(p, encoding="utf-8") as fh:
                self.meta_view.insert("1.0", f"({p})\n\n" + fh.read())
        except OSError:
            self.meta_view.insert("1.0", "No report yet. It is made in the image's output folder when you save the "
                                         "notes, make a MIP or zoom, or rename; or press Update report now.")
        self.meta_btn.configure(state="disabled" if self.proc else "normal")

    # ================================================================== MIP
    def mip_args(self, zoom=None):
        """The command for the MIP tab's settings; with zoom (boxes from the Zoom tab), the command for zoomed MIPs
        of those regions instead (always full resolution; same channels, colors, contrast and planes)."""
        a = [self.image]
        if not self.meta:
            return a
        lvl = self.level_box.current()
        if lvl > 0 and not zoom:
            a += ["--level", str(self.meta["levels"][lvl])]
        Z = self.meta["shape"][0]
        try:
            z0, z1 = int(self.z0_var.get()), int(self.z1_var.get())
            if (z0, z1) != (1, Z):
                a += ["--z", str(z0), str(z1)]
        except ValueError:
            pass
        used = [i for i, d in enumerate(self.chan_rows) if d["use"].get()]
        if len(used) != len(self.chan_rows):
            a += ["--channels", ",".join(str(i + 1) for i in used)]
        cols, ranges, gam = [], [], []
        any_col = any_rng = False
        for i in used:
            d = self.chan_rows[i]
            cols.append(d["color"])
            any_col |= d["color"].lower() != d["file_color"].lower()
            stored = self.meta["ranges"][i]
            mode = d["mode"].get()
            if mode == "custom":
                ranges.append(f"{d['lo'].get().strip()}-{d['hi'].get().strip()}")
                any_rng = True
            elif mode == "auto":
                ranges.append("auto")
                any_rng |= bool(stored)          # 'auto' differs from the default only when the file has a range
            else:                                # 'from file' = the default; spelled out if --ranges is needed
                ranges.append(f"{stored[0]:g}-{stored[1]:g}")
            gam.append(d["gamma"].get().strip() or "1")
        if any_col:
            a += ["--colors", ",".join(cols)]
        if any_rng:
            a += ["--ranges", ",".join(ranges)]
        if any(g not in ("1", "1.0") for g in gam):
            a += ["--gamma", ",".join(gam)]
        ks = [str(k) for k, v in self.ds.items() if v.get()]
        if zoom:
            for b in zoom:
                a += ["--zoom"] + [f"{b[k]:.2f}" for k in ("x", "y", "w", "h")] + [b["label"]]
        else:
            if ks:
                a += ["--downsample"] + ks
            if not self.full_var.get():
                a.append("--no-full")
            if self.rgb_var.get():
                a.append("--rgb")
            try:
                if float(self.bar_var.get() or 0) > 0:
                    a += ["--scalebar", self.bar_var.get().strip()]
            except ValueError:
                pass
            if not self.prev_var.get():
                a.append("--no-preview")
        default_out = default_outdir(self.image)
        if os.path.abspath(self.out_var.get() or default_out) != os.path.abspath(default_out):
            a += ["-o", self.out_var.get()]
        if self.image.lower().endswith(".ims"):
            a += ["--workers", self.workers_var.get()]
        if not self.notes_var.get():
            a.append("--skip-notes")
        return a

    def update_command(self):
        if not getattr(self, "image", None) or not self.meta:
            return
        import re
        q = lambda s: s if re.fullmatch(r"[\w.:\/-]+", s) else f'"{s}"'  # noqa: E731  (quote #, spaces, commas)
        cmd = ("py" if sys.platform.startswith("win") else "python3") + " -m bigmip " +             " ".join(q(x) for x in self.mip_args())
        self.cmd_text.delete("1.0", "end")
        self.cmd_text.insert("1.0", cmd)

    def copy_command(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.cmd_text.get("1.0", "end").strip())

    def make_mip(self):
        if not getattr(self, "image", None):
            messagebox.showinfo("bigmip", "Choose an image first.", parent=self.root)
            return
        if not self.full_var.get() and not any(v.get() for v in self.ds.values()):
            messagebox.showinfo("bigmip", "Tick at least one size to write (full size, or a smaller copy).",
                                parent=self.root)
            return
        if self.notes_form and self.notes_form.dirty and self.notes_var.get():
            if messagebox.askyesno("bigmip", "Save the histology notes first (so the MIP includes them)?",
                                   parent=self.root):
                self.notes_form.save()
        s, level, msg, _ = self.notes_state()
        if self.notes_var.get() and level != "ok" and not messagebox.askyesno(
                "bigmip", f"{msg[0].upper() + msg[1:]}.\n\nThe notes are optional, but without them the MIP carries no "
                          "record of the staining (what each channel shows, antibodies, dilutions, dates).\n\n"
                          "Make the MIP anyway?\n(No = go to the notes tab)", icon="warning", parent=self.root):
            self.nb.select(self.tab_notes)
            return
        self.outputs = []
        self.run_tool(["-m", "bigmip"] + self.mip_args(), "Making the MIP")

    def _buttons(self, running):
        for b in (self.go_btn, self.meta_btn, self.zoom_btn, self.batch_btn, self.batch_meta_btn):
            b.configure(state="disabled" if running else "normal")
        for b in (self.stop_btn, self.batch_stop_btn):
            b.configure(state="normal" if running else "disabled")

    def run_tool(self, args, what):
        if self.proc:
            messagebox.showinfo("bigmip", f"Wait until '{self.what}' has finished (or Stop it).", parent=self.root)
            return
        env = dict(os.environ, BIGMIP_GUI="1", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # the jobs use this same bigmip,
        env["PYTHONPATH"] = os.pathsep.join([here] + [p for p in [os.environ.get("PYTHONPATH")] if p])  # from anywhere
        win = sys.platform.startswith("win")
        self.log_line(f"> py {' '.join(args)}")
        try:
            self.proc = subprocess.Popen([python_exe()] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
                                         creationflags=0x08000000 if win else 0,      # no extra console window
                                         start_new_session=not win)                  # so Stop can end its workers
        except OSError as e:
            messagebox.showerror("bigmip", f"Could not start Python:\n{e}", parent=self.root)
            return
        self.what = what
        self._buttons(True)
        self.prog.configure(value=0)
        self.prog_label.configure(text=f"{what}...", foreground="")

        def reader(p=self.proc):        # messages carry their run, so a stopped run's last lines are ignored
            for line in p.stdout:
                self.q.put(("line", p, line.rstrip("\n")))
            self.q.put(("exit", p, p.wait()))
        threading.Thread(target=reader, daemon=True).start()

    def stop(self):
        if self.proc:
            kill_tree(self.proc)
            self.log_line("stopped by user")

    def _end_run(self, why):
        """End the running MIP / report now and forget it (another file is being opened)."""
        kill_tree(self.proc)
        self.proc = None
        self._buttons(False)
        self.prog_label.configure(text=f"{self.what}: {why}", foreground=RED)

    def _poll(self):
        try:
            while True:
                kind, p, val = self.q.get_nowait()
                if p is not self.proc:
                    continue
                if kind == "line":
                    if val.startswith("@@batch"):
                        self._batch_line(val)
                        i, n = self.batch_pos
                        self.prog.configure(value=0)
                        self.prog_label.configure(text=f"image {i} of {n}: {os.path.basename(val.split(' ', 4)[4])}")
                    elif val.startswith("@@progress"):
                        _, frac, el, left, label = val.split(" ", 4)
                        self.prog.configure(value=float(frac) * 1000)
                        t = lambda s: f"{int(s) // 60}:{int(s) % 60:02d}"  # noqa: E731
                        where = (f"image {self.batch_pos[0]} of {self.batch_pos[1]}:   "
                                 if self.what.startswith("Batch") and self.batch_pos else "")
                        self.prog_label.configure(text=f"{where}{100 * float(frac):.0f}%   {label}   elapsed {t(el)}"
                                                       + (f"   left ~{t(left)}" if int(left) >= 0 else ""))
                    else:
                        self.log_line(val)
                        if val.strip().startswith("wrote ") and not self.what.startswith("Batch"):
                            self.outputs.append(val.strip()[6:])
                        if val.startswith("[batch]") and "Log: " in val:
                            self.batch_log = val.split("Log: ", 1)[1].strip()
                else:
                    ok = val == 0
                    self.proc = None
                    self._buttons(False)
                    if ok:
                        self.prog.configure(value=1000)
                    if self.what.startswith("Batch"):
                        summary, stopped = self._batch_finished()
                        self.prog_label.configure(text=f"{self.what}: {'stopped' if stopped else 'finished'}: "
                                                       f"{summary}", foreground=GREEN if ok else RED)
                    else:
                        self.prog_label.configure(text=f"{self.what}: {'done' if ok else 'stopped / failed (see log)'}",
                                                  foreground=GREEN if ok else RED)
                    if ok and self.what.startswith(("Making the MIP", "Making zoomed")):
                        self.fiji_btn.configure(state="normal")
                    if ok and self.what.startswith("Making zoomed"):       # made boxes become grey ones
                        made, self.zoom_boxes = self.zoom_boxes, []
                        self._zoom_read_prev()
                        self.zoom_prev = self.zoom_prev or made
                        self._zoom_list()
                        self._zoom_draw()
                    if self.image:
                        self._show_existing_report()         # every run remakes the report first
                    if ok and self.what.startswith("Making the metadata"):
                        self.refresh_badge()
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def log_line(self, s):
        self.log.configure(state="normal")
        self.log.insert("end", s + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def choose_outdir(self):
        d = filedialog.askdirectory(parent=self.root, initialdir=self.out_var.get() or None)
        if d:
            self.out_var.set(d)

    def open_outdir(self):
        d = self.out_var.get()
        if d and os.path.isdir(d):
            open_path(d)

    def choose_fiji(self):
        p = filedialog.askopenfilename(parent=self.root, title="Where is Fiji? (ImageJ-win64.exe, or Fiji.app on a "
                                                               "Mac)")
        if p:
            self.fiji_var.set(p)
            self.settings["fiji"] = p
            save_settings(self.settings)

    def open_in_fiji(self):
        mips = [o for o in self.outputs if o.lower().endswith(".tif") and "_RGB" not in o]
        if not mips:
            return
        target = next((o for o in mips if "smaller" in o), mips[0]) if len(mips) > 1 else mips[0]
        fiji = self.fiji_var.get()
        if not fiji or not os.path.exists(fiji):
            messagebox.showinfo("bigmip", "Tell bigmip where Fiji is (Choose Fiji...), or open the file from Fiji: "
                                          f"\n{target}", parent=self.root)
            return
        self.settings["fiji"] = fiji
        save_settings(self.settings)
        if sys.platform == "darwin" and fiji.endswith(".app"):
            subprocess.Popen(["open", "-a", fiji, target])
        else:
            subprocess.Popen([fiji, target])
        self.log_line(f"opening in Fiji: {target}")

    # ================================================================== metadata
    def make_meta(self):
        if not getattr(self, "image", None):
            return
        if self.notes_form and self.notes_form.dirty and messagebox.askyesno(
                "bigmip", "Save the histology notes first (they go into the report)?", parent=self.root):
            self.notes_form.save()
        self.run_tool(["-m", "bigmip.metadata", self.image], "Making the metadata report")

    def _report_after(self, image):
        """Remake the report in the background (e.g. after a rename) and show it."""
        def done(written, problem):
            if problem:
                self.log_line(f"note: {problem}")
            self._show_existing_report()
        report_in_background(self.root, image, None, done)

    # ================================================================== rename
    def _rename_plan(self):
        from .rename import plan_rename, split_stem
        stem = split_stem(os.path.basename(self.image))[0]
        if self.rn_mode.get() == "replace":
            a_, b_ = self.rn_a.get(), self.rn_b.get()
            if not a_ or a_ not in stem:
                messagebox.showinfo("bigmip", f"'{a_}' is not in the name '{stem}'.", parent=self.root)
                return None
            new = stem.replace(a_, b_)
        else:
            new = split_stem(self.rn_new.get().strip())[0]
        if not new or new == stem:
            messagebox.showinfo("bigmip", "Type a different name.", parent=self.root)
            return None
        if any(ch in new for ch in '\\/:*?"<>|'):
            messagebox.showerror("bigmip", "File names cannot contain \\ / : * ? \" < > |", parent=self.root)
            return None
        also = [self.out_var.get()] if self.out_var.get() else []
        plan, old = plan_rename(self.image, new, also)
        return plan, old, new

    def rename_preview(self):
        if not getattr(self, "image", None):
            return None
        res = self._rename_plan()
        self.rn_tree.delete(*self.rn_tree.get_children())
        if not res:
            return None
        plan, old, new = res
        base = os.path.dirname(self.image)
        for o, n in plan:
            shown = os.path.relpath(o, base) if os.path.splitdrive(o)[0] == os.path.splitdrive(base)[0] else o
            self.rn_tree.insert("", "end", values=(shown, os.path.basename(n)))
        return res

    def _busy(self):
        """A MIP / report is running: its files are open, so renaming them would fail."""
        if self.proc:
            messagebox.showinfo("bigmip", f"Wait until '{self.what}' has finished (or Stop it): the files are in "
                                          "use while it runs.", parent=self.root)
        return bool(self.proc)

    def _renamed(self, done, error):
        img = next((n for o, n in done if os.path.abspath(o) == os.path.abspath(self.image)), None)
        if img:
            self.set_image(img)               # (clears the log, so the renames are listed after it)
            if not error:
                self._report_after(img)       # the report under the new name, in the renamed output folder
        for o, n in done:
            self.log_line(f"renamed {o} -> {os.path.basename(n)}")
        if error:
            self.log_line(error)
            messagebox.showerror("bigmip", error, parent=self.root)
        elif done:
            messagebox.showinfo("bigmip", f"Renamed {len(done)} item(s).", parent=self.root)

    def rename_do(self):
        if self._busy():
            return
        res = self.rename_preview()
        if not res:
            return
        plan, old, new = res
        if any(os.path.exists(n) for _, n in plan):
            messagebox.showerror("bigmip", "Some new names already exist; nothing was renamed.", parent=self.root)
            return
        if not messagebox.askyesno("bigmip", f"Rename {len(plan)} file(s)\n\n{old}\n->\n{new} ?", parent=self.root):
            return
        if self.notes_form and self.notes_form.dirty:
            self.notes_form.save()
        from .rename import do_rename
        self._renamed(*do_rename(plan, old, new, assume_yes=True, report=False))

    def rename_undo(self):
        if not getattr(self, "image", None) or self._busy():
            return
        from .rename import undo
        if not messagebox.askyesno("bigmip", "Undo the last rename of this image?", parent=self.root):
            return
        try:
            res = undo(self.image, assume_yes=True, report=False)
        except SystemExit as e:
            messagebox.showinfo("bigmip", str(e), parent=self.root)
            return
        self._renamed(*res)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    _dpi_aware()
    root = tk.Tk()
    App(root, argv[0] if argv else None)
    root.mainloop()


if __name__ == "__main__":
    main()
