"""Channel colors: parsing user input, reading colors stored in files, and building ImageJ LUTs."""
import re

import numpy as np

NAMED = {
    "red": (1, 0, 0), "green": (0, 1, 0), "blue": (0, 0, 1),
    "cyan": (0, 1, 1), "magenta": (1, 0, 1), "yellow": (1, 1, 0),
    "gray": (1, 1, 1), "grey": (1, 1, 1), "white": (1, 1, 1),
    "orange": (1, 0.5, 0),
}

# Used only when a file stores no usable color: typical color by excitation laser line (nm).
BY_WAVELENGTH = [(420, "blue"), (530, "green"), (620, "red"), (10_000, "magenta")]


def parse_color(text):
    """'red', 'magenta', '#ff8000' or 'ff8000' -> (r, g, b) floats in 0..1."""
    t = text.strip().lower()
    if t in NAMED:
        return tuple(float(v) for v in NAMED[t])
    h = t.lstrip("#")
    if re.fullmatch(r"[0-9a-f]{6}", h):
        return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    raise ValueError(f"unknown color '{text}' (use a name like {', '.join(NAMED)} or a hex code like #ff8000)")


def color_from_wavelength(text):
    """Guess a color from a channel name or wavelength string such as '488_GFP' or '561 nm'."""
    m = re.search(r"(\d{3})", text or "")
    if not m:
        return None
    nm = int(m.group(1))
    for limit, name in BY_WAVELENGTH:
        if nm < limit:
            return NAMED[name]
    return None


RED_NM, FAR_RED_NM = 530, 620   # laser lines 530-619 nm (532, 561, 568, 594) = red; 620 nm and up = far red


def _band(name):
    """'red', 'far red' or None, from the laser line in the channel name (or a dye / protein name)."""
    t = (name or "").lower()
    m = re.search(r"(\d{3})", t)
    nm = int(m.group(1)) if m else None
    if (nm and FAR_RED_NM <= nm < 1000) or re.search(r"cy5|far[\s_-]*red|draq5", t):
        return "far red"
    if (nm and RED_NM <= nm < FAR_RED_NM) or re.search(r"rfp|cherry|tomato|dsred|cy3|texas", t):
        return "red"
    return None


def is_far_red(name):
    """'638_Cy5_CF40_Zyla', 'Alexa 647', 'Cy5', 'far red' -> True."""
    return _band(name) == "far red"


def display_color(name, stored):
    """The color a channel starts with: the file's own, or a guess from the wavelength when it has none, except that
    red channels start pure red (microscope software often stores orange / yellow) and far-red channels magenta (the
    usual convention, distinct from red). A stored color that isn't red / orange / yellow, e.g. one chosen in Fiji, is
    kept."""
    band = _band(name)
    warm = stored is None or (stored[0] >= 0.5 and stored[2] <= 0.3)
    if band == "far red" and (stored is None or (warm and stored[1] <= 0.3)):
        return NAMED["magenta"]
    if band == "red" and warm:
        return NAMED["red"]
    return stored or color_from_wavelength(name)


def color_from_ome(value, bgr=False):
    """OME-XML Channel Color is a signed 32-bit int. The OME spec says RGBA (0xRRGGBBAA). Andor Fusion / Bitplane
    writers store a Windows-style 0x00BBGGRR value instead; the two cannot be told apart from the number alone, so
    the caller says which layout to use (see TiffStack: decided from the writer named in the OME-XML)."""
    v = int(value) & 0xFFFFFFFF
    if bgr:
        r, g, b = v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF
    else:
        r, g, b = (v >> 24) & 0xFF, (v >> 16) & 0xFF, (v >> 8) & 0xFF
    if r == g == b == 0:
        return None
    return (r / 255, g / 255, b / 255)


def per_channel(text, names, what="colors", strict=True):
    """A per-channel option (--colors, --ranges, --gamma): either a comma list in channel order ('blue,green,red') or
    assignments by channel number or by the start of the channel name ('1=blue,4=gray' or '405=blue,638=gray'), so
    the same settings fit every image with the same channels. Returns {channel index: value text}. A name that
    matches no channel is an error, or (strict=False, in a batch) skipped with a note."""
    items = [s.strip() for s in text.split(",")]
    if all("=" not in s for s in items):
        return {i: s for i, s in enumerate(items) if s}
    out = {}
    for s in items:
        if not s:
            continue
        if "=" not in s:
            raise ValueError(f"--{what}: give either a list in channel order or CHANNEL=VALUE items, not both "
                             f"('{text}')")
        key, val = (p.strip() for p in s.split("=", 1))
        if key.isdigit() and 1 <= int(key) <= len(names):      # small number = channel number (1-based)
            hits = [int(key) - 1]
        else:                                                    # otherwise = start of the channel name, e.g. 405
            hits = [i for i, n in enumerate(names) if n.lower().startswith(key.lower())]
        if not hits:
            if strict:
                raise ValueError(f"--{what}: no channel matches '{key}' (channels: {names})")
            print(f"  note: --{what}: this image has no channel '{key}' (it has {', '.join(names)})")
        for i in hits:
            out[i] = val
    return out


def parse_color_list(text, names, strict=True):
    """'--colors' option (see per_channel). Returns {channel index: rgb}."""
    return {i: parse_color(v) for i, v in per_channel(text, names, "colors", strict).items()}


def imagej_lut(rgb):
    """(3, 256) uint8 LUT ramping from black to the given color, as ImageJ expects."""
    ramp = np.arange(256, dtype=np.float64)
    return np.stack([(ramp * c).round().astype(np.uint8) for c in rgb])
