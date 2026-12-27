"""QR styles, payload builders, AI art blending and decoding."""
import base64
import io
import re
from urllib.parse import quote

import aiohttp
import qrcode
import zxingcpp
from PIL import Image, ImageColor, ImageDraw, ImageOps
from qrcode.constants import ERROR_CORRECT_H
from qrcode.image.styledpil import StyledPilImage
from qrcode.image.styles.moduledrawers.pil import (
    CircleModuleDrawer as Dot, GappedSquareModuleDrawer as Gap, HorizontalBarsDrawer as HBar,
    RoundedModuleDrawer as Round, SquareModuleDrawer as Square, VerticalBarsDrawer as VBar)
from qrcode.util import pattern_position

# name: (shape, gradient, colour1, colour2, background, premium_only)
STYLES = {
    "classic": (Square, None, "#000000", None, "#FFFFFF", False),
    "rounded": (Round, None, "#111111", None, "#FFFFFF", False),
    "dots": (Dot, None, "#14213D", None, "#FFFFFF", False),
    "gapped": (Gap, None, "#000000", None, "#FFFFFF", False),
    "vbars": (VBar, None, "#1B4332", None, "#FFFFFF", False),
    "hbars": (HBar, None, "#3A0CA3", None, "#FFFFFF", False),
    "sunset": (Round, "horizontal", "#AD1457", "#BF360C", "#FFFFFF", True),
    "ocean": (Dot, "vertical", "#01579B", "#004D40", "#FFFFFF", True),
    "galaxy": (Round, "radial", "#6A1B9A", "#0D1B4C", "#FFFFFF", True),
    "forest": (VBar, "diagonal", "#1B5E20", "#33691E", "#F1F8E9", True),
    "gold": (Square, "diagonal", "#FFD700", "#FFB000", "#0A0A0A", True),
    "neon": (Round, "horizontal", "#00F5FF", "#FF6BE6", "#0A0A0A", True),
    "matrix": (Gap, None, "#00FF66", None, "#050505", True),
}

ART_PRESETS = {
    "cyberpunk": "cyberpunk neon city at night, rain reflections, highly detailed digital art",
    "anime": "beautiful anime landscape, cherry blossoms, vibrant sky, studio quality",
    "gold": "luxury black and gold ornamental art, marble texture, elegant",
    "nature": "lush green valley with waterfall, golden hour, photorealistic",
    "space": "colorful nebula and planets, deep space, cinematic",
    "ocean": "giant turquoise ocean wave, japanese woodblock art style",
}


