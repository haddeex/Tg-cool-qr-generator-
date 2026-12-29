"""Business cards and printable QR posters at 300 DPI."""
import io
import re
from pathlib import Path

import qrcode
from PIL import Image, ImageDraw, ImageFont, ImageOps
from qrcode.constants import ERROR_CORRECT_M

FONTS = Path(__file__).parent / "fonts"

# name: (top colour, bottom colour, text, accent, premium)
THEMES = {
    "gold": ("#0A0A0A", "#0A0A0A", "#FFFFFF", "#FFD700", False),
    "minimal": ("#FFFFFF", "#FFFFFF", "#111111", "#D62839", False),
    "ocean": ("#0F2027", "#2C5364", "#FFFFFF", "#00E5FF", True),
    "royal": ("#1B1035", "#3A1C71", "#FFFFFF", "#E0AAFF", True),
    "emerald": ("#F4FBF7", "#D5F0E2", "#0B3D2E", "#0A7D45", True),
}


def _write(draw, xy, text, size, colour, width, bold=False, anchor="la"):
    """Shrink, then truncate, so text never leaves its box."""
    if not text:
        return
    path = str(FONTS / f"Poppins-{'Bold' if bold else 'Regular'}.ttf")
    font = ImageFont.truetype(path, size)
    while size > 20 and draw.textlength(text, font=font) > width:
        size -= 2
        font = ImageFont.truetype(path, size)
    while len(text) > 2 and draw.textlength(text, font=font) > width:
        text = text[:-2] + "…"
    draw.text(xy, text, font=font, fill=colour, anchor=anchor)


def _canvas(size, top, bottom):
    fade = Image.linear_gradient("L").resize(size)
    return Image.composite(Image.new("RGB", size, bottom), Image.new("RGB", size, top), fade)


def _qr(data, side):
    q = qrcode.QRCode(error_correction=ERROR_CORRECT_M, border=3)
    q.add_data(data)
    q.make(fit=True)
    q.box_size = max(1, side // (q.modules_count + 6))
    code = q.make_image().get_image().convert("RGB")
    tile = Image.new("RGB", (side, side), "white")
    tile.paste(code, ((side - code.width) // 2,) * 2)
    return tile


def vcard(name, title, company, phone, email, web):
    def esc(s):
        return re.sub(r"([\\;,])", r"\\\1", s)

    rows = [("TITLE", title), ("ORG", company), ("TEL", phone), ("EMAIL", email), ("URL", web)]
    body = "".join(f"{key}:{esc(value)}\n" for key, value in rows if value)
    return f"BEGIN:VCARD\nVERSION:3.0\nN:{esc(name)};;;;\nFN:{esc(name)}\n{body}END:VCARD"


def card(info, theme="gold", logo=None):
    """Return (front, back) for a 3.5 x 2 inch card."""
    name, title, company, phone, email, web = info
    top, bottom, ink, accent, _ = THEMES[theme]
    front = _canvas((1050, 600), top, bottom)
    d = ImageDraw.Draw(front)
    d.rectangle((0, 0, 16, 600), fill=accent)
    _write(d, (70, 60), name, 62, ink, 560, True)
    _write(d, (70, 150), title, 30, accent, 560)
    _write(d, (70, 200), company, 32, ink, 560, True)
    lines = [x for x in (phone, email, web) if x]
    for i, line in enumerate(lines):
        y = 540 - 54 * (len(lines) - i)
        d.ellipse((72, y + 14, 86, y + 28), fill=accent)
        _write(d, (105, y), line, 28, ink, 530)
    d.rounded_rectangle((662, 102, 998, 438), 24, fill="white", outline=accent, width=4)
    front.paste(_qr(vcard(*info), 310), (675, 115))
    _write(d, (830, 462), "Scan to save contact", 22, ink, 330, anchor="ma")

    back = _canvas((1050, 600), top, bottom)
    d = ImageDraw.Draw(back)
    middle = 280
    if logo:
        mark = ImageOps.contain(logo.convert("RGBA"), (420, 200))
        back.paste(mark, ((1050 - mark.width) // 2, 80), mark)
        middle = 370
    _write(d, (525, middle), company or name, 76, ink, 920, True, "mm")
    d.rounded_rectangle((465, middle + 66, 585, middle + 74), 4, fill=accent)
    _write(d, (525, middle + 125), web or title, 30, accent, 900, anchor="mm")
    return front, back


def poster(heading, data, title, note, footer, theme="gold"):
    """A6 printable poster with one large QR."""
    top, bottom, ink, accent, _ = THEMES[theme]
    img = _canvas((1240, 1748), top, bottom)
    d = ImageDraw.Draw(img)
    _write(d, (620, 190), heading, 130, accent, 1100, True, "mm")
    _write(d, (620, 345), title, 68, ink, 1100, True, "mm")
    d.rounded_rectangle((170, 450, 1070, 1350), 50, fill="white", outline=accent, width=8)
    img.paste(_qr(data, 840), (200, 480))
    _write(d, (620, 1460), note, 48, ink, 1100, anchor="mm")
    _write(d, (620, 1610), footer, 38, accent, 1100, anchor="mm")
    return img


def png(img):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def pdf(*pages):
    buf = io.BytesIO()
    pages[0].save(buf, "PDF", resolution=300, save_all=True, append_images=list(pages[1:]))
    return buf.getvalue()
