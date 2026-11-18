"""Run with:  python -m pytest -q     (from the repository folder)"""
import os
import sys

import numpy as np
import tifffile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bigmip.cli import main  # noqa: E402
from bigmip.colors import color_from_ome, parse_color_list  # noqa: E402
from bigmip.metadata import write_report  # noqa: E402
from bigmip.readers import open_stack  # noqa: E402
from make_test_data import synthetic_volume, write_ims, write_notes, write_ome_tiff  # noqa: E402
import pytest  # noqa: E402


def _read_composite(path):
    t = tifffile.TiffFile(path)
    md = t.imagej_metadata
    xr = t.pages[0].tags["XResolution"].value
    return t.asarray(), md, xr[1] / xr[0]


def test_ims_projection_and_metadata(tmp_path):
    vol = synthetic_volume()
    p = str(tmp_path / "s.ims")
    write_ims(p, vol)
    st = open_stack(p)
    assert st.meta["shape"] == vol.shape[1:]
    assert abs(st.meta["pixel_um"][0] - 0.25) < 1e-9 and abs(st.meta["z_um"] - 1.0) < 1e-9
    assert st.meta["colors"][1] == (0.0, 1.0, 0.0)
    for c in range(vol.shape[0]):
        assert np.array_equal(st.max_projection(c, workers=2, block=128), vol[c].max(0))
    assert np.array_equal(st.max_projection(0, 2, 5, workers=1, block=128), vol[0, 2:5].max(0))
    st.close()