def _png(img):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def readable(fg, bg):
    """WCAG-style contrast check so custom colours stay scannable."""
    def lum(c):
        ch = [v / 255 for v in ImageColor.getrgb(c)[:3]]
        ch = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in ch]
        return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]
    hi, lo = sorted((lum(fg), lum(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05) >= 3


def make_qr(data, style="classic", fg=None, bg=None, logo=None):
    shape, grad, c1, c2, back, _ = STYLES.get(style, STYLES["classic"])
    if fg:
        grad, c1, back = None, fg, bg or "#FFFFFF"
    q = qrcode.QRCode(error_correction=ERROR_CORRECT_H, box_size=16, border=4)
    q.add_data(data)
    q.make(fit=True)
    drawn = q.make_image(image_factory=StyledPilImage, module_drawer=shape()).get_image()
    mask = ImageOps.invert(drawn.convert("L"))
    front = Image.new("RGB", mask.size, c1)
    if grad:
        g = Image.radial_gradient("L") if grad == "radial" else Image.linear_gradient("L")
        if grad == "horizontal":
            g = g.rotate(90)
        elif grad == "diagonal":
            g = g.rotate(45).crop((53, 53, 203, 203))
        front = Image.composite(Image.new("RGB", mask.size, c2), front, g.resize(mask.size))
    img = Image.composite(front, Image.new("RGB", mask.size, back), mask)
    if logo:
        side = img.width // 5
        mark = ImageOps.contain(logo.convert("RGBA"), (side, side))
        tile = Image.new("RGB", (side + side // 5,) * 2, "white")
        tile.paste(mark, ((tile.width - mark.width) // 2, (tile.height - mark.height) // 2), mark)
        img.paste(tile, ((img.width - tile.width) // 2,) * 2)
    return _png(img)


def decode(img):
    return [(str(r.format), r.text) for r in zxingcpp.read_barcodes(img.convert("RGB"))]


def _scans(img, data):
    """True only if the code reads back correctly at full and half size."""
    for im in (img, img.resize((img.width // 2,) * 2)):
        if not any(r.bytes == data.encode() for r in zxingcpp.read_barcodes(im)):
            return False
    return True


def blend_art(data, art):
    """Merge AI art with a QR. Raises strength until it scans; None if it never does."""
    q = qrcode.QRCode(version=5, error_correction=ERROR_CORRECT_H, border=0)
    q.add_data(data)
    q.make(fit=True)
    matrix, n, cell = q.get_matrix(), q.modules_count, 18
    size, margin = n * cell, cell * 3
    target = Image.new("L", (n, n))
    target.putdata([0 if v else 255 for row in matrix for v in row])
    target = target.resize((size, size), Image.NEAREST).convert("RGB")
    pos = pattern_position(q.version)
    align = [(r - 2, c - 2) for r in pos for c in pos
             if not ((r < 9 and (c < 9 or c > n - 10)) or (r > n - 10 and c < 9))]

    def solid(r, c):  # finder and alignment patterns must stay crisp
        if (r < 8 and (c < 8 or c >= n - 8)) or (r >= n - 8 and c < 8):
            return True
        return any(a <= r < a + 5 and b <= c < b + 5 for a, b in align)

    art = ImageOps.fit(art.convert("RGB"), (size + 2 * margin,) * 2)
    inner = art.crop((margin, margin, margin + size, margin + size))
    for strength, dot in ((0.30, 0.40), (0.45, 0.48), (0.60, 0.58), (0.78, 0.72)):
        mask = Image.new("L", (size, size), 0)
        draw, pad = ImageDraw.Draw(mask), cell * (1 - dot) / 2
        for r in range(n):
            for c in range(n):
                x, y = c * cell, r * cell
                if solid(r, c):
                    draw.rectangle((x, y, x + cell - 1, y + cell - 1), fill=255)
                else:
                    draw.rounded_rectangle((x + pad, y + pad, x + cell - pad, y + cell - pad),
                                           radius=cell * dot / 2, fill=255)
        out = Image.blend(art, Image.new("RGB", art.size, "white"), 0.75)  # quiet zone
        out.paste(Image.composite(target, Image.blend(inner, target, strength), mask), (margin, margin))
        if _scans(out, data):
            return _png(out)
    return None


async def ai_art(session, prompt, pollinations_key="", cf_account="", cf_token=""):
    """Pollinations if its key is set, otherwise Cloudflare Workers AI."""
    timeout = aiohttp.ClientTimeout(total=120)
    if pollinations_key:
        url = f"https://gen.pollinations.ai/image/{quote(prompt[:800], safe='')}?width=1024&height=1024"
        async with session.get(url, headers={"Authorization": f"Bearer {pollinations_key}"},
                               timeout=timeout) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Pollinations {resp.status}: {(await resp.text())[:300]}")
            raw = await resp.read()
    else:
        url = (f"https://api.cloudflare.com/client/v4/accounts/{cf_account}"
               "/ai/run/@cf/black-forest-labs/flux-1-schnell")
        async with session.post(url, headers={"Authorization": f"Bearer {cf_token}"},
                                json={"prompt": prompt[:1500], "steps": 4}, timeout=timeout) as resp:
            body = await resp.json(content_type=None)
        if not body.get("success"):
            raise RuntimeError(str(body.get("errors"))[:300])
        raw = base64.b64decode(body["result"]["image"])
    return Image.open(io.BytesIO(raw)).convert("RGB")


def build_payload(kind, parts):
    a, b, c = ([p.strip() for p in parts] + ["", "", ""])[:3]

    def esc(s):
        return re.sub(r'([\\;,:"])', r"\\\1", s)

    digits = re.sub(r"\D", "", a)
    if kind == "wifi":
        return f"WIFI:T:{c or 'WPA'};S:{esc(a)};P:{esc(b)};;"
    if kind == "upi":
        url = f"upi://pay?pa={quote(a, safe='@')}&pn={quote(b or a)}&cu=INR"
        return url + (f"&am={quote(c)}" if c else "")
    if kind == "vcard":
        return f"BEGIN:VCARD\nVERSION:3.0\nFN:{a}\nTEL:{b}\nEMAIL:{c}\nEND:VCARD"
    if kind == "wa":
        return f"https://wa.me/{digits}" + (f"?text={quote(b)}" if b else "")
    if kind == "email":
        return f"mailto:{a}?subject={quote(b)}&body={quote(c)}"
    if kind == "sms":
        return f"SMSTO:{a}:{b}"
    if kind == "phone":
        return f"tel:{a}"
    return f"geo:{a},{b}"
