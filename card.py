"""把结构化日报渲染成中文卡片图片（Pillow）。"""

from __future__ import annotations

import re
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from . import confidence as conf_mod
from PIL import Image, ImageColor, ImageDraw, ImageFont

W = 1080
M = 46
# Low-glare dark theme (for astigmatism / night reading); no pure white/black.
BG = "#101619"
INK = "#D2DAD4"
MUTED = "#8C9B95"
LINE = "#2A363B"
WHITE = "#1B2428"          # card surface in the dark theme
DARK = "#0E2228"
ACCENTS = conf_mod.ACCENTS
SOFT = conf_mod.SOFT
EVENT_STYLES = {
    "new_model": ("新模型", "#8DB3DF", "#1D2C3D"),
    "major_version": ("大版本", "#B7A1E3", "#2A2440"),
    "minor_update": ("小版本", "#9EC6C3", "#1E3330"),
    "major_capability": ("重大能力", "#7BC7A6", "#1C322B"),
    "price_change": ("价格变动", "#D2AD70", "#332A1B"),
    "retirement": ("下线退役", "#D2AD70", "#332A1B"),
    "open_weights": ("开源", "#7BC7A6", "#1C322B"),
    "security": ("安全事件", "#D9A097", "#382422"),
}
FONT_DIR = Path(__file__).with_name("fonts")


def _font(size: int, bold: bool = False):
    name = "NotoSansCJK-Bold.ttc" if bold else "NotoSansCJK-Regular.ttc"
    p = FONT_DIR / name
    try:
        return ImageFont.truetype(str(p), size, index=0)
    except Exception:
        return ImageFont.load_default()


def _clean(s: Any) -> str:
    s = str(s or "")
    s = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]", "", s)
    s = s.replace("\u200b", "").replace("\ufeff", "")
    s = s.replace("**", "").replace("##", "").strip()
    return re.sub(r"[ \t]+", " ", s)


def _lines(draw: ImageDraw.ImageDraw, text: Any, font: Any, max_w: int) -> List[str]:
    text = _clean(text)
    if not text:
        return []
    out: List[str] = []
    token_re = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/+'’\-]*|[^\s]|\s+")
    closing = "）】》」』，。、；：！？,.!?;:’”)％%"
    for para in text.splitlines():
        if not para.strip():
            if out and out[-1] != "":
                out.append("")
            continue
        cur = ""
        for tok in token_re.findall(para):
            if tok.isspace():
                if cur and not cur.endswith(" "):
                    cur += " "
                continue
            # Hanging closing punctuation: don't leave a lone ），。 on its own line.
            if tok in closing and cur and draw.textlength(cur + tok, font=font) <= max_w + max(18, getattr(font, "size", 30)):
                cur += tok
                continue
            if draw.textlength(cur + tok, font=font) <= max_w:
                cur += tok
            else:
                if cur.strip():
                    out.append(cur.rstrip())
                cur = ""
                if draw.textlength(tok, font=font) > max_w:
                    for ch in tok:
                        if draw.textlength(cur + ch, font=font) <= max_w:
                            cur += ch
                        else:
                            if cur:
                                out.append(cur)
                            cur = ch
                else:
                    cur = tok
        if cur:
            out.append(cur.rstrip())
    return out or []


def _host(url: str) -> str:
    try:
        h = urlparse(str(url or "")).hostname or ""
        return h.replace("www.", "")
    except Exception:
        return ""


def _confidence_group(it: Dict[str, Any]) -> str:
    return conf_mod.group(it.get("confidence"))


_ICON_DIR = Path(__file__).with_name("icons")
_ICON_CACHE: Dict[str, Any] = {}


def _icon_key(vendor: Any, model: Any) -> Optional[str]:
    s = f"{vendor} {model}".lower()
    if "deepseek" in s:
        return "deepseek"
    if "anthropic" in s or "claude" in s:
        return "anthropic"
    if "openai" in s or "gpt" in s or "codex" in s:
        return "openai"
    if "deepmind" in s or "gemini" in s or "google" in s:
        return "deepmind"
    if "kimi" in s or "moonshot" in s or "月之暗面" in s:
        return "kimi"
    if "minimax" in s:
        return "minimax"
    if "seed" in s or "bytedance" in s or "字节" in s or "doubao" in s or "豆包" in s:
        return "seed"
    if "ernie" in s or "文心" in s or "baidu" in s or "百度" in s:
        return "ernie"
    if "glm" in s or "智谱" in s or "zhipu" in s:
        return "zhipu"
    if "qwen" in s or "千问" in s or "通义" in s or "阿里" in s or "alibaba" in s:
        return "qwen"
    return None


_VENDOR_NAMES = {
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "deepmind": "Google DeepMind",
    "deepseek": "DeepSeek",
    "qwen": "阿里 · 千问",
    "kimi": "月之暗面 Kimi",
    "minimax": "MiniMax",
    "seed": "字节跳动 Seed",
    "ernie": "百度 · 文心",
    "zhipu": "智谱",
}

def _vendor_group(item: Dict[str, Any]) -> Tuple[str, str]:
    vendor = _clean(item.get("vendor") or "其他")
    key = _icon_key(vendor, item.get("model_name"))
    if key:
        return key, _VENDOR_NAMES.get(key, vendor)
    return "other:" + vendor.lower(), vendor