def test_ims_cli_outputs(tmp_path):
    vol = synthetic_volume()
    p = str(tmp_path / "s.ims")
    write_ims(p, vol)
    out = tmp_path / "out"
    write_notes(str(tmp_path / "s_histology.toml"), ["405_ch", "488_ch", "561_ch"])
    main([p, "-o", str(out), "--downsample", "2", "--rgb", "--scalebar", "20", "--workers", "2"])
    arr, md, px = _read_composite(str(out / "s_MIP.tif"))
    assert np.array_equal(arr, vol.max(1))
    assert abs(px - 0.25) < 1e-6 and md["unit"] == "micron"
    assert md["Labels"][0] == "405_ch | thing0 (dye0)"            # notes label the channels
    assert "melanopsin" in md["Info"] and (out / "s_histology.toml").exists()
    assert tuple(md["LUTs"][2][:, -1]) == (255, 0, 0)            # file color kept (channel 3 red)
    small, _, px2 = _read_composite(str(out / "s_MIP_x2smaller.tif"))
    assert small.shape[1:] == (vol.shape[2] // 2, vol.shape[3] // 2) and abs(px2 - 0.5) < 1e-6
    assert (out / "s_MIP_RGB.tif").exists() and (out / "s_MIP_preview.png").exists()
    # never overwrite
    main([p, "-o", str(out), "--no-preview", "--workers", "1"])
    assert (out / "s_MIP_2.tif").exists() and (out / "s_histology_2.toml").exists()


def test_level_and_recolor(tmp_path):
    vol = synthetic_volume()
    p = str(tmp_path / "s.ims")
    write_ims(p, vol)
    out = tmp_path / "o"
    main([p, "-o", str(out), "--level", "1", "--colors", "2=magenta", "--channels", "1,2", "--no-preview",
          "--workers", "1", "--z", "2", "4", "--skip-notes"])
    arr, md, px = _read_composite(str(out / "s_MIP_z2-4_level1.tif"))
    assert arr.shape[0] == 2 and abs(px - 0.5) < 1e-6
    assert tuple(md["LUTs"][1][:, -1]) == (255, 0, 255)


def test_ome_tiff_standard_rgba(tmp_path):
    vol = synthetic_volume(nc=3, nz=3, ny=64, nx=80)
    p = str(tmp_path / "g.ome.tif")
    write_ome_tiff(p, vol, bgr_colors=False)
    st = open_stack(p)
    assert st.meta["colors"] == [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]
    st.close()


def test_ome_tiff(tmp_path):
    vol = synthetic_volume(nc=3, nz=5, ny=200, nx=260)
    p = str(tmp_path / "f.ome.tif")
    write_ome_tiff(p, vol)
    st = open_stack(p)
    assert st.meta["shape"] == vol.shape[1:]
    assert st.meta["names"] == ["405_test", "488_test", "561_test"]
    assert st.meta["colors"][0] == (0.0, 0.0, 1.0)                # 0x00BBGGRR decoded: DAPI blue
    assert abs(st.meta["pixel_um"][0] - 0.151) < 1e-9
    for c in range(3):
        assert np.array_equal(st.max_projection(c), vol[c].max(0))
    st.close()
    out = tmp_path / "o"
    main([p, "-o", str(out), "--colors", "gray,green,magenta", "--ranges", "auto,100-500,auto", "--no-preview",
          "--skip-notes"])
    arr, md, px = _read_composite(str(out / "f.ome_MIP.tif"))
    assert np.array_equal(arr, vol.max(1)) and abs(px - 0.151) < 1e-6
    assert md["Ranges"][2:4] == (100.0, 500.0)


def test_color_helpers():
    assert color_from_ome(-16776961) == (1.0, 0.0, 0.0)            # RGBA 0xFF0000FF = red
    assert color_from_ome(16711935) == (0.0, 1.0, 0.0)             # RGBA 0x00FF00FF = green
    # Fusion values from a real file: 405 blue, 488 green, 561 orange, 638 red (BGR layout)
    assert color_from_ome(16718336, bgr=True) == (0.0, 26 / 255, 1.0)
    assert color_from_ome(65320, bgr=True) == (40 / 255, 1.0, 0.0)
    assert color_from_ome(51455, bgr=True) == (1.0, 200 / 255, 0.0)
    assert color_from_ome(219, bgr=True) == (219 / 255, 0.0, 0.0)
    assert parse_color_list("405=cyan", ["405_DAPI", "488_GFP"]) == {0: (0.0, 1.0, 1.0)}
    assert parse_color_list("blue,#ff8000", ["a", "b"])[1] == (1.0, 128 / 255, 0.0)
    from bigmip.colors import display_color, is_far_red
    assert is_far_red("638_Cy5_CF40_Zyla") and is_far_red("Alexa 647") and is_far_red("Cy5")
    assert not is_far_red("405_DAPI_CF40_Zyla") and not is_far_red("561_RFP_CF40_Zyla")
    assert display_color("638_Cy5_CF40_Zyla", (219 / 255, 0.0, 0.0)) == (1, 0, 1)     # Fusion's red -> magenta
    assert display_color("Alexa 647", None) == (1, 0, 1)
    assert display_color("638_Cy5", (0.5, 0.5, 0.5)) == (0.5, 0.5, 0.5)              # a chosen color is kept
    assert display_color("561_RFP_CF40_Zyla", (1.0, 200 / 255, 0.0)) == (1, 0, 0)    # Fusion's orange -> red
    assert display_color("561_RFP", (0.5, 0.5, 0.5)) == (0.5, 0.5, 0.5) and display_color("mCherry", None) == (1, 0, 0)
    assert display_color("488_GFP", (0.16, 1.0, 0.0)) == (0.16, 1.0, 0.0)            # other channels: the file's color


def test_metadata_report(tmp_path):
    vol = synthetic_volume()
    p = str(tmp_path / "s.ims")
    write_ims(p, vol)
    s, written = write_report(p, str(tmp_path / "meta"))
    assert s["image"]["size (X x Y x Z)"] == "520 x 300 x 7"
    assert s["channels"][1]["color"] == "#00ff00" and s["channels"][0]["display range"] == "90 - 3100"
    md = open(written[0], encoding="utf-8").read()
    assert "## Channels" in md and "405_ch" in md


def _wait_for_reports():
    import threading
    for t in threading.enumerate():
        if t.name == "bigmip-report":
            t.join(60)


def test_report_made_by_every_action(tmp_path, tk_root):
    """Notes saved, MIP, zoom, rename: each remakes the metadata report (with the current notes) in the image's own
    output folder, replacing the previous one."""
    from bigmip.metadata import refresh, report_path
    from bigmip.notes_gui import NotesForm
    from bigmip.rename import main as rename_main
    vol = synthetic_volume()
    p = str(tmp_path / "s.ims")
    write_ims(p, vol)
    out = tmp_path / "s_bigmip_output"
    rep = out / "s_metadata.md"
    form = NotesForm(tk_root, p, str(tmp_path / "s_histology.toml"), ["405_ch", "488_ch", "561_ch"])
    form.vars[("sample", None, "sample_id")].set("ID77")
    assert form.save()                                                 # notes saved -> report (in the background)
    _wait_for_reports()
    assert rep.exists() and "ID77" in rep.read_text(encoding="utf-8") and (out / "s_metadata.json").exists()
    assert not (tmp_path / "s_metadata.md").exists() and report_path(p) == str(rep)
    form.vars[("sample", None, "sample_id")].set("ID78")
    form.save()
    _wait_for_reports()
    assert "ID78" in rep.read_text(encoding="utf-8") and not (out / "s_metadata_2.md").exists()   # replaced
    os.remove(rep)
    main([p, "-o", str(tmp_path / "elsewhere"), "--workers", "1", "--no-preview"])   # MIP sent elsewhere:
    assert rep.exists() and not (tmp_path / "elsewhere" / "s_metadata.md").exists()  # the report stays with the image
    os.remove(rep)
    main([p, "--zoom", "10", "10", "20", "20", "cell", "--workers", "1"])            # zoom
    assert rep.exists() and not list(tmp_path.glob("*.tmp")) and not list(out.glob("*.tmp"))
    rename_main([p, "t", "--yes"])                                                    # rename
    new = tmp_path / "t_bigmip_output" / "t_metadata.md"
    assert new.exists() and new.read_text(encoding="utf-8").startswith("# t.ims")
    tif = str(tmp_path / "f.ome.tif")                                  # a TIFF: the basics
    write_ome_tiff(tif, synthetic_volume(nc=3, nz=3, ny=64, nx=80))
    written, problem = refresh(tif)
    assert problem is None and written[0] == report_path(tif) == str(tmp_path / "f.ome_bigmip_output" /
                                                                     "f.ome_metadata.md")
    txt = open(written[0], encoding="utf-8").read()
    assert "405_test" in txt and "0.1510 x 0.1510" in txt and "No histology notes" in txt
    bad = tmp_path / "bad.ims"                                         # a problem never stops the action
    bad.write_bytes(b"x")
    written, problem = refresh(str(bad))
    assert written == [] and "not updated" in problem and not (tmp_path / "bad_bigmip_output").exists()
    assert refresh(str(tmp_path / "missing.ims")) == ([], None)


def test_app_shows_the_report(tmp_path, tk_root):
    from bigmip.gui import App
    vol = synthetic_volume()
    p = str(tmp_path / "s.ims")
    write_ims(p, vol)
    old = tmp_path / "s_metadata.md"                                   # made by an older bigmip, next to the image
    old.write_text("# s.ims (old report)", encoding="utf-8")
    app = App(tk_root, p)
    assert "old report" in app.meta_view.get("1.0", "end")
    app.notes_form.vars[("sample", None, "sample_id")].set("ID5")
    app.notes_form.save()
    _wait_for_reports()
    tk_root.update()
    import time
    t = time.time()
    while "ID5" not in app.meta_view.get("1.0", "end") and time.time() - t < 10:   # shown once it is made
        tk_root.update()
        time.sleep(0.05)
    assert "ID5" in app.meta_view.get("1.0", "end") and "s_bigmip_output" in app.meta_view.get("1.0", "2.0")
    assert old.exists()                                                # the old one is left where it is


def test_notes_optional_and_checked(tmp_path, capsys):
    from bigmip.notes import check, completeness, load, main as notes_main
    vol = synthetic_volume()
    p = str(tmp_path / "s.ims")
    write_ims(p, vol)
    chans = ["405_ch", "488_ch", "561_ch"]
    main([p, "-o", str(tmp_path / "o"), "--workers", "1", "--no-preview"])     # no notes: the MIP is made anyway
    assert "WARNING: no histology notes" in capsys.readouterr().out          # ... but flagged
    arr, md, _ = _read_composite(str(tmp_path / "o" / "s_MIP.tif"))
    assert list(md["Labels"]) == chans and not (tmp_path / "o" / "s_histology.toml").exists()
    notes_main([p, "--text", "--no-open"])                           # creates the blank form
    form = tmp_path / "s_histology.toml"
    d = load(str(form))
    assert [c["image_channel"] for c in d["channels"]] == chans
    assert check(d, chans) == ([], [])                               # empty fields are fine: nothing is required
    assert completeness(d) == ("none", "histology notes empty")      # but an empty record is flagged
    main([p, "-o", str(tmp_path / "o1"), "--workers", "1", "--no-preview"])
    assert "WARNING: histology notes empty" in capsys.readouterr().out
    write_notes(str(form), chans, primary_incubation__duration="four")
    issues, sugg = check(load(str(form)), chans)
    assert issues == ["Primary incubation: duration 'four' -- expected a time with units, e.g. 10 min, 2 h, "
                      "3 nights, overnight"] and sugg == []
    main([p, "-o", str(tmp_path / "o2"), "--workers", "1", "--no-preview"])    # an odd entry never blocks a MIP
    assert (tmp_path / "o2" / "s_histology.toml").exists()
    write_notes(str(form), chans)
    assert check(load(str(form)), chans) == ([], [])
    notes_main([p, "--check"])
    # --from copies the protocol but clears the animal and dates
    p2 = str(tmp_path / "t.ims")
    write_ims(p2, vol)
    notes_main([p2, "--text", "--from", str(form), "--no-open"])
    d2 = load(str(tmp_path / "t_histology.toml"))
    assert d2["primary_antibodies"][0]["dilution"] == "1:10000" and d2["sample"]["sample_id"] == ""
    assert d2["dates"]["staining_started"] == "" and d2["channels"][0]["shows"] == "thing0"


def test_notes_dates_formats_and_smart_options(tmp_path):
    from make_test_data import FILLED_NOTES
    from bigmip.notes import (check, completeness, fluorophore_for, load, normalize_date, save,
                              secondary_target_options, shows_options)
    assert normalize_date("10/12/26") == "2026-10-12" == normalize_date("10/12/2026")      # US month/day/year
    assert normalize_date("2026/10/12") == "2026-10-12" == normalize_date("2026-10-12")
    assert normalize_date("13/40/26") == "13/40/26" and normalize_date("last week") == "last week"
    f = str(tmp_path / "a_histology.toml")
    save(f, {"dates": {"staining_started": "10/12/26", "imaged": "10/21/2026"}})
    assert load(f)["dates"] == dict(load(f)["dates"], staining_started="2026-10-12", imaged="2026-10-21")
    d = {"dates": {"imaged": "10/21/26"}, "fixation": {"duration": "monday - friday"},
         "other_stains": [{"stain": "hoechst", "dilution": ".005mg/ml", "duration": "5min"}],
         "blocking": {"duration": "1h", "temperature": "rt"}}
    assert check(d) == ([], [])                                       # unusual-looking but valid entries
    # completeness: 'largely missing' = < 25% of fields or 3+ of the 5 core items empty
    assert completeness(d)[0] == "sparse"                             # no sample, primaries or channels
    assert completeness({"sample": {"sample_id": "ID1"}, "notes": {"text": ""}}) == (
        "sparse", "histology notes largely missing: 1 of 54 fields filled in; nothing yet on dates, primary "
                  "antibodies, secondary antibodies or stains, what each image channel shows")
    full = dict(FILLED_NOTES, channels=[{"image_channel": "a", "shows": "melanopsin"}])
    assert completeness(full)[0] == "ok" and "nothing yet" not in completeness(full)[1]
    full["channels"] = [{"image_channel": "a", "shows": ""}]
    assert completeness(full)[0] == "ok" and completeness(full)[1].endswith("nothing yet on what each image "
                                                                            "channel shows")
    assert check({"other_stains": [{"dilution": "1/500"}]})[0]        # 1/500 is not a dilution format
    # drop-downs and auto-filled fluorophores, from what was typed on the other tabs (aliases: gp = guinea pig)
    d = dict(FILLED_NOTES, primary_antibodies=[
        {"target": "melanopsin", "host": "chicken"}, {"target": "beta3-tubulin", "host": "guinea pig"}],
        secondary_antibodies=[{"target": "chicken", "fluorophore": "Alexa 647"},
                              {"target": "anti-gp", "fluorophore": "Alexa 488"},
                              {"target": "RFP", "host": "alpaca", "fluorophore": "Alexa 594"}])
    assert secondary_target_options(d)[:2] == ["anti-chicken", "anti-guinea pig"]
    assert shows_options(d)[:4] == ["melanopsin", "beta3-tubulin", "RFP", "nuclei (Hoechst 33342)"]
    assert fluorophore_for(d, "melanopsin") == "Alexa 647" and fluorophore_for(d, "beta3-tubulin") == "Alexa 488"
    assert fluorophore_for(d, "RFP") == "Alexa 594" and fluorophore_for(d, "nuclei (Hoechst 33342)") == "Hoechst 33342"
    assert check(d) == ([], [])
    # a secondary against a host no primary has is pointed out (e.g. anti-guinea pig with a goat primary)
    d["primary_antibodies"][1]["host"] = "goat"
    d["secondary_antibodies"][1].update(target="gp", host="chicken")
    assert check(d)[1] == ["Secondary #2 binds 'guinea pig', but no primary antibody has that host "
                           "(primary hosts: chicken, goat)"]
    assert fluorophore_for(d, "beta3-tubulin") == ""                  # no matching secondary: left for the user


@pytest.fixture(scope="module")
def _tk():
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError as e:
        pytest.skip(f"no display ({e})")
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def tk_root(_tk):
    """One hidden window shared by the window tests (a 2nd Tk interpreter in the same run can fail to load ttk)."""
    yield _tk
    for w in _tk.winfo_children():
        w.destroy()


def test_notes_form_window(tmp_path, tk_root):
    from make_test_data import FILLED_NOTES
    from bigmip.notes import load, save
    from bigmip.notes_gui import NotesForm
    f = str(tmp_path / "s_histology.toml")
    chans = ["405_ch", "488_ch", "561_ch"]
    d = dict(FILLED_NOTES, dates={"staining_started": "10/12/26"},
             channels=[{"image_channel": "561_ch", "shows": "melanopsin"}])
    save(f, d)
    form = NotesForm(tk_root, str(tmp_path / "s.ims"), f, chans)      # cards with drop-downs fed by other cards
    got = form.collect()
    assert got["secondary_antibodies"][0]["target"] == "anti-chicken" and got["dates"]["staining_started"] == \
        "2026-10-12"
    assert [c["image_channel"] for c in got["channels"]] == chans
    form._auto_fluor(2)                                                # melanopsin -> the anti-chicken secondary
    assert form.vars[("channels", 2, "fluorophore")].get() == "Alexa 647"
    form.vars[("primary_incubation", None, "duration")].set("four")
    assert form.labels[("primary_incubation", None, "duration")].cget("style") == "Odd.TLabel"
    assert "1 thing(s) to look at" in form.status.cget("text") and form.dirty
    form.add_item("secondary_antibodies", {"target": "RFP", "host": "alpaca", "fluorophore": "Alexa 594"})
    form.vars[("dates", None, "imaged")].set("10/21/26")
    assert form.save() and not form.dirty
    saved = load(f)
    assert saved["dates"]["imaged"] == "2026-10-21" and saved["secondary_antibodies"][1]["target"] == "RFP"
    assert saved["channels"][2]["fluorophore"] == "Alexa 647" and saved["primary_incubation"]["duration"] == "four"


def test_app_notes_optional(tmp_path, tk_root):
    from bigmip.gui import App
    vol = synthetic_volume()
    p = str(tmp_path / "s.ims")
    write_ims(p, vol)
    app = App(tk_root, p)
    assert app.badge.cget("text").startswith("Histology notes: none yet. Optional, but the MIP will carry no")
    assert "--skip-notes" not in app.mip_args()
    app.notes_var.set(False)
    assert app.mip_args()[-1] == "--skip-notes"
    app.full_var.set(False)
    assert "--no-full" in app.mip_args()
    write_notes(str(tmp_path / "s_histology.toml"), ["405_ch", "488_ch", "561_ch"],
                primary_incubation__duration="four")
    app.set_image(p)
    assert app.badge.cget("text").endswith("fields filled in; 1 thing(s) to look at (tab 1, Check)")
    (tmp_path / "s_histology.toml").write_text('[sample]\nsample_id = ID1\n', encoding="utf-8")
    app.set_image(p)                                                   # a broken notes file does not stop the app
    assert app.notes_form is None and "could not be read" in app.badge.cget("text")


def test_unquoted_value_gives_clear_error(tmp_path):
    from bigmip.notes import load
    f = tmp_path / "bad_histology.toml"
    f.write_text('[sample]\nsample_id = ID1\n', encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        load(str(f))
    assert "quotes" in str(e.value)


def test_rename_and_undo(tmp_path):
    from bigmip.metadata import write_report
    from bigmip.notes import load
    from bigmip.rename import main as rename_main
    vol = synthetic_volume()
    p = str(tmp_path / "ID1_25X_s.ims")
    write_ims(p, vol)
    write_notes(str(tmp_path / "ID1_25X_s_histology.toml"), ["405_ch", "488_ch", "561_ch"])
    main([p, "--workers", "1", "--downsample", "2"])                 # outputs in ID1_25X_s_bigmip_output/
    assert (tmp_path / "ID1_25X_s_bigmip_output" / "ID1_25X_s_MIP.tif").exists()
    write_report(p)                                                    # report in the image's output folder
    (tmp_path / "ID1_25X_s_crop.ims").write_bytes(b"x")              # another image: must NOT be touched
    (tmp_path / "bigmip_output").mkdir()                               # an older shared output folder is covered too
    (tmp_path / "bigmip_output" / "ID1_25X_s_MIP_old.tif").write_bytes(b"x")
    rename_main([p, "--replace", "25X", "63X", "--yes"])
    new = tmp_path / "ID1_63X_s.ims"
    assert new.exists() and not os.path.exists(p)
    assert not (tmp_path / "ID1_25X_s_bigmip_output").exists()        # the image's own output folder moved along
    assert (tmp_path / "bigmip_output" / "ID1_63X_s_MIP_old.tif").exists()
    out = tmp_path / "ID1_63X_s_bigmip_output"
    assert (out / "ID1_63X_s_MIP.tif").exists() and (out / "ID1_63X_s_MIP_x2smaller.tif").exists()
    assert (out / "ID1_63X_s_histology.toml").exists() and (tmp_path / "ID1_63X_s_histology.toml").exists()
    md = (out / "ID1_63X_s_metadata.md").read_text(encoding="utf-8")    # remade under the new name
    assert "ID1_63X_s.ims" in md and "25X" not in md and not (out / "ID1_25X_s_metadata.md").exists()
    hist = load(str(tmp_path / "ID1_63X_s_histology.toml"))
    assert hist["file_history"]["renamed_from"].startswith("ID1_25X_s")
    assert (tmp_path / "ID1_25X_s_crop.ims").exists()                 # unrelated file untouched
    assert (tmp_path / "rename_log.csv").exists()
    import builtins
    orig = builtins.input
    builtins.input = lambda *_: "y"
    try:
        rename_main([str(new), "--undo"])
    finally:
        builtins.input = orig
    out = tmp_path / "ID1_25X_s_bigmip_output"                         # undo: folder and files back, in reverse order
    assert os.path.exists(p) and (out / "ID1_25X_s_MIP.tif").exists() and not (tmp_path / "ID1_63X_s_bigmip_output").exists()
    assert (tmp_path / "bigmip_output" / "ID1_25X_s_MIP_old.tif").exists()


def test_rename_reports_problems(tmp_path, monkeypatch):
    from bigmip.rename import do_rename, plan_rename
    p = tmp_path / "a.ims"
    p.write_bytes(b"x")
    (tmp_path / "a_metadata.md").write_text("a.ims", encoding="utf-8")
    (tmp_path / "b.ims").write_bytes(b"y")
    plan, old = plan_rename(str(p), "b")
    done, error = do_rename(plan, old, "b", assume_yes=True)          # new name taken: nothing renamed, explained
    assert done == [] and "already exist" in error and p.exists()
    real = os.rename

    def busy(o, n):                                                    # 2nd file open in another program
        if o.endswith(".md"):
            raise PermissionError(13, "The process cannot access the file because it is being used by another "
                                      "process")
        real(o, n)
    monkeypatch.setattr(os, "rename", busy)
    plan, old = plan_rename(str(p), "c")
    done, error = do_rename(plan, old, "c", assume_yes=True)
    assert len(done) == 1 and (tmp_path / "c.ims").exists()
    assert "open in another program" in error and "Undo puts them back" in error


def _log_rows(path):
    import csv
    with open(path, encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def test_change_log(tmp_path, monkeypatch):
    import copy
    from make_test_data import FILLED_NOTES
    from bigmip.notes import OUTSIDE, changes_path, load, render, save, track
    from bigmip.rename import main as rename_main
    vol = synthetic_volume()
    img = str(tmp_path / "ID1_25X_s.ims")
    write_ims(img, vol)
    f = str(tmp_path / "ID1_25X_s_histology.toml")
    log = changes_path(f)
    assert log == str(tmp_path / "ID1_25X_s_histology_changes.csv")
    d = copy.deepcopy(FILLED_NOTES)
    d["primary_antibodies"].append({"target": "beta3-tubulin", "host": "guinea pig", "dilution": "1:500"})
    save(f, d)                                                          # created: every filled field logged
    rows = _log_rows(log)
    assert {r["how"] for r in rows} == {"created"} and rows[0]["who"]
    assert ["Primary antibodies", "#2", "target", "", "beta3-tubulin"] in \
        [[r["section"], r["entry"], r["field"], r["old value"], r["new value"]] for r in rows]
    assert save(f, load(f)) is None and len(_log_rows(log)) == len(rows)   # saving unchanged notes logs nothing
    # an edit in the app
    d2 = load(f)
    d2["primary_incubation"]["duration"] = "3 nights"
    del d2["primary_antibodies"][0]                                     # remove antibody 1 of 2
    save(f, d2)
    new = _log_rows(log)[len(rows):]
    got = [[r["how"], r["section"], r["entry"], r["field"], r["old value"], r["new value"]] for r in new]
    assert ["bigmip app", "Primary incubation", "", "duration", "4 nights", "3 nights"] in got
    assert ["bigmip app", "Primary antibodies", "#1", "(whole entry removed)",
            "target: melanopsin, host: chicken, dilution: 1:10000, catalog: X1", ""] in got
    assert len(got) == 2                                                # antibody 2 is not reported as edited
    # an edit in a text editor is found the next time bigmip opens the notes
    d3 = load(f)
    d3["mounting"]["medium"] = "Vectashield"
    with open(f, "w", encoding="utf-8") as fh:
        fh.write(render(d3))
    n0 = len(_log_rows(log))
    logged = track(f)
    assert [r[2:] for r in logged] == [[OUTSIDE, "Mounting", "", "medium", "ProLong Glass", "Vectashield"]]
    assert track(f) == [] and len(_log_rows(log)) == n0 + 1             # logged once
    # a MIP adds a row naming the MIP; the change log is not copied into the output
    main([img, "--workers", "1", "--no-preview"])
    last = _log_rows(log)[-1]
    assert last["how"] == "MIP made with these notes" and last["new value"].endswith("ID1_25X_s_MIP.tif")
    # rename carries the log and the last-logged copy; old names inside the log are kept; the rename is logged
    rename_main([img, "--replace", "25X", "63X", "--yes"])
    log2 = str(tmp_path / "ID1_63X_s_histology_changes.csv")
    assert os.path.exists(log2) and os.path.exists(str(tmp_path / "ID1_63X_s_histology_lastlogged.toml"))
    rows2 = _log_rows(log2)
    assert "ID1_25X_s_MIP.tif" in rows2[-2]["new value"]                 # history unchanged
    assert rows2[-1]["how"] == "renamed ID1_25X_s -> ID1_63X_s" and rows2[-1]["section"] == "file history"
    assert not os.path.exists(str(tmp_path / "ID1_63X_s_bigmip_output" / "ID1_63X_s_histology_changes.csv"))
    # a log that can't be written (e.g. open in Excel) never stops a save; the change is logged later
    f2 = str(tmp_path / "b_histology.toml")
    save(f2, {"sample": {"sample_id": "B"}})
    import bigmip.notes as notes_mod
    real = notes_mod._write_log

    def locked(*a, **k):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(notes_mod, "_write_log", locked)
    save(f2, {"sample": {"sample_id": "B2"}})
    assert load(f2)["sample"]["sample_id"] == "B2"
    monkeypatch.setattr(notes_mod, "_write_log", real)
    late = track(f2)
    assert [r[2:] for r in late] == [[OUTSIDE, "Sample and animal", "", "sample_id", "B", "B2"]]


def test_change_log_starts_for_existing_notes(tmp_path):
    from bigmip.notes import changes_path, track
    f = str(tmp_path / "x_histology.toml")
    write_notes(f, ["a"])                                               # notes made before the change log existed
    rows = track(f)
    assert rows[0][2] == "change log started" and "earlier changes not recorded" in rows[0][7]
    assert os.path.exists(changes_path(f)) and track(f) == []


def test_no_full_size(tmp_path):
    vol = synthetic_volume()
    p = str(tmp_path / "s.ims")
    write_ims(p, vol)
    out = tmp_path / "o"
    with pytest.raises(SystemExit):                                     # nothing would be written
        main([p, "-o", str(out), "--no-full", "--skip-notes"])
    main([p, "-o", str(out), "--no-full", "--downsample", "4", "2", "--rgb", "--workers", "1", "--skip-notes"])
    assert not (out / "s_MIP.tif").exists()
    small, _, px2 = _read_composite(str(out / "s_MIP_x2smaller.tif"))
    assert np.array_equal(small, vol.max(1)[:, :vol.shape[2] // 2 * 2, :vol.shape[3] // 2 * 2]
                          .reshape(3, vol.shape[2] // 2, 2, vol.shape[3] // 2, 2).max((2, 4)))   # block max
    rgb = tifffile.imread(str(out / "s_MIP_x2smaller_RGB.tif"))         # picture from the largest copy
    assert rgb.shape[:2] == small.shape[1:] and not (out / "s_MIP_RGB.tif").exists()


def test_wheel_never_changes_fields(tk_root):
    from tkinter import ttk
    from bigmip.notes_gui import apply_style
    apply_style(tk_root)
    for cls in ("TCombobox", "TSpinbox"):
        assert tk_root.bind_class(cls, "<MouseWheel>") == ""
    cb = ttk.Combobox(tk_root, values=["a", "b", "c"])
    cb.pack()
    cb.set("a")
    cb.event_generate("<MouseWheel>", delta=-120, when="now")
    assert cb.get() == "a"


def test_one_output_folder_per_image(tmp_path):
    from bigmip.output import default_outdir
    vol = synthetic_volume()
    a, b = str(tmp_path / "a.ims"), str(tmp_path / "b.ims")
    write_ims(a, vol)
    write_ims(b, vol)
    for p in (a, b):
        main([p, "--workers", "2", "--no-preview", "--skip-notes"])
    assert default_outdir(a) == str(tmp_path / "a_bigmip_output")
    assert (tmp_path / "a_bigmip_output" / "a_MIP.tif").exists() and (tmp_path / "b_bigmip_output" / "b_MIP.tif").exists()
    assert not (tmp_path / "bigmip_output").exists()


def test_slow_file_warning_and_ticking_clock(tmp_path, monkeypatch, capsys):
    import time
    import bigmip.cli as cli
    vol = synthetic_volume()
    p = str(tmp_path / "s.ims")
    write_ims(p, vol)
    monkeypatch.setattr(cli, "read_speed", lambda path: 12.0)         # as measured for an online-only Drive file
    main([p, "-o", str(tmp_path / "o"), "--no-preview", "--skip-notes", "--workers", "1"])
    out = capsys.readouterr().out
    assert "WARNING: this file reads slowly (12 MB/s)" in out and "Available offline" in out
    monkeypatch.setenv("BIGMIP_GUI", "1")                             # the app's clock moves without progress
    bar = cli.StatusBar(1)
    bar.update(0, 0.0, "channel 1/1")
    time.sleep(2.5)
    bar.done()
    lines = [l for l in capsys.readouterr().out.splitlines() if l.startswith("@@progress 0.0000")]
    assert len(lines) >= 3 and lines[-1].split()[2] in ("2", "3")     # elapsed seconds keep counting


_SLEEPY = """
import os, sys, time
sys.path.insert(0, {repo!r})
from concurrent.futures import ProcessPoolExecutor
from bigmip.readers import _watch_parent
if __name__ == "__main__":
    ex = ProcessPoolExecutor(2, initializer=_watch_parent)
    pids = {{ex.submit(os.getpid).result() for _ in range(20)}}
    for _ in range(2):
        ex.submit(time.sleep, 120)
    print(" ".join(map(str, pids)), flush=True)
    time.sleep(120)
"""


def _alive(pid):
    if sys.platform.startswith("win"):
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x00100000, False, pid)      # SYNCHRONIZE
        if not h:
            return False
        try:
            return ctypes.windll.kernel32.WaitForSingleObject(h, 0) != 0     # 0 = exited
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def test_workers_exit_when_their_run_is_killed(tmp_path):
    import subprocess
    import time
    script = tmp_path / "sleepy.py"
    script.write_text(_SLEEPY.format(repo=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    proc = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True)
    pids = [int(x) for x in proc.stdout.readline().split()]
    assert pids and all(_alive(x) for x in pids)
    proc.kill()                                                         # like Stop / closing the app / a crash
    proc.wait()
    t = time.time()
    while any(_alive(x) for x in pids) and time.time() - t < 15:
        time.sleep(0.2)
    assert not any(_alive(x) for x in pids)


def test_new_file_resets_the_app(tmp_path, tk_root):
    from bigmip.gui import App
    from bigmip.output import default_outdir
    vol = synthetic_volume()
    a, b = str(tmp_path / "a.ims"), str(tmp_path / "b.ims")
    write_ims(a, vol)
    write_ims(b, vol)
    app = App(tk_root, a)
    app.full_var.set(False)
    app.rgb_var.set(True)
    app.bar_var.set("50")
    app.out_var.set(str(tmp_path / "elsewhere"))
    app.rn_a.set("x")
    app.log_line("old run output")
    app.set_image(b)
    assert app.full_var.get() and not app.rgb_var.get() and app.bar_var.get() == "0" and app.rn_a.get() == ""
    assert app.ds[2].get() and not app.ds[4].get() and not app.ds[8].get()          # default: a 2x smaller copy
    assert app.out_var.get() == default_outdir(b) and "-o" not in app.mip_args()
    assert "old run output" not in app.log.get("1.0", "end")


def test_zoom_regions(tmp_path):
    import json
    vol = synthetic_volume()
    p = str(tmp_path / "s.ims")
    write_ims(p, vol)
    st = open_stack(p)
    for reg in [(13, 211, 57, 400), (250, 300, 500, 520)]:            # crossing block edges, at the image corner
        y0, y1, x0, x1 = reg
        for w in (1, 2):                                               # in-process and parallel
            assert np.array_equal(st.max_projection(1, workers=w, block=128, region=reg), vol[1].max(0)[y0:y1, x0:x1])
    st.close()
    t = str(tmp_path / "f.ome.tif")
    v2 = synthetic_volume(nc=3, nz=5, ny=200, nx=260)
    write_ome_tiff(t, v2)
    st = open_stack(t)
    assert np.array_equal(st.max_projection(2, region=(10, 90, 20, 200)), v2[2].max(0)[10:90, 20:200])
    st.close()
    # --zoom X Y W H [LABEL] in microns (0.25 um pixels): 10, 20, 50 x 25 um = pixels x 40-240, y 80-180
    main([p, "--zoom", "10", "20", "50", "25", "cell 1", "--zoom", "100", "50", "30", "30", "--workers", "2",
          "--skip-notes"])
    out = tmp_path / "s_bigmip_output"
    a, md, px = _read_composite(str(out / "s_zoom_cell_1.tif"))
    assert np.array_equal(a, vol.max(1)[:, 80:180, 40:240]) and abs(px - 0.25) < 1e-6
    assert (out / "s_zoom_cell_1_bar10um.png").exists() and (out / "s_zoom_2.tif").exists()
    assert not (out / "s_MIP.tif").exists()                           # zoom mode makes no full MIP
    rec = json.loads((out / "s_zoom_boxes.json").read_text())
    assert [r["label"] for r in rec] == ["cell_1", "2"] and rec[0]["x_px"] == 40 and rec[0]["w_px"] == 200


def test_zoom_distance_from_onh(tmp_path):
    from bigmip.zoom import OnhDistance
    small = np.full((1, 200, 200), 10, np.uint16)                     # dim background
    small[0, 20:180, 20:40] = small[0, 160:180, 20:180] = small[0, 20:180, 160:180] = 1000   # a U of tissue
    d = OnhDistance(small, (1.0, 1.0), (1.0, 1.0), (30.0, 25.0))     # ONH at the top of the left arm
    straight, along = d((170.0, 25.0))                                # top of the right arm
    assert abs(straight - 140) < 1 and 380 < along < 470              # the path follows the U, not the gap
    straight, along = d((30.0, 100.0))                                # same arm: about the straight line
    assert abs(along - straight) < 10
    assert d((100.0, 25.0))[1] is None or d((100.0, 25.0))[1] >= 75   # off tissue: never shorter than straight


def test_zoom_onh_in_names_and_rename(tmp_path):
    import json
    from bigmip.rename import main as rename_main
    vol = synthetic_volume()
    p = str(tmp_path / "A_1.ims")
    write_ims(p, vol)
    main([p, "--zoom", "100", "30", "20", "20", "ONH", "--zoom", "10", "10", "20", "20", "peripheral",
          "--workers", "1", "--skip-notes"])
    out = tmp_path / "A_1_bigmip_output"
    rec = {r["label"]: r for r in json.loads((out / "A_1_zoom_boxes.json").read_text())}
    p_rec = rec["peripheral"]
    assert p_rec["from_onh_straight_um"] > 80 and p_rec["files"][0].startswith("A_1_zoom_peripheral_")
    assert "um-from-ONH" in p_rec["files"][0] and rec["ONH"]["from_onh_straight_um"] is None
    main([p, "--zoom", "50", "50", "10", "10", "peripheral", "--workers", "1", "--skip-notes"])   # ONH remembered
    assert "um-from-ONH" in json.loads((out / "A_1_zoom_boxes.json").read_text())[-1]["files"][0]
    rename_main([p, "--replace", "A_1", "B_1", "--yes"])
    new_out = tmp_path / "B_1_bigmip_output"
    assert (new_out / "B_1_zoom_ONH.tif").exists() and (new_out / "B_1_zoom_boxes.json").exists()


def test_app_zoom_command(tmp_path, tk_root):
    from bigmip.gui import App
    vol = synthetic_volume()
    p = str(tmp_path / "s.ims")
    write_ims(p, vol)
    app = App(tk_root, p)
    app.level_box.current(1)                                           # zooms are always full resolution
    args = app.mip_args(zoom=[dict(x=10, y=20, w=50, h=25, label="ONH")])
    assert args[args.index("--zoom"):args.index("--zoom") + 6] == ["--zoom", "10.00", "20.00", "50.00", "25.00",
                                                                     "ONH"]
    assert "--level" not in args and "--downsample" not in args and "--level" in app.mip_args()


def _batch_folder(tmp_path):
    """A folder (with a space in its name) of 2 good .ims, a damaged one, a TIFF, an old MIP lying next to them and a
    subfolder with one more image."""
    d = tmp_path / "my data"
    (d / "sub").mkdir(parents=True)
    vol = synthetic_volume()
    for name in ("a.ims", "b.ims", "sub/c.ims"):
        write_ims(str(d / name), vol)
    (d / "bad.ims").write_bytes(b"not an image")
    write_ome_tiff(str(d / "t.ome.tif"), synthetic_volume(nc=3, nz=3, ny=64, nx=80))
    (d / "a_MIP.tif").write_bytes(b"x")                                # made by an older bigmip: not an input
    return d


def test_batch_command_line(tmp_path):
    from bigmip.batch import expand_inputs, mip_files
    from bigmip.metadata import main as meta_main
    d = _batch_folder(tmp_path)
    found, problems = expand_inputs([str(d)])
    assert [os.path.basename(p) for p in found] == ["a.ims", "b.ims", "bad.ims", "t.ome.tif"] and not problems
    assert [os.path.basename(p) for p in expand_inputs([str(d / "*.ims")])[0]] == ["a.ims", "b.ims", "bad.ims"]
    assert len(expand_inputs([str(d)], recursive=True)[0]) == 5
    opts = ["--workers", "1", "--no-preview", "--skip-notes"]
    with pytest.raises(SystemExit) as e:                                # the damaged image fails; the others are made
        main([str(d)] + opts)
    assert e.value.code == 1
    assert mip_files(str(d / "a.ims")) and mip_files(str(d / "b.ims")) and mip_files(str(d / "t.ome.tif"))
    assert (d / "a_bigmip_output" / "a_metadata.md").exists()          # each image's report too
    import csv
    logs = sorted(d.glob("bigmip_batch_mip_*.csv"))
    rows = list(csv.DictReader(open(logs[-1], encoding="utf-8-sig")))
    assert [(os.path.basename(r["image"]), r["result"]) for r in rows] == [
        ("a.ims", "done"), ("b.ims", "done"), ("bad.ims", "failed"), ("t.ome.tif", "done")]
    before = os.path.getmtime(mip_files(str(d / "a.ims"))[0])
    lst = tmp_path / "list.txt"                                         # a list file, with the subfolder's image
    lst.write_text(f"# images\n{d / 'a.ims'}\n\n{d / 'sub' / 'c.ims'}\n", encoding="utf-8")
    main(["--list", str(lst), "--skip-done"] + opts)
    assert os.path.getmtime(mip_files(str(d / "a.ims"))[0]) == before and mip_files(str(d / "sub" / "c.ims"))
    with pytest.raises(SystemExit) as e:
        main([str(d), "--zoom", "1", "1", "5", "5"])
    assert "single file" in str(e.value.code)
    with pytest.raises(SystemExit):                                     # reports of a whole folder
        meta_main([str(d)])
    assert (d / "b_bigmip_output" / "b_metadata.md").exists() and sorted(d.glob("bigmip_batch_metadata_report_*.csv"))
    (d / "bigmip_output").mkdir()                                       # a MIP in the older shared folder counts too
    (d / "bigmip_output" / "bad_MIP.tif").write_bytes(b"x")
    assert mip_files(str(d / "bad.ims")) and len(expand_inputs([str(d)], recursive=True)[0]) == 5


def test_app_batch(tmp_path, tk_root, monkeypatch):
    import time
    from bigmip import gui
    from bigmip.batch import expand_inputs
    d = _batch_folder(tmp_path)
    paths = expand_inputs([str(d)])[0]
    asked = []
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: asked.append(a[1]) or True)
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda *a, **k: asked.append(a[1]))
    app = gui.App(tk_root)                                              # no image open: the batch works anyway
    app.batch_add(paths)
    app.batch_add(paths[:1])                                            # added twice: listed once
    assert len(app.b_tree.get_children()) == 4 and app.b_tree.set(paths[0], "notes") == "none"
    app.b_ds[4].set(True)
    args = app.batch_args()
    assert args[:4] == paths and args[args.index("--downsample") + 1:args.index("--downsample") + 3] == ["2", "4"]
    assert "--skip-done" in args and "--workers" in args
    app.batch_start()                                                   # the real thing, as a background run
    t = time.time()
    while app.proc and time.time() - t < 120:
        tk_root.update()
        time.sleep(0.05)
    tk_root.update()
    st = {os.path.basename(p): app.b_tree.set(p, "status") for p in paths}
    assert st == {"a.ims": "done", "b.ims": "done", "bad.ims": "FAILED (see log)", "t.ome.tif": "done"}, st
    assert app.b_tree.set(paths[0], "mip") == "yes" and "3 done, 0 skipped, 1 failed" in app.prog_label.cget("text")
    assert app.batch_log and os.path.exists(app.batch_log) and "Make MIPs of 4 image(s)" in asked[0]
    app.batch_start()                                                   # again: the 3 made are skipped
    t = time.time()
    while app.proc and time.time() - t < 120:
        tk_root.update()
        time.sleep(0.05)
    tk_root.update()
    assert "skipping 3 that already have one" in asked[-1]
    assert [app.b_tree.set(p, "status") for p in paths].count("skipped (has a MIP)") == 3
    app.proc, app.what = object(), "Batch MIPs"                         # a batch running: opening an image keeps it
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: pytest.fail("asked to stop the batch"))
    app.log_line("batch output")
    app.set_image(paths[0])
    assert app.proc is not None and "batch output" in app.log.get("1.0", "end")
    app.proc = None


def test_batch_luts_by_channel_name(tmp_path, tk_root, monkeypatch):
    """Colors, contrast and gamma given by channel name fit every image of a batch; an image without that channel
    gets a note, not a failure. In the app they are copied from the open image's Make MIP settings."""
    from bigmip import gui
    from bigmip.colors import per_channel
    assert per_channel("405=blue,2=red", ["405_a", "488_b"]) == {0: "blue", 1: "red"}
    assert per_channel("auto,,100-500", ["a", "b", "c"]) == {0: "auto", 2: "100-500"}
    with pytest.raises(ValueError):
        per_channel("638=gray", ["405_a"])
    assert per_channel("638=gray", ["405_a"], strict=False) == {}
    d = _batch_folder(tmp_path)
    a, t = str(d / "a.ims"), str(d / "t.ome.tif")                     # channels 405_ch.. and 405_test..
    with pytest.raises(SystemExit) as e:                                # one image: a missing channel is an error
        main([a, "--colors", "638=gray", "--skip-notes"])
    assert "no channel matches '638'" in str(e.value.code)
    main([a, t, "--colors", "405=magenta,488=#00ffff,638=gray", "--ranges", "488=100-500,561=auto",
          "--gamma", "561=0.5", "--workers", "1", "--skip-notes", "--rgb"])           # a batch: 638 just noted
    for img, stem in ((a, "a"), (t, "t.ome")):
        arr, md, _ = _read_composite(os.path.join(d, f"{stem}_bigmip_output", f"{stem}_MIP.tif"))
        assert tuple(md["LUTs"][0][:, -1]) == (255, 0, 255) and tuple(md["LUTs"][1][:, -1]) == (0, 255, 255)
        assert md["Ranges"][2:4] == (100.0, 500.0)                   # the same contrast in both images
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda *x, **k: None)
    app = gui.App(tk_root, a)
    app.chan_rows[1]["color"] = "#00ffff"                               # set in the Make MIP tab
    app.chan_rows[1]["mode"].set("custom")
    app.chan_rows[1]["lo"].set("100")
    app.chan_rows[1]["hi"].set("500")
    app.chan_rows[2]["gamma"].set("0.7")
    app.batch_add([a, t])
    app.batch_lut_from_open()
    assert [x["key"] for x in app.b_chans] == ["405", "488", "561"] and app.b_lut.get() == "same"
    args = app.batch_args()
    cols = args[args.index("--colors") + 1]
    assert cols.startswith("405=#") and "488=#00ffff" in cols and args[args.index("--ranges") + 1] == "488=100-500"
    assert args[args.index("--gamma") + 1] == "561=0.7"
    app.b_chans[0]["mode"].set("fixed")                                 # fixed without numbers: caught before starting
    app.b_chans[0]["lo"].set("")
    assert "needs a low and a high" in app._batch_lut_problem()
    app.b_lut.set("own")
    assert "--colors" not in app.batch_args() and app._batch_lut_problem() is None
    app.batch_lut_from_first()                                          # from the stored settings of the 1st image
    assert app.b_lut.get() == "same" and app.b_chans[2]["mode"].get() in ("from file", "auto")
