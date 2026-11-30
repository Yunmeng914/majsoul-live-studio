"""Four Symbols inspired broadcast layout generator."""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent
ASSETS_DIR = ROOT / "素材"
BG_DIR = ASSETS_DIR / "01_背景底图"
DECOR_DIR = ASSETS_DIR / "02_边框装饰层"
LOGO_DIR = ASSETS_DIR / "03_左上角图标"
PLAYER_AVATAR_DIR = ASSETS_DIR / "04_选手头像"
OUT = ROOT / "导出"
W, H = 1920, 1080
GAME = (300, 90, 1900, 990)
GAME_HOLE = (GAME[0], GAME[1], GAME[2] - 1, GAME[3] - 1)  # Inclusive PIL box -> exact 1600x900 pixels
CARD_TOPS = (222, 415, 608, 801)
AVATARS = PLAYER_AVATAR_DIR / "默认头像"
SIDE_ORDER = ("left", "bottom", "right", "top")


def font(size: int, *, serif: bool = False) -> ImageFont.FreeTypeFont:
    names = ["simkai.ttf", "msyh.ttc", "simhei.ttf"] if serif else ["msyh.ttc", "simhei.ttf"]
    for name in names:
        path = Path("C:/Windows/Fonts") / name
        if path.exists():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default(size=size)


def text(d: ImageDraw.ImageDraw, xy, value, size, fill, *, anchor=None, serif=False, stroke=0):
    d.text(
        xy,
        str(value),
        font=font(size, serif=serif),
        fill=fill,
        anchor=anchor,
        stroke_width=stroke,
        stroke_fill="#1a0d0c" if stroke else None,
    )


def background_only() -> Image.Image:
    """Build ONLY the seamless Four-Symbols starry backdrop with exact 1600x900 transparent cutout."""
    im = Image.new("RGBA", (W, H), (8, 75, 142, 255))
    d = ImageDraw.Draw(im, "RGBA")

    # Unified seamless 2D sapphire gradient across full 1920x1080 (zero vertical seam at x=290/300).
    for y in range(H):
        ty = y / H
        r = 7 + int(6 * ty)
        g = 71 + int(27 * ty)
        b = 136 + int(26 * ty)
        d.line((0, y, W - 1, y), fill=(r, g, b, 255))

    # Smooth subtle horizontal depth sheen across the full width (no step cutoff).
    sheen = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sheen, "RGBA")
    for x in range(W):
        tx = x / W
        alpha = int(round(32 * (tx ** 1.4)))
        sd.line((x, 0, x, H - 1), fill=(36, 148, 224, alpha))
    im.alpha_composite(sheen)
    d = ImageDraw.Draw(im, "RGBA")

    # Constellation rings and orbital lines strictly across the outer frame margins (quiet in left rail).
    constel = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(constel, "RGBA")
    for radius in (505, 560, 620, 685, 760, 850, 960, 1080):
        cd.ellipse((1100 - radius, 540 - radius, 1100 + radius, 540 + radius), outline=(58, 148, 210, 145), width=2)
    cd.line((312, 48, 700, 12, 1100, 56, 1490, 16, 1890, 58), fill=(68, 158, 218, 170), width=2, joint="curve")
    cd.line((312, 1044, 710, 1012, 1100, 1052, 1505, 1022, 1894, 1058), fill=(68, 158, 218, 170), width=2, joint="curve")
    # Keep top-left logo zone & left player score column completely clear of rings/lines.
    cd.rectangle((0, 0, 289, H - 1), fill=(0, 0, 0, 0))
    im.alpha_composite(constel)
    d = ImageDraw.Draw(im, "RGBA")

    rng = random.Random(1956)
    for _ in range(220):
        x, y = rng.randrange(W), rng.randrange(H)
        if 288 <= x <= 1912 and 78 <= y <= 1002:
            continue
        # Keep top-left logo area (0..290 x 0..220) and 4 player card zones crisp and dot-free.
        if x < 290 and y < 220:
            continue
        if x < 285 and any(top + 12 <= y <= top + 172 for top in CARD_TOPS):
            continue
        r = rng.choice((1, 1, 1, 2, 2, 3))
        d.ellipse((x - r, y - r, x + r, y + r), fill=rng.choice(((90, 184, 230, 225), (155, 222, 250, 235), (220, 246, 255, 240))))
    for x, y in ((383, 35), (799, 19), (1610, 47), (1790, 1036), (505, 1048)):
        d.ellipse((x - 2, y - 2, x + 2, y + 2), fill=(239, 77, 88, 255))

    d.rectangle(GAME_HOLE, fill=(0, 0, 0, 0))
    return im