def _group_by_vendor(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    groups: Dict[str, Dict[str, Any]] = {}
    for it in items:
        key, name = _vendor_group(it)
        if key not in groups:
            groups[key] = {"key": key, "name": name, "items": []}
        groups[key]["items"].append(it)
    result = []
    for g in groups.values():
        g["items"].sort(key=lambda it: -conf_mod.rank(it.get("confidence")))
        g["best"] = conf_mod.canonical(
            max((it.get("confidence") for it in g["items"]), key=conf_mod.rank, default=conf_mod.OTHER)
        )
        result.append(g)
    result.sort(key=lambda g: (-conf_mod.rank(g["best"]), -len(g["items"]), g["name"]))
    return result


def _draw_vendor_icon(img: Image.Image, draw: ImageDraw.ImageDraw, x: int, y: int, size: int, vendor: Any, model: Any) -> None:
    """Draw a small official favicon badge at the far left of the item title."""
    key = _icon_key(vendor, model)
    # Medium-light neutral tile so black marks (OpenAI/Anthropic) remain readable
    # in the low-glare dark theme without creating a bright white block.
    draw.rounded_rectangle((x, y, x + size, y + size), radius=15, fill="#AFC1B9")
    icon = None
    if key:
        if key not in _ICON_CACHE:
            p = _ICON_DIR / f"{key}.png"
            if p.exists():
                try:
                    _ICON_CACHE[key] = Image.open(p).convert("RGBA")
                except Exception:
                    _ICON_CACHE[key] = None
            else:
                _ICON_CACHE[key] = None
        icon = _ICON_CACHE.get(key)
    if icon is not None:
        target = size - 16
        ic = icon.copy()
        ic.thumbnail((target, target), Image.LANCZOS)
        if ic.width < target and ic.height < target:
            scale = min(target / ic.width, target / ic.height)
            ic = ic.resize((max(1, int(ic.width * scale)), max(1, int(ic.height * scale))), Image.LANCZOS)
        img.paste(ic, (x + (size - ic.width) // 2, y + (size - ic.height) // 2), ic)
    else:
        # Fallback monogram for a vendor without a downloaded icon.
        if key == "microsoft":
            mark = "MS"
        elif key == "qwen":
            mark = "Q"
        elif key == "zhipu":
            mark = "Z"
        else:
            raw = _clean(vendor)
            mark = raw[:2].upper() if raw else "AI"
        f = _font(max(18, int(size * 0.36)), True)
        tw = draw.textlength(mark, font=f)
        draw.text((x + (size - tw) / 2, y + size * 0.24), mark, font=f, fill="#11201D")


def _draw_vendor_header(img: Image.Image, draw: ImageDraw.ImageDraw, y: int, group: Dict[str, Any]) -> int:
    """Vendor icon + vendor name + item count; followed by that vendor's news."""
    x = M + 4
    icon_size = 62
    _draw_vendor_icon(img, draw, x, y, icon_size, group["name"], "")
    accent = ACCENTS.get(group.get("best") or "other", ACCENTS["other"])
    f_name = _font(31, True)
    f_count = _font(17, True)
    name = _clean(group.get("name") or "其他")
    nx = x + icon_size + 16
    draw.text((nx, y + 8), name, font=f_name, fill=INK)
    nw = draw.textlength(name, font=f_name)
    count_text = f"{len(group.get('items') or [])} 条"
    cx = nx + nw + 16
    cw = draw.textlength(count_text, font=f_count) + 24
    draw.rounded_rectangle((cx, y + 15, cx + cw, y + 44), radius=14, fill=SOFT.get(group.get("best") or "other", SOFT["other"]))
    draw.text((cx + 12, y + 18), count_text, font=f_count, fill=accent)
    # subtle rule under the vendor header
    draw.line((x, y + icon_size + 9, W - M, y + icon_size + 9), fill=LINE, width=1)
    return y + icon_size + 24


def _section_title(draw: ImageDraw.ImageDraw, y: int, title: str, subtitle: str, color: str, soft: str) -> int:
    f = _font(26, True)
    fs = _font(17)
    # left accent line
    draw.rounded_rectangle((M, y + 4, M + 6, y + 43), radius=3, fill=color)
    draw.text((M + 20, y), title, font=f, fill=INK)
    if subtitle:
        w = draw.textlength(title, font=f)
        draw.text((M + 20 + w + 14, y + 10), subtitle, font=fs, fill=MUTED)
    return y + 56


def _draw_hero(draw: ImageDraw.ImageDraw, y: int, report: Dict[str, Any]) -> int:
    x0, x1 = M, W - M
    pad = 28
    inner = x1 - x0 - pad * 2
    fh = _font(40, True)
    fo = _font(22)
    head = report.get("headline") or "今日 AI 前沿速递"
    over = report.get("overview") or ""
    hl = _lines(draw, head, fh, inner)
    ol = _lines(draw, over, fo, inner)
    h = pad + 24 + 10 + len(hl) * 56 + 12 + len(ol) * 33 + pad
    draw.rounded_rectangle((x0, y, x1, y + h), radius=24, fill=WHITE, outline=LINE, width=2)
    draw.rounded_rectangle((x0, y, x0 + 8, y + h), radius=4, fill="#9E7C44")
    cy = y + pad
    draw.text(
        (x0 + pad, cy),
        (
            "本 周 焦 点"
            if str(report.get("report_type") or "") == "weekly"
            else "官 方 快 讯"
            if str(report.get("report_type") or "") == "alert"
            else "今 日 焦 点"
        ),
        font=_font(17, True),
        fill="#C7A36A",
    )
    cy += 24 + 10
    for ln in hl:
        draw.text((x0 + pad, cy), ln, font=fh, fill=INK)
        cy += 56
    cy += 12
    for ln in ol:
        draw.text((x0 + pad, cy), ln, font=fo, fill=MUTED)
        cy += 33
    return y + h + 18


def _event_seal(event_type: str, label: str, icon_variant: str = "", version_label: str = "") -> Image.Image:
    """Make a slightly tilted round, antique-gold ink seal."""
    size = 180
    center = size // 2
    gold = ImageColor.getrgb("#D2AD70")
    ink = ImageColor.getrgb("#30291E")
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    compact = event_type == "minor_update" and icon_variant == "compact"
    if compact:
        r = 60
        d.ellipse((center - r, center - r, center + r, center + r), fill=ink + (235,))
        for a in range(0, 360, 24):
            d.arc((center - r, center - r, center + r, center + r), a + 2, a + 18, fill=gold + (245,), width=4)
    else:
        r = 76
        d.ellipse(
            (center - r, center - r, center + r, center + r),
            fill=ink + (235,), outline=gold + (238,), width=5,
        )
        r2 = 62
        d.ellipse(
            (center - r2, center - r2, center + r2, center + r2),
            outline=gold + (155,), width=2,
        )
    # per-type emblem inside the ring, above the label
    cy = center - 30
    cx = center
    if event_type == "major_version":
        icon_variant = icon_variant or "digits"
        if icon_variant == "rocket":
            d.polygon([(cx - 4, cy + 11), (cx, cy + 18), (cx + 4, cy + 11)], fill=gold + (220,))
            d.polygon([(cx - 5, cy + 3), (cx - 15, cy + 14), (cx - 5, cy + 11)], fill=gold + (255,))
            d.polygon([(cx + 5, cy + 3), (cx + 15, cy + 14), (cx + 5, cy + 11)], fill=gold + (255,))
            d.polygon(
                [(cx, cy - 20), (cx + 6, cy - 10), (cx + 7, cy + 8), (cx + 4, cy + 11),
                 (cx - 4, cy + 11), (cx - 7, cy + 8), (cx - 6, cy - 10)],
                fill=gold + (255,),
            )
            d.ellipse((cx - 3, cy - 7, cx + 3, cy - 1), fill=ink + (230,))
        elif icon_variant == "stairs":
            d.polygon(
                [(cx - 19, cy + 14), (cx - 19, cy + 6), (cx - 9, cy + 6), (cx - 9, cy - 2),
                 (cx + 1, cy - 2), (cx + 1, cy - 10), (cx + 11, cy - 10), (cx + 11, cy - 18),
                 (cx + 19, cy - 18), (cx + 19, cy + 14)],
                fill=gold + (255,),
            )
        elif icon_variant == "refresh":
            d.arc((cx - 17, cy - 17, cx + 17, cy + 17), 35, 305, fill=gold + (255,), width=4)
            d.polygon([(cx + 1, cy - 18), (cx + 15, cy - 12), (cx + 3, cy - 4)], fill=gold + (255,))
        elif icon_variant == "version":
            d.rounded_rectangle((cx - 19, cy - 14, cx + 19, cy + 12), radius=5, outline=gold + (255,), width=3)
            d.text((cx, cy - 2), "v5", font=_font(24, True), fill=gold + (255,), anchor="mm")
        elif icon_variant == "calendar":
            d.rounded_rectangle((cx - 17, cy - 13, cx + 17, cy + 16), radius=4, outline=gold + (255,), width=3)
            d.line((cx - 17, cy - 5, cx + 17, cy - 5), fill=gold + (255,), width=2)
            for rx in (-9, 9):
                d.line((cx + rx, cy - 18, cx + rx, cy - 9), fill=gold + (255,), width=3)
            d.polygon([(cx + 6, cy + 16), (cx + 17, cy + 5), (cx + 17, cy + 16)], fill=gold + (255,))
            for dx, dy in ((-8, 2), (0, 2), (8, 2), (-8, 9), (0, 9)):
                d.ellipse((cx + dx - 2, cy + dy - 2, cx + dx + 2, cy + dy + 2), fill=gold + (255,))
        elif icon_variant == "flag":
            d.line((cx - 12, cy - 17, cx - 12, cy + 16), fill=gold + (255,), width=3)
            d.polygon([(cx - 10, cy - 15), (cx + 16, cy - 9), (cx - 10, cy - 1)], fill=gold + (255,))
            d.ellipse((cx - 16, cy + 13, cx - 8, cy + 21), fill=gold + (255,))
        elif icon_variant == "confetti":
            d.polygon([(cx - 18, cy + 16), (cx - 12, cy + 1), (cx - 1, cy + 7)], fill=gold + (255,))
            for x1, y1, x2, y2 in (
                (cx + 1, cy - 2, cx + 5, cy - 12), (cx + 8, cy + 1, cx + 16, cy - 5),
                (cx + 5, cy + 6, cx + 15, cy + 8), (cx + 10, cy - 7, cx + 17, cy - 15),
            ):
                d.line((x1, y1, x2, y2), fill=gold + (255,), width=2)
            for px, py in ((cx + 2, cy - 16), (cx + 17, cy - 13), (cx + 18, cy + 1), (cx + 2, cy + 14)):
                d.ellipse((px - 2, py - 2, px + 2, py + 2), fill=gold + (255,))
        elif icon_variant == "digits":
            if version_label:
                version_text = version_label
                fit_font = _font(31, True)
                for fs in (34, 31, 28, 25, 22, 19):
                    fit_font = _font(fs, True)
                    if d.textlength(version_text, font=fit_font) <= 78:
                        break
                d.text((cx, cy - 1), version_text, font=fit_font, fill=gold + (255,), anchor="mm")
            else:
                # No official version label was found: fall back to the old
                # chevrons rather than inventing a made-up version number.
                for dy in (-7, 6):
                    d.line(
                        [(cx - 16, cy + dy + 6), (cx, cy + dy - 8), (cx + 16, cy + dy + 6)],
                        fill=gold + (255,), width=5, joint="curve",
                    )
        else:
            for dy in (-7, 6):
                d.line(
                    [(cx - 16, cy + dy + 6), (cx, cy + dy - 8), (cx + 16, cy + dy + 6)],
                    fill=gold + (255,), width=5, joint="curve",
                )
    elif event_type == "major_capability":
        icon_variant = icon_variant or "wand"
        if icon_variant == "star":
            star = [
                (cx, cy - 19), (cx + 5, cy - 5), (cx + 19, cy), (cx + 5, cy + 5),
                (cx, cy + 19), (cx - 5, cy + 5), (cx - 19, cy), (cx - 5, cy - 5),
            ]
            d.polygon(star, fill=gold + (255,))
        elif icon_variant == "thumb":
            d.rounded_rectangle((cx - 19, cy - 3, cx - 12, cy + 15), radius=3, fill=gold + (255,))
            d.rounded_rectangle((cx - 9, cy - 1, cx + 15, cy + 15), radius=6, fill=gold + (255,))
            d.polygon(
                [
                    (cx - 9, cy - 1), (cx - 8, cy - 11), (cx - 5, cy - 18),
                    (cx - 1, cy - 18), (cx + 2, cy - 12), (cx + 2, cy - 1),
                ],
                fill=gold + (255,),
            )
            for fx in (cx + 4, cx + 9):
                d.line((fx, cy + 1, fx, cy + 13), fill=ink + (200,), width=2)
        elif icon_variant == "muscle":
            d.line((cx - 16, cy + 12, cx + 7, cy + 10), fill=gold + (255,), width=14, joint="curve")
            d.ellipse((cx - 15, cy - 4, cx + 7, cy + 12), fill=gold + (255,))
            d.line((cx + 7, cy + 9, cx + 9, cy - 8), fill=gold + (255,), width=13, joint="curve")
            d.rounded_rectangle((cx + 2, cy - 16, cx + 18, cy - 3), radius=6, fill=gold + (255,))
            d.arc((cx - 11, cy - 2, cx + 4, cy + 11), 200, 330, fill=ink + (160,), width=2)
        elif icon_variant == "flame":
            flame = [
                (cx, cy - 20), (cx + 5, cy - 11), (cx + 11, cy - 8), (cx + 9, cy - 2),
                (cx + 15, cy + 1), (cx + 13, cy + 9), (cx + 7, cy + 15), (cx, cy + 18),
                (cx - 8, cy + 15), (cx - 13, cy + 9), (cx - 11, cy + 1), (cx - 8, cy - 2),
                (cx - 6, cy - 9),
            ]
            d.polygon(flame, fill=gold + (255,))
            inner_flame = [
                (cx + 1, cy - 2), (cx + 4, cy + 3), (cx + 5, cy + 8), (cx + 2, cy + 13),
                (cx - 2, cy + 14), (cx - 6, cy + 10), (cx - 5, cy + 5), (cx - 2, cy + 2),
            ]
            d.polygon(inner_flame, fill=ink + (180,))
        elif icon_variant == "diamond":
            d.polygon(
                [(cx - 17, cy - 8), (cx - 8, cy - 18), (cx + 8, cy - 18), (cx + 17, cy - 8), (cx, cy + 18)],
                fill=gold + (255,),
            )
            d.line((cx - 17, cy - 8, cx + 17, cy - 8), fill=ink + (170,), width=2)
            d.line((cx - 8, cy - 18, cx - 4, cy - 8), fill=ink + (150,), width=2)
            d.line((cx + 8, cy - 18, cx + 4, cy - 8), fill=ink + (150,), width=2)
            d.line((cx - 4, cy - 8, cx, cy + 18), fill=ink + (130,), width=1)
            d.line((cx + 4, cy - 8, cx, cy + 18), fill=ink + (130,), width=1)
        elif icon_variant == "rocket":
            d.polygon([(cx - 4, cy + 11), (cx, cy + 18), (cx + 4, cy + 11)], fill=gold + (220,))
            d.polygon([(cx - 5, cy + 3), (cx - 15, cy + 14), (cx - 5, cy + 11)], fill=gold + (255,))
            d.polygon([(cx + 5, cy + 3), (cx + 15, cy + 14), (cx + 5, cy + 11)], fill=gold + (255,))
            d.polygon(
                [(cx, cy - 20), (cx + 6, cy - 10), (cx + 7, cy + 8), (cx + 4, cy + 11),
                 (cx - 4, cy + 11), (cx - 7, cy + 8), (cx - 6, cy - 10)],
                fill=gold + (255,),
            )
            d.ellipse((cx - 3, cy - 7, cx + 3, cy - 1), fill=ink + (230,))
        elif icon_variant == "trophy":
            d.arc((cx - 25, cy - 17, cx - 8, cy + 1), 90, 270, fill=gold + (255,), width=3)
            d.arc((cx + 8, cy - 17, cx + 25, cy + 1), 270, 450, fill=gold + (255,), width=3)
            d.rectangle((cx - 3, cy + 4, cx + 3, cy + 12), fill=gold + (255,))
            d.rounded_rectangle((cx - 10, cy + 11, cx + 10, cy + 16), radius=2, fill=gold + (255,))
            d.polygon(
                [(cx - 15, cy - 18), (cx + 15, cy - 18), (cx + 10, cy - 2), (cx + 6, cy + 3),
                 (cx, cy + 5), (cx - 6, cy + 3), (cx - 10, cy - 2)],
                fill=gold + (255,),
            )
            d.line((cx - 7, cy - 14, cx + 7, cy - 14), fill=ink + (150,), width=2)
        elif icon_variant == "brain":
            d.ellipse((cx - 16, cy - 11, cx + 1, cy + 10), fill=gold + (255,))
            d.ellipse((cx - 1, cy - 11, cx + 16, cy + 10), fill=gold + (255,))
            d.line((cx, cy - 11, cx, cy + 11), fill=ink + (170,), width=2)
            d.arc((cx - 13, cy - 7, cx - 3, cy + 4), 180, 310, fill=ink + (160,), width=2)
            d.arc((cx + 3, cy - 7, cx + 13, cy + 4), 230, 360, fill=ink + (160,), width=2)
            d.arc((cx - 11, cy + 1, cx - 2, cy + 9), 200, 340, fill=ink + (160,), width=2)
            d.arc((cx + 2, cy + 1, cx + 11, cy + 9), 200, 340, fill=ink + (160,), width=2)
        elif icon_variant == "chip":
            for tx in (-8, -3, 3, 8):
                d.line((cx + tx, cy - 12, cx + tx, cy - 18), fill=gold + (255,), width=2)
                d.line((cx + tx, cy + 12, cx + tx, cy + 18), fill=gold + (255,), width=2)
            for ty in (-8, -3, 3, 8):
                d.line((cx - 12, cy + ty, cx - 18, cy + ty), fill=gold + (255,), width=2)
                d.line((cx + 12, cy + ty, cx + 18, cy + ty), fill=gold + (255,), width=2)
            d.rounded_rectangle((cx - 12, cy - 12, cx + 12, cy + 12), radius=3, fill=gold + (255,))
            d.rounded_rectangle((cx - 6, cy - 6, cx + 6, cy + 6), radius=2, fill=ink + (230,))
            d.ellipse((cx - 2, cy - 2, cx + 2, cy + 2), fill=gold + (255,))
        elif icon_variant == "wand":
            d.line((cx - 15, cy + 15, cx + 8, cy - 8), fill=gold + (255,), width=4)
            sx, sy = cx + 11, cy - 11
            d.polygon(
                [(sx, sy - 10), (sx + 3, sy - 3), (sx + 10, sy), (sx + 3, sy + 3),
                 (sx, sy + 10), (sx - 3, sy + 3), (sx - 10, sy), (sx - 3, sy - 3)],
                fill=gold + (255,),
            )
            d.ellipse((cx - 10, cy - 12, cx - 7, cy - 9), fill=gold + (255,))
        elif icon_variant == "gear":
            pts = []
            for i in range(16):
                a = -math.pi / 2 + i * math.pi / 8
                rr = 18 if i % 2 == 0 else 12
                pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
            d.polygon(pts, fill=gold + (255,))
            d.ellipse((cx - 7, cy - 7, cx + 7, cy + 7), fill=ink + (235,))
        elif icon_variant == "key":
            d.ellipse((cx - 20, cy - 6, cx - 7, cy + 7), outline=gold + (255,), width=4)
            d.line((cx - 7, cy, cx + 17, cy), fill=gold + (255,), width=4)
            d.line((cx + 9, cy, cx + 9, cy + 8), fill=gold + (255,), width=3)
            d.line((cx + 14, cy, cx + 14, cy + 7), fill=gold + (255,), width=3)
        elif icon_variant == "target":
            for rr, ww in ((17, 3), (9, 2)):
                d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=gold + (255,), width=ww)
            d.ellipse((cx - 3, cy - 3, cx + 3, cy + 3), fill=gold + (255,))
        elif icon_variant == "bulb":
            d.ellipse((cx - 11, cy - 18, cx + 11, cy + 4), fill=gold + (255,))
            d.rounded_rectangle((cx - 5, cy + 3, cx + 5, cy + 15), radius=3, fill=gold + (255,))
            d.line((cx - 5, cy + 9, cx + 5, cy + 9), fill=ink + (200,), width=2)
            d.line((cx - 4, cy + 13, cx + 4, cy + 13), fill=ink + (200,), width=2)
        else:
            bolt = [
                (cx + 5, cy - 17), (cx - 15, cy + 2), (cx - 2, cy + 2),
                (cx - 7, cy + 18), (cx + 15, cy - 4), (cx + 3, cy - 4),
            ]
            d.polygon(bolt, fill=gold + (255,))
    elif event_type == "price_change":
        d.ellipse((cx - 16, cy - 16, cx + 16, cy + 16), outline=gold + (255,), width=3)
        d.text((cx, cy - 1), "¥", font=_font(23, True), fill=gold + (255,), anchor="mm")
    elif event_type == "minor_update":
        icon_variant = icon_variant or "refresh"
        g = gold + (255,)
        if icon_variant == "compact":
            pass
        elif icon_variant == "gear":
            pts = []
            for i in range(16):
                a = -math.pi / 2 + i * math.pi / 8
                rr = 18 if i % 2 == 0 else 12
                pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
            d.polygon(pts, fill=g)
            d.ellipse((cx - 7, cy - 7, cx + 7, cy + 7), fill=ink + (235,))
        elif icon_variant == "puzzle":
            d.rounded_rectangle((cx - 15, cy - 10, cx + 15, cy + 15), radius=4, fill=g)
            d.ellipse((cx - 5, cy - 19, cx + 5, cy - 9), fill=g)
            d.ellipse((cx + 8, cy - 5, cx + 22, cy + 9), fill=ink + (235,))
        elif icon_variant == "sprout":
            d.line((cx, cy + 17, cx, cy - 6), fill=g, width=3)
            d.polygon(
                [(cx - 1, cy - 2), (cx - 8, cy - 10), (cx - 18, cy - 12), (cx - 15, cy - 1), (cx - 6, cy + 3)],
                fill=g,
            )
            d.polygon(
                [(cx + 1, cy - 7), (cx + 8, cy - 15), (cx + 19, cy - 16), (cx + 15, cy - 4), (cx + 5, cy + 1)],
                fill=g,
            )
        elif icon_variant == "doc_pencil":
            d.rounded_rectangle((cx - 18, cy - 16, cx + 2, cy + 16), radius=4, outline=g, width=3)
            for yy in (-8, 0, 8):
                d.line((cx - 13, cy + yy, cx - 3, cy + yy), fill=g, width=2)
            d.line((cx + 2, cy + 13, cx + 18, cy - 14), fill=g, width=5)
            d.polygon([(cx + 15, cy - 19), (cx + 20, cy - 12), (cx + 12, cy - 14)], fill=g)
        elif icon_variant == "wrench":
            d.line((cx - 15, cy + 15, cx + 5, cy - 5), fill=g, width=5)
            d.ellipse((cx + 1, cy - 21, cx + 21, cy - 1), fill=g)
            d.ellipse((cx + 7, cy - 15, cx + 15, cy - 7), fill=ink + (235,))
            d.line((cx + 11, cy - 19, cx + 18, cy - 12), fill=ink + (235,), width=5)
        elif icon_variant == "pulse":
            d.line(
                [(cx - 18, cy), (cx - 10, cy), (cx - 5, cy - 13), (cx + 1, cy + 13),
                 (cx + 6, cy - 7), (cx + 10, cy), (cx + 18, cy)],
                fill=g, width=4, joint="curve",
            )
        elif icon_variant == "hourglass":
            d.rounded_rectangle((cx - 13, cy - 18, cx + 13, cy - 14), radius=2, fill=g)
            d.rounded_rectangle((cx - 13, cy + 14, cx + 13, cy + 18), radius=2, fill=g)
            d.polygon([(cx - 9, cy - 14), (cx + 9, cy - 14), (cx + 2, cy), (cx - 2, cy)], fill=g)
            d.polygon([(cx - 2, cy), (cx + 2, cy), (cx + 9, cy + 14), (cx - 9, cy + 14)], fill=g)
        elif icon_variant == "plus_one":
            d.text((cx, cy - 1), "+1", font=_font(34, True), fill=g, anchor="mm")
        elif icon_variant == "sliders":
            for yy, kx in ((cy - 11, cx - 6), (cy, cx + 7), (cy + 11, cx - 3)):
                d.line((cx - 18, yy, cx + 18, yy), fill=g, width=2)
                d.ellipse((kx - 4, yy - 4, kx + 4, yy + 4), fill=g)
        elif icon_variant == "stack":
            d.rounded_rectangle((cx - 19, cy + 5, cx + 19, cy + 15), radius=3, fill=g)
            d.rounded_rectangle((cx - 15, cy - 4, cx + 15, cy + 4), radius=3, fill=g)
            d.rounded_rectangle((cx - 10, cy - 15, cx + 10, cy - 7), radius=3, fill=g)
        elif icon_variant == "dots":
            for dx in (-14, 0, 14):
                d.ellipse((cx + dx - 5, cy - 5, cx + dx + 5, cy + 5), fill=g)
        elif icon_variant == "footprints":
            d.ellipse((cx - 13, cy - 5, cx - 3, cy + 11), fill=g)
            for tx, ty in ((cx - 13, cy - 10), (cx - 8, cy - 13), (cx - 4, cy - 11)):
                d.ellipse((tx - 2, ty - 2, tx + 2, ty + 2), fill=g)
            d.ellipse((cx + 3, cy + 1, cx + 13, cy + 17), fill=g)
            for tx, ty in ((cx + 3, cy - 4), (cx + 8, cy - 7), (cx + 12, cy - 5)):
                d.ellipse((tx - 2, ty - 2, tx + 2, ty + 2), fill=g)
        elif icon_variant == "flask":
            d.polygon(
                [(cx - 4, cy - 18), (cx + 4, cy - 18), (cx + 4, cy - 5), (cx + 16, cy + 12),
                 (cx + 12, cy + 17), (cx - 12, cy + 17), (cx - 16, cy + 12), (cx - 4, cy - 5)],
                fill=g,
            )
            d.line((cx - 10, cy + 8, cx + 10, cy + 8), fill=ink + (180,), width=2)
            for bx, by in ((-4, 12), (3, 8), (6, 13)):
                d.ellipse((cx + bx - 2, cy + by - 2, cx + bx + 2, cy + by + 2), fill=ink + (180,))
        elif icon_variant == "branch":
            d.line((cx - 9, cy - 15, cx - 9, cy + 15), fill=g, width=3)
            d.line((cx - 9, cy + 1, cx + 8, cy + 1), fill=g, width=3)
            d.line((cx + 8, cy + 1, cx + 8, cy - 9), fill=g, width=3)
            for nx, ny in ((cx - 9, cy - 15), (cx - 9, cy), (cx - 9, cy + 15), (cx + 8, cy - 9)):
                d.ellipse((nx - 3, ny - 3, nx + 3, ny + 3), fill=g)
        elif icon_variant == "bulb":
            d.ellipse((cx - 11, cy - 18, cx + 11, cy + 4), fill=g)
            d.rounded_rectangle((cx - 5, cy + 3, cx + 5, cy + 15), radius=3, fill=g)
            d.line((cx - 5, cy + 9, cx + 5, cy + 9), fill=ink + (200,), width=2)
            d.line((cx - 4, cy + 13, cx + 4, cy + 13), fill=ink + (200,), width=2)
        elif icon_variant == "brush":
            d.line((cx - 15, cy + 15, cx + 1, cy - 1), fill=g, width=4)
            d.polygon([(cx, cy - 1), (cx + 6, cy - 16), (cx + 16, cy - 10), (cx + 8, cy + 4)], fill=g)
            d.line((cx + 8, cy - 11, cx + 14, cy - 6), fill=ink + (200,), width=2)
        elif icon_variant == "dashed_ring":
            for a in range(0, 360, 45):
                d.arc((cx - 15, cy - 15, cx + 15, cy + 15), a + 5, a + 28, fill=g, width=3)
        else:
            d.arc((cx - 17, cy - 17, cx + 17, cy + 17), 35, 305, fill=g, width=4)
            d.polygon([(cx + 1, cy - 18), (cx + 15, cy - 12), (cx + 3, cy - 4)], fill=g)
    elif event_type == "retirement":
        icon_variant = icon_variant or "power"
        g = gold + (255,)
        if icon_variant == "archive_box":
            d.rounded_rectangle((cx - 18, cy + 3, cx + 18, cy + 17), radius=3, fill=g)
            d.rectangle((cx - 10, cy + 8, cx + 10, cy + 12), fill=ink + (235,))
            d.line((cx, cy - 18, cx, cy - 3), fill=g, width=4)
            d.polygon([(cx - 7, cy - 7), (cx + 7, cy - 7), (cx, cy + 3)], fill=g)
        elif icon_variant == "calendar_x":
            d.rounded_rectangle((cx - 16, cy - 14, cx + 16, cy + 16), radius=4, outline=g, width=3)
            d.line((cx - 16, cy - 5, cx + 16, cy - 5), fill=g, width=2)
            for rx in (-9, 9):
                d.line((cx + rx, cy - 18, cx + rx, cy - 9), fill=g, width=3)
            d.line((cx - 8, cy + 1, cx + 8, cy + 12), fill=g, width=4)
            d.line((cx + 8, cy + 1, cx - 8, cy + 12), fill=g, width=4)
        elif icon_variant == "sunset":
            d.pieslice((cx - 14, cy - 8, cx + 14, cy + 20), 180, 360, fill=g)
            d.line((cx - 19, cy + 11, cx + 19, cy + 11), fill=g, width=3)
        elif icon_variant == "power":
            d.arc((cx - 17, cy - 17, cx + 17, cy + 17), 300, 600, fill=g, width=4)
            d.line((cx, cy - 19, cx, cy - 2), fill=g, width=4)
        elif icon_variant == "prohibition":
            d.ellipse((cx - 17, cy - 17, cx + 17, cy + 17), outline=g, width=4)
            d.line((cx - 12, cy + 12, cx + 12, cy - 12), fill=g, width=4)
        elif icon_variant in ("eol", "end"):
            d.text((cx, cy - 1), "EOL" if icon_variant == "eol" else "END", font=_font(26, True), fill=g, anchor="mm")
        elif icon_variant == "exit":
            d.rounded_rectangle((cx - 18, cy - 17, cx + 1, cy + 17), radius=3, outline=g, width=3)
            d.line((cx - 1, cy + 1, cx + 18, cy + 1), fill=g, width=3)
            d.polygon([(cx + 11, cy - 6), (cx + 20, cy + 1), (cx + 11, cy + 8)], fill=g)
        else:
            d.rounded_rectangle((cx - 13, cy - 18, cx + 13, cy - 14), radius=2, fill=g)
            d.rounded_rectangle((cx - 13, cy + 14, cx + 13, cy + 18), radius=2, fill=g)
            d.polygon([(cx - 9, cy - 14), (cx + 9, cy - 14), (cx + 2, cy), (cx - 2, cy)], fill=g)
            d.polygon([(cx - 2, cy), (cx + 2, cy), (cx + 9, cy + 14), (cx - 9, cy + 14)], fill=g)
    elif event_type == "open_weights":
        icon_variant = icon_variant or "code"
        g = gold + (255,)
        if icon_variant == "code":
            d.text((cx, cy - 1), "</>", font=_font(26, True), fill=g, anchor="mm")
        elif icon_variant == "open_box":
            d.polygon([(cx - 18, cy - 2), (cx - 9, cy - 10), (cx - 1, cy - 3), (cx - 10, cy + 4)], fill=g)
            d.polygon([(cx + 1, cy - 3), (cx + 9, cy - 10), (cx + 18, cy - 2), (cx + 10, cy + 4)], fill=g)
            d.polygon([(cx - 15, cy + 2), (cx + 15, cy + 2), (cx + 13, cy + 17), (cx - 13, cy + 17)], fill=g)
            d.ellipse((cx - 10, cy - 2, cx + 10, cy + 4), fill=ink + (235,))
        elif icon_variant == "key":
            d.ellipse((cx - 20, cy - 6, cx - 7, cy + 7), outline=g, width=4)
            d.line((cx - 7, cy, cx + 17, cy), fill=g, width=4)
            d.line((cx + 9, cy, cx + 9, cy + 8), fill=g, width=3)
            d.line((cx + 14, cy, cx + 14, cy + 7), fill=g, width=3)
        elif icon_variant == "branch":
            d.line((cx - 9, cy - 15, cx - 9, cy + 15), fill=g, width=3)
            d.line((cx - 9, cy + 1, cx + 8, cy + 1), fill=g, width=3)
            d.line((cx + 8, cy + 1, cx + 8, cy - 9), fill=g, width=3)
            for nx, ny in ((cx - 9, cy - 15), (cx - 9, cy), (cx - 9, cy + 15), (cx + 8, cy - 9)):
                d.ellipse((nx - 3, ny - 3, nx + 3, ny + 3), fill=g)
        elif icon_variant == "globe":
            d.ellipse((cx - 17, cy - 17, cx + 17, cy + 17), outline=g, width=3)
            d.ellipse((cx - 8, cy - 17, cx + 8, cy + 17), outline=g, width=2)
            d.line((cx - 17, cy, cx + 17, cy), fill=g, width=2)
        elif icon_variant == "share":
            for dx, dy in ((10, -13), (10, 13)):
                d.line((cx - 11, cy + 1, cx + dx, cy + dy), fill=g, width=3)
            for nx, ny in ((cx - 11, cy + 1), (cx + 10, cy - 13), (cx + 10, cy + 13)):
                d.ellipse((nx - 4, ny - 4, nx + 4, ny + 4), fill=g)
        elif icon_variant == "license_doc":
            d.rounded_rectangle((cx - 14, cy - 18, cx + 14, cy + 18), radius=3, outline=g, width=3)
            for yy in (-10, -3):
                d.line((cx - 8, cy + yy, cx + 8, cy + yy), fill=g, width=2)
            d.line([(cx - 5, cy + 6), (cx + 1, cy + 11), (cx + 10, cy + 1)], fill=g, width=4, joint="curve")
        elif icon_variant == "braces":
            d.text((cx, cy - 1), "{}", font=_font(32, True), fill=g, anchor="mm")
        elif icon_variant == "terminal":
            d.text((cx, cy - 1), ">_", font=_font(32, True), fill=g, anchor="mm")
        elif icon_variant == "source_file":
            d.rounded_rectangle((cx - 14, cy - 18, cx + 14, cy + 18), radius=3, outline=g, width=3)
            d.line([(cx - 8, cy - 4), (cx - 4, cy), (cx - 8, cy + 4)], fill=g, width=3, joint="curve")
            d.line([(cx + 8, cy - 4), (cx + 4, cy), (cx + 8, cy + 4)], fill=g, width=3, joint="curve")
            d.line((cx + 2, cy + 7, cx - 2, cy - 7), fill=g, width=2)
        elif icon_variant == "open_text":
            d.text((cx, cy - 1), "OPEN", font=_font(27, True), fill=g, anchor="mm")
        elif icon_variant == "download":
            d.line((cx, cy - 19, cx, cy + 4), fill=g, width=4)
            d.polygon([(cx - 8, cy + 4), (cx + 8, cy + 4), (cx, cy + 16)], fill=g)
            d.line((cx - 15, cy + 17, cx + 15, cy + 17), fill=g, width=3)
            d.line((cx - 15, cy + 17, cx - 15, cy + 10), fill=g, width=3)
            d.line((cx + 15, cy + 17, cx + 15, cy + 10), fill=g, width=3)
        elif icon_variant == "community":
            for nx, ny, nr in ((cx - 15, cy - 6, 5), (cx + 15, cy - 6, 5)):
                d.ellipse((nx - nr, ny - nr, nx + nr, ny + nr), fill=g)
                d.rounded_rectangle((nx - 8, ny + 6, nx + 8, ny + 16), radius=4, fill=g)
            d.ellipse((cx - 7, cy - 12, cx + 7, cy + 2), fill=g)
            d.rounded_rectangle((cx - 11, cy + 2, cx + 11, cy + 17), radius=5, fill=g)
        else:
            d.rounded_rectangle((cx - 14, cy - 2, cx + 14, cy + 17), radius=4, fill=g)
            d.arc((cx - 9, cy - 18, cx + 9, cy + 2), 180, 345, fill=g, width=4)
            d.line((cx - 9, cy - 9, cx - 9, cy - 2), fill=g, width=4)
            d.ellipse((cx - 3, cy + 4, cx + 3, cy + 10), fill=ink + (235,))
            d.line((cx, cy + 8, cx, cy + 13), fill=ink + (235,), width=2)
    elif event_type == "security":
        d.polygon([(cx, cy - 19), (cx + 20, cy + 15), (cx - 20, cy + 15)], fill=gold + (255,))
        d.line((cx, cy - 8, cx, cy + 5), fill=ink + (235,), width=4)
        d.ellipse((cx - 2.5, cy + 8, cx + 2.5, cy + 13), fill=ink + (235,))
    else:
        crown = [
            (cx - 17, cy + 12), (cx - 20, cy - 10), (cx - 8, cy + 1),
            (cx, cy - 14), (cx + 8, cy + 1), (cx + 20, cy - 10), (cx + 17, cy + 12),
        ]
        d.polygon(crown, fill=gold + (255,))
        for tx, ty in ((cx - 20, cy - 10), (cx, cy - 14), (cx + 20, cy - 10)):
            d.ellipse((tx - 2, ty - 2, tx + 2, ty + 2), fill=gold + (255,))
        d.line((cx - 16, cy + 8, cx + 16, cy + 8), fill=ink + (210,), width=2)
    if compact:
        f = _font(31, True)
        d.text((center, center - 1), label, font=f, fill=gold + (255,), anchor="mm")
    else:
        d.ellipse((center - 3, center + 48, center + 3, center + 54), fill=gold + (220,))
        f = _font(32 if len(label) <= 3 else 26, True)
        d.text((center, center + 10), label, font=f, fill=gold + (255,), anchor="mm")
    return layer.rotate(-8, resample=Image.BICUBIC, expand=False)


def _draw_item(img: Image.Image, draw: ImageDraw.ImageDraw, y: int, item: Dict[str, Any], idx: int) -> int:
    x0, x1 = M, W - M
    pad = 30
    inner = x1 - x0 - pad * 2 - 14
    conf = _confidence_group(item)
    accent = ACCENTS.get(conf, ACCENTS["other"])
    soft = SOFT.get(conf, SOFT["other"])
    f_badge = _font(19, True)
    f_title = _font(32, True)
    f_body = _font(24)
    f_label = _font(19, True)
    f_small = _font(19)
    f_quote = _font(20)
    title = _clean(item.get("model_name") or "未命名")
    vendor = _clean(item.get("vendor") or "官方")
    label = _clean(conf_mod.label(item.get("confidence"), item.get("confidence_label") or "参考"))
    what = _clean(item.get("what_it_does") or "")
    imps = [_clean(x) for x in (item.get("improvements") or []) if _clean(x)]
    quote = _clean(item.get("tencent_quote") or "")
    sources = item.get("official_sources") or []
    source_names = []
    for s in sources:
        nm = _clean(s.get("source_name") or "官方")
        host = _host(s.get("url") or "")
        source_names.append(nm + (f" · {host}" if host else ""))
    # de-dupe source names
    source_names = list(dict.fromkeys(source_names))
    source_text = "官方：" + " / ".join(source_names) if source_names else "来源：官方来源"
    if item.get("tencent_match"):
        source_text += "　对照：腾讯研究院 AI 速递"
    tl = _lines(draw, f"{vendor} · {title}", f_title, inner)
    wl = _lines(draw, what, f_body, inner) if what else []
    imp_text = "；".join(imps)
    il = _lines(draw, imp_text, f_body, inner) if imp_text else []
    sl = _lines(draw, source_text, f_small, inner)
    ql = _lines(draw, quote, f_quote, inner - 24) if quote else []
    event_label = (EVENT_STYLES.get(str(item.get("event_type") or "")) or ("",))[0]
    top_extra = 64 if event_label else 0
    # height: badge+title+what+improvements+source+quote
    height = pad + 34 + 10 + top_extra + len(tl) * 46 + 8
    if wl:
        height += 26 + 8 + len(wl) * 34 + 8
    if il:
        height += 26 + 8 + len(il) * 34 + 8
    height += len(sl) * 27 + 8
    if ql:
        height += 26 + 12 + len(ql) * 31 + 12
    height += pad - 8
    # card
    draw.rounded_rectangle((x0, y, x1, y + height), radius=20, fill=WHITE, outline=LINE, width=2)
    draw.rounded_rectangle((x0, y + 20, x0 + 6, y + height - 20), radius=3, fill=accent)
    cy = y + pad
    # badge
    bw = draw.textlength(label, font=f_badge) + 28
    draw.rounded_rectangle((x0 + pad, cy, x0 + pad + bw, cy + 32), radius=16, fill=soft)
    draw.text((x0 + pad + 14, cy + 1), label, font=f_badge, fill=accent)
    # index at right; the seal is pasted over it below so it covers both the
    # number and the card's top-right corner edge.
    right = x1 - pad
    idx_text = f"{idx:02d}"
    iw = draw.textlength(idx_text, font=_font(21, True))
    draw.text((right - iw, cy + 1), idx_text, font=_font(21, True), fill="#4A5A5F")
    if event_label:
        seal = _event_seal(
            str(item.get("event_type") or ""), event_label,
            str(item.get("seal_icon") or ""), str(item.get("version_label") or ""),
        )
        seal_cx = x1 - 32
        seal_cy = y + 52
        seal_anchor_y = seal.height - seal.width // 2
        img.paste(seal, (seal_cx - seal.width // 2, seal_cy - seal_anchor_y), seal)
    cy += 34 + 10 + top_extra
    for ln in tl:
        draw.text((x0 + pad, cy), ln, font=f_title, fill=INK)
        cy += 46
    cy += 8
    if wl:
        draw.text((x0 + pad, cy), "能做什么", font=f_label, fill=accent)
        cy += 26 + 8
        for ln in wl:
            draw.text((x0 + pad, cy), ln, font=f_body, fill=INK)
            cy += 34
        cy += 8
    if il:
        draw.text((x0 + pad, cy), "提升了什么", font=f_label, fill=accent)
        cy += 26 + 8
        for ln in il:
            draw.text((x0 + pad, cy), ln, font=f_body, fill=INK)
            cy += 34
        cy += 8
    for ln in sl:
        draw.text((x0 + pad, cy), ln, font=f_small, fill=MUTED)
        cy += 27
    cy += 8
    if ql:
        box_h = 12 + len(ql) * 31 + 12
        draw.rounded_rectangle((x0 + pad, cy, x1 - pad, cy + box_h), radius=12, fill="#252A25")
        qy = cy + 12
        for ln in ql:
            draw.text((x0 + pad + 12, qy), ln, font=f_quote, fill="#B9B09A")
            qy += 31
        cy += box_h + 12
    return y + height + 16


def _draw_compact_list(draw: ImageDraw.ImageDraw, y: int, entries: List[Dict[str, Any]], color: str) -> int:
    x0, x1 = M, W - M
    pad = 26
    inner = x1 - x0 - pad * 2
    f_title = _font(24, True)
    f_body = _font(20)
    blocks = []
    total_h = pad
    for e in entries:
        title = _clean(e.get("title") or e.get("model_name") or "")
        body = _clean(e.get("summary") or e.get("tencent_quote") or e.get("what_it_does") or "")
        attention = bool(e.get("attention"))
        tl = _lines(draw, title, f_title, inner)
        bl = _lines(draw, body, f_body, inner) if body else []
        blocks.append((tl, bl, attention))
        total_h += (34 if attention else 0) + len(tl) * 33 + (len(bl) * 29 + 4 if bl else 0) + 12
    total_h += pad - 4
    draw.rounded_rectangle((x0, y, x1, y + total_h), radius=18, fill=WHITE, outline=LINE, width=2)
    cy = y + pad
    for tl, bl, attention in blocks:
        if attention:
            badge = "★ 值得关注 · 仍待核实"
            badge_f = _font(17, True)
            bw = draw.textlength(badge, font=badge_f) + 22
            muted = color == ACCENTS["other"]
            badge_bg = "#263238" if muted else "#332A1B"
            badge_fg = "#C6D2D5" if muted else "#D2AD70"
            draw.rounded_rectangle(
                (x0 + pad, cy, x0 + pad + bw, cy + 27), radius=13,
                fill=badge_bg, outline=color, width=1,
            )
            draw.text((x0 + pad + 11, cy + 1), badge, font=badge_f, fill=badge_fg)
            cy += 34
        draw.ellipse((x0 + pad, cy + 10, x0 + pad + 8, cy + 18), fill=color)
        for ln in tl:
            draw.text((x0 + pad + 22, cy), ln, font=f_title, fill=INK)
            cy += 33
        for ln in bl:
            draw.text((x0 + pad + 22, cy), ln, font=f_body, fill=MUTED)
            cy += 29
        if bl:
            cy += 4
        cy += 12
    return y + total_h + 16


def _make_footer(report: Dict[str, Any], page_no: int, total_pages: int) -> Image.Image:
    temp = Image.new("RGB", (W, 500), BG)
    d = ImageDraw.Draw(temp)
    f = _font(16)
    fs = _font(15)
    y = 14
    d.line((M, y, W - M, y), fill=LINE, width=2)
    y += 13
    legend = conf_mod.LEGEND
    for ln in _lines(d, legend, f, W - M * 2):
        d.text((M, y), ln, font=f, fill=MUTED)
        y += 24
    source = (
        "官方来源：OpenAI / Google DeepMind / Anthropic / DeepSeek / 阿里云百炼 /"
        f" Kimi / MiniMax / 智谱 / 字节 Seed / 百度 ERNIE 等 · 整理模型组：{report.get('model_group') or '—'}"
    )
    for ln in _lines(d, source, f, W - M * 2):
        d.text((M, y), ln, font=f, fill=MUTED)
        y += 24
    page_text = f"第 {page_no}/{total_pages} 页"
    d.text((W - M - d.textlength(page_text, font=fs), y + 1), page_text, font=fs, fill=MUTED)
    d.text((M, y + 1), str(report.get("report_title") or ""), font=fs, fill=MUTED)
    y += 28
    return temp.crop((0, 0, W, y))


def _plan_pages(total: int, breaks: List[int], max_content: int = 2900) -> List[Tuple[int, int]]:
    if total <= max_content:
        return [(0, total)]
    n = max(1, math.ceil(total / max_content))
    bks = sorted(set(b for b in breaks if 0 < b < total))
    pages: List[Tuple[int, int]] = []
    start = 0
    for i in range(n - 1):
        remaining = n - i
        target = start + (total - start) / remaining
        choices = [b for b in bks if start + 700 <= b <= min(total, start + max_content)]
        if not choices:
            choices = [b for b in bks if b > start + 400]
        if not choices:
            break
        end = min(choices, key=lambda b: abs(b - target))
        if end <= start:
            break
        pages.append((start, end))
        start = end
    if start < total:
        pages.append((start, total))
    return pages


def render_cards(report: Dict[str, Any], data_dir: Path) -> List[Path]:
    """Render report to cards/ai_daily_<date>_<time>.png and return the path."""
    img = Image.new("RGB", (W, 9000), BG)
    draw = ImageDraw.Draw(img)
    is_weekly = str(report.get("report_type") or "") == "weekly"
    is_alert = str(report.get("report_type") or "") == "alert"

    # ---------- header ----------
    header_h = 286
    for yy in range(header_h):
        t = yy / max(1, header_h - 1)
        c = (
            int(13 + 7 * t),
            int(26 + 15 * t),
            int(31 + 14 * t),
        )
        draw.line((0, yy, W, yy), fill=c)
    # decorative blocks / circles
    draw.ellipse((W - 310, -130, W + 100, 280), fill="#183035")
    draw.ellipse((W - 200, -60, W + 140, 300), fill="#1D3A3F")
    draw.ellipse((W - 145, 140, W - 85, 200), fill="#9D7E4C")
    draw.text(
        (M, 52),
        (
            "AI FRONTIER BRIEF  /  WEEKLY"
            if is_weekly
            else "AI FRONTIER BRIEF  /  ALERT"
            if is_alert
            else "AI FRONTIER BRIEF  /  DAILY"
        ),
        font=_font(19, True),
        fill="#7A9695",
    )
    draw.text(
        (M, 88),
        "AI 前沿速递 · 周报" if is_weekly else "AI 前沿速递 · 快讯" if is_alert else "AI 前沿速递",
        font=_font(64, True),
        fill="#DCE6DF",
    )
    date_str = str(report.get("date") or "")
    updated_suffix = ""
    try:
        gdt = datetime.fromisoformat(str(report.get("generated_at") or ""))
        if gdt.tzinfo is not None:
            gdt = gdt.astimezone(timezone(timedelta(hours=8)))
        updated_suffix = f"  ·  更新 {gdt:%m-%d %H:%M}"
    except Exception:
        pass
    if is_weekly:
        date_line = str(report.get("period_label") or date_str) + updated_suffix
    else:
        try:
            d = datetime.strptime(date_str, "%Y-%m-%d")
            wk = "一二三四五六日"[d.weekday()]
            date_line = f"{d.year}.{d.month:02d}.{d.day:02d}  ·  周{wk}" + updated_suffix
        except Exception:
            date_line = date_str
    draw.text((M, 183), date_line, font=_font(24), fill="#A8BFBA")
    subtitle = (
        "一周回顾 / 按模型厂商分组 / 腾讯研究院对照"
        if is_weekly
        else "官方刚发布 · 快讯 · 尚未与腾讯研究院对照"
        if is_alert
        else "新模型 / 能力升级 / 厂商官方发布  ×  腾讯研究院 AI 速递对照"
    )
    draw.text((M + 4, 228), subtitle, font=_font(18), fill="#7F9A98")

    # ---------- hero ----------
    y = header_h + 8
    y = _draw_hero(draw, y, report)
    breaks: List[int] = [y]

    # ---------- weekly: themes ----------
    if is_weekly and report.get("themes"):
        y = _section_title(draw, y, "本周趋势", "编辑部归纳 · 不是新增事实", ACCENTS["reference"], SOFT["reference"])
        y = _draw_compact_list(
            draw,
            y,
            [{"title": str(t)} for t in report["themes"]],
            ACCENTS["reference"],
        )
        breaks.append(y)

    # ---------- items grouped by model vendor ----------
    items = report.get("items") or []
    idx = 1
    for group in _group_by_vendor(items):
        y = _draw_vendor_header(img, draw, y, group)
        for i in group["items"]:
            # Reserve lead space before a stamped card so a page break never
            # clips the top of the round seal (the previous break stays above it).
            if str(i.get("event_type") or "") in EVENT_STYLES:
                y += 24
            y = _draw_item(img, draw, y, i, idx); idx += 1
            breaks.append(y)

    if report.get("tencent_only"):
        y = _section_title(draw, y, "腾讯研究院速递", "仅有腾讯研究院来源 · 二手参考 · 待官方确认", ACCENTS["reference"], SOFT["reference"])
        y = _draw_compact_list(draw, y, report["tencent_only"], ACCENTS["reference"])
        breaks.append(y)
    if report.get("unverified"):
        y = _section_title(draw, y, "未证实 / 观察", "传闻、预测或只有单一二手来源", ACCENTS["other"], SOFT["other"])
        y = _draw_compact_list(draw, y, report["unverified"], ACCENTS["other"])
        breaks.append(y)
    if is_weekly and report.get("watch"):
        y = _section_title(draw, y, "下周关注", "待确认 / 需要继续观察", ACCENTS["reference"], SOFT["reference"])
        y = _draw_compact_list(
            draw,
            y,
            [{"title": str(w)} for w in report["watch"]],
            ACCENTS["reference"],
        )
        breaks.append(y)

    # ---------- paginate + footer on every page ----------
    content_end = max(header_h + 20, y)
    pages = _plan_pages(content_end, breaks)
    total_pages = len(pages)
    out_dir = Path(data_dir) / "cards"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%H%M%S")
    paths: List[Path] = []
    for i, (start, end) in enumerate(pages, 1):
        content = img.crop((0, start, W, end))
        footer = _make_footer(report, i, total_pages)
        page = Image.new("RGB", (W, content.height + footer.height), BG)
        page.paste(content, (0, 0))
        page.paste(footer, (0, content.height))
        prefix = "ai_daily_alert" if is_alert else "ai_daily"
        path = out_dir / f"{prefix}_{report.get('date') or 'unknown'}_{stamp}_p{i}.png"
        page.save(path, "PNG", optimize=True)
        paths.append(path)
        try:
            if i == 1 and is_alert:
                page.save(out_dir / "latest_alert_card.png", "PNG", optimize=True)
            elif i == 1:
                page.save(out_dir / "latest_card.png", "PNG", optimize=True)
        except Exception:
            pass
    return paths


def render_card(report: Dict[str, Any], data_dir: Path) -> Path:
    """Backward-compatible first page only; multi-page pushes use render_cards."""
    return render_cards(report, data_dir)[0]
