"""Validated IPP media dimensions and advertised media profiles, in millimetres."""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

# Existing public profile IDs remain stable.
ROLLS = {"A4": (210, 297), "Letter": (215.9, 279.4), "4x6": (101.6, 152.4),
         "62x100": (62, 100), "29x90": (29, 90)}

_NUMBER = r"[0-9]{1,4}(?:\.[0-9]{1,4})?"
_SIZE = re.compile(rf"({_NUMBER})x({_NUMBER})(mm|in)?", re.I)
_FIXED = re.compile(rf"(?:^|_)({_NUMBER})x({_NUMBER})(mm|in)$", re.I)
_RANGE = re.compile(rf"^(?:roll|custom)_(min|max)_({_NUMBER})x({_NUMBER})(mm|in)$", re.I)
_ALIASES = {"a4": "A4", "iso_a4": "A4", "letter": "Letter", "na_letter": "Letter",
            "na_index-4x6": "4x6"}


def _format(value):
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _values(width, length, unit=None):
    try:
        w, h = Decimal(width), Decimal(length)
        if unit and unit.lower() == "in":
            w, h = w * Decimal("25.4"), h * Decimal("25.4")
        # IPP dimensions use hundredths of a millimetre.
        w, h = (n.quantize(Decimal(".01"), rounding=ROUND_HALF_UP) for n in (w, h))
        return float(w), float(h)
    except (InvalidOperation, ValueError):
        return None


def _safe(size):
    return bool(size and 12 <= size[0] <= 216 and 12 <= size[1] <= 1000
                and size[0] * size[1] <= 70000)


def dimensions(roll):
    if not isinstance(roll, str):
        raise ValueError("Unsupported media")
    if roll in ROLLS:
        return ROLLS[roll]
    raw = roll.removeprefix("roll-")
    match = _SIZE.fullmatch(raw)
    if not match or match[3] or any("." in n and len(n.split(".")[1]) > 2 for n in match.groups()[:2]):
        raise ValueError("Unsupported media")
    size = _values(match[1], match[2])
    if not _safe(size) or raw != f"{_format(size[0])}x{_format(size[1])}":
        raise ValueError("Unsupported media")
    return size


def _special(name):
    """Sheet and inch-label profiles have special layout rules."""
    if not isinstance(name, str):
        return None
    lower = name.lower()
    if lower in _ALIASES:
        return _ALIASES[lower]
    for prefix, profile in (("iso_a4_", "A4"), ("na_letter_", "Letter"),
                            ("na_index-4x6_", "4x6")):
        if lower.startswith(prefix):
            match = _FIXED.search(name)
            if match and _values(*match.groups()) == ROLLS[profile]:
                return profile
    return None


def _fixed_size(name):
    if not isinstance(name, str) or _RANGE.fullmatch(name):
        return None
    lower = name.lower()
    if lower in _ALIASES:
        return ROLLS[_ALIASES[lower]]
    match = _FIXED.search(name)
    if not match:
        return None
    size = _values(*match.groups())
    return size if _safe(size) else None


def roll_range(names):
    """Return one advertised continuous range, if both bounds are present."""
    ranges = {"roll": {}, "custom": {}}
    for name in names:
        if not isinstance(name, str):
            continue
        match = _RANGE.fullmatch(name)
        if match:
            family = name.partition("_")[0].lower()
            ranges[family].setdefault(match[1].lower(), _values(*match.groups()[1:]))
    bounds = ranges["roll"] or ranges["custom"]
    if not bounds.get("min") or not bounds.get("max"):
        return None
    (a, b), (c, d) = bounds["min"], bounds["max"]
    if not (0 < a <= c and 0 < b <= d):
        return None
    a, b, c, d = max(12, a), max(12, b), min(216, c), min(1000, d)
    if a > c or b > d or a * b > 70000:
        return None
    return dict(min_width=a, max_width=c, min_length=b, max_length=d)


def media_name(roll, names):
    try:
        size = dimensions(roll)
    except (ValueError, TypeError):
        return None
    if roll.startswith("roll-"):
        bounds = roll_range(names)
        if bounds and (bounds["min_width"] <= size[0] <= bounds["max_width"]
                       and bounds["min_length"] <= size[1] <= bounds["max_length"]):
            return f"custom_{_format(size[0])}x{_format(size[1])}mm"
        return None
    if roll in ("A4", "Letter", "4x6"):
        return next((name for name in names if _special(name) == roll), None)
    return next((name for name in names if not _special(name) and _fixed_size(name) == size), None)


def profiles(names):
    """List selectable fixed profiles. Continuous media is exposed by roll_range."""
    result = {}
    for name in names:
        size = _fixed_size(name)
        if not size:
            continue
        roll = _special(name) or f"{_format(size[0])}x{_format(size[1])}"
        result[roll] = None
    return list(result)


def loaded_sizes(attrs):
    """Report (width, length) in mm. A missing length confirms only the width."""
    sizes = []
    for item in attrs.get("media-col-ready", []):
        dimensions_mm = item.get("media-size", {})
        x = dimensions_mm.get("x-dimension", 0)
        y = dimensions_mm.get("y-dimension", 0)
        if x > 0 and y > 0:
            sizes.append((x / 100, y / 100))
            continue
        name = item.get("media-size-name") or item.get("media-key")
        size = _fixed_size(name)
        if size:
            sizes.append(size)
        elif x > 0 and y == 0:
            sizes.append((x / 100, None))
    flat = [size for name in attrs["media-ready"] if (size := _fixed_size(name))]
    # A specific flat keyword can complete a width-only collection.
    if flat and sizes and all(h is None for w, h in sizes):
        matches = [size for size in flat if (size[0], None) in sizes]
        if matches:
            return matches, "media-ready"
    if sizes:
        return sizes, "media-col-ready"
    return (flat, "media-ready") if flat else ([], None)


def snmp_size(name):
    """Accept an explicit metric size or a width, never guess a length."""
    size = _fixed_size(name)
    if size:
        return size
    match = re.fullmatch(r"(\d{1,3}(?:\.\d{1,2})?)\s*(?:mm\s*)?[xX×]\s*(\d{1,4}(?:\.\d{1,2})?)\s*mm", name, re.I)
    if match:
        size = tuple(map(float, match.groups()))
        return size if _safe(size) else None
    width = re.fullmatch(r'(\d{1,3}(?:\.\d{1,2})?)\s*mm(?:\s*/\s*[\d.]+")?', name, re.I)
    if width and 12 <= float(width[1]) <= 216:
        return float(width[1]), None
    return None


def matches(roll, sizes):
    w, h = dimensions(roll)
    return any(w == x and (y is None or h == y) for x, y in sizes)


def describe(sizes):
    return [f"{w:g} × {h:g} mm" if h else f"{w:g} mm" for w, h in sizes]


def automatic_profile(names, sizes, length=None):
    """Resolve one loaded size, never a default or a merely supported size."""
    distinct = set(sizes)
    if len(distinct) != 1:
        return None
    width, height = distinct.pop()
    if height is not None:
        matches = [p for p in profiles(names) if dimensions(p) == (width, height)]
        return matches[0] if len(matches) == 1 else None
    if length is None or not _safe((width, length)):
        return None
    profile = f"roll-{_format(width)}x{_format(length)}"
    return profile if media_name(profile, names) else None