def _draw_aligned_frame(d: ImageDraw.ImageDraw) -> None:
    """Draw pixel-exact concentric frame around GAME_HOLE (300..1899 x 90..989) with flush bottom accent."""
    # Outer deep-navy bezel: x=290..1909, y=80..999 (6px thick)
    d.rectangle((290, 80, 1909, 999), outline=(6, 43, 94, 255), width=6)
    # Middle sky-cyan rim: x=296..1903, y=86..993 (3px thick)
    d.rectangle((296, 86, 1903, 993), outline=(82, 180, 226, 255), width=3)
    # Inner crisp ice-white hairline: x=299..1900, y=89..990 (1px thick, strictly outside 1600x900 hole)
    d.rectangle((299, 89, 1900, 990), outline=(221, 247, 255, 255), width=1)

    # Symmetric highlight segments centered around X=1100
    d.line((348, 87, 756, 87), fill=(196, 240, 255, 255), width=2)
    d.line((1444, 87, 1852, 87), fill=(196, 240, 255, 255), width=2)
    d.line((348, 992, 756, 992), fill=(196, 240, 255, 255), width=2)
    d.line((1444, 992, 1852, 992), fill=(196, 240, 255, 255), width=2)

    # 4 exact symmetric L-brackets flush along the middle cyan rim corners (no overhang/offset)
    arm = 30
    corners = (
        (296, 86, 1, 1),
        (1903, 86, -1, 1),
        (296, 993, 1, -1),
        (1903, 993, -1, -1),
    )
    for cx, cy, dx, dy in corners:
        d.line((cx, cy, cx + dx * arm, cy), fill=(238, 251, 255, 255), width=3)
        d.line((cx, cy, cx, cy + dy * arm), fill=(238, 251, 255, 255), width=3)

    # Bottom accent bar flush left=290 and right=1909 with outer bezel
    d.line((290, 1018, 1909, 1018), fill=(60, 164, 219, 255), width=3)
    d.line((290, 1018, 668, 1018), fill=(241, 82, 92, 255), width=3)


def build_decor_overlay() -> Image.Image:
    """Build ONLY the transparent UI chrome layer (aligned frame border, accent bar, 4 card guides & avatar rings)."""
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im, "RGBA")
    _draw_aligned_frame(d)
    cards(im, [], False)
    d = ImageDraw.Draw(im, "RGBA")
    d.rectangle(GAME_HOLE, fill=(0, 0, 0, 0))
    return im


def background(*, include_text: bool = True) -> Image.Image:
    im = background_only()
    d = ImageDraw.Draw(im, "RGBA")
    _draw_aligned_frame(d)
    d.rectangle(GAME_HOLE, fill=(0, 0, 0, 0))

    if include_text:
        text(d, (330, 47), "雀魂赛事 · 对局直播", 27, "#f4fbff", anchor="lm")
        text(d, (1535, 47), "MAHJONG  /  LIVE", 19, "#d5f0ff", anchor="lm")
        d.line((1742, 22, 1742, 68), fill=(209, 243, 255, 255), width=1)
        d.rounded_rectangle((1775, 23, 1883, 63), 19, fill=(237, 52, 66, 255))
        text(d, (1829, 44), "LIVE", 20, "#ffffff", anchor="mm")
        text(d, (329, 1053), "雀魂赛事直播间", 20, "#e4f5ff", anchor="lm")
        text(d, (1882, 1053), "2026  /  MAHJONG LIVE", 19, "#d4efff", anchor="rm")
    return im


