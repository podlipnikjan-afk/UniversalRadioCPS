"""Izpis kanalov na A4, s pisavo velikosti 14 pt."""
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

DPI = 150
PAGE = (1240, 1754)
FONT_SIZE = round(14 * DPI / 72)
MARGIN = 70
ROW_HEIGHT = 59
COLUMNS = (82, 326, 190, 190, 312)


def printable_tones(receive, transmit):
    if receive == transmit:
        return str(receive or "")
    return " / ".join(part for part in (f"Sprejem {receive}" if receive else "",
                                         f"Oddaja {transmit}" if transmit else "") if part)


def save(path: Path, model: str, rows):
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    regular = ImageFont.truetype(str(fonts / "segoeui.ttf"), FONT_SIZE)
    bold = ImageFont.truetype(str(fonts / "segoeuib.ttf"), FONT_SIZE)
    rows = list(rows)
    per_page = (PAGE[1] - 2 * MARGIN - 2 * ROW_HEIGHT) // ROW_HEIGHT
    with path.open("x+b") as stream:
        for start in range(0, max(1, len(rows)), per_page):
            image = Image.new("RGB", PAGE, "white")
            draw = ImageDraw.Draw(image)
            draw.text((MARGIN, MARGIN), f"Kanali · {model}", font=bold, fill="black")
            for index, row in enumerate([
                ("Št.", "Ime", "Sprejem (MHz)", "Oddaja (MHz)", "Ton"),
                *rows[start:start + per_page],
            ]):
                y = MARGIN + (index + 1) * ROW_HEIGHT
                draw.line((MARGIN, y, PAGE[0] - MARGIN, y), fill="gray")
                x = MARGIN
                font = bold if index == 0 else regular
                for value, width in zip(row, COLUMNS):
                    value = str(value)
                    if font.getlength(value) > width - 18:
                        while font.getlength(value + "…") > width - 18:
                            value = value[:-1]
                        value += "…"
                    draw.text((x + 8, y + 10), value, font=font, fill="black")
                    x += width
            stream.seek(0)
            image.save(stream, format="PDF", resolution=DPI, append=bool(start))
