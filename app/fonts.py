"""Text in Noto Sans CJK TC, with Symbola filling in icons and emoji."""
import re
from functools import lru_cache
from itertools import groupby

from fontTools.ttLib import TTFont
from PIL import ImageFont

NOTO = "/usr/share/fonts/opentype/noto/NotoSansCJK-{}.ttc"
TC_INDEX = 3  # face order in the .ttc files: JP, KR, SC, TC, HK
SYMBOLA = "/usr/share/fonts/truetype/ancient-scripts/Symbola_hint.ttf"

# The icon picker, in display order.
ICONS = {
    "⛔": "No entry", "🚫": "Prohibited", "⚠": "Warning", "❗": "Important", "❓": "Question", "⚡": "Electricity",
    "🔥": "Hot, fire", "❄": "Frozen, cold", "☠": "Poison", "☣": "Biohazard", "☢": "Radiation", "🚭": "No smoking",
    "🚯": "No littering", "🚱": "Not drinking water", "🔞": "Over 18 only", "♿": "Accessible",
    "✔": "Tick", "✖": "Cross", "☐": "Empty box", "☑": "Ticked box", "★": "Star", "❤": "Heart",
    "⬅": "Left", "➡": "Right", "⬆": "Up", "⬇": "Down",
    "🔒": "Locked", "🔓": "Unlocked", "🔑": "Key", "💡": "Light", "🔌": "Plug", "🔋": "Battery", "🔧": "Spanner",
    "🔨": "Hammer", "✂": "Scissors", "📌": "Pin", "🏠": "Home", "🚪": "Door", "🛏": "Bed", "🚿": "Shower",
    "🚽": "Toilet", "🗑": "Bin", "♻": "Recycle", "📦": "Parcel", "✉": "Mail", "☎": "Phone", "📷": "Camera",
    "💻": "Computer", "🖨": "Printer", "🎁": "Gift", "📅": "Date", "⏰": "Time", "💊": "Medicine", "👶": "Baby",
    "🐶": "Dog", "🐱": "Cat", "🌱": "Plant", "🌿": "Herbs", "🌶": "Spicy", "🍎": "Fruit", "🥕": "Vegetables",
    "🍞": "Bread", "🥚": "Eggs", "🥛": "Milk", "🥩": "Meat", "🐟": "Fish", "🍵": "Tea", "☕": "Coffee", "🍷": "Wine",
}

# Invisible emoji modifiers (colour style, joiner, skin tone). Phones add them; neither font uses them.
_MODIFIERS = re.compile("[\ufe0e\ufe0f\u200d\U0001f3fb-\U0001f3ff]")


def _characters(path, index=0):
    with TTFont(path, fontNumber=index, lazy=True) as font:
        return frozenset(font.getBestCmap())


_NOTO_CHARS = _characters(NOTO.format("Regular"), TC_INDEX)
_SYMBOLA_CHARS = _characters(SYMBOLA)
# Noto has a few of the icons too. Take the picker's icons from Symbola so that they match, except its small star.
_PREFER_SYMBOLA = frozenset(map(ord, ICONS)) - {ord("★")}


def clean(text):
    return _MODIFIERS.sub("", text)


def uses_symbola(char):
    code = ord(char)
    return code in _SYMBOLA_CHARS and (code in _PREFER_SYMBOLA or code not in _NOTO_CHARS)


def unsupported(text):
    """Characters that neither font can draw, in order, without repeats."""
    return [c for c in dict.fromkeys(text)
            if not c.isspace() and ord(c) not in _NOTO_CHARS and ord(c) not in _SYMBOLA_CHARS]


class LabelFont:
    def __init__(self, size, bold):
        self.text = ImageFont.truetype(NOTO.format("Bold" if bold else "Regular"), size, index=TC_INDEX)
        self.symbols = ImageFont.truetype(SYMBOLA, size)

    def _parts(self, line):
        for symbols, chars in groupby(line, uses_symbola):
            yield self.symbols if symbols else self.text, "".join(chars)

    def getlength(self, line):
        return sum(font.getlength(part) for font, part in self._parts(line))

    def draw(self, draw, x, baseline, line):
        for font, part in self._parts(line):
            draw.text((round(x), round(baseline)), part, font=font, fill=0, anchor="ls")
            x += font.getlength(part)


@lru_cache(maxsize=256)
def get_font(size, bold):
    return LabelFont(size, bold)
