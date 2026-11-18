"""Batch processing: which images a batch covers (files, folders, wildcards, a list file), which already have a MIP, the
run itself (one image after the other; a failed image never stops the others) and the batch log.

Used by  bigmip FILE FILE ... / bigmip FOLDER  (MIPs),  bigmip.metadata FOLDER  (reports) and the app's Batch tab.
"""
import csv
import datetime
import glob
import os
import re
import time
import traceback

from .output import OUTDIR_SUFFIX, default_outdir

IMAGE_EXT = (".ims", ".tif", ".tiff")
_MADE_BY_BIGMIP = re.compile(r"_(MIP|zoom)(_|$)", re.I)       # NAME_MIP..., NAME_zoom_... are outputs, not inputs


def _stem(name):
    from .rename import split_stem
    return split_stem(os.path.basename(name))[0]


def is_output(path):
    """A file bigmip made (a MIP or zoom TIFF, or anything in an output folder): never an input of a batch."""
    parent = os.path.basename(os.path.dirname(os.path.abspath(path)))
    return bool(_MADE_BY_BIGMIP.search(_stem(path))) or parent.endswith(OUTDIR_SUFFIX) or parent == "bigmip_output"


def _is_input(path):
    return path.lower().endswith(IMAGE_EXT) and os.path.isfile(path) and not is_output(path)


def read_list(path):
    """A list file: one image, folder or wildcard per line (blank lines and lines starting with # are skipped)."""
    with open(path, encoding="utf-8-sig") as fh:
        return [ln.strip().strip('"') for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]


def expand_inputs(items, recursive=False):
    """(images, problems). Files are taken as given; a folder gives the .ims / .tif / .tiff images in it (with
    subfolders if recursive, never bigmip's output folders); a wildcard is expanded. MIPs and other bigmip outputs are
    left out. Each item's images are sorted by name; an image named twice is processed once."""
    out, problems, seen = [], [], set()

    def add(p):
        p = os.path.abspath(p)
        if os.path.normcase(p) not in seen:
            seen.add(os.path.normcase(p))
            out.append(p)
    for it in items:
        it = it.strip().strip('"')
        if os.path.isdir(it):
            found = []
            for root, dirs, files in os.walk(it):
                dirs[:] = sorted(d for d in dirs if not (d.endswith(OUTDIR_SUFFIX) or d == "bigmip_output")) \
                    if recursive else []
                found += [p for p in (os.path.join(root, f) for f in files) if _is_input(p)]
            if not found:
                problems.append(f"no images in {it}" + ("" if recursive else " (subfolders not searched)"))
            for p in sorted(found, key=str.lower):
                add(p)
        elif any(ch in it for ch in "*?["):
            found = [p for p in glob.glob(it, recursive=recursive) if _is_input(p)]
            if not found:
                problems.append(f"no images match {it}")
            for p in sorted(found, key=str.lower):
                add(p)
        elif os.path.isfile(it):
            add(it)
        else:
            problems.append(f"file not found: {it}")
    return out, problems


def mip_files(image, outdir=None):
    """The MIP TIFFs made of this image: in its output folder (or outdir), or in the shared 'bigmip_output' folder
    older versions of bigmip used."""
    stem = os.path.splitext(os.path.basename(image))[0]
    found = []
    for d in (outdir or default_outdir(image), os.path.join(os.path.dirname(os.path.abspath(image)), "bigmip_output")):
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        found += [os.path.join(d, n) for n in names if n.startswith(stem + "_MIP") and n.lower().endswith(".tif")]
    return found


def common_folder(paths):
    try:
        return os.path.commonpath([os.path.dirname(p) for p in paths])
    except ValueError:                           # different drives
        return os.path.dirname(paths[0])


def announce(i, n, state, path):
    """For the app: which image of the batch, and how it went (running / done / skipped / failed / stopped)."""
    if os.environ.get("BIGMIP_GUI") == "1":
        print(f"@@batch {i} {n} {state} {path}", flush=True)


class _Log:
    """The batch log: one CSV row per image, written as it finishes, so a stopped batch still has its log."""

    COLUMNS = ["when", "image", "result", "minutes", "problem"]

    def __init__(self, folder, what):
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
        self.path = os.path.join(folder, f"bigmip_batch_{what}_{stamp}.csv")
        self.ok = True

    def add(self, image, result, seconds, problem=""):
        if not self.ok:
            return
        try:
            new = not os.path.exists(self.path)
            with open(self.path, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(self.COLUMNS)
                w.writerow([datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), image, result,
                            f"{seconds / 60:.1f}", problem])
        except OSError as e:
            self.ok = False
            print(f"note: the batch log could not be written ({e}); the results are listed at the end instead")


def _hms(sec):
    sec = int(round(sec))
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


def run_batch(paths, do_one, what="MIP", skip=None, log_folder=None):
    """Run do_one(image) for each image, one after the other. An image that fails (SystemExit with a message, or any
    error) is logged and the batch goes on; Ctrl+C / Stop ends it. skip(image) -> a reason to skip, or None.
    Returns {'done': n, 'skipped': n, 'failed': n} and the log path."""
    n = len(paths)
    log = _Log(log_folder or common_folder(paths), what.lower().replace(" ", "_"))
    counts, failed = {"done": 0, "skipped": 0, "failed": 0}, []
    t_all = time.time()
    print(f"[batch] {n} image(s), one after the other. Log: {log.path}", flush=True)
    i, p = 0, None
    try:
        for i, p in enumerate(paths, 1):
            print(f"\n========== [{i}/{n}] {p}", flush=True)
            reason = skip(p) if skip else None
            if reason:
                print(f"  skipped: {reason}", flush=True)
                counts["skipped"] += 1
                log.add(p, "skipped", 0, reason)
                announce(i, n, "skipped", p)
                continue
            announce(i, n, "running", p)
            t, problem = time.time(), ""
            try:
                do_one(p)
                result = "done"
            except SystemExit as e:              # the tools stop with a message when an image can't be done
                result, problem = ("done", "") if e.code in (0, None) else ("failed", str(e.code))
            except Exception as e:               # noqa: BLE001 -- one bad image must not stop the batch
                traceback.print_exc()
                result, problem = "failed", f"{type(e).__name__}: {e}"
            counts[result] += 1
            if problem:
                failed.append((p, problem))
                print(f"  FAILED: {problem}", flush=True)
            log.add(p, result, time.time() - t, problem)
            announce(i, n, result, p)
        p = None
    except KeyboardInterrupt:
        if p:
            log.add(p, "stopped", 0, "stopped by the user")
            announce(i, n, "stopped", p)
        print("\n[batch] stopped by the user", flush=True)
        raise
    finally:
        print(f"\n[batch] finished in {_hms(time.time() - t_all)}: {counts['done']} done, {counts['skipped']} skipped, "
              f"{counts['failed']} failed", flush=True)
        for fp, why in failed:
            print(f"  failed: {fp}\n          {why}")
        if log.ok:
            print(f"  log: {log.path}", flush=True)
    return counts, log.path
