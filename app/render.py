"""Draws a label. The preview and the print job both use the image returned by render()."""
import re
from dataclasses import dataclass, field
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

from .labels import is_continuous, is_red, is_round

DPI = 300
FONT_DIR = "/usr/share/fonts/opentype/noto/"
TC_INDEX = 3  # face order in the .ttc files: JP, KR, SC, TC, HK

MIN_LENGTH = 150  # dots; the printer's minimum
MAX_LENGTH_MM = 300  # stops a typing mistake from using up a roll
MIN_LENGTH_MM = 20
MIN_PT, MAX_PT = 6, 200
AUTO_MAX_PT = 72
AUTO_WRAP_PT = 14  # auto size keeps your own line breaks unless the text would be smaller than this
SECOND_RATIO = 0.6  # auto size of the second area, relative to the first

LINE_HEIGHT, BASELINE = 1.2, 0.95  # in ems
AREA_GAP = 20
LINE_WIDTH = 5

_OPEN = "「『（《〈【〔“‘"
_CLOSE = "，。、！？：；」』）》〉】〕”’…"
_CJK = "\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\U00020000-\U0003ffff"
_TOKENS = re.compile(rf"[{_OPEN}]*[{_CJK}][{_CLOSE}]*|\s+|[^\s{_CJK}]+")


def dots(mm):
    return round(mm / 25.4 * DPI)


def pt_to_dots(pt):
    return round(pt / 72 * DPI)


@dataclass
class Area:
    text: str
    size_pt: float | None = None  # None = auto
    align: str = "center"
    bold: bool = False
    red: bool = False  # only on the black/red roll; black on any other label
    red_chars: list | None = None  # one flag per non-space character, to make only part of the text red


@dataclass
class Spec:
    label: object
    areas: list
    divider: bool = False
    border: bool = False
    along: bool = False  # text runs along the tape instead of across it
    length_mm: float | None = None  # continuous tape only; None = auto


@dataclass
class Result:
    image: Image.Image  # reading orientation, only pure black, white and red dots; mode "L", or "RGB" if there is red
    warnings: list = field(default_factory=list)
    empty: bool = False


@lru_cache(maxsize=256)
def get_font(size, bold):
    name = "NotoSansCJK-Bold.ttc" if bold else "NotoSansCJK-Regular.ttc"
    return ImageFont.truetype(FONT_DIR + name, size, index=TC_INDEX)


def wrap(text, font, width):
    """Wrap to width. Returns (lines, True if a single word had to be split)."""
    out, split_word = [], False
    for para in text.split("\n"):
        if font.getlength(para) <= width:
            out.append(para)
            continue
        line = ""
        for token in _TOKENS.findall(para):
            if font.getlength((line + token).rstrip()) <= width:
                line += token
                continue
            if line.strip():
                out.append(line.rstrip())
            line = "" if token.isspace() else token
            while len(line) > 1 and font.getlength(line) > width:
                split_word = True
                cut = len(line) - 1
                while cut > 1 and font.getlength(line[:cut]) > width:
                    cut -= 1
                out.append(line[:cut])
                line = line[cut:]
        out.append(line.rstrip())
    return out, split_word


def parse_marks(text):
    """Split text with [[red parts]] into plain text and a red flag per non-space character."""
    plain, flags = "", []
    for i, part in enumerate(re.split(r"\[\[(.*?)\]\]", text, flags=re.S)):
        plain += part
        flags += [i % 2 == 1] * sum(not c.isspace() for c in part)
    return plain, flags


def colour_runs(line, flags):
    """Split a line into (start, end, red) runs, taking one flag per non-space character.
    Wrapping only ever drops spaces, so the flags stay in step across lines."""
    runs = []
    for i, char in enumerate(line):
        red = runs[-1][2] if runs else False
        if not char.isspace():
            red = next(flags)
        if runs and runs[-1][2] == red:
            runs[-1][1] = i + 1
        else:
            runs.append([i, i + 1, red])
    return runs


def block_height(lines, size):
    return round(len(lines) * size * LINE_HEIGHT)


def _largest(low, high, fits):
    """Largest size in low..high that fits, or None."""
    best = None
    while low <= high:
        mid = (low + high) // 2
        if fits(mid):
            best, low = mid, mid + 1
        else:
            high = mid - 1
    return best


def auto_size(area, width, height, cap):
    lines = area.text.split("\n")
    low = pt_to_dots(MIN_PT)
    cap = max(low, cap)

    def fits_unwrapped(size):
        font = get_font(size, area.bold)
        return block_height(lines, size) <= height and all(font.getlength(l) <= width for l in lines)

    def fits_wrapped(size):
        wrapped, split_word = wrap(area.text, get_font(size, area.bold), width)
        return not split_word and block_height(wrapped, size) <= height

    size = _largest(low, cap, fits_unwrapped)
    wrap_cap = min(cap, pt_to_dots(AUTO_WRAP_PT))
    if size is None or size < wrap_cap:
        size = max(size or low, _largest(low, wrap_cap, fits_wrapped) or low)
    return size