def cards(im: Image.Image, players: list[dict], filled: bool) -> None:
    # Four open leaderboard rows, as in the original Four Symbols layout.
    glow = Image.new("RGBA", im.size)
    gd = ImageDraw.Draw(glow)
    for top in CARD_TOPS:
        gd.ellipse((17, top + 14, 132, top + 129), fill=(145, 224, 254, 90))
    im.alpha_composite(glow.filter(ImageFilter.GaussianBlur(10)))
    d = ImageDraw.Draw(im, "RGBA")
    for i, top in enumerate(CARD_TOPS):
        d.line((16, top - 8, 274, top - 8), fill=(63, 148, 206, 255), width=1)
        d.line((16, top + 174, 274, top + 174), fill=(54, 134, 196, 255), width=1)
        d.line((16, top + 174, 82, top + 174), fill=(220, 245, 255, 255), width=2)
        d.ellipse((271, top + 171, 277, top + 177), fill=(220, 245, 255, 255))
        d.ellipse((18, top + 18, 126, top + 126), fill=(204, 240, 252, 255), outline=(117, 211, 245, 255), width=4)
        # The live overlay supplies avatars so this frame can be reused for
        # future matches without rebuilding its PNG.
        d.ellipse((24, top + 24, 120, top + 120), fill=(235, 250, 255, 255))
        if filled:
            avatar_path = AVATARS / f"{SIDE_ORDER[i]}.png"
            if avatar_path.exists():
                avatar = Image.open(avatar_path).convert("RGBA").resize((96, 96), Image.Resampling.LANCZOS)
                im.alpha_composite(avatar, (24, top + 24))
        d.ellipse((24, top + 24, 120, top + 120), outline=(22, 110, 181, 255), width=2)
        if filled:
            p = players[i]
            text(d, (136, top + 60), p.get("score", "—"), 39, "#ffffff", anchor="lm")
            text(d, (136, top + 107), p.get("points", "—"), 28, "#ffe3e8", anchor="lm")
            text(d, (23, top + 151), p.get("name", f"选手{i + 1}"), 24, "#f5fcff", anchor="lm")
        # Fine ticker marks aligned cleanly inside right margin x=274.
        for j in range(3):
            d.line((246 + 11 * j, top + 136, 251 + 11 * j, top + 136), fill=(124, 212, 240, 255), width=2)


def build(players: list[dict], filled: bool) -> Image.Image:
    im = background(include_text=True)
    logo_src = LOGO_DIR / "默认_图标源文件.png"
    if logo_src.exists():
        badge = default_logo_image().resize((208, 208), Image.Resampling.LANCZOS)
        im.alpha_composite(badge, (43, 8))
    cards(im, players, filled)
    assert im.getpixel((1000, 500))[3] == 0
    return im


def build_clean_base() -> Image.Image:
    """Build the exact Four-Symbols frame without hardcoded team text or badge."""
    im = background(include_text=False)
    cards(im, [], False)
    assert im.getpixel((1000, 500))[3] == 0
    return im


def default_logo_image() -> Image.Image:
    """Return the default 512px circular crop of the bundled default logo source."""
    logo_src = LOGO_DIR / "默认_图标源文件.png"
    if not logo_src.exists():
        logo_src = ROOT / "team_logo_source.png"
    source = Image.open(logo_src).convert("RGBA")
    if source.size == (1440, 1080) or (source.width >= 1200 and source.height >= 960):
        badge = source.crop((266, 44, 1168, 946))
    else:
        side = min(source.width, source.height)
        x0 = (source.width - side) // 2
        y0 = (source.height - side) // 2
        badge = source.crop((x0, y0, x0 + side, y0 + side))
    existing_alpha = badge.getchannel("A")
    mask = Image.new("L", badge.size, 0)
    ImageDraw.Draw(mask).ellipse((2, 2, badge.width - 3, badge.height - 3), fill=255)
    soft_mask = mask.filter(ImageFilter.GaussianBlur(0.7))
    badge.putalpha(ImageChops.darker(existing_alpha, soft_mask))
    return badge.resize((512, 512), Image.Resampling.LANCZOS)