def _sizes(areas, width, height, height_is_fixed):
    """Font size in dots for each area."""
    sizes = [pt_to_dots(a.size_pt) if a.size_pt else None for a in areas]
    remaining = height
    for area, size in zip(areas, sizes):
        if size:
            remaining -= block_height(wrap(area.text, get_font(size, area.bold), width)[0], size)
    remaining = max(1, remaining)
    both_auto = sizes.count(None) == 2
    for i, area in enumerate(areas):
        if sizes[i]:
            continue
        cap = pt_to_dots(AUTO_MAX_PT)
        share = remaining
        if both_auto and height_is_fixed:
            share = remaining * (SECOND_RATIO if i == 0 else 1 - SECOND_RATIO)
        if i == 1:
            cap = min(cap, round(sizes[0] * SECOND_RATIO))
        sizes[i] = auto_size(area, width, share, cap)
    return sizes


def render(spec):
    label = spec.label
    tape, die_length = label.dots_printable
    warnings = []

    if is_continuous(label):
        max_length = dots(MAX_LENGTH_MM) - 2 * label.feed_margin
        length = None
        if spec.length_mm:
            # The printer adds a blank feed margin at both ends; include it in the requested length.
            length = min(max_length, max(MIN_LENGTH, dots(spec.length_mm) - 2 * label.feed_margin))
    else:
        max_length = length = die_length
    W, H = (length, tape) if spec.along else (tape, length)

    short = min(tape, length or tape)
    area_gap = min(AREA_GAP, round(short * 0.05))
    pad = min(34, round(short * 0.12)) if spec.border else 10
    if is_round(label):
        pad = round(tape * 0.16)
    box_w = (W or max_length) - 2 * pad
    box_h = (H or max_length) - 2 * pad

    areas = [a for a in spec.areas if a.text.strip()]
    gap = 0
    if len(areas) == 2:
        gap = area_gap + (area_gap + LINE_WIDTH if spec.divider else 0)

    blocks = []
    if areas:
        for area, size in zip(areas, _sizes(areas, box_w, box_h - gap, H is not None)):
            font = get_font(size, area.bold)
            lines, _ = wrap(area.text, font, box_w)
            blocks.append((area, size, font, lines))

    text_w = max((f.getlength(l) for _, _, f, lines in blocks for l in lines), default=0)
    text_h = sum(block_height(lines, size) for _, size, _, lines in blocks) + gap
    if text_w > box_w or text_h > box_h:
        warnings.append("The text doesn't fit and will be cut off. Use a smaller or auto font size.")

    if W is None:
        W = min(max_length, max(MIN_LENGTH, int(text_w) + 1 + 2 * pad))
    if H is None:
        H = min(max_length, max(MIN_LENGTH, text_h + 2 * pad))

    image = Image.new("L", (W, H), 255)
    draw = ImageDraw.Draw(image)
    red_image = Image.new("L", (W, H), 255)
    red_draw = ImageDraw.Draw(red_image)
    y = (H - text_h) / 2 if text_h <= H - 2 * pad else pad
    for i, (area, size, font, lines) in enumerate(blocks):
        if i:
            if spec.divider:
                top = round(y + area_gap)
                draw.rectangle((pad, top, W - pad - 1, top + LINE_WIDTH - 1), fill=0)
            y += gap
        flags = iter(area.red_chars or [])
        mixed = is_red(label) and not area.red and any(area.red_chars or [])
        for line in lines:
            spare = W - 2 * pad - font.getlength(line)
            x = pad + spare * {"left": 0, "center": 0.5, "right": 1}[area.align]
            runs = colour_runs(line, flags) if mixed else [(0, len(line), area.red and is_red(label))]
            for start, end, red in runs:
                at = (round(x + font.getlength(line[:start])), round(y + size * BASELINE))
                (red_draw if red else draw).text(at, line[start:end], font=font, fill=0, anchor="ls")
            y += size * LINE_HEIGHT

    if spec.border:
        edge = (2, 2, W - 3, H - 3)
        if is_round(label):
            draw.ellipse(edge, outline=0, width=LINE_WIDTH)
        else:
            draw.rounded_rectangle(edge, radius=min(36, round(short * 0.13)), outline=0, width=LINE_WIDTH)

    # The print head has no greys. Threshold here so the preview shows the exact dots.
    image = image.point(lambda v: 0 if v < 128 else 255)
    red_mask = red_image.point(lambda v: 255 if v < 128 else 0)
    if red_mask.getbbox():
        image = image.convert("RGB")
        image.paste((255, 0, 0), mask=red_mask)
    return Result(image, warnings, empty=not areas)