def compose_branded_frame(
    base_im: Image.Image,
    branding: dict,
    logo_im: Image.Image | None,
    decor_im: Image.Image | None = None,
) -> Image.Image:
    """Compose a downloadable 1920x1080 static frame PNG with independent background, decor, logo & text layers."""
    if branding.get("show_frame", True):
        im = base_im.convert("RGBA").resize((W, H), Image.Resampling.LANCZOS)
    else:
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    scrim = float(branding.get("frame_scrim", 0.0) or 0.0)
    if scrim > 0.01:
        alpha = max(0, min(220, int(round(scrim * 255))))
        ov = Image.new("RGBA", (W, H), (4, 12, 26, alpha))
        ImageDraw.Draw(ov, "RGBA").rectangle(GAME_HOLE, fill=(0, 0, 0, 0))
        im.alpha_composite(ov)
    if branding.get("show_decor", True) and decor_im is not None:
        im.alpha_composite(decor_im.convert("RGBA").resize((W, H), Image.Resampling.LANCZOS))
    if branding.get("show_logo", True) and logo_im is not None:
        sz = max(100, min(240, int(branding.get("logo_size", 208))))
        dx = int(branding.get("logo_dx", 0))
        dy = int(branding.get("logo_dy", 0))
        lx = int(round(145 - sz / 2 + dx))
        ly = int(round(112 - sz / 2 + dy))
        bd = branding.get("logo_backdrop", "none")
        if bd == "white_circle":
            pad = 14
            bd_d = ImageDraw.Draw(im, "RGBA")
            bd_d.ellipse((lx, ly, lx + sz - 1, ly + sz - 1), fill=(248, 252, 255, 255), outline=(154, 217, 255, 224), width=3)
            inner = max(32, sz - pad * 2)
            badge = logo_im.convert("RGBA")
            badge.thumbnail((inner, inner), Image.Resampling.LANCZOS)
            bw, bh = badge.size
            im.alpha_composite(badge, (lx + (sz - bw) // 2, ly + (sz - bh) // 2))
        else:
            badge = logo_im.convert("RGBA")
            badge.thumbnail((sz, sz), Image.Resampling.LANCZOS)
            bw, bh = badge.size
            im.alpha_composite(badge, (lx + (sz - bw) // 2, ly + (sz - bh) // 2))
    d = ImageDraw.Draw(im, "RGBA")
    if branding.get("show_titles", True):
        if branding.get("title_top_left"):
            text(d, (330, 47), branding["title_top_left"], 27, "#f4fbff", anchor="lm")
        if branding.get("title_top_right"):
            text(d, (1718, 47), branding["title_top_right"], 19, "#d5f0ff", anchor="rm")
        if branding.get("live_badge"):
            d.line((1742, 22, 1742, 68), fill=(209, 243, 255, 255), width=1)
            d.rounded_rectangle((1775, 23, 1883, 63), 19, fill=(237, 52, 66, 255))
            text(d, (1829, 44), branding["live_badge"], 20, "#ffffff", anchor="mm")
    if branding.get("show_footer", True):
        if branding.get("footer_left"):
            text(d, (329, 1053), branding["footer_left"], 20, "#e4f5ff", anchor="lm")
        if branding.get("footer_right"):
            text(d, (1882, 1053), branding["footer_right"], 19, "#d4efff", anchor="rm")
    d.rectangle(GAME_HOLE, fill=(0, 0, 0, 0))
    return im


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference", help="Earlier match screenshot for preview only")
    parser.add_argument("--game-rect", default="263,73,1687,887", help="Preview game region x1,y1,x2,y2")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    players = json.loads((ROOT / "players.json").read_text(encoding="utf-8"))
    blank = build(players, False)
    blank.save(OUT / "成电四象风格-自动比分用.png")
    # The supplied real game screenshot starts at 25000 in every seat.
    sample = [{"name": p.get("name") or f"选手{i + 1}", "score": "25000", "points": "— pt"}
              for i, p in enumerate(players)]
    filled = build(sample, True)
    filled.save(OUT / "成电四象风格-静态示例.png")
    if args.reference:
        screenshot = Image.open(args.reference).convert("RGB")
        rect = tuple(map(int, args.game_rect.split(",")))
        game = screenshot.crop(rect).resize((1600, 900), Image.Resampling.LANCZOS)
        preview = Image.new("RGBA", (W, H), (13, 87, 153, 255))
        preview.paste(game, (GAME[0], GAME[1]))
        preview.alpha_composite(filled)
        preview.convert("RGB").save(OUT / "成电四象风格-效果预览.jpg", quality=92, subsampling=0)
    print(OUT)


if __name__ == "__main__":
    main()
