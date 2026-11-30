"""Local, configurable Mahjong Soul live broadcast workbench & 1-layer overlay.

Single browser source for Bilibili Live / OBS (1920x1080):
    http://127.0.0.1:8765/live
Unified local Web Workbench:
    http://127.0.0.1:8765/
Legacy overlay-only source (for 3-layer static PNG setups):
    http://127.0.0.1:8765/overlay-four
"""

from __future__ import annotations

import argparse
import csv
import ctypes
from ctypes import wintypes
from difflib import SequenceMatcher
from io import BytesIO, StringIO
import itertools
import json
import logging
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
import webbrowser

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "score_ocr_vendor"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import cv2  # noqa: F401
    import numpy as np
    import onnxruntime  # noqa: F401
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageGrab, ImageOps, UnidentifiedImageError
    from rapidocr import RapidOCR  # noqa: E402
except ModuleNotFoundError as exc:
    print(f"\n[启动失败] 缺少运行依赖：{exc.name}")
    print("请在项目根目录执行以下命令安装完整依赖（含 OCR 与 onnxruntime 推理引擎）：")
    print("    pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple")
    print("或直接双击「启动自动比分.cmd」，按提示一键自动创建 .venv 并配置 OCR 环境。\n")
    sys.exit(1)

import build_overlay_four_style as frame_builder  # noqa: E402

REGIONS = ROOT / "score_regions.json"
PLAYERS = ROOT / "players.json"
MATCH_STATE = ROOT / "match_state.json"

# 1-to-1 layered local asset folders mirroring the Web Console layers
ASSETS_DIR = ROOT / "素材"
BG_DIR = ASSETS_DIR / "01_背景底图"
DECOR_DIR = ASSETS_DIR / "02_边框装饰层"
LOGO_DIR = ASSETS_DIR / "03_左上角图标"
UPLOADED_AVATARS = ASSETS_DIR / "04_选手头像"
AVATARS = UPLOADED_AVATARS / "默认头像"
COMMENTATOR_AVATARS = ASSETS_DIR / "05_解说头像"
DEFAULT_EXPORT_DIR_REL = "导出"

CLEAN_BG_ONLY = BG_DIR / "默认_四象星空背景.png"
CUSTOM_FRAME_PATH = BG_DIR / "当前_自定义背景.png"
DECOR_OVERLAY = DECOR_DIR / "默认_四象边框装饰.png"
CUSTOM_DECOR_PATH = DECOR_DIR / "当前_自定义边框.png"
DEFAULT_LOGO_SOURCE = LOGO_DIR / "默认_图标源文件.png"
CUSTOM_LOGO_PATH = LOGO_DIR / "当前_自定义图标.png"

SEAT_CYCLE = ("left", "bottom", "right", "top")
WINDS = ("东", "南", "西", "北")
DEFAULT_UMA = [15.0, 5.0, -5.0, -15.0]
DEFAULT_ORIGIN = 25000
AVATAR_DEFAULTS = SEAT_CYCLE
MAX_AVATAR_BYTES = 8 * 1024 * 1024
MAX_ASSET_BYTES = 20 * 1024 * 1024
LOG = logging.getLogger("score_live")

EXCLUDED_WINDOW_KEYWORDS = (
    "控制台",
    "工作台",
    "雀魂直播",
    "cmd.exe",
    "powershell",
    "windows terminal",
    "visual studio",
    "antigravity",
    "启动自动比分",
    "启动演示比分",
)

DEFAULT_SITUATION_REGIONS = {
    "round": [0.468, 0.350, 0.532, 0.394],
    "remain": [0.468, 0.388, 0.532, 0.428],
    "riichi": [0.044, 0.118, 0.088, 0.166],
    "honba": [0.115, 0.118, 0.162, 0.166],
}
DEFAULT_DEALER_CORNERS = {
    "left": [0.417, 0.285, 0.452, 0.335],
    "bottom": [0.410, 0.448, 0.446, 0.498],
    "right": [0.550, 0.448, 0.586, 0.498],
    "top": [0.548, 0.285, 0.583, 0.335],
}
DEFAULT_NAME_REGIONS = {
    "left": [0.005, 0.348, 0.118, 0.402],
    "bottom": [0.130, 0.742, 0.305, 0.808],
    "right": [0.875, 0.344, 0.995, 0.402],
    "top": [0.680, 0.130, 0.805, 0.178],
}
DEFAULT_AVATAR_REGIONS = {
    "left": [0.041, 0.256, 0.086, 0.338],
    "bottom": [0.226, 0.657, 0.271, 0.739],
    "right": [0.898, 0.249, 0.943, 0.331],
    "top": [0.715, 0.041, 0.760, 0.123],
}

DEFAULT_BRANDING = {
    "title_top_left": "雀魂赛事 · 淘汰赛直播",
    "title_top_right": "MAHJONG / LIVE",
    "live_badge": "LIVE",
    "footer_left": "雀魂赛事直播导播台 · 本地自动抓分",
    "footer_right": "2026 / MAHJONG LIVE",
    "hanchan1_label": "第1半庄",
    "hanchan2_label": "第2半庄",
    "waiting_label": "等待场况",
    "label_live_pt": "本局",
    "label_h1_pt": "半1",
    "label_total_pt": "总分",
    "rank_suffix": "位",
    "show_frame": True,
    "show_decor": True,
    "frame_scrim": 0.0,
    "show_logo": True,
    "logo_shape": "circle",
    "logo_backdrop": "none",
    "logo_size": 208,
    "logo_dx": 0,
    "logo_dy": 0,
    "show_titles": True,
    "show_hud": True,
    "show_footer": True,
}
DEFAULT_COMMENTATORS = {
    "enabled": False,
    "position": "bottom-right",
    "display_mode": "avatar_name",
    "label": "解说",
    "items": [
        {"id": "c1", "name": "", "role": ""},
        {"id": "c2", "name": "", "role": ""},
    ],
}
DEFAULT_RULES = {
    "origin": DEFAULT_ORIGIN,
    "uma": list(DEFAULT_UMA),
    "advancing_count": 2,
}
DEFAULT_RULE_PRESETS = [
    {"id": "preset_1", "name": "标准25000(5-15)", "origin": 25000, "uma": [15.0, 5.0, -5.0, -15.0], "advancing_count": 2},
    {"id": "preset_2", "name": "M-League", "origin": 30000, "uma": [30.0, 10.0, -10.0, -30.0], "advancing_count": 2},
]
DEFAULT_CAPTURE = {
    "mode": "window",
    "window_title": "雀魂",
    "selected_hwnd": None,
    "active_test_file": "",
}
DEFAULT_EXPORT = {
    "output_dir": DEFAULT_EXPORT_DIR_REL,
}


def find_test_dir() -> Path | None:
    """Locate the workspace test/ directory without changing folder hierarchy."""
    for candidate in (ROOT / "test", ROOT.parent / "test", ROOT.parent.parent / "test"):
        if candidate.is_dir():
            return candidate
    return None


def list_test_scene_files() -> list[Path]:
    tdir = find_test_dir()
    if not tdir:
        return []
    found: list[Path] = []
    for ext in ("*.png", "*.jpg", "*.jpeg"):
        found.extend(sorted(tdir.glob(ext)))
    return found


def _save_png_atomic(im: Image.Image, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".png", delete=False) as tmp:
        im.save(tmp.name, format="PNG", optimize=True)
        tmp_path = Path(tmp.name)
    os.replace(tmp_path, target)


def ensure_clean_base_frame() -> Path:
    """Ensure independent 1-to-1 layered asset directories, export directory, and default Four-Symbols layers exist."""
    for d in (BG_DIR, DECOR_DIR, LOGO_DIR, UPLOADED_AVATARS, AVATARS, COMMENTATOR_AVATARS, ROOT / DEFAULT_EXPORT_DIR_REL):
        d.mkdir(parents=True, exist_ok=True)
    if not CLEAN_BG_ONLY.exists():
        _save_png_atomic(frame_builder.background_only(), CLEAN_BG_ONLY)
    if not DECOR_OVERLAY.exists():
        _save_png_atomic(frame_builder.build_decor_overlay(), DECOR_OVERLAY)
    return CLEAN_BG_ONLY


def resolve_export_dir(match_state: dict | None = None, *, ensure: bool = False) -> tuple[Path, str]:
    """Resolve user-configured export folder (relative to project root or absolute path)."""
    ms = match_state if isinstance(match_state, dict) else load_match_state_file()
    raw_dir = str((ms.get("export") or {}).get("output_dir", DEFAULT_EXPORT_DIR_REL)).strip().strip('"').strip("'")
    if not raw_dir:
        raw_dir = DEFAULT_EXPORT_DIR_REL
    p = Path(raw_dir)
    resolved = p.resolve() if p.is_absolute() else (ROOT / p).resolve()
    if ensure:
        resolved.mkdir(parents=True, exist_ok=True)
    return resolved, raw_dir


def pick_folder_dialog(initial_dir: Path) -> str | None:
    """Open native Windows folder selection dialog via STA PowerShell."""
    init_str = str(initial_dir).replace("'", "''")
    ps = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
        "$d.Description = '选择默认导出保存文件夹'; "
        "$d.ShowNewFolderButton = $true; "
        f"if (Test-Path -LiteralPath '{init_str}') {{ $d.SelectedPath = '{init_str}' }}; "
        "$top = New-Object System.Windows.Forms.Form; $top.TopMost = $true; "
        "if ($d.ShowDialog($top) -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.SelectedPath }"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-Command", ps],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    chosen = (proc.stdout or "").strip()
    return chosen or None


_DEFAULT_LOGO_BYTES_CACHE: bytes | None = None


def default_logo_bytes() -> bytes:
    global _DEFAULT_LOGO_BYTES_CACHE
    if _DEFAULT_LOGO_BYTES_CACHE is None:
        im = frame_builder.default_logo_image()
        buf = BytesIO()
        im.save(buf, format="PNG", optimize=True)
        _DEFAULT_LOGO_BYTES_CACHE = buf.getvalue()
    return _DEFAULT_LOGO_BYTES_CACHE


def resolve_frame_path() -> tuple[Path, str]:
    if CUSTOM_FRAME_PATH.exists():
        return CUSTOM_FRAME_PATH, f"custom-{CUSTOM_FRAME_PATH.stat().st_mtime_ns}"
    base = ensure_clean_base_frame()
    return base, f"bg-{base.stat().st_mtime_ns}"


def resolve_decor_path() -> tuple[Path, str]:
    if CUSTOM_DECOR_PATH.exists():
        return CUSTOM_DECOR_PATH, f"custom-{CUSTOM_DECOR_PATH.stat().st_mtime_ns}"
    ensure_clean_base_frame()
    return DECOR_OVERLAY, f"decor-{DECOR_OVERLAY.stat().st_mtime_ns}"


def resolve_logo_bytes() -> tuple[bytes, str]:
    if CUSTOM_LOGO_PATH.exists():
        return CUSTOM_LOGO_PATH.read_bytes(), f"custom-{CUSTOM_LOGO_PATH.stat().st_mtime_ns}"
    raw = default_logo_bytes()
    ver = f"default-{DEFAULT_LOGO_SOURCE.stat().st_mtime_ns if DEFAULT_LOGO_SOURCE.exists() else len(raw)}"
    return raw, ver


def sanitize_cid(cid: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", str(cid or ""))[:16]
    return clean or "c1"


def commentator_avatar_path(cid: str) -> Path:
    return COMMENTATOR_AVATARS / f"{sanitize_cid(cid)}.png"


def avatar_path(index: int) -> Path:
    uploaded = UPLOADED_AVATARS / f"{index}.png"
    return uploaded if uploaded.exists() else AVATARS / f"{AVATAR_DEFAULTS[index]}.png"


def make_circle_png(square_rgb: Image.Image, size: int = 256) -> bytes:
    """Directly clip a cropped portrait into a smooth circular PNG."""
    hi = size * 2
    img = ImageOps.fit(square_rgb.convert("RGBA"), (hi, hi), Image.Resampling.LANCZOS)
    mask = Image.new("L", (hi, hi), 0)
    ImageDraw.Draw(mask).ellipse((2, 2, hi - 3, hi - 3), fill=255)
    img.putalpha(mask)
    img = img.resize((size, size), Image.Resampling.LANCZOS)
    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def prepare_avatar(raw: bytes, size: int = 512) -> bytes:
    """Center-crop an uploaded picture to a transparent circle."""
    with Image.open(BytesIO(raw)) as source:
        if source.width > 8192 or source.height > 8192 or source.width < 16 or source.height < 16:
            raise ValueError("图片尺寸应在 16～8192 像素之间")
        source = ImageOps.exif_transpose(source)
        square = ImageOps.fit(source.convert("RGBA"), (size, size), Image.Resampling.LANCZOS)
    circle = Image.new("L", (size, size), 0)
    ImageDraw.Draw(circle).ellipse((0, 0, size - 1, size - 1), fill=255)
    square.putalpha(ImageChops.multiply(square.getchannel("A"), circle))
    output = BytesIO()
    square.save(output, format="PNG", optimize=True)
    return output.getvalue()


def _remove_solid_logo_bg(im: Image.Image, tol: float = 34.0) -> Image.Image:
    """Remove border-connected solid background from a logo while preserving interior shapes."""
    import cv2

    rgba = np.asarray(im.convert("RGBA")).copy()
    h, w = rgba.shape[:2]
    if h < 16 or w < 16:
        return im
    border = np.concatenate([rgba[0, :], rgba[-1, :], rgba[:, 0], rgba[:, -1]], axis=0)
    if float((border[:, 3] < 20).mean()) > 0.60:
        return im  # Already transparent around border

    opaque_border = border[border[:, 3] >= 20][:, :3].astype(np.float32)
    if len(opaque_border) == 0:
        return im
    bg_rgb = np.median(opaque_border, axis=0)
    rgb = rgba[:, :, :3].astype(np.float32)
    dist = np.linalg.norm(rgb - bg_rgb, axis=2)

    cand = (dist <= tol).astype(np.uint8)
    num_labels, labels = cv2.connectedComponents(cand, connectivity=8)
    edge_labels = set(np.unique(labels[0, :])) | set(np.unique(labels[-1, :])) | set(np.unique(labels[:, 0])) | set(np.unique(labels[:, -1]))
    edge_labels.discard(0)
    if not edge_labels:
        return im

    bg_mask = np.isin(labels, list(edge_labels))
    # Soft defringe transition for pixels just outside the removed background
    fg_alpha = np.where(bg_mask, 0.0, 255.0).astype(np.float32)
    dilated_bg = cv2.dilate(bg_mask.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=1).astype(bool)
    edge_band = dilated_bg & (~bg_mask)
    soft_edge = np.clip((dist - tol * 0.85) / max(1.0, tol * 0.9), 0.0, 1.0) * 255.0
    fg_alpha[edge_band] = np.minimum(fg_alpha[edge_band], soft_edge[edge_band])

    # Keep existing alpha and feather cleanly
    orig_a = rgba[:, :, 3].astype(np.float32)
    new_a = np.minimum(orig_a, fg_alpha)
    new_a = cv2.GaussianBlur(new_a, (0, 0), sigmaX=0.65)
    rgba[:, :, 3] = np.clip(new_a, 0, 255).astype(np.uint8)

    out = Image.fromarray(rgba, mode="RGBA")
    bbox = out.getbbox()
    if bbox:
        bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
        pad = max(2, int(round(max(bw, bh) * 0.04)))
        x1 = max(0, bbox[0] - pad)
        y1 = max(0, bbox[1] - pad)
        x2 = min(w, bbox[2] + pad)
        y2 = min(h, bbox[3] + pad)
        out = out.crop((x1, y1, x2, y2))
    return out


def _polish_logo_edges(im: Image.Image) -> Image.Image:
    """Sharpen fuzzy logo contours and smooth jagged alpha stair-stepping."""
    rgba = im.convert("RGBA")
    rgb = rgba.convert("RGB").filter(ImageFilter.UnsharpMask(radius=1.1, percent=115, threshold=3))
    a_arr = np.asarray(rgba.getchannel("A").filter(ImageFilter.GaussianBlur(radius=0.55)), dtype=np.float32)
    a_clean = np.clip((a_arr - 20.0) * 1.16, 0.0, 255.0).astype(np.uint8)
    out = rgb.convert("RGBA")
    out.putalpha(Image.fromarray(a_clean, mode="L"))
    return out


def prepare_logo_png(
    raw: bytes,
    *,
    shape: str = "circle",
    size: int = 512,
    remove_bg: bool = False,
    enhance_edges: bool = True,
) -> bytes:
    """Prepare a tournament logo with optional solid-bg removal, anti-aliased edge polishing, and circle/original shape."""
    with Image.open(BytesIO(raw)) as source:
        if source.width > 8192 or source.height > 8192 or source.width < 16 or source.height < 16:
            raise ValueError("图标尺寸应在 16～8192 像素之间")
        im = ImageOps.exif_transpose(source).convert("RGBA")
    if remove_bg:
        im = _remove_solid_logo_bg(im)
    if shape == "circle":
        hi = size * 2
        sq = ImageOps.fit(im, (hi, hi), Image.Resampling.LANCZOS)
        circle = Image.new("L", (hi, hi), 0)
        ImageDraw.Draw(circle).ellipse((2, 2, hi - 3, hi - 3), fill=255)
        sq.putalpha(ImageChops.multiply(sq.getchannel("A"), circle))
        im = sq.resize((size, size), Image.Resampling.LANCZOS)
    else:
        im.thumbnail((size, size), Image.Resampling.LANCZOS)
    if enhance_edges:
        im = _polish_logo_edges(im)
    out = BytesIO()
    im.save(out, format="PNG", optimize=True)
    return out.getvalue()


def prepare_frame_png(raw: bytes, *, cutout_game_hole: bool = True) -> bytes:
    """Validate and fit an uploaded background image to 1920x1080 RGBA, optionally cutting out the 1600x900 game viewport."""
    with Image.open(BytesIO(raw)) as source:
        if source.width > 8192 or source.height > 8192 or source.width < 320 or source.height < 180:
            raise ValueError("背景图尺寸应在 320×180～8192×8192 像素之间")
        src = ImageOps.exif_transpose(source).convert("RGBA")
        im = src if src.size == (1920, 1080) else ImageOps.fit(src, (1920, 1080), Image.Resampling.LANCZOS)
    if cutout_game_hole:
        ImageDraw.Draw(im, "RGBA").rectangle(frame_builder.GAME_HOLE, fill=(0, 0, 0, 0))
    out = BytesIO()
    im.save(out, format="PNG", optimize=True)
    return out.getvalue()


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 1)]


def window_list() -> list[tuple[int, str]]:
    user32 = ctypes.windll.user32
    found: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def visit(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if buf.value.strip():
                    found.append((hwnd, buf.value.strip()))
        return True

    user32.EnumWindows(visit, 0)
    return found


def client_area(hwnd: int) -> tuple[int, int, int, int]:
    user32 = ctypes.windll.user32
    rect = RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        raise RuntimeError("无法读取窗口大小")
    start = POINT(rect.left, rect.top)
    end = POINT(rect.right, rect.bottom)
    user32.ClientToScreen(hwnd, ctypes.byref(start))
    user32.ClientToScreen(hwnd, ctypes.byref(end))
    if end.x <= start.x or end.y <= start.y:
        raise RuntimeError("窗口已最小化")
    return start.x, start.y, end.x, end.y


def _point_belongs_to_window(hwnd: int, x: int, y: int) -> bool:
    try:
        user32 = ctypes.windll.user32
        user32.WindowFromPoint.argtypes = [POINT]
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        hit = user32.WindowFromPoint(POINT(int(x), int(y)))
        if not hit:
            return False
        root_hit = user32.GetAncestor(hit, 2)  # GA_ROOT
        return int(hit) == int(hwnd) or int(root_hit) == int(hwnd)
    except Exception:
        return False


def is_window_center_visible(hwnd: int, area: tuple[int, int, int, int]) -> bool:
    """Return True if the center of hwnd is visibly unoccluded on any monitor (even when not foreground)."""
    cx = (area[0] + area[2]) // 2
    cy = (area[1] + area[3]) // 2
    return _point_belongs_to_window(hwnd, cx, cy)


def is_window_fully_visible(hwnd: int, area: tuple[int, int, int, int]) -> bool:
    """Return True if center and all 4 inset corners of hwnd are unobstructed on screen."""
    x1, y1, x2, y2 = area
    w, h = x2 - x1, y2 - y1
    if w < 100 or h < 100:
        return False
    mx, my = max(12, w // 12), max(12, h // 12)
    points = (
        ((x1 + x2) // 2, (y1 + y2) // 2),
        (x1 + mx, y1 + my),
        (x2 - mx, y1 + my),
        (x1 + mx, y2 - my),
        (x2 - mx, y2 - my),
    )
    return all(_point_belongs_to_window(hwnd, px, py) for px, py in points)


def trim_black_padding(image: Image.Image, threshold: int = 10) -> Image.Image:
    """Strip solid-black DPI scaling void (e.g. 125%/150%/200% PrintWindow offset) or pure-black bars."""
    rgb = image.convert("RGB")
    arr = np.asarray(rgb)
    h, w = arr.shape[:2]
    if w < 64 or h < 64:
        return rgb
    row_active = np.where(arr.max(axis=(1, 2)) > threshold)[0]
    col_active = np.where(arr.max(axis=(0, 2)) > threshold)[0]
    if len(row_active) == 0 or len(col_active) == 0:
        return rgb
    y1, y2 = int(row_active[0]), int(row_active[-1]) + 1
    x1, x2 = int(col_active[0]), int(col_active[-1]) + 1
    nw, nh = x2 - x1, y2 - y1
    if nw >= 320 and nh >= 180 and (nw < w * 0.985 or nh < h * 0.985):
        return rgb.crop((x1, y1, x2, y2))
    return rgb


def list_candidate_windows() -> list[dict]:
    """Return usable visible windows for the web UI dropdown."""
    out: list[dict] = []
    for hwnd, text in window_list():
        low = text.lower()
        if any(bad in low for bad in EXCLUDED_WINDOW_KEYWORDS):
            continue
        try:
            x1, y1, x2, y2 = client_area(hwnd)
        except RuntimeError:
            continue
        w, h = x2 - x1, y2 - y1
        if w < 480 or h < 300:
            continue
        is_majsoul = ("雀魂" in text) or ("mahjongsoul" in low)
        out.append({"hwnd": int(hwnd), "title": text, "width": w, "height": h, "recommended": is_majsoul})
    out.sort(key=lambda item: (not item["recommended"], -(item["width"] * item["height"])))
    return out


def find_game_window(title_query: str, selected_hwnd: int | None = None) -> tuple[int, str, bool] | None:
    """Find the best game window (or explicitly selected HWND).

    Returns (hwnd, title, is_minimized) or None.
    """
    user32 = ctypes.windll.user32
    visible = window_list()
    if selected_hwnd:
        for hwnd, text in visible:
            if int(hwnd) == int(selected_hwnd):
                minimized = bool(user32.IsIconic(hwnd))
                if minimized:
                    return hwnd, text, True
                try:
                    x1, y1, x2, y2 = client_area(hwnd)
                    if x2 - x1 >= 320 and y2 - y1 >= 180:
                        return hwnd, text, False
                except RuntimeError:
                    return hwnd, text, True
    query = (title_query or "雀魂").lower().strip()
    candidates: list[tuple[int, int, int, int, str, bool]] = []
    for hwnd, text in visible:
        low = text.lower()
        if query not in low:
            continue
        if any(bad in low for bad in EXCLUDED_WINDOW_KEYWORDS):
            continue
        minimized = bool(user32.IsIconic(hwnd))
        if minimized:
            priority = 2 if ("雀魂麻将" in text or "雀魂麻將" in text or "mahjongsoul" in low) else 1
            candidates.append((0, priority, 0, hwnd, text, True))
            continue
        try:
            x1, y1, x2, y2 = client_area(hwnd)
        except RuntimeError:
            continue
        w, h = x2 - x1, y2 - y1
        if w < 320 or h < 180:
            continue
        priority = 2 if ("雀魂麻将" in text or "雀魂麻將" in text or "mahjongsoul" in low) else 1
        candidates.append((1, priority, w * h, hwnd, text, False))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    _, _, _, hwnd, text, minimized = candidates[0]
    return hwnd, text, minimized


def capture_window(hwnd: int) -> Image.Image | None:
    """Ask Windows to render the game's client area even when another window covers it."""
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(BITMAPINFO),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]

    rect = RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return None
    info = BITMAPINFO()
    info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    info.bmiHeader.biWidth = width
    info.bmiHeader.biHeight = -height
    info.bmiHeader.biPlanes = 1
    info.bmiHeader.biBitCount = 32
    info.bmiHeader.biCompression = 0
    screen_dc = user32.GetDC(hwnd)
    if not screen_dc:
        return None
    memory_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = None
    original = None
    try:
        if not memory_dc:
            return None
        pixels = ctypes.c_void_p()
        bitmap = gdi32.CreateDIBSection(
            memory_dc, ctypes.byref(info), 0, ctypes.byref(pixels), None, 0
        )
        if not bitmap or not pixels.value:
            return None
        original = gdi32.SelectObject(memory_dc, bitmap)
        if not original:
            return None
        for flags in (3, 1):
            ctypes.memset(pixels, 0, width * height * 4)
            if not user32.PrintWindow(hwnd, memory_dc, flags):
                continue
            raw_img = Image.frombytes(
                "RGB",
                (width, height),
                ctypes.string_at(pixels, width * height * 4),
                "raw",
                "BGRX",
                0,
                1,
            )
            image = trim_black_padding(raw_img)
            tw, th = image.size
            if tw < 320 or th < 180:
                continue
            arr = np.asarray(image)
            center = arr[th // 4 : (3 * th) // 4, tw // 4 : (3 * tw) // 4]
            if arr.std() > 5 and center.std() > 5:
                return image
        return None
    finally:
        if original and memory_dc:
            gdi32.SelectObject(memory_dc, original)
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if memory_dc:
            gdi32.DeleteDC(memory_dc)
        user32.ReleaseDC(hwnd, screen_dc)


def parse_rect(value: str) -> tuple[int, int, int, int]:
    result = tuple(int(v.strip()) for v in value.split(","))
    if len(result) != 4 or result[2] <= result[0] or result[3] <= result[1]:
        raise argparse.ArgumentTypeError("矩形格式应为 x1,y1,x2,y2")
    return result


def read_config() -> dict:
    cfg = json.loads(REGIONS.read_text(encoding="utf-8"))
    cfg.setdefault("sidebar_order", list(SEAT_CYCLE))
    cfg.setdefault("situation_regions", DEFAULT_SITUATION_REGIONS)
    cfg.setdefault("dealer_corners", DEFAULT_DEALER_CORNERS)
    cfg.setdefault("name_regions", DEFAULT_NAME_REGIONS)
    cfg.setdefault("avatar_regions", DEFAULT_AVATAR_REGIONS)
    return cfg


def parse_pt_value(raw) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = round(float(raw), 1)
        return 0.0 if val == 0 else val
    text = str(raw).strip()
    if not text:
        return None
    text = text.replace("＋", "+").replace("－", "-").replace("−", "-").replace("–", "-")
    match = re.search(r"[+-]?\d+(?:\.\d+)?", text)
    if not match:
        raise ValueError(f"无效的精算点数值：{raw}")
    val = round(float(match.group(0)), 1)
    if not -500.0 <= val <= 500.0:
        raise ValueError(f"精算点超出合理范围：{val}")
    return 0.0 if val == 0 else val


def format_pt(value: float | None) -> str:
    if value is None:
        return "—"
    rounded = round(float(value), 1)
    if abs(rounded) < 0.05:
        return "0.0"
    return f"{rounded:+.1f}"


def calculate_settlement(
    scores: dict[str, int | None],
    east1_seat: str | None = None,
    *,
    origin: int = DEFAULT_ORIGIN,
    uma: list[float] | tuple[float, ...] = DEFAULT_UMA,
) -> dict[str, dict]:
    """Compute settlement points using configurable origin & uma with East-1 tie-breaking."""
    if any(scores.get(side) is None for side in SEAT_CYCLE):
        return {}
    starter = east1_seat if east1_seat in SEAT_CYCLE else SEAT_CYCLE[0]
    start_idx = SEAT_CYCLE.index(starter)
    priority = {side: (SEAT_CYCLE.index(side) - start_idx) % 4 for side in SEAT_CYCLE}
    ordered = sorted(SEAT_CYCLE, key=lambda side: (-int(scores[side]), priority[side]))
    uma_list = list(uma) if len(uma) == 4 else list(DEFAULT_UMA)
    result: dict[str, dict] = {}
    for rank_idx, side in enumerate(ordered):
        score = int(scores[side])
        raw_pt = round((score - int(origin)) / 1000.0, 1)
        uma_val = float(uma_list[rank_idx])
        pt = round(raw_pt + uma_val, 1)
        if abs(pt) < 0.05:
            pt = 0.0
        result[side] = {
            "score": score,
            "rank": rank_idx + 1,
            "raw_pt": raw_pt,
            "uma": uma_val,
            "pt": pt,
            "pt_text": format_pt(pt),
            "east1_wind": WINDS[priority[side]],
        }
    return result


def score_from_text(text: str) -> int | None:
    compact = re.sub(r"[\s,，]", "", text)
    compact = (
        compact.replace("O", "0")
        .replace("o", "0")
        .replace("−", "-")
        .replace("–", "-")
        .replace("—", "-")
        .replace("－", "-")
    )
    if compact == "0":
        return 0
    matches = re.findall(r"-?\d{3,6}", compact)
    if not matches:
        return None
    value = int(matches[0])
    return value if -100000 <= value <= 300000 and value % 100 == 0 else None


def round_from_text(text: str) -> tuple[str, int, str] | None:
    match = re.search(r"([東南东西南北束柬冻])\s*([1-4])\s*局?", text)
    if not match:
        return None
    wind_map = {
        "東": "东",
        "东": "东",
        "束": "东",
        "柬": "东",
        "冻": "东",
        "南": "南",
        "西": "西",
        "北": "北",
    }
    wind = wind_map[match.group(1)]
    num = int(match.group(2))
    return wind, num, f"{wind}{num}局"


def remain_from_text(text: str) -> int | None:
    compact = text.replace("O", "0").replace("o", "0")
    match = re.search(r"余?\s*(\d{1,2})", compact)
    if not match:
        return None
    val = int(match.group(1))
    return val if 0 <= val <= 70 else None


def counter_from_text(text: str) -> int | None:
    compact = text.replace("O", "0").replace("o", "0")
    match = re.search(r"[xX×<*]\s*(\d{1,2})", compact)
    if match:
        val = int(match.group(1))
        return val if 0 <= val <= 20 else None
    nums = re.findall(r"\d{1,2}", compact)
    if nums:
        val = int(nums[-1])
        return val if 0 <= val <= 20 else None
    return None


def crop_uv(image: Image.Image, canvas: tuple[float, float, float, float], box: list[float] | tuple[float, ...]) -> Image.Image:
    gx1, gy1, gw, gh = canvas
    w, h = image.size
    u1, v1, u2, v2 = box
    x1 = max(0, min(w - 1, int(round(gx1 + u1 * gw))))
    y1 = max(0, min(h - 1, int(round(gy1 + v1 * gh))))
    x2 = max(x1 + 1, min(w, int(round(gx1 + u2 * gw))))
    y2 = max(y1 + 1, min(h, int(round(gy1 + v2 * gh))))
    return image.crop((x1, y1, x2, y2))


def rec_crop_fast(crop: Image.Image, ocr: RapidOCR, target_h: int = 48) -> tuple[str, float]:
    if crop.width < 4 or crop.height < 4:
        return "", 0.0
    scale = target_h / crop.height
    nw = max(8, int(round(crop.width * scale)))
    resized = crop.resize((nw, target_h), Image.Resampling.LANCZOS)
    result = ocr(np.asarray(resized), use_det=False, use_cls=False)
    if result.txts and result.scores:
        return result.txts[0].strip(), float(result.scores[0])
    return "", 0.0


def standard_16_9_canvas(w: int, h: int) -> tuple[float, float, float, float]:
    """Return the exact centered 16:9 game canvas inside a standalone desktop client window."""
    if w / max(1, h) >= 16.0 / 9.0:
        gh = float(h)
        gw = gh * 16.0 / 9.0
        gx1 = (w - gw) / 2.0
        gy1 = 0.0
    else:
        gw = float(w)
        gh = gw * 9.0 / 16.0
        gx1 = 0.0
        gy1 = (h - gh) / 2.0
    return (gx1, gy1, gw, gh)


def locate_game_canvas(image: Image.Image, ocr: RapidOCR) -> tuple[float, float, float, float] | None:
    """Auto-locate the 16:9 Mahjong Soul game canvas using round or top/bottom score anchors."""
    image = image.convert("RGB")
    w, h = image.size
    cx1, cy1, cx2, cy2 = int(0.34 * w), int(0.20 * h), int(0.68 * w), int(0.62 * h)
    sub = image.crop((cx1, cy1, cx2, cy2))
    target_w = min(560, sub.width)
    scale = target_w / max(1, sub.width)
    sub_small = sub.resize((target_w, max(16, int(round(sub.height * scale)))), Image.Resampling.BILINEAR)
    res = ocr(np.asarray(sub_small), use_det=True, use_cls=False)
    items: list[tuple[tuple[float, float, float, float], str, float]] = []
    if res.boxes is not None:
        for box, txt, sc in zip(res.boxes, res.txts, res.scores):
            xs = [p[0] / scale + cx1 for p in box]
            ys = [p[1] / scale + cy1 for p in box]
            items.append(((min(xs), min(ys), max(xs), max(ys)), str(txt), float(sc)))

    round_box = None
    for b, txt, sc in items:
        if round_from_text(txt) is not None and sc >= 0.60:
            round_box = b
            break

    tscore = None
    bscore = None
    rcx = (round_box[0] + round_box[2]) / 2.0 if round_box else (w / 2.0)

    if round_box is not None:
        rcy = (round_box[1] + round_box[3]) / 2.0
        rw = max(1.0, round_box[2] - round_box[0])
        rh = max(1.0, round_box[3] - round_box[1])
        for b, txt, sc in items:
            if not re.search(r"\d{3,6}", txt) or "余" in txt:
                continue
            bx = (b[0] + b[2]) / 2.0
            by = (b[1] + b[3]) / 2.0
            bw = b[2] - b[0]
            bh = b[3] - b[1]
            if abs(bx - rcx) < rw * 0.85 and bw > bh:
                if 1.3 * rh < (by - rcy) < 4.0 * rh:
                    if bscore is None or abs(bx - rcx) < abs((bscore[0] + bscore[2]) / 2.0 - rcx):
                        bscore = b
                elif 0.65 * rh < (rcy - by) < 3.0 * rh:
                    if tscore is None or abs(bx - rcx) < abs((tscore[0] + tscore[2]) / 2.0 - rcx):
                        tscore = b
    else:
        # Skin-proof fallback: locate top & bottom horizontal 3-6 digit scores aligned vertically
        # Works in standalone client, browser, AND inside Bilibili Live / OBS preview windows!
        horiz_nums = []
        for b, txt, sc in items:
            if "余" in txt:
                continue
            bx = (b[0] + b[2]) / 2.0
            by = (b[1] + b[3]) / 2.0
            bw = b[2] - b[0]
            bh = b[3] - b[1]
            if bw > bh * 1.1 and abs(bx - w / 2.0) < w * 0.14 and re.search(r"\d{3,6}", txt):
                horiz_nums.append((by, bx, b, txt))
        horiz_nums.sort(key=lambda x: x[0])
        for i in range(len(horiz_nums)):
            for j in range(i + 1, len(horiz_nums)):
                dy = horiz_nums[j][0] - horiz_nums[i][0]
                dx = abs(horiz_nums[j][1] - horiz_nums[i][1])
                if 0.042 * h <= dy <= 0.16 * h and dx < w * 0.025:
                    tscore = horiz_nums[i][2]
                    bscore = horiz_nums[j][2]
                    rcx = (horiz_nums[i][1] + horiz_nums[j][1]) / 2.0
                    break
            if tscore and bscore:
                break

    if tscore is not None and bscore is not None:
        tcy = (tscore[1] + tscore[3]) / 2.0
        bcy = (bscore[1] + bscore[3]) / 2.0
        gh = (bcy - tcy) / 0.1089
        gy1 = (tcy + bcy) / 2.0 - 0.3895 * gh
    elif round_box is not None and bscore is not None:
        rcy = (round_box[1] + round_box[3]) / 2.0
        bcy = (bscore[1] + bscore[3]) / 2.0
        gh = (bcy - rcy) / 0.0711
        gy1 = rcy - 0.3728 * gh
    elif round_box is not None and tscore is not None:
        rcy = (round_box[1] + round_box[3]) / 2.0
        tcy = (tscore[1] + tscore[3]) / 2.0
        gh = (rcy - tcy) / 0.0378
        gy1 = rcy - 0.3728 * gh
    else:
        return None

    gw = gh * 16.0 / 9.0
    gx1 = rcx - 0.5 * gw
    if gw < 320 or gh < 180 or gx1 < -0.2 * w or gy1 < -0.2 * h or gx1 + gw > 1.2 * w or gy1 + gh > 1.2 * h:
        return None
    return (gx1, gy1, gw, gh)


def detect_dealer_seat(
    image: Image.Image,
    canvas: tuple[float, float, float, float],
    config: dict,
) -> str | None:
    arr = np.asarray(image)
    h, w, _ = arr.shape
    gx1, gy1, gw, gh = canvas
    corners = config.get("dealer_corners", DEFAULT_DEALER_CORNERS)
    scores: dict[str, float] = {}
    for side in SEAT_CYCLE:
        u1, v1, u2, v2 = corners[side]
        x1 = max(0, min(w - 1, int(round(gx1 + u1 * gw))))
        y1 = max(0, min(h - 1, int(round(gy1 + v1 * gh))))
        x2 = max(x1 + 1, min(w, int(round(gx1 + u2 * gw))))
        y2 = max(y1 + 1, min(h, int(round(gy1 + v2 * gh))))
        patch = arr[y1:y2, x1:x2].astype(np.float32)
        redness = np.maximum(0.0, patch[:, :, 0] - np.maximum(patch[:, :, 1], patch[:, :, 2]))
        scores[side] = float(redness.mean())
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    if ranked[0][1] >= 14.0 and (ranked[0][1] >= ranked[1][1] * 1.35 or ranked[0][1] - ranked[1][1] >= 10.0):
        return ranked[0][0]
    return None


def derive_seat_winds(dealer_seat: str | None, round_num: int | None) -> tuple[dict[str, str], str | None]:
    if dealer_seat not in SEAT_CYCLE:
        return {}, None
    d_idx = SEAT_CYCLE.index(dealer_seat)
    seat_winds = {side: WINDS[(SEAT_CYCLE.index(side) - d_idx) % 4] for side in SEAT_CYCLE}
    east1_seat = None
    if round_num is not None and 1 <= round_num <= 4:
        east1_seat = SEAT_CYCLE[(d_idx - (round_num - 1)) % 4]
    return seat_winds, east1_seat


def detect_table_fast(
    image: Image.Image,
    ocr: RapidOCR,
    config: dict,
    canvas: tuple[float, float, float, float],
) -> dict:
    image = image.convert("RGB")
    gx1, gy1, gw, gh = canvas
    scores: dict[str, int | None] = {}
    for side, item in config["regions"].items():
        crop = crop_uv(image, canvas, item["box"]).rotate(item.get("rotate", 0), expand=True)
        txt, conf = rec_crop_fast(crop, ocr, target_h=48)
        val = score_from_text(txt) if conf >= 0.80 else None
        scores[side] = val

    sit_boxes = config.get("situation_regions", DEFAULT_SITUATION_REGIONS)
    rnd_txt, rnd_conf = rec_crop_fast(crop_uv(image, canvas, sit_boxes["round"]), ocr, target_h=48)
    rnd_parsed = round_from_text(rnd_txt) if rnd_conf >= 0.70 else None

    rem_txt, rem_conf = rec_crop_fast(crop_uv(image, canvas, sit_boxes["remain"]), ocr, target_h=48)
    remain = remain_from_text(rem_txt) if rem_conf >= 0.70 else None

    # On wider-than-16:9 windows (e.g. 2880x1512 desktop client), top-left riichi/honba HUD hugs x=0
    edge_left_canvas = (0.0, gy1, gw, gh) if gx1 > 12.0 else canvas
    riichi_txt, riichi_conf = rec_crop_fast(crop_uv(image, edge_left_canvas, sit_boxes["riichi"]), ocr, target_h=48)
    riichi = counter_from_text(riichi_txt) if riichi_conf >= 0.55 else None

    honba_txt, honba_conf = rec_crop_fast(crop_uv(image, edge_left_canvas, sit_boxes["honba"]), ocr, target_h=48)
    honba = counter_from_text(honba_txt) if honba_conf >= 0.55 else None

    dealer = detect_dealer_seat(image, canvas, config)
    round_wind = rnd_parsed[0] if rnd_parsed else None
    round_num = rnd_parsed[1] if rnd_parsed else None
    round_text = rnd_parsed[2] if rnd_parsed else None
    seat_winds, east1_seat = derive_seat_winds(dealer, round_num)

    return {
        "scores": scores,
        "round_wind": round_wind,
        "round_num": round_num,
        "round_text": round_text,
        "remaining_tiles": remain,
        "riichi_sticks": riichi,
        "honba": honba,
        "dealer_seat": dealer,
        "seat_winds": seat_winds,
        "east1_seat": east1_seat,
    }


def detect_single_seat_name_avatar(
    image: Image.Image,
    ocr: RapidOCR,
    config: dict,
    canvas: tuple[float, float, float, float],
    side: str,
) -> tuple[str, bytes | None]:
    image = image.convert("RGB")
    gx1, gy1, gw, gh = canvas
    name_boxes = config.get("name_regions", DEFAULT_NAME_REGIONS)
    avatar_boxes = config.get("avatar_regions", DEFAULT_AVATAR_REGIONS)

    u1, v1, u2, v2 = name_boxes[side]
    # On wider-than-16:9 windows, left/right UI avatars & nameplates pin to the outer window edges
    if side == "left" and gx1 > 12.0:
        rx1 = max(0, int(round(u1 * gw)))
        rx2 = min(image.width, int(round(gx1 + u2 * gw)))
    elif side == "right" and (gx1 + gw) < image.width - 12.0:
        rx1 = max(0, int(round(gx1 + u1 * gw)))
        rx2 = min(image.width, int(round(image.width - (1.0 - u2) * gw)))
    else:
        rx1 = max(0, min(image.width - 1, int(round(gx1 + u1 * gw))))
        rx2 = max(rx1 + 1, min(image.width, int(round(gx1 + u2 * gw))))
    ry1 = max(0, min(image.height - 1, int(round(gy1 + v1 * gh))))
    ry2 = max(ry1 + 1, min(image.height, int(round(gy1 + v2 * gh))))

    crop = image.crop((rx1, ry1, rx2, ry2))
    scale = max(1.0, min(3.5, 84.0 / max(1, crop.height)))
    up_w = max(16, int(round(crop.width * scale)))
    up_h = max(16, int(round(crop.height * scale)))
    up = crop.resize((up_w, up_h), Image.Resampling.LANCZOS) if scale > 1.05 else crop
    res = ocr(np.asarray(up), use_det=True, use_cls=False)

    cands: list[tuple[float, float, float, float, str, float]] = []
    if res.boxes is not None:
        for box, txt, sc in zip(res.boxes, res.txts, res.scores):
            clean_txt = str(txt).strip()
            if float(sc) < 0.55 or not clean_txt:
                continue
            xs = [p[0] / scale for p in box]
            ys = [p[1] / scale for p in box]
            cy_rel = ((min(ys) + max(ys)) / 2.0) / max(1.0, float(crop.height))
            cands.append((cy_rel, float(min(xs)), float(max(xs)), float(min(ys)), clean_txt, float(sc)))

    if cands:
        cands.sort(key=lambda x: x[0])
        lines: list[list[tuple[float, float, float, float, str, float]]] = []
        for item in cands:
            if not lines or abs(item[0] - lines[-1][0][0]) > 0.24:
                lines.append([item])
            else:
                lines[-1].append(item)
        top_line = sorted(lines[0], key=lambda x: x[1])
        name = "".join(x[4] for x in top_line)[:24]
        tx1 = min(x[1] for x in top_line) + rx1
        tx2 = max(x[2] for x in top_line) + rx1
        ty1 = min(x[3] for x in top_line) + ry1
        cx = (tx1 + tx2) / 2.0
        av_side = 0.082 * gh
        av_bottom = ty1 - 0.012 * gh
        ax1 = max(0, int(round(cx - av_side / 2.0)))
        ay1 = max(0, int(round(av_bottom - av_side)))
        ax2 = min(image.width, max(ax1 + 8, int(round(cx + av_side / 2.0))))
        ay2 = min(image.height, max(ay1 + 8, int(round(av_bottom))))
        portrait = image.crop((ax1, ay1, ax2, ay2))
    else:
        name = ""
        portrait = crop_uv(image, canvas, avatar_boxes[side])

    avatar_png = make_circle_png(portrait, size=256) if (portrait.width >= 16 and portrait.height >= 16) else None
    return name, avatar_png


def detect_names_and_avatars(
    image: Image.Image,
    ocr: RapidOCR,
    config: dict,
    canvas: tuple[float, float, float, float],
) -> tuple[dict[str, str], dict[str, bytes]]:
    names: dict[str, str] = {}
    avatars: dict[str, bytes] = {}
    for side in SEAT_CYCLE:
        nm, av = detect_single_seat_name_avatar(image, ocr, config, canvas, side)
        names[side] = nm
        if av:
            avatars[side] = av
    return names, avatars


def detect_player_names(
    image: Image.Image,
    ocr: RapidOCR,
    config: dict,
    canvas: tuple[float, float, float, float],
) -> dict[str, str]:
    names, _ = detect_names_and_avatars(image, ocr, config, canvas)
    return names


def crop_board_jpeg(image: Image.Image, canvas: tuple[float, float, float, float], size: tuple[int, int] = (1280, 720)) -> bytes:
    gx1, gy1, gw, gh = canvas
    w, h = image.size
    x1 = max(0, min(w - 1, int(round(gx1))))
    y1 = max(0, min(h - 1, int(round(gy1))))
    x2 = max(x1 + 1, min(w, int(round(gx1 + gw))))
    y2 = max(y1 + 1, min(h, int(round(gy1 + gh))))
    board = image.convert("RGB").crop((x1, y1, x2, y2)).resize(size, Image.Resampling.LANCZOS)
    buf = BytesIO()
    board.save(buf, format="JPEG", quality=86)
    return buf.getvalue()


def analyze_frame(
    image: Image.Image,
    ocr: RapidOCR,
    config: dict,
    *,
    canvas: tuple[float, float, float, float] | None = None,
    include_names: bool = True,
    include_avatars: bool = False,
    rules: dict | None = None,
) -> dict:
    image = trim_black_padding(image)
    table = None
    if canvas is None:
        std_canvas = standard_16_9_canvas(*image.size)
        std_table = detect_table_fast(image, ocr, config, std_canvas)
        std_scores = std_table["scores"]
        if all(std_scores.get(s) is not None for s in SEAT_CYCLE) and 80000 <= sum(std_scores.values()) <= 105000:
            canvas = std_canvas
            table = std_table
        else:
            canvas = locate_game_canvas(image, ocr)
    if canvas is None:
        w, h = image.size
        canvas = (0.0, 0.0, float(w), float(h))
    if table is None:
        table = detect_table_fast(image, ocr, config, canvas)
    if include_names or include_avatars:
        names, avatars = detect_names_and_avatars(image, ocr, config, canvas)
    else:
        names, avatars = {}, {}
    r = rules or DEFAULT_RULES
    settlement = calculate_settlement(
        table["scores"],
        table["east1_seat"],
        origin=int(r.get("origin", DEFAULT_ORIGIN)),
        uma=r.get("uma", DEFAULT_UMA),
    )
    out = {
        "canvas": [round(float(v), 1) for v in canvas],
        "trimmed_size": [image.width, image.height],
        "table": table,
        "names": names if include_names else {},
        "settlement": settlement,
    }
    if include_avatars:
        out["avatars"] = avatars
    return out


def detect_scores(image: Image.Image, ocr: RapidOCR, config: dict) -> dict[str, int | None]:
    canvas = locate_game_canvas(image, ocr)
    if canvas is None:
        w, h = image.size
        canvas = (0.0, 0.0, float(w), float(h))
    return detect_table_fast(image, ocr, config, canvas)["scores"]


def parse_score_value(raw) -> int | None:
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "").replace("，", "").replace(" ", "")
    text = text.replace("＋", "+").replace("－", "-").replace("−", "-").replace("–", "-")
    if not text:
        return None
    if not re.fullmatch(r"[+-]?\d+", text):
        raise ValueError(f"无效的终局点数：{raw}")
    val = int(text)
    if not -100000 <= val <= 300000:
        raise ValueError(f"终局点数超出范围：{val}")
    return val


def load_players_file() -> list[dict]:
    defaults = [
        {
            "name": f"选手{i + 1}",
            "auto_name": True,
            "auto_avatar": True,
            "seat": SEAT_CYCLE[i],
            "hanchan1_score": None,
            "hanchan1_pt": None,
            "points": "",
        }
        for i in range(4)
    ]
    if not PLAYERS.exists():
        return defaults
    try:
        raw = json.loads(PLAYERS.read_text(encoding="utf-8"))
        if not isinstance(raw, list) or len(raw) != 4:
            return defaults
    except Exception:
        return defaults
    cleaned: list[dict] = []
    for i, item in enumerate(raw):
        seat = item.get("seat") if item.get("seat") in SEAT_CYCLE else SEAT_CYCLE[i]
        h1_val = None
        if "hanchan1_pt" in item and item["hanchan1_pt"] is not None:
            try:
                h1_val = parse_pt_value(item["hanchan1_pt"])
            except ValueError:
                h1_val = None
        h1_score = None
        if "hanchan1_score" in item and item["hanchan1_score"] is not None:
            try:
                h1_score = parse_score_value(item["hanchan1_score"])
            except ValueError:
                h1_score = None
        cleaned.append(
            {
                "name": str(item.get("name", f"选手{i + 1}"))[:24],
                "auto_name": bool(item.get("auto_name", True)),
                "auto_avatar": bool(item.get("auto_avatar", True)),
                "seat": seat,
                "hanchan1_score": h1_score,
                "hanchan1_pt": h1_val,
                "points": str(item.get("points", ""))[:20],
            }
        )
    return cleaned


def save_players_file(players: list[dict]) -> None:
    PLAYERS.write_text(json.dumps(players, ensure_ascii=False, indent=2), encoding="utf-8")


def normalize_match_state(raw: dict | None) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    hanchan = 2 if int(raw.get("hanchan", 1)) == 2 else 1

    b_in = raw.get("branding") if isinstance(raw.get("branding"), dict) else {}
    try:
        frame_scrim = max(0.0, min(0.75, round(float(b_in.get("frame_scrim", DEFAULT_BRANDING["frame_scrim"])), 2)))
    except (ValueError, TypeError):
        frame_scrim = 0.0
    try:
        logo_size = max(100, min(240, int(b_in.get("logo_size", DEFAULT_BRANDING["logo_size"]))))
    except (ValueError, TypeError):
        logo_size = 208
    try:
        logo_dx = max(-80, min(80, int(b_in.get("logo_dx", 0))))
        logo_dy = max(-60, min(60, int(b_in.get("logo_dy", 0))))
    except (ValueError, TypeError):
        logo_dx, logo_dy = 0, 0
    logo_shape = "original" if b_in.get("logo_shape") == "original" else "circle"
    logo_backdrop = b_in.get("logo_backdrop", DEFAULT_BRANDING["logo_backdrop"])
    if logo_backdrop not in ("none", "glow", "white_circle"):
        logo_backdrop = "none"

    branding = {
        "title_top_left": str(b_in.get("title_top_left", DEFAULT_BRANDING["title_top_left"]))[:40],
        "title_top_right": str(b_in.get("title_top_right", DEFAULT_BRANDING["title_top_right"]))[:28],
        "live_badge": str(b_in.get("live_badge", DEFAULT_BRANDING["live_badge"]))[:10],
        "footer_left": str(b_in.get("footer_left", DEFAULT_BRANDING["footer_left"]))[:48],
        "footer_right": str(b_in.get("footer_right", DEFAULT_BRANDING["footer_right"]))[:36],
        "hanchan1_label": str(b_in.get("hanchan1_label", DEFAULT_BRANDING["hanchan1_label"]))[:16] or "第1半庄",
        "hanchan2_label": str(b_in.get("hanchan2_label", DEFAULT_BRANDING["hanchan2_label"]))[:16] or "第2半庄",
        "waiting_label": str(b_in.get("waiting_label", DEFAULT_BRANDING["waiting_label"]))[:16],
        "label_live_pt": str(b_in.get("label_live_pt", DEFAULT_BRANDING["label_live_pt"]))[:8] or "本局",
        "label_h1_pt": str(b_in.get("label_h1_pt", DEFAULT_BRANDING["label_h1_pt"]))[:8] or "半1",
        "label_total_pt": str(b_in.get("label_total_pt", DEFAULT_BRANDING["label_total_pt"]))[:8] or "总分",
        "rank_suffix": str(b_in.get("rank_suffix", DEFAULT_BRANDING["rank_suffix"]))[:4],
        "show_frame": bool(b_in.get("show_frame", DEFAULT_BRANDING["show_frame"])),
        "show_decor": bool(b_in.get("show_decor", DEFAULT_BRANDING["show_decor"])),
        "frame_scrim": frame_scrim,
        "show_logo": bool(b_in.get("show_logo", DEFAULT_BRANDING["show_logo"])),
        "logo_shape": logo_shape,
        "logo_backdrop": logo_backdrop,
        "logo_size": logo_size,
        "logo_dx": logo_dx,
        "logo_dy": logo_dy,
        "show_titles": bool(b_in.get("show_titles", DEFAULT_BRANDING["show_titles"])),
        "show_hud": bool(b_in.get("show_hud", DEFAULT_BRANDING["show_hud"])),
        "show_footer": bool(b_in.get("show_footer", DEFAULT_BRANDING["show_footer"])),
    }

    cm_in = raw.get("commentators") if isinstance(raw.get("commentators"), dict) else {}
    cm_pos = cm_in.get("position", DEFAULT_COMMENTATORS["position"])
    if cm_pos not in ("bottom-right", "bottom-left", "bottom-center"):
        cm_pos = "bottom-right"
    cm_mode = "name_only" if cm_in.get("display_mode") == "name_only" else "avatar_name"
    cm_items_raw = cm_in.get("items")
    cm_items: list[dict] = []
    if isinstance(cm_items_raw, list):
        seen_ids: set[str] = set()
        for idx, it in enumerate(cm_items_raw[:5]):
            if not isinstance(it, dict):
                continue
            cid = sanitize_cid(it.get("id") or f"c{idx + 1}")
            while cid in seen_ids:
                cid = f"c{idx + 1}_{len(seen_ids)}"
            seen_ids.add(cid)
            cm_items.append(
                {
                    "id": cid,
                    "name": str(it.get("name", ""))[:20],
                    "role": str(it.get("role", ""))[:10],
                }
            )
    else:
        cm_items = [dict(x) for x in DEFAULT_COMMENTATORS["items"]]
    commentators = {
        "enabled": bool(cm_in.get("enabled", DEFAULT_COMMENTATORS["enabled"])),
        "position": cm_pos,
        "display_mode": cm_mode,
        "label": str(cm_in.get("label", DEFAULT_COMMENTATORS["label"]))[:12] or "解说",
        "items": cm_items,
    }

    r_in = raw.get("rules") if isinstance(raw.get("rules"), dict) else {}
    try:
        origin = int(r_in.get("origin", DEFAULT_ORIGIN))
        if not 10000 <= origin <= 100000:
            origin = DEFAULT_ORIGIN
    except (ValueError, TypeError):
        origin = DEFAULT_ORIGIN
    uma_raw = r_in.get("uma")
    uma = list(DEFAULT_UMA)
    if isinstance(uma_raw, list) and len(uma_raw) == 4:
        try:
            uma = [round(float(x), 1) for x in uma_raw]
        except (ValueError, TypeError):
            uma = list(DEFAULT_UMA)
    try:
        adv = int(r_in.get("advancing_count", 2))
        adv = max(1, min(3, adv))
    except (ValueError, TypeError):
        adv = 2

    rp_in = raw.get("rule_presets")
    rule_presets: list[dict] = []
    if isinstance(rp_in, list) and rp_in:
        seen_pids: set[str] = set()
        for idx, p in enumerate(rp_in[:12]):
            if not isinstance(p, dict):
                continue
            pid = sanitize_cid(p.get("id") or f"preset_{idx + 1}")
            while pid in seen_pids:
                pid = f"preset_{idx + 1}_{len(seen_pids)}"
            seen_pids.add(pid)
            pname = str(p.get("name", f"规则{idx + 1}")).strip()[:20] or f"规则{idx + 1}"
            try:
                p_orig = int(p.get("origin", DEFAULT_ORIGIN))
                if not 10000 <= p_orig <= 100000:
                    p_orig = DEFAULT_ORIGIN
            except (ValueError, TypeError):
                p_orig = DEFAULT_ORIGIN
            p_uma = list(DEFAULT_UMA)
            if isinstance(p.get("uma"), list) and len(p["uma"]) == 4:
                try:
                    p_uma = [round(float(x), 1) for x in p["uma"]]
                except (ValueError, TypeError):
                    p_uma = list(DEFAULT_UMA)
            try:
                p_adv = max(1, min(3, int(p.get("advancing_count", 2))))
            except (ValueError, TypeError):
                p_adv = 2
            rule_presets.append(
                {"id": pid, "name": pname, "origin": p_orig, "uma": p_uma, "advancing_count": p_adv}
            )
    if not rule_presets:
        rule_presets = [dict(x, uma=list(x["uma"])) for x in DEFAULT_RULE_PRESETS]
    active_pid = str(raw.get("active_rule_preset_id", ""))
    if active_pid not in {p["id"] for p in rule_presets}:
        active_pid = rule_presets[0]["id"]

    c_in = raw.get("capture") if isinstance(raw.get("capture"), dict) else {}
    mode = "test" if c_in.get("mode") == "test" else "window"
    sel_hwnd = c_in.get("selected_hwnd")
    try:
        sel_hwnd = int(sel_hwnd) if sel_hwnd not in (None, "", 0, "0") else None
    except (ValueError, TypeError):
        sel_hwnd = None

    ex_in = raw.get("export") if isinstance(raw.get("export"), dict) else {}
    ex_dir = str(ex_in.get("output_dir", DEFAULT_EXPORT_DIR_REL)).strip().strip('"').strip("'")[:260] or DEFAULT_EXPORT_DIR_REL

    return {
        "hanchan": hanchan,
        "hanchan1_locked": bool(raw.get("hanchan1_locked", False)),
        "stage_label": str(raw.get("stage_label", "赛事淘汰赛"))[:24],
        "branding": branding,
        "commentators": commentators,
        "rules": {"origin": origin, "uma": uma, "advancing_count": adv},
        "rule_presets": rule_presets,
        "active_rule_preset_id": active_pid,
        "capture": {
            "mode": mode,
            "window_title": str(c_in.get("window_title", "雀魂"))[:32] or "雀魂",
            "selected_hwnd": sel_hwnd,
            "active_test_file": str(c_in.get("active_test_file", ""))[:120],
        },
        "export": {
            "output_dir": ex_dir,
        },
    }


def load_match_state_file() -> dict:
    if not MATCH_STATE.exists():
        return normalize_match_state(None)
    try:
        return normalize_match_state(json.loads(MATCH_STATE.read_text(encoding="utf-8")))
    except Exception:
        return normalize_match_state(None)


def save_match_state_file(match_state: dict) -> None:
    normalized = normalize_match_state(match_state)
    MATCH_STATE.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")


def format_situation_summary(sit: dict) -> str:
    rnd = sit.get("round_text")
    if not rnd:
        return "等待对局"
    parts = [rnd]
    honba = sit.get("honba")
    if honba is not None:
        parts[0] = f"{rnd} {honba}本场"
    riichi = sit.get("riichi_sticks")
    if riichi is not None:
        parts.append(f"供托{riichi}")
    rem = sit.get("remaining_tiles")
    if rem is not None:
        parts.append(f"余{rem}")
    return " · ".join(parts)


class ScoreState:
    def __init__(self, config: dict):
        self.config = config
        self.lock = threading.Lock()
        self.ocr_lock = threading.Lock()
        self._ocr: RapidOCR | None = None
        self.scores: dict[str, int | None] = {side: None for side in SEAT_CYCLE}
        self.pending: tuple[dict[str, int], int] | None = None
        self.situation: dict = {
            "round_wind": None,
            "round_num": None,
            "round_text": None,
            "remaining_tiles": None,
            "riichi_sticks": None,
            "honba": None,
            "dealer_seat": None,
            "seat_winds": {},
            "east1_seat": None,
        }
        self.detected_names: dict[str, str] = {side: "" for side in SEAT_CYCLE}
        self.auto_avatars: dict[str, bytes] = {}
        self.auto_avatar_versions: dict[str, int] = {side: 0 for side in SEAT_CYCLE}
        self.live_board_jpeg: bytes | None = None
        self.live_board_version: int = 0
        self.last_seen = 0.0
        self.last_names_scan = 0.0
        self.capture_source = "等待采集"
        self.capture_runtime: dict = {
            "active_hwnd": None,
            "window_title": "",
            "method": "",
            "frame_size": None,
            "canvas_locked": False,
            "tick_ms": 0,
            "scan_count": 0,
        }
        self.last_scan = 0.0
        self.message = "等待游戏窗口"
        self.name_scan_event = threading.Event()
        self.name_scan_event.set()
        self.reset_canvas_event = threading.Event()
        self.players_override: list[dict] | None = None
        self.match_override: dict | None = None

    def clear_live_snapshot(self, message: str = "正在重新采集窗口...") -> None:
        with self.lock:
            self.scores = {side: None for side in SEAT_CYCLE}
            self.pending = None
            self.situation = {
                "round_wind": None,
                "round_num": None,
                "round_text": None,
                "remaining_tiles": None,
                "riichi_sticks": None,
                "honba": None,
                "dealer_seat": None,
                "seat_winds": {},
                "east1_seat": None,
            }
            self.detected_names = {side: "" for side in SEAT_CYCLE}
            self.auto_avatars = {}
            self.auto_avatar_versions = {side: 0 for side in SEAT_CYCLE}
            self.live_board_jpeg = None
            self.live_board_version = 0
            self.capture_runtime["canvas_locked"] = False
            self.message = message
        self.reset_canvas_event.set()
        self.name_scan_event.set()

    def get_ocr(self) -> RapidOCR:
        with self.ocr_lock:
            if self._ocr is None:
                self._ocr = RapidOCR(params={"Det.limit_side_len": 640, "Det.limit_type": "max"})
            return self._ocr

    def apply_still_image(self, image: Image.Image, label: str) -> dict:
        """Analyze a still screenshot (test scene or upload) and publish it directly into live state."""
        ocr = self.get_ocr()
        match_state = self.match_override if self.match_override is not None else load_match_state_file()
        trimmed = trim_black_padding(image)
        t0 = time.perf_counter()
        with self.ocr_lock:
            res = analyze_frame(
                trimmed,
                ocr,
                self.config,
                include_names=True,
                include_avatars=True,
                rules=match_state["rules"],
            )
        dt_ms = int(round((time.perf_counter() - t0) * 1000))
        board_jpg = crop_board_jpeg(trimmed, tuple(res["canvas"]))
        with self.lock:
            self.scores = {s: None for s in SEAT_CYCLE}
            self.pending = None
            self.live_board_jpeg = board_jpg
            self.live_board_version = time.time_ns()
            self.capture_source = f"实景图片 · {label[:20]}"
            self.capture_runtime = {
                "active_hwnd": None,
                "window_title": label[:32],
                "method": "still",
                "frame_size": [trimmed.width, trimmed.height],
                "canvas_locked": True,
                "tick_ms": dt_ms,
                "scan_count": self.capture_runtime.get("scan_count", 0) + 1,
            }
            self.last_scan = time.time()
        self.update_table(res["table"])
        self.update_names(res["names"])
        if res.get("avatars"):
            self.update_avatars(res["avatars"])
        return res

    def update_table(self, table: dict) -> bool:
        round_reset = False
        with self.lock:
            prev_round = self.situation.get("round_text")
            if table.get("round_text"):
                if prev_round and prev_round.startswith("南") and table["round_text"] == "东1局":
                    round_reset = True
                self.situation["round_wind"] = table["round_wind"]
                self.situation["round_num"] = table["round_num"]
                self.situation["round_text"] = table["round_text"]
            if table.get("remaining_tiles") is not None:
                self.situation["remaining_tiles"] = table["remaining_tiles"]
            if table.get("riichi_sticks") is not None:
                self.situation["riichi_sticks"] = table["riichi_sticks"]
            if table.get("honba") is not None:
                self.situation["honba"] = table["honba"]
            if table.get("dealer_seat"):
                self.situation["dealer_seat"] = table["dealer_seat"]
                rnum = table.get("round_num") or self.situation.get("round_num")
                winds, east1 = derive_seat_winds(table["dealer_seat"], rnum)
                self.situation["seat_winds"] = winds
                if east1:
                    self.situation["east1_seat"] = east1

            values = table.get("scores", {})
            if any(values.get(side) is None for side in SEAT_CYCLE):
                self.pending = None
                self.message = "点数暂时不可见，保留上一组数据"
                return round_reset

            candidate = {side: int(values[side]) for side in SEAT_CYCLE}
            total = sum(candidate.values())
            if not 80000 <= total <= 105000:
                self.pending = None
                self.message = "忽略异常识别，保留上一组数据"
                return round_reset

            previous_complete = all(value is not None for value in self.scores.values())
            previous_total = sum(self.scores.values()) if previous_complete else None
            if previous_total is not None and abs(total - previous_total) > 15000:
                self.pending = None
                self.message = "忽略异常识别，保留上一组数据"
                return round_reset
            if previous_total is not None and abs(total - previous_total) > 2000:
                earlier, count = self.pending if self.pending is not None else ({}, 0)
                count = count + 1 if earlier == candidate else 1
                self.pending = (candidate, count)
                if count < 2:
                    self.message = "核对新比分中"
                    return round_reset

            self.scores = candidate
            self.pending = None
            self.last_seen = time.time()
            self.message = "实时同步正常"
            return round_reset

    def update(self, values: dict[str, int | None]) -> None:
        self.update_table({"scores": values})

    def update_names(self, names: dict[str, str]) -> None:
        with self.lock:
            for side in SEAT_CYCLE:
                val = (names.get(side) or "").strip()
                if val:
                    self.detected_names[side] = val
            self.last_names_scan = time.time()

    def update_avatars(self, avatars: dict[str, bytes]) -> None:
        ts = time.time_ns()
        with self.lock:
            for side in SEAT_CYCLE:
                data = avatars.get(side)
                if data:
                    self.auto_avatars[side] = data
                    self.auto_avatar_versions[side] = ts

    def update_board_preview(self, jpeg_bytes: bytes) -> None:
        with self.lock:
            self.live_board_jpeg = jpeg_bytes
            self.live_board_version = time.time_ns()

    def resolve_avatar(self, index: int) -> tuple[bytes, str]:
        players = self.players_override if self.players_override is not None else load_players_file()
        player = players[index]
        seat = player.get("seat", SEAT_CYCLE[index])
        use_auto = bool(player.get("auto_avatar", True))
        uploaded = UPLOADED_AVATARS / f"{index}.png"

        with self.lock:
            auto_bytes = self.auto_avatars.get(seat)
            auto_ver = self.auto_avatar_versions.get(seat, 0)

        if use_auto and auto_bytes:
            return auto_bytes, f"auto-{seat}-{auto_ver}"
        if uploaded.exists():
            return uploaded.read_bytes(), f"up-{uploaded.stat().st_mtime_ns}"
        if auto_bytes:
            return auto_bytes, f"auto-{seat}-{auto_ver}"
        default_path = AVATARS / f"{AVATAR_DEFAULTS[index]}.png"
        return default_path.read_bytes(), f"def-{default_path.stat().st_mtime_ns}"

    def auto_match_seats(self) -> list[dict]:
        players = load_players_file()
        with self.lock:
            live_names = dict(self.detected_names)
        if not any(live_names.values()):
            raise ValueError("尚未抓取到牌桌ID，请先确认对局画面可见")

        def sim(a: str, b: str) -> float:
            a, b = a.strip().lower(), b.strip().lower()
            if not a or not b:
                return 0.0
            if a == b:
                return 2.0
            return SequenceMatcher(None, a, b).ratio()

        best_perm = None
        best_score = -1.0
        for perm in itertools.permutations(SEAT_CYCLE):
            score = sum(sim(players[i]["name"], live_names[perm[i]]) for i in range(4))
            if score > best_score:
                best_score = score
                best_perm = perm
        if best_perm is None or best_score <= 0.0:
            raise ValueError("当前玩家名称与画面ID无匹配项")
        for i, seat in enumerate(best_perm):
            players[i]["seat"] = seat
        save_players_file(players)
        return players

    def payload(self) -> dict:
        players = self.players_override if self.players_override is not None else load_players_file()
        match_state = self.match_override if self.match_override is not None else load_match_state_file()
        rules = match_state["rules"]
        branding = dict(match_state["branding"])
        _, frame_ver = resolve_frame_path()
        _, decor_ver = resolve_decor_path()
        _, logo_ver = resolve_logo_bytes()
        branding["frame_version"] = frame_ver
        branding["decor_version"] = decor_ver
        branding["logo_version"] = logo_ver
        branding["has_custom_frame"] = CUSTOM_FRAME_PATH.exists()
        branding["has_custom_decor"] = CUSTOM_DECOR_PATH.exists()
        branding["has_custom_logo"] = CUSTOM_LOGO_PATH.exists()

        cm_state = dict(match_state.get("commentators") or DEFAULT_COMMENTATORS)
        cm_items_out: list[dict] = []
        for it in cm_state.get("items", []):
            cid = sanitize_cid(it.get("id", "c1"))
            avp = commentator_avatar_path(cid)
            has_av = avp.exists()
            cm_items_out.append(
                {
                    "id": cid,
                    "name": it.get("name", ""),
                    "role": it.get("role", ""),
                    "has_avatar": has_av,
                    "avatar_version": f"{avp.stat().st_mtime_ns}" if has_av else "0",
                }
            )
        cm_state["items"] = cm_items_out

        with self.lock:
            scores_by_seat = dict(self.scores)
            sit = dict(self.situation)
            sit["seat_winds"] = dict(self.situation.get("seat_winds", {}))
            detected_names = dict(self.detected_names)
            last_seen = self.last_seen
            last_scan = self.last_scan
            last_names_scan = self.last_names_scan
            capture_source = self.capture_source
            capture_runtime = dict(self.capture_runtime)
            message = self.message
            board_ver = self.live_board_version

        settlement_by_seat = calculate_settlement(
            scores_by_seat,
            sit.get("east1_seat"),
            origin=int(rules["origin"]),
            uma=rules["uma"],
        )
        sit["summary"] = format_situation_summary(sit)

        rows: list[dict] = []
        values: list[int | None] = []
        hanchan = match_state["hanchan"]
        adv_cnt = int(rules["advancing_count"])
        for i, p in enumerate(players):
            seat = p["seat"]
            score = scores_by_seat.get(seat)
            values.append(score)
            settle = settlement_by_seat.get(seat)
            live_pt = settle["pt"] if settle else None
            live_rank = settle["rank"] if settle else None
            h1_pt = p.get("hanchan1_pt")
            if hanchan == 2:
                if h1_pt is not None and live_pt is not None:
                    total_pt = round(h1_pt + live_pt, 1)
                elif h1_pt is not None:
                    total_pt = h1_pt
                else:
                    total_pt = live_pt
            else:
                total_pt = live_pt
            if total_pt is not None and abs(total_pt) < 0.05:
                total_pt = 0.0

            ocr_name = detected_names.get(seat, "")
            auto_name = bool(p.get("auto_name", True))
            display_name = ocr_name if (auto_name and ocr_name) else (p.get("name") or ocr_name or f"选手{i + 1}")
            wind = sit["seat_winds"].get(seat, "")
            rows.append(
                {
                    "index": i,
                    "name": p.get("name", ""),
                    "display_name": display_name,
                    "ocr_name": ocr_name,
                    "auto_name": auto_name,
                    "auto_avatar": bool(p.get("auto_avatar", True)),
                    "has_uploaded_avatar": (UPLOADED_AVATARS / f"{i}.png").exists(),
                    "seat": seat,
                    "wind": wind,
                    "is_dealer": bool(sit.get("dealer_seat") == seat),
                    "score": score,
                    "live_rank": live_rank,
                    "live_pt": live_pt,
                    "live_pt_text": format_pt(live_pt),
                    "hanchan1_score": p.get("hanchan1_score"),
                    "hanchan1_pt": h1_pt,
                    "hanchan1_pt_text": format_pt(h1_pt),
                    "total_pt": total_pt,
                    "total_pt_text": format_pt(total_pt),
                    "points": format_pt(total_pt if hanchan == 2 else live_pt),
                }
            )

        if all(r["total_pt"] is not None for r in rows):
            ranked_indices = sorted(
                range(4),
                key=lambda idx: (
                    -(rows[idx]["total_pt"] if rows[idx]["total_pt"] is not None else -9999.0),
                    -(rows[idx]["live_pt"] if rows[idx]["live_pt"] is not None else -9999.0),
                    idx,
                ),
            )
            for pos, idx in enumerate(ranked_indices):
                rows[idx]["total_rank"] = pos + 1
                rows[idx]["advancing"] = pos < adv_cnt
        else:
            for r in rows:
                r["total_rank"] = r["live_rank"]
                r["advancing"] = (r["live_rank"] is not None and r["live_rank"] <= adv_cnt)

        avatar_versions = [self.resolve_avatar(i)[1] for i in range(4)]
        if message == "实时同步正常":
            status_level = "ok"
        elif any(k in message for k in ("最小化", "遮挡", "未找到", "失败", "受限", "无法")):
            status_level = "error"
        else:
            status_level = "warn"
        exp_resolved, exp_cfg = resolve_export_dir(match_state, ensure=False)
        return {
            "scores": values,
            "players": rows,
            "match": {
                "hanchan": hanchan,
                "hanchan1_locked": match_state["hanchan1_locked"],
                "stage_label": match_state["stage_label"],
            },
            "branding": branding,
            "commentators": cm_state,
            "rules": rules,
            "rule_presets": match_state.get("rule_presets", DEFAULT_RULE_PRESETS),
            "active_rule_preset_id": match_state.get("active_rule_preset_id", "preset_1"),
            "capture": match_state["capture"],
            "export": {
                "output_dir": exp_cfg,
                "resolved_dir": str(exp_resolved),
            },
            "situation": sit,
            "detected_names": detected_names,
            "last_seen": last_seen,
            "last_scan": last_scan,
            "last_names_scan": last_names_scan,
            "capture_source": capture_source,
            "capture_runtime": capture_runtime,
            "message": message,
            "status_level": status_level,
            "avatars": avatar_versions,
            "board_version": str(board_ver),
        }


# ---------------------------------------------------------------------------
# All-in-One Single Browser Source (/live) & Legacy Overlay (/overlay-four)
# ---------------------------------------------------------------------------

def _build_overlay_html(*, include_chrome: bool) -> str:
    chrome_css = (
        ".frame-bg,.decor-bg{position:absolute;inset:0;width:1920px;height:1080px;pointer-events:none}"
        ".scrim-part{position:absolute;pointer-events:none;background:rgba(4,12,26,0)}"
        ".scrim-l{left:0;top:0;width:300px;height:1080px}"
        ".scrim-t{left:300px;top:0;width:1600px;height:90px}"
        ".scrim-b{left:300px;top:990px;width:1600px;height:90px}"
        ".scrim-r{left:1900px;top:0;width:20px;height:1080px}"
        ".brand-logo{position:absolute;left:41px;top:8px;width:208px;height:208px;border-radius:50%;object-fit:cover;box-sizing:border-box;filter:drop-shadow(0 4px 10px rgba(10,45,95,.45))}"
        ".brand-logo.orig{border-radius:0;object-fit:contain}"
        ".brand-logo.bd-glow{filter:drop-shadow(0 0 5px rgba(235,248,255,.92)) drop-shadow(0 0 13px rgba(125,211,252,.62))}"
        ".brand-logo.bd-white_circle{border-radius:50%;object-fit:contain;background:#f8fcff;padding:14px;border:3px solid rgba(154,217,255,.88);filter:drop-shadow(0 4px 12px rgba(6,28,68,.55))}"
        ".brand-tl{position:absolute;left:296px;top:24px;max-width:340px;font-size:27px;line-height:36px;font-weight:600;color:#f4fbff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}"
        ".brand-tr{position:absolute;right:16px;top:19px;height:46px;display:flex;align-items:center;gap:16px}"
        ".brand-tr-txt{font-size:19px;letter-spacing:1px;color:#d5f0ff;white-space:nowrap}"
        ".brand-tr-div{width:1px;height:40px;background:rgba(209,243,255,.82)}"
        ".brand-live{min-width:104px;height:38px;padding:0 16px;box-sizing:border-box;border-radius:19px;background:#ed3442;color:#fff;font-size:20px;font-weight:700;display:flex;align-items:center;justify-content:center;letter-spacing:1px}"
        ".brand-fl{position:absolute;left:296px;top:1036px;font-size:20px;line-height:30px;color:#e4f5ff;white-space:nowrap}"
        ".brand-fr{position:absolute;right:16px;top:1036px;font-size:19px;line-height:30px;color:#d4efff;white-space:nowrap}"
        if include_chrome
        else ""
    )
    chrome_dom = (
        '<img class="frame-bg" id="frame-bg" alt="">'
        '<div class="scrim-part scrim-l"></div>'
        '<div class="scrim-part scrim-t"></div>'
        '<div class="scrim-part scrim-b"></div>'
        '<div class="scrim-part scrim-r"></div>'
        '<img class="decor-bg" id="decor-bg" alt="">'
        '<img class="brand-logo" id="brand-logo" alt="">'
        '<div class="brand-tl" id="brand-tl"></div>'
        '<div class="brand-tr" id="brand-tr">'
        '<span class="brand-tr-txt" id="brand-tr-txt"></span>'
        '<span class="brand-tr-div" id="brand-tr-div"></span>'
        '<span class="brand-live" id="brand-live"></span>'
        '</div>'
        '<div class="brand-fl" id="brand-fl"></div>'
        '<div class="brand-fr" id="brand-fr"></div>'
        if include_chrome
        else ""
    )
    chrome_js = (
        """function renderBranding(s,commActivePos){
  const b=s.branding||{};
  const fb=document.getElementById('frame-bg');
  if(b.show_frame!==false){
    fb.style.display='block';
    const fv=String(b.frame_version||0);
    if(fb.dataset.v!==fv){fb.src='/asset/frame?v='+encodeURIComponent(fv);fb.dataset.v=fv;}
  }else{fb.style.display='none';}
  const scrim=Math.max(0,Math.min(0.75,Number(b.frame_scrim||0)));
  const bg='rgba(4,12,26,'+scrim.toFixed(2)+')';
  document.querySelectorAll('.scrim-part').forEach(el=>{el.style.background=bg;});
  const db=document.getElementById('decor-bg');
  if(b.show_decor!==false){
    db.style.display='block';
    const dv=String(b.decor_version||0);
    if(db.dataset.v!==dv){db.src='/asset/decor?v='+encodeURIComponent(dv);db.dataset.v=dv;}
  }else{db.style.display='none';}
  const lg=document.getElementById('brand-logo');
  if(b.show_logo!==false){
    lg.style.display='block';
    const sz=Math.max(100,Math.min(240,Number(b.logo_size||208)));
    const dx=Number(b.logo_dx||0),dy=Number(b.logo_dy||0);
    lg.style.width=sz+'px';lg.style.height=sz+'px';
    lg.style.left=Math.round(145-sz/2+dx)+'px';
    lg.style.top=Math.round(112-sz/2+dy)+'px';
    lg.classList.toggle('orig',b.logo_shape==='original');
    lg.classList.toggle('bd-glow',b.logo_backdrop==='glow');
    lg.classList.toggle('bd-white_circle',b.logo_backdrop==='white_circle');
    const lv=String(b.logo_version||0);
    if(lg.dataset.v!==lv){lg.src='/asset/logo?v='+encodeURIComponent(lv);lg.dataset.v=lv;}
  }else{lg.style.display='none';}
  const showT=b.show_titles!==false;
  const tl=document.getElementById('brand-tl');
  const tr=document.getElementById('brand-tr');
  tl.style.display=showT?'block':'none';
  tr.style.display=showT?'flex':'none';
  tl.textContent=b.title_top_left||'';
  document.getElementById('brand-tr-txt').textContent=b.title_top_right||'';
  const badge=document.getElementById('brand-live');
  const divEl=document.getElementById('brand-tr-div');
  if(b.live_badge){badge.style.display='flex';badge.textContent=b.live_badge;divEl.style.display=b.title_top_right?'block':'none';}
  else{badge.style.display='none';divEl.style.display='none';}
  const showF=b.show_footer!==false;
  const fl=document.getElementById('brand-fl');
  const fr=document.getElementById('brand-fr');
  fl.style.display=(showF&&commActivePos!=='bottom-left')?'block':'none';
  fr.style.display=(showF&&commActivePos!=='bottom-right')?'block':'none';
  fl.textContent=b.footer_left||'';
  fr.textContent=b.footer_right||'';
}"""
        if include_chrome
        else "function renderBranding(s,commActivePos){}"
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
html,body{{margin:0;width:1920px;height:1080px;background:transparent;overflow:hidden;font-family:'Microsoft YaHei',sans-serif;font-variant-numeric:tabular-nums}}
{chrome_css}
.hud{{position:absolute;left:650px;top:16px;width:900px;height:56px;display:flex;align-items:center;justify-content:center;gap:14px;color:#f4fbff}}
.pill{{padding:5px 16px;border-radius:18px;background:rgba(6,38,82,.78);border:1px solid rgba(145,216,255,.45);font-size:20px;font-weight:600;line-height:24px;white-space:nowrap}}
.pill.stage{{background:rgba(218,44,60,.88);border-color:rgba(255,196,204,.65);color:#fff}}
.pill.round{{color:#ffe985;font-size:22px}}
.comm-bar{{position:absolute;bottom:10px;height:46px;padding:0 16px 0 13px;border-radius:23px;background:rgba(6,34,74,.82);border:1px solid rgba(145,216,255,.42);box-shadow:0 4px 14px rgba(2,16,40,.34);display:none;align-items:center;gap:12px;color:#f4fbff;white-space:nowrap;max-width:1180px}}
.comm-bar.pos-bottom-right{{right:16px;left:auto;transform:none}}
.comm-bar.pos-bottom-left{{left:296px;right:auto;transform:none}}
.comm-bar.pos-bottom-center{{left:1100px;right:auto;transform:translateX(-50%)}}
.comm-head{{display:flex;align-items:center;gap:6px;padding-right:11px;border-right:1px solid rgba(145,216,255,.32);font-size:15px;font-weight:700;color:#9ad9ff;letter-spacing:.5px}}
.comm-mic{{width:16px;height:16px;flex-shrink:0}}
.comm-list{{display:flex;align-items:center;gap:14px}}
.comm-item{{display:flex;align-items:center;gap:8px}}
.comm-av{{width:32px;height:32px;border-radius:50%;object-fit:cover;border:1.5px solid rgba(154,217,255,.78);background:#0c2d5c;flex-shrink:0}}
.comm-init{{width:30px;height:30px;border-radius:50%;background:linear-gradient(135deg,#0ea5e9,#1d4ed8);border:1.5px solid rgba(186,230,253,.72);color:#fff;font-size:14px;font-weight:700;display:flex;align-items:center;justify-content:center;flex-shrink:0}}
.comm-name{{font-size:18px;font-weight:600;color:#f4fbff;letter-spacing:.2px;text-shadow:0 1px 3px rgba(0,16,42,.45)}}
.comm-role{{padding:1px 7px;border-radius:9px;background:rgba(56,189,248,.22);border:1px solid rgba(125,211,252,.38);font-size:12px;font-weight:600;color:#bae6fd}}
.comm-sep{{color:rgba(145,216,255,.48);font-size:16px;font-weight:700}}
.card{{position:absolute;left:0;width:295px;height:185px;color:#fff}}
.avatar{{position:absolute;left:24px;top:24px;width:96px;height:96px;box-sizing:border-box;border:2px solid #166eb5;border-radius:50%;object-fit:cover;background:#eefaff}}
.wind{{position:absolute;left:16px;top:16px;width:28px;height:28px;border-radius:50%;display:none;align-items:center;justify-content:center;font-size:15px;font-weight:700;background:#0a3b75;border:1.5px solid #9ad9ff;color:#e6f6ff;box-shadow:0 2px 6px rgba(0,0,0,.35)}}
.wind.dealer{{background:#df283c;border-color:#ffd7dc;color:#fff}}
.rank{{position:absolute;left:88px;top:94px;min-width:34px;height:24px;padding:0 6px;box-sizing:border-box;border-radius:12px;display:none;align-items:center;justify-content:center;font-size:13px;font-weight:700;background:rgba(8,37,78,.9);border:1px solid rgba(162,218,255,.6);color:#d7f1ff}}
.rank.top{{background:rgba(199,144,12,.95);border-color:#fff0a8;color:#fff}}
.score{{position:absolute;left:134px;top:22px;font-size:36px;line-height:40px;font-weight:700;letter-spacing:.3px;text-shadow:0 2px 6px rgba(0,22,56,.45)}}
.pt-h1mode{{position:absolute;left:134px;top:72px;font-size:28px;line-height:32px;font-weight:700}}
.h2-box{{position:absolute;left:134px;top:44px;width:152px;display:none;flex-direction:column;gap:2px}}
.h2-line{{display:flex;align-items:baseline;justify-content:space-between;font-size:16px;line-height:20px;color:#d6eeff}}
.h2-line .lbl{{font-size:14px;color:#9ed1f2;font-weight:500}}
.h2-line.total{{margin-top:3px;padding-top:3px;border-top:1px solid rgba(165,220,255,.35);font-size:23px;line-height:27px;font-weight:700}}
.h2-line.total .lbl{{font-size:15px;color:#d9f1ff;font-weight:600}}
.card.mode-h2 .score{{top:8px;font-size:30px;line-height:33px}}
.card.mode-h2 .pt-h1mode{{display:none}}
.card.mode-h2 .h2-box{{display:flex}}
.pos{{color:#7effba}}.neg{{color:#ff9aa8}}.zero{{color:#e6f6ff}}.adv{{color:#ffe478}}
.name{{position:absolute;left:22px;top:135px;font-size:22px;line-height:28px;font-weight:600;color:#f5fcff;white-space:nowrap;max-width:258px;overflow:hidden;text-overflow:ellipsis;text-shadow:0 1px 4px rgba(0,20,50,.4)}}
</style>
{chrome_dom}
<div class="hud" id="hud"></div>
<div class="comm-bar pos-bottom-right" id="comm-bar"></div>
<div id="cards"></div>
<script>
const tops=[222,415,608,801];
const root=document.getElementById('cards');
const hud=document.getElementById('hud');
const commBar=document.getElementById('comm-bar');
let lastCommKey='';
tops.forEach((top)=>{{
  const card=document.createElement('div');
  card.className='card';
  card.style.top=top+'px';
  card.innerHTML=
    '<img class="avatar" alt="">'+
    '<div class="wind"></div>'+
    '<div class="rank"></div>'+
    '<div class="score">—</div>'+
    '<div class="pt-h1mode">—</div>'+
    '<div class="h2-box">'+
      '<div class="h2-line"><span class="lbl">本局</span><span class="v-live">—</span></div>'+
      '<div class="h2-line"><span class="lbl">半1</span><span class="v-h1">—</span></div>'+
      '<div class="h2-line total"><span class="lbl">总分</span><span class="v-tot">—</span></div>'+
    '</div>'+
    '<div class="name"></div>';
  root.appendChild(card);
}});
function ptClass(v){{if(v===null||v===undefined)return 'zero';if(v>0.04)return 'pos';if(v<-0.04)return 'neg';return 'zero';}}
function esc(t){{return String(t||'').replace(/[&<>"']/g,m=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[m]));}}
{chrome_js}
function renderHud(s){{
  const b=s.branding||{{}};
  if(b.show_hud===false){{hud.style.display='none';return;}}
  hud.style.display='flex';
  const m=s.match||{{}};const sit=s.situation||{{}};
  const hLabel=m.hanchan===2?(b.hanchan2_label||'第2半庄'):(b.hanchan1_label||'第1半庄');
  const pills=['<span class="pill stage">'+esc(hLabel)+'</span>'];
  if(sit.round_text){{
    const honba=sit.honba!==null&&sit.honba!==undefined?' '+sit.honba+'本场':'';
    pills.push('<span class="pill round">'+esc(sit.round_text+honba)+'</span>');
  }}else if(b.waiting_label){{
    pills.push('<span class="pill">'+esc(b.waiting_label)+'</span>');
  }}
  hud.innerHTML=pills.join('');
}}
function renderCommentators(s){{
  const cm=s.commentators||{{}};
  const active=(cm.items||[]).filter(it=>it&&String(it.name||'').trim());
  if(!cm.enabled||!active.length){{
    commBar.style.display='none';
    lastCommKey='';
    return '';
  }}
  const pos=['bottom-right','bottom-left','bottom-center'].includes(cm.position)?cm.position:'bottom-right';
  const mode=cm.display_mode==='name_only'?'name_only':'avatar_name';
  const key=JSON.stringify([pos,mode,cm.label||'解说',active]);
  commBar.className='comm-bar pos-'+pos;
  commBar.style.display='flex';
  if(key!==lastCommKey){{
    lastCommKey=key;
    const mic='<svg class="comm-mic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10a7 7 0 0 0 14 0M12 17v5M8 22h8"/></svg>';
    const parts=active.map((it,idx)=>{{
      const nm=String(it.name||'').trim();
      const role=String(it.role||'').trim();
      const roleHtml=role?'<span class="comm-role">'+esc(role)+'</span>':'';
      let avHtml='';
      if(mode==='avatar_name'){{
        if(it.has_avatar){{
          avHtml='<img class="comm-av" src="/api/commentator-avatar/'+encodeURIComponent(it.id)+'?v='+encodeURIComponent(it.avatar_version||'0')+'" alt="">';
        }}else{{
          avHtml='<span class="comm-init">'+esc(nm.slice(0,1).toUpperCase())+'</span>';
        }}
      }}
      const sep=(mode==='name_only'&&idx>0)?'<span class="comm-sep">·</span>':'';
      return sep+'<div class="comm-item">'+avHtml+'<span class="comm-name">'+esc(nm)+'</span>'+roleHtml+'</div>';
    }});
    commBar.innerHTML='<div class="comm-head">'+mic+'<span>'+esc(cm.label||'解说')+'</span></div><div class="comm-list">'+parts.join('')+'</div>';
  }}
  return pos;
}}
async function tick(){{
  try{{
    const r=await fetch('/api/state?ts='+Date.now(),{{cache:'no-store'}});
    const s=await r.json();
    const commPos=renderCommentators(s);
    renderBranding(s,commPos);
    renderHud(s);
    const isH2=(s.match&&s.match.hanchan===2);
    const b=s.branding||{{}};
    const lblLive=b.label_live_pt||'本局';
    const lblH1=b.label_h1_pt||'半1';
    const lblTot=b.label_total_pt||'总分';
    const rkSuf=(b.rank_suffix!==undefined&&b.rank_suffix!==null)?String(b.rank_suffix):'位';
    [...root.children].forEach((c,i)=>{{
      const p=s.players[i]||{{}};
      c.classList.toggle('mode-h2',isH2);
      const a=c.querySelector('.avatar');
      const v=String(s.avatars?.[i]??0);
      if(a.dataset.v!==v){{a.src='/avatar/'+i+'?v='+encodeURIComponent(v);a.dataset.v=v;}}
      const w=c.querySelector('.wind');
      if(p.wind){{w.style.display='flex';w.textContent=p.wind;w.classList.toggle('dealer',!!p.is_dealer);}}
      else{{w.style.display='none';}}
      const rk=c.querySelector('.rank');
      const rankNum=isH2?p.total_rank:p.live_rank;
      if(rankNum){{rk.style.display='flex';rk.textContent=rankNum+rkSuf;rk.classList.toggle('top',isH2?!!p.advancing:rankNum===1);}}
      else{{rk.style.display='none';}}
      c.querySelector('.score').textContent=p.score!==null&&p.score!==undefined?p.score:'—';
      const lbls=c.querySelectorAll('.h2-line .lbl');
      if(lbls.length===3){{lbls[0].textContent=lblLive;lbls[1].textContent=lblH1;lbls[2].textContent=lblTot;}}
      const h1el=c.querySelector('.pt-h1mode');
      h1el.textContent=p.live_pt_text??'—';
      h1el.className='pt-h1mode '+ptClass(p.live_pt);
      const vl=c.querySelector('.v-live');
      vl.textContent=p.live_pt_text??'—';
      vl.className='v-live '+ptClass(p.live_pt);
      const vh1=c.querySelector('.v-h1');
      vh1.textContent=p.hanchan1_pt_text??'—';
      vh1.className='v-h1 '+ptClass(p.hanchan1_pt);
      const vt=c.querySelector('.v-tot');
      vt.textContent=p.total_pt_text??'—';
      vt.className='v-tot '+(p.advancing?'adv':ptClass(p.total_pt));
      c.querySelector('.name').textContent=p.display_name??'';
    }});
  }}catch(e){{}}
}}
tick();setInterval(tick,500);
</script>
</html>"""


LIVE_ALL_IN_ONE_HTML = _build_overlay_html(include_chrome=True)
OVERLAY_FOUR_HTML = _build_overlay_html(include_chrome=False)
OVERLAY_HTML = OVERLAY_FOUR_HTML.replace(
    ".card{position:absolute;left:0;width:295px;height:185px;color:#fff}",
    ".card{position:absolute;left:0;width:295px;height:185px;color:#0b4f98}",
).replace(
    "color:#f5fcff",
    "color:#124f90",
).replace(
    ".avatar{position:absolute;",
    ".avatar{display:none;position:absolute;",
)
OVERLAY_V2_HTML = OVERLAY_FOUR_HTML.replace(
    ".avatar{position:absolute;",
    ".avatar{display:none;position:absolute;",
)

PREVIEW_PAGE_HTML = """<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<title>直播画面实时预览</title>
<style>
html,body{margin:0;width:100%;height:100%;background:#07172e;overflow:hidden}
#stage{position:absolute;left:0;top:0;width:1920px;height:1080px;transform-origin:0 0}
#board-empty{position:absolute;left:300px;top:90px;width:1600px;height:900px;background:radial-gradient(ellipse at center,#244d78,#0c2240 72%);display:flex;align-items:center;justify-content:center;color:#9cc7ea;font:34px 'Microsoft YaHei',sans-serif}
#board-img{position:absolute;left:300px;top:90px;width:1600px;height:900px;object-fit:cover;display:none}
#live{position:absolute;inset:0;width:1920px;height:1080px;border:0;pointer-events:none}
</style>
<div id="stage">
  <div id="board-empty">对局画面区域（1600 × 900）</div>
  <img id="board-img" alt="">
  <iframe id="live" src="/live"></iframe>
</div>
<script>
const stage=document.getElementById('stage');
const img=document.getElementById('board-img');
const empty=document.getElementById('board-empty');
function fit(){
  const s=Math.min(innerWidth/1920,innerHeight/1080);
  stage.style.transform='scale('+s+')';
  stage.style.left=Math.max(0,(innerWidth-1920*s)/2)+'px';
  stage.style.top=Math.max(0,(innerHeight-1080*s)/2)+'px';
}
addEventListener('resize',fit);fit();
async function pollBoard(){
  try{
    const r=await fetch('/api/state?ts='+Date.now(),{cache:'no-store'});
    const s=await r.json();
    const bv=String(s.board_version||'0');
    if(bv!=='0'){
      if(img.dataset.v!==bv){img.src='/asset/live-board?v='+bv;img.dataset.v=bv;}
      img.style.display='block';empty.style.display='none';
    }else{
      img.style.display='none';empty.style.display='flex';
    }
  }catch(e){}
}
pollBoard();setInterval(pollBoard,500);
</script>
</html>"""


def build_frame_export_png_bytes(state: ScoreState) -> bytes:
    frame_path, _ = resolve_frame_path()
    decor_path, _ = resolve_decor_path()
    logo_bytes, _ = resolve_logo_bytes()
    match_state = state.match_override if state.match_override is not None else load_match_state_file()
    composed = frame_builder.compose_branded_frame(
        Image.open(frame_path),
        match_state["branding"],
        Image.open(BytesIO(logo_bytes)),
        decor_im=Image.open(decor_path),
    )
    buf = BytesIO()
    composed.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def build_config_json_bytes() -> bytes:
    bundle = {
        "players": load_players_file(),
        "match": load_match_state_file(),
    }
    return json.dumps(bundle, ensure_ascii=False, indent=2).encode("utf-8")


def build_report_csv_bytes(state: ScoreState) -> bytes:
    payload = state.payload()
    sio = StringIO()
    writer = csv.writer(sio)
    writer.writerow(["顺位", "选手ID", "座位", "自风", "实时点数", "本局精算", "半1精算", "总精算", "晋级状态", "场况"])
    sit_txt = payload["situation"].get("summary", "")
    for r in sorted(payload["players"], key=lambda x: x.get("total_rank") or 9):
        writer.writerow([
            r.get("total_rank") or "",
            r.get("display_name") or "",
            r.get("seat") or "",
            r.get("wind") or "",
            r.get("score") if r.get("score") is not None else "",
            r.get("live_pt_text") or "",
            r.get("hanchan1_pt_text") or "",
            r.get("total_pt_text") or "",
            "晋级区" if r.get("advancing") else "",
            sit_txt,
        ])
    return ("\ufeff" + sio.getvalue()).encode("utf-8")


def save_export_file(kind: str, state: ScoreState) -> dict:
    """Save report CSV, config JSON, or composed frame PNG directly into the configured export folder."""
    export_dir, cfg_dir = resolve_export_dir(ensure=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    if kind == "report":
        fname = f"战报_{ts}.csv"
        data = build_report_csv_bytes(state)
    elif kind == "config":
        fname = f"配置_{ts}.json"
        data = build_config_json_bytes()
    elif kind == "frame":
        fname = f"合成底图_{ts}.png"
        data = build_frame_export_png_bytes(state)
    else:
        raise ValueError(f"不支持的导出类型：{kind}")
    dest = export_dir / fname
    with tempfile.NamedTemporaryFile(dir=export_dir, suffix=dest.suffix, delete=False) as tmp:
        tmp.write(data)
        tmp_path = Path(tmp.name)
    os.replace(tmp_path, dest)
    return {
        "ok": True,
        "kind": kind,
        "filename": fname,
        "path": str(dest),
        "dir": str(export_dir),
        "output_dir": cfg_dir,
    }


def make_handler(state: ScoreState):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, content: bytes, kind: str, *, download_name: str | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            if download_name:
                self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
            self.end_headers()
            self.wfile.write(content)

        def _send_json(self, code: int, obj: object, *, download_name: str | None = None) -> None:
            body = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
            self._send(code, body, "application/json; charset=utf-8", download_name=download_name)

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            want_dl = qs.get("download", ["0"])[0] == "1"

            if path in ("/", "/control"):
                self._send(200, (ROOT / "control.html").read_bytes(), "text/html; charset=utf-8")
            elif path in ("/live", "/overlay-live"):
                self._send(200, LIVE_ALL_IN_ONE_HTML.encode("utf-8"), "text/html; charset=utf-8")
            elif path == "/preview":
                self._send(200, PREVIEW_PAGE_HTML.encode("utf-8"), "text/html; charset=utf-8")
            elif path == "/overlay":
                self._send(200, OVERLAY_HTML.encode("utf-8"), "text/html; charset=utf-8")
            elif path == "/overlay-v2":
                self._send(200, OVERLAY_V2_HTML.encode("utf-8"), "text/html; charset=utf-8")
            elif path == "/overlay-four":
                self._send(200, OVERLAY_FOUR_HTML.encode("utf-8"), "text/html; charset=utf-8")
            elif path.startswith("/avatar/"):
                key = path.rsplit("/", 1)[-1]
                if key.isdigit() and 0 <= int(key) < 4:
                    img_bytes, _ = state.resolve_avatar(int(key))
                    dl = f"player_{int(key) + 1}_avatar.png" if want_dl else None
                    self._send(200, img_bytes, "image/png", download_name=dl)
                elif key in AVATAR_DEFAULTS:
                    self._send(200, (AVATARS / (key + ".png")).read_bytes(), "image/png")
                else:
                    self.send_error(404)
            elif path == "/asset/frame":
                frame_path, _ = resolve_frame_path()
                dl = "overlay_background.png" if want_dl else None
                self._send(200, frame_path.read_bytes(), "image/png", download_name=dl)
            elif path == "/asset/decor":
                decor_path, _ = resolve_decor_path()
                dl = "overlay_decor.png" if want_dl else None
                self._send(200, decor_path.read_bytes(), "image/png", download_name=dl)
            elif path == "/asset/frame-export":
                self._send(200, build_frame_export_png_bytes(state), "image/png", download_name="overlay_frame_branded.png")
            elif path == "/asset/logo":
                logo_bytes, _ = resolve_logo_bytes()
                dl = "tournament_logo.png" if want_dl else None
                self._send(200, logo_bytes, "image/png", download_name=dl)
            elif path.startswith("/api/commentator-avatar/"):
                cid = sanitize_cid(path.rsplit("/", 1)[-1])
                avp = commentator_avatar_path(cid)
                if avp.exists():
                    dl = f"commentator_{cid}.png" if want_dl else None
                    self._send(200, avp.read_bytes(), "image/png", download_name=dl)
                else:
                    self.send_error(404)
            elif path == "/asset/live-board":
                with state.lock:
                    jpg = state.live_board_jpeg
                if jpg:
                    self._send(200, jpg, "image/jpeg")
                else:
                    self.send_error(404)
            elif path == "/api/state":
                self._send_json(200, state.payload())
            elif path == "/api/windows":
                self._send_json(200, {"windows": list_candidate_windows()})
            elif path == "/api/test-scenes":
                tdir = find_test_dir()
                files = [{"name": p.name, "size_kb": round(p.stat().st_size / 1024, 1)} for p in list_test_scene_files()]
                self._send_json(200, {"dir": str(tdir) if tdir else "", "files": files})
            elif path == "/api/config/export":
                self._send(200, build_config_json_bytes(), "application/json; charset=utf-8", download_name="majsoul_live_config.json")
            elif path == "/api/report/export":
                self._send(200, build_report_csv_bytes(state), "text/csv; charset=utf-8", download_name="match_report.csv")
            else:
                self.send_error(404)

        def do_POST(self):
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            # --- Commentator avatar upload & reset ---
            if path.startswith("/api/commentator-avatar/") and path.endswith("/reset"):
                cid = sanitize_cid(path.split("/")[3])
                avp = commentator_avatar_path(cid)
                if avp.exists():
                    avp.unlink()
                self.send_response(204)
                self.end_headers()
                return

            if path.startswith("/api/commentator-avatar/"):
                cid = sanitize_cid(path.rsplit("/", 1)[-1])
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_AVATAR_BYTES:
                        raise ValueError("解说头像不可超过 8 MB")
                    av_data = prepare_avatar(self.rfile.read(length), size=256)
                    COMMENTATOR_AVATARS.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(dir=COMMENTATOR_AVATARS, suffix=".png", delete=False) as tmp:
                        tmp.write(av_data)
                        temporary = Path(tmp.name)
                    os.replace(temporary, commentator_avatar_path(cid))
                except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self.send_response(204)
                self.end_headers()
                return

            # --- Avatar upload & reset ---
            if path.startswith("/api/avatar/") and path.endswith("/reset"):
                key = path.split("/")[3]
                if not key.isdigit() or not 0 <= int(key) < 4:
                    self.send_error(404)
                    return
                idx = int(key)
                up = UPLOADED_AVATARS / f"{idx}.png"
                if up.exists():
                    up.unlink()
                if state.players_override is None:
                    players = load_players_file()
                    players[idx]["auto_avatar"] = True
                    save_players_file(players)
                else:
                    state.players_override[idx]["auto_avatar"] = True
                self.send_response(204)
                self.end_headers()
                return

            if path.startswith("/api/avatar/"):
                key = path.rsplit("/", 1)[-1]
                if not key.isdigit() or not 0 <= int(key) < 4:
                    self.send_error(404)
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(400, {"error": "图片长度无效"})
                    return
                if not 0 < length <= MAX_AVATAR_BYTES:
                    self._send_json(413, {"error": "图片不可超过 8 MB"})
                    return
                try:
                    image_data = prepare_avatar(self.rfile.read(length))
                    UPLOADED_AVATARS.mkdir(exist_ok=True)
                    with tempfile.NamedTemporaryFile(dir=UPLOADED_AVATARS, suffix=".png", delete=False) as tmp:
                        tmp.write(image_data)
                        temporary = Path(tmp.name)
                    os.replace(temporary, UPLOADED_AVATARS / f"{key}.png")
                    if state.players_override is None:
                        players = load_players_file()
                        players[int(key)]["auto_avatar"] = False
                        save_players_file(players)
                    else:
                        state.players_override[int(key)]["auto_avatar"] = False
                except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self.send_response(204)
                self.end_headers()
                return

            # --- Logo upload & reset ---
            if path == "/api/asset/logo/reset":
                if CUSTOM_LOGO_PATH.exists():
                    CUSTOM_LOGO_PATH.unlink()
                self.send_response(204)
                self.end_headers()
                return

            if path == "/api/asset/logo":
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_AVATAR_BYTES:
                        raise ValueError("Logo 不可超过 8 MB")
                    ms = load_match_state_file()
                    shape = qs.get("shape", [ms["branding"].get("logo_shape", "circle")])[0]
                    shape = "original" if shape == "original" else "circle"
                    remove_bg = qs.get("remove_bg", ["0"])[0] == "1"
                    enhance = qs.get("enhance", ["1"])[0] != "0"
                    logo_data = prepare_logo_png(
                        self.rfile.read(length),
                        shape=shape,
                        size=512,
                        remove_bg=remove_bg,
                        enhance_edges=enhance,
                    )
                    LOGO_DIR.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(dir=LOGO_DIR, suffix=".png", delete=False) as tmp:
                        tmp.write(logo_data)
                        temporary = Path(tmp.name)
                    os.replace(temporary, CUSTOM_LOGO_PATH)
                    ms["branding"]["logo_shape"] = shape
                    save_match_state_file(ms)
                    if state.match_override is not None:
                        state.match_override = load_match_state_file()
                except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self.send_response(204)
                self.end_headers()
                return

            # --- Decor overlay upload & reset (Layer 2) ---
            if path == "/api/asset/decor/reset":
                if CUSTOM_DECOR_PATH.exists():
                    CUSTOM_DECOR_PATH.unlink()
                self.send_response(204)
                self.end_headers()
                return

            if path == "/api/asset/decor":
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_ASSET_BYTES:
                        raise ValueError("边框层不可超过 20 MB")
                    cutout = qs.get("cutout", ["1"])[0] != "0"
                    decor_data = prepare_frame_png(self.rfile.read(length), cutout_game_hole=cutout)
                    DECOR_DIR.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(dir=DECOR_DIR, suffix=".png", delete=False) as tmp:
                        tmp.write(decor_data)
                        temporary = Path(tmp.name)
                    os.replace(temporary, CUSTOM_DECOR_PATH)
                except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self.send_response(204)
                self.end_headers()
                return

            # --- Frame backdrop upload & reset (Layer 1) ---
            if path == "/api/asset/frame/reset":
                if CUSTOM_FRAME_PATH.exists():
                    CUSTOM_FRAME_PATH.unlink()
                self.send_response(204)
                self.end_headers()
                return

            if path == "/api/asset/frame":
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_ASSET_BYTES:
                        raise ValueError("背景图不可超过 20 MB")
                    cutout = qs.get("cutout", ["1"])[0] != "0"
                    frame_data = prepare_frame_png(self.rfile.read(length), cutout_game_hole=cutout)
                    BG_DIR.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(dir=BG_DIR, suffix=".png", delete=False) as tmp:
                        tmp.write(frame_data)
                        temporary = Path(tmp.name)
                    os.replace(temporary, CUSTOM_FRAME_PATH)
                except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self.send_response(204)
                self.end_headers()
                return

            # --- Upload still screenshot for live test mode ---
            if path == "/api/test-upload":
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_ASSET_BYTES:
                        raise ValueError("测试截图不可超过 20 MB")
                    raw = self.rfile.read(length)
                    with Image.open(BytesIO(raw)) as im:
                        img_rgb = im.convert("RGB")
                    fname = unquote(self.headers.get("X-Filename", "上传截图.png"))[:40]
                    ms = load_match_state_file()
                    ms["capture"]["mode"] = "test"
                    ms["capture"]["active_test_file"] = fname
                    save_match_state_file(ms)
                    res = state.apply_still_image(img_rgb, fname)
                    self._send_json(200, {"ok": True, "canvas": res["canvas"], "names": res["names"], "scores": res["table"]["scores"]})
                except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            # --- Rescan / Seat auto-match ---
            if path == "/api/rescan-names":
                state.name_scan_event.set()
                self.send_response(204)
                self.end_headers()
                return

            if path == "/api/match-seats":
                try:
                    players = state.auto_match_seats()
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self._send_json(200, {"players": players})
                return

            if path == "/api/reset-match":
                ms = load_match_state_file()
                ms["hanchan"] = 1
                ms["hanchan1_locked"] = False
                save_match_state_file(ms)
                players = load_players_file()
                for i, p in enumerate(players):
                    p["hanchan1_score"] = None
                    p["hanchan1_pt"] = None
                    p["points"] = ""
                    p["seat"] = SEAT_CYCLE[i]
                    p["auto_name"] = True
                    p["auto_avatar"] = True
                save_players_file(players)
                if state.players_override is not None:
                    state.players_override = players
                if state.match_override is not None:
                    state.match_override = ms
                with state.lock:
                    state.detected_names = {s: "" for s in SEAT_CYCLE}
                    state.auto_avatars = {}
                    state.auto_avatar_versions = {s: 0 for s in SEAT_CYCLE}
                state.name_scan_event.set()
                self.send_response(204)
                self.end_headers()
                return

            # --- Local export directory actions ---
            if path in ("/api/export/report", "/api/export/config", "/api/export/frame"):
                kind = path.rsplit("/", 1)[-1]
                try:
                    info = save_export_file(kind, state)
                except (ValueError, OSError) as exc:
                    self._send_json(400, {"error": f"导出失败：{exc}"})
                    return
                self._send_json(200, info)
                return

            if path == "/api/export/open-dir":
                try:
                    export_dir, _ = resolve_export_dir(ensure=True)
                    if hasattr(os, "startfile"):
                        os.startfile(str(export_dir))
                    self._send_json(200, {"ok": True, "dir": str(export_dir)})
                except OSError as exc:
                    self._send_json(400, {"error": f"无法打开目录：{exc}"})
                return

            if path == "/api/export/browse-dir":
                try:
                    cur_dir, _ = resolve_export_dir(ensure=True)
                    chosen = pick_folder_dialog(cur_dir)
                    if not chosen:
                        self._send_json(200, {"selected": False})
                        return
                    chosen_path = Path(chosen).resolve()
                    try:
                        rel = chosen_path.relative_to(ROOT.resolve())
                        saved_val = str(rel) if str(rel) != "." else DEFAULT_EXPORT_DIR_REL
                    except ValueError:
                        saved_val = str(chosen_path)
                    ms = load_match_state_file()
                    ms["export"]["output_dir"] = saved_val
                    save_match_state_file(ms)
                    if state.match_override is not None:
                        state.match_override = load_match_state_file()
                    self._send_json(200, {"selected": True, "output_dir": saved_val, "resolved_dir": str(chosen_path)})
                except Exception as exc:
                    self._send_json(400, {"error": f"打开文件夹选择器失败：{exc}"})
                return

            # --- Branding, Commentators, Rules, Presets & Export path ---
            if path == "/api/branding":
                try:
                    raw = self.rfile.read(min(int(self.headers.get("Content-Length", "0")), 80000))
                    data = json.loads(raw)
                    ms = load_match_state_file()
                    if isinstance(data.get("branding"), dict):
                        ms["branding"].update(data["branding"])
                    if isinstance(data.get("commentators"), dict):
                        ms["commentators"].update(data["commentators"])
                    if isinstance(data.get("rules"), dict):
                        ms["rules"].update(data["rules"])
                    if isinstance(data.get("rule_presets"), list):
                        ms["rule_presets"] = data["rule_presets"]
                    if "active_rule_preset_id" in data:
                        ms["active_rule_preset_id"] = str(data["active_rule_preset_id"])
                    if isinstance(data.get("export"), dict) and "output_dir" in data["export"]:
                        candidate = str(data["export"]["output_dir"]).strip().strip('"').strip("'") or DEFAULT_EXPORT_DIR_REL
                        test_ms = dict(ms, export={"output_dir": candidate})
                        resolve_export_dir(test_ms, ensure=True)
                        ms["export"]["output_dir"] = candidate
                    save_match_state_file(ms)
                    if state.match_override is not None:
                        state.match_override = load_match_state_file()
                except (ValueError, TypeError, KeyError, OSError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self.send_response(204)
                self.end_headers()
                return

            # --- Capture source / Test scene switch ---
            if path == "/api/capture":
                try:
                    raw = self.rfile.read(min(int(self.headers.get("Content-Length", "0")), 40000))
                    data = json.loads(raw)
                    ms = load_match_state_file()
                    cap = ms["capture"]
                    if "mode" in data:
                        cap["mode"] = "test" if data["mode"] == "test" else "window"
                    if "window_title" in data:
                        cap["window_title"] = str(data["window_title"])[:32] or "雀魂"
                    if "selected_hwnd" in data:
                        v = data["selected_hwnd"]
                        cap["selected_hwnd"] = int(v) if v not in (None, "", 0, "0") else None
                    test_file = data.get("test_file")
                    if test_file:
                        cap["mode"] = "test"
                        cap["active_test_file"] = str(test_file)
                    save_match_state_file(ms)
                    if state.match_override is not None:
                        state.match_override = load_match_state_file()

                    if cap["mode"] == "test" and test_file:
                        tdir = find_test_dir()
                        if not tdir:
                            raise ValueError("未找到 test 目录")
                        target = (tdir / Path(str(test_file)).name).resolve()
                        if target.parent != tdir.resolve() or not target.exists():
                            raise ValueError(f"测试截图不存在：{test_file}")
                        with Image.open(target) as im:
                            img_rgb = im.convert("RGB")
                        res = state.apply_still_image(img_rgb, target.name)
                        self._send_json(200, {"ok": True, "file": target.name, "scores": res["table"]["scores"], "names": res["names"]})
                        return
                    if cap["mode"] == "window":
                        state.clear_live_snapshot("已切换实时采集，正在扫描窗口...")
                    else:
                        state.name_scan_event.set()
                except (ValueError, TypeError, KeyError, OSError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self.send_response(204)
                self.end_headers()
                return

            # --- Config import ---
            if path == "/api/config/import":
                try:
                    raw = self.rfile.read(min(int(self.headers.get("Content-Length", "0")), 80000))
                    data = json.loads(raw)
                    if not isinstance(data, dict):
                        raise ValueError("配置文件格式无效")
                    if isinstance(data.get("players"), list) and len(data["players"]) == 4:
                        seats = [p.get("seat") for p in data["players"]]
                        if set(seats) != set(SEAT_CYCLE):
                            raise ValueError("配置中的四个座位必须分别为左/下/右/上")
                        cleaned = [
                            {
                                "name": str(p.get("name", ""))[:24],
                                "auto_name": bool(p.get("auto_name", True)),
                                "auto_avatar": bool(p.get("auto_avatar", True)),
                                "seat": p["seat"],
                                "hanchan1_pt": parse_pt_value(p.get("hanchan1_pt")),
                                "points": "",
                            }
                            for p in data["players"]
                        ]
                        save_players_file(cleaned)
                    if isinstance(data.get("match"), dict):
                        save_match_state_file(data["match"])
                    if state.match_override is not None:
                        state.match_override = load_match_state_file()
                except (ValueError, TypeError, KeyError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self.send_response(204)
                self.end_headers()
                return

            # --- Explicit Hanchan 1 settlement / correction / recalculation ---
            if path == "/api/hanchan1":
                try:
                    raw = self.rfile.read(min(int(self.headers.get("Content-Length", "0")), 40000))
                    data = json.loads(raw)
                    mode = str(data.get("mode", "pt"))
                    existing_players = load_players_file()
                    existing_match = load_match_state_file()
                    rules = existing_match["rules"]

                    if mode == "scores":
                        scores_in = data.get("scores")
                        if not isinstance(scores_in, list) or len(scores_in) != 4:
                            raise ValueError("需要填写全部 4 位选手的第 1 半庄终局点数")
                        parsed_scores = [parse_score_value(v) for v in scores_in]
                        if any(v is None for v in parsed_scores):
                            raise ValueError("请填写完整的 4 位选手终局点数")
                        try:
                            east1_idx = int(data.get("east1_index", 0))
                        except (ValueError, TypeError):
                            east1_idx = 0
                        east1_idx = max(0, min(3, east1_idx))
                        seat_scores = {SEAT_CYCLE[i]: parsed_scores[i] for i in range(4)}
                        settle = calculate_settlement(
                            seat_scores,
                            SEAT_CYCLE[east1_idx],
                            origin=int(rules["origin"]),
                            uma=rules["uma"],
                        )
                        for i in range(4):
                            s_res = settle[SEAT_CYCLE[i]]
                            existing_players[i]["hanchan1_score"] = parsed_scores[i]
                            existing_players[i]["hanchan1_pt"] = s_res["pt"]
                            existing_players[i]["points"] = s_res["pt_text"]
                    elif mode == "pt":
                        pts_in = data.get("hanchan1_pt")
                        if not isinstance(pts_in, list) or len(pts_in) != 4:
                            raise ValueError("需要 4 位选手的第 1 半庄精算点")
                        scores_opt = data.get("scores")
                        for i in range(4):
                            pt_val = parse_pt_value(pts_in[i])
                            existing_players[i]["hanchan1_pt"] = pt_val
                            existing_players[i]["points"] = format_pt(pt_val) if pt_val is not None else ""
                            if isinstance(scores_opt, list) and len(scores_opt) == 4:
                                existing_players[i]["hanchan1_score"] = parse_score_value(scores_opt[i])
                    else:
                        raise ValueError(f"不支持的半1修改模式：{mode}")

                    if "hanchan" in data:
                        existing_match["hanchan"] = 2 if int(data["hanchan"]) == 2 else 1
                    if "hanchan1_locked" in data:
                        existing_match["hanchan1_locked"] = bool(data["hanchan1_locked"])

                    save_players_file(existing_players)
                    save_match_state_file(existing_match)
                    if state.players_override is not None:
                        state.players_override = existing_players
                    if state.match_override is not None:
                        state.match_override = existing_match
                    self._send_json(200, {"ok": True, "players": existing_players, "match": existing_match})
                except (ValueError, TypeError, KeyError) as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            # --- Players & Match state save ---
            if path != "/api/players":
                self.send_error(404)
                return

            try:
                raw = self.rfile.read(min(int(self.headers.get("Content-Length", "0")), 40000))
                payload = json.loads(raw)
                if isinstance(payload, list):
                    players_in = payload
                    match_in = None
                elif isinstance(payload, dict):
                    players_in = payload.get("players")
                    match_in = payload.get("match")
                else:
                    raise ValueError("请求格式错误")

                if not isinstance(players_in, list) or len(players_in) != 4 or not all(isinstance(p, dict) for p in players_in):
                    raise ValueError("需要四位选手")

                seats = [p.get("seat") for p in players_in]
                if set(seats) != set(SEAT_CYCLE) or len(set(seats)) != 4:
                    raise ValueError("四个座位需分别对应左、下、右、上")

                existing_players = load_players_file()
                existing_match = load_match_state_file()
                was_locked = existing_match["hanchan1_locked"]

                if isinstance(match_in, dict):
                    existing_match["hanchan"] = 2 if int(match_in.get("hanchan", existing_match["hanchan"])) == 2 else 1
                    existing_match["hanchan1_locked"] = bool(match_in.get("hanchan1_locked", was_locked))
                    if "stage_label" in match_in:
                        existing_match["stage_label"] = str(match_in["stage_label"])[:24]
                new_locked = existing_match["hanchan1_locked"]

                cleaned_players: list[dict] = []
                for i, p in enumerate(players_in):
                    if was_locked and new_locked:
                        h1_val = existing_players[i].get("hanchan1_pt")
                        h1_sc = existing_players[i].get("hanchan1_score")
                    else:
                        h1_val = parse_pt_value(p.get("hanchan1_pt"))
                        h1_sc = (
                            parse_score_value(p.get("hanchan1_score"))
                            if "hanchan1_score" in p
                            else existing_players[i].get("hanchan1_score")
                        )
                    cleaned_players.append(
                        {
                            "name": str(p.get("name", ""))[:24],
                            "auto_name": bool(p.get("auto_name", True)),
                            "auto_avatar": bool(p.get("auto_avatar", existing_players[i].get("auto_avatar", True))),
                            "seat": p["seat"],
                            "hanchan1_score": h1_sc,
                            "hanchan1_pt": h1_val,
                            "points": format_pt(h1_val) if h1_val is not None else "",
                        }
                    )
                save_players_file(cleaned_players)
                save_match_state_file(existing_match)
                if state.players_override is not None:
                    state.players_override = cleaned_players
                if state.match_override is not None:
                    state.match_override = existing_match
            except (ValueError, TypeError, KeyError) as exc:
                self._send_json(400, {"error": str(exc)})
                return
            self.send_response(204)
            self.end_headers()

        def log_message(self, format, *args):
            if self.path.startswith("/api/state") or self.path.startswith("/asset/live-board"):
                return
            LOG.info("HTTP " + format, *args)

    return Handler


def score_loop(state: ScoreState, default_title: str, screen_rect: tuple[int, int, int, int] | None) -> None:
    ocr = state.get_ocr()
    cached_canvas: tuple[float, float, float, float] | None = None
    cached_size: tuple[int, int] | None = None
    consecutive_misses = 0
    lobby_ticks = 0
    last_board_push = 0.0
    pending_name_seats: list[str] = []

    while True:
        try:
            t_start = time.perf_counter()
            if state.reset_canvas_event.is_set():
                state.reset_canvas_event.clear()
                cached_canvas = None
                cached_size = None
                consecutive_misses = 0
                lobby_ticks = 0
                pending_name_seats = []

            ms = load_match_state_file()
            cap = ms["capture"]
            if cap["mode"] == "test" and not screen_rect:
                time.sleep(0.35)
                continue

            active_hwnd: int | None = None
            active_title = ""
            cap_method = ""

            if screen_rect:
                image = trim_black_padding(ImageGrab.grab(bbox=screen_rect, all_screens=True))
                source = "指定屏幕区域"
                active_title = "屏幕区域"
                cap_method = "rect"
            else:
                title_query = cap.get("window_title") or default_title
                sel_hwnd = cap.get("selected_hwnd")
                found = find_game_window(title_query, selected_hwnd=sel_hwnd)
                if not found:
                    with state.lock:
                        state.capture_source = "未找到目标窗口"
                        state.capture_runtime = {
                            "active_hwnd": None,
                            "window_title": "",
                            "method": "missing",
                            "frame_size": None,
                            "canvas_locked": False,
                            "tick_ms": 0,
                            "scan_count": state.capture_runtime.get("scan_count", 0),
                        }
                        state.message = f"未找到窗口「{title_query}」（请先打开雀魂客户端，或点击采集源切换窗口）"
                    time.sleep(1.0)
                    continue
                hwnd, win_title, is_minimized = found
                active_hwnd = int(hwnd)
                active_title = win_title
                if is_minimized:
                    with state.lock:
                        state.capture_source = f"已最小化 · {win_title[:16]}"
                        state.capture_runtime = {
                            "active_hwnd": active_hwnd,
                            "window_title": active_title,
                            "method": "minimized",
                            "frame_size": None,
                            "canvas_locked": False,
                            "tick_ms": 0,
                            "scan_count": state.capture_runtime.get("scan_count", 0),
                        }
                        state.last_scan = time.time()
                        state.message = f"窗口「{win_title[:16]}」已最小化，请还原窗口（放后台被盖住没关系）"
                    time.sleep(1.0)
                    continue

                user32 = ctypes.windll.user32
                user32.GetForegroundWindow.restype = wintypes.HWND
                area = client_area(hwnd)
                if user32.GetForegroundWindow() == hwnd:
                    image = trim_black_padding(ImageGrab.grab(bbox=area, all_screens=True))
                    source = f"前台直采 · {win_title[:16]}"
                    cap_method = "foreground"
                elif is_window_fully_visible(hwnd, area):
                    image = trim_black_padding(ImageGrab.grab(bbox=area, all_screens=True))
                    source = f"无遮挡直采 · {win_title[:16]}"
                    cap_method = "visible"
                else:
                    # Prefer clean unobstructed PrintWindow (works in background for Steam 雀魂麻將 & browsers!)
                    image = capture_window(hwnd)
                    if image is not None:
                        source = f"后台无遮挡采集 · {win_title[:16]}"
                        cap_method = "printwindow"
                    elif is_window_center_visible(hwnd, area):
                        image = trim_black_padding(ImageGrab.grab(bbox=area, all_screens=True))
                        source = f"屏幕可见采集 · {win_title[:16]}"
                        cap_method = "visible_partial"
                    else:
                        with state.lock:
                            state.capture_source = f"后台采集受限 · {win_title[:16]}"
                            state.capture_runtime = {
                                "active_hwnd": active_hwnd,
                                "window_title": active_title,
                                "method": "blocked",
                                "frame_size": None,
                                "canvas_locked": False,
                                "tick_ms": 0,
                                "scan_count": state.capture_runtime.get("scan_count", 0),
                            }
                            state.last_scan = time.time()
                            state.message = f"窗口「{win_title[:16]}」被遮挡且受DX限制无法后台截屏，请露出窗口或直接选择「雀魂麻將」"
                        time.sleep(0.5)
                        continue

            if cached_canvas is None or cached_size != image.size or consecutive_misses >= 15:
                # Stage 1: Try exact centered 16:9 canvas directly (instant ~0.4s & immune to custom skins!)
                std_canvas = standard_16_9_canvas(image.width, image.height)
                with state.ocr_lock:
                    std_table = detect_table_fast(image, ocr, state.config, std_canvas)
                std_scores = std_table["scores"]
                if all(std_scores.get(s) is not None for s in SEAT_CYCLE) and 80000 <= sum(std_scores.values()) <= 105000:
                    located = std_canvas
                    table = std_table
                else:
                    # Stage 2: Auto-locate offset canvas inside browsers / OBS / 直播姬.
                    # On standalone 16:9 game clients in lobby, skip heavy DBNet on most ticks to keep preview snappy!
                    aspect = image.width / max(1, image.height)
                    near_16_9 = 1.60 <= aspect <= 2.15
                    should_run_det = (not near_16_9) or (lobby_ticks % 4 == 0)
                    lobby_ticks += 1
                    located = None
                    table = None
                    if should_run_det:
                        with state.ocr_lock:
                            located = locate_game_canvas(image, ocr)

                if located is not None:
                    cached_canvas = located
                    cached_size = image.size
                    consecutive_misses = 0
                    lobby_ticks = 0
                    state.name_scan_event.set()
                    LOG.info("自动定位牌桌区域: %s (窗口 %s)", [round(v, 1) for v in located], image.size)
                else:
                    dt_ms = int(round((time.perf_counter() - t_start) * 1000))
                    if time.time() - last_board_push > 0.55:
                        state.update_board_preview(crop_board_jpeg(image, std_canvas))
                        last_board_push = time.time()
                    with state.lock:
                        state.capture_source = source
                        state.capture_runtime = {
                            "active_hwnd": active_hwnd,
                            "window_title": active_title,
                            "method": cap_method,
                            "frame_size": [image.width, image.height],
                            "canvas_locked": False,
                            "tick_ms": dt_ms,
                            "scan_count": state.capture_runtime.get("scan_count", 0) + 1,
                        }
                        state.last_scan = time.time()
                        state.message = "已连接画面，等待进入牌桌"
                    time.sleep(0.45)
                    continue
            else:
                table = None

            if table is None:
                with state.ocr_lock:
                    table = detect_table_fast(image, ocr, state.config, cached_canvas)

            dt_ms = int(round((time.perf_counter() - t_start) * 1000))
            with state.lock:
                state.capture_source = source
                state.capture_runtime = {
                    "active_hwnd": active_hwnd,
                    "window_title": active_title,
                    "method": cap_method,
                    "frame_size": [image.width, image.height],
                    "canvas_locked": True,
                    "tick_ms": dt_ms,
                    "scan_count": state.capture_runtime.get("scan_count", 0) + 1,
                }
                state.last_scan = time.time()

            if time.time() - last_board_push > 0.50:
                state.update_board_preview(crop_board_jpeg(image, cached_canvas))
                last_board_push = time.time()

            if all(table["scores"].get(s) is not None for s in SEAT_CYCLE):
                consecutive_misses = 0
            else:
                consecutive_misses += 1

            round_reset = state.update_table(table)
            if round_reset:
                state.name_scan_event.set()

            with state.lock:
                missing_seats = [
                    s for s in SEAT_CYCLE if (not state.detected_names.get(s)) or (s not in state.auto_avatars)
                ]
                since_name_scan = time.time() - state.last_names_scan
            if state.name_scan_event.is_set():
                state.name_scan_event.clear()
                pending_name_seats = list(SEAT_CYCLE)
            elif not pending_name_seats and missing_seats and since_name_scan > 45.0:
                pending_name_seats = list(missing_seats)

            if pending_name_seats:
                seat_now = pending_name_seats.pop(0)
                with state.ocr_lock:
                    nm, av = detect_single_seat_name_avatar(image, ocr, state.config, cached_canvas, seat_now)
                if nm:
                    state.update_names({seat_now: nm})
                if av:
                    state.update_avatars({seat_now: av})
                if not pending_name_seats:
                    with state.lock:
                        state.last_names_scan = time.time()
                LOG.info("抓取座位 %s ID=%s (头像=%s)", seat_now, nm or "—", "OK" if av else "MISS")

            LOG.info(
                "场况=%s | 点数=%s | 庄=%s (%dms)",
                format_situation_summary(table),
                table["scores"],
                table.get("dealer_seat"),
                dt_ms,
            )
        except Exception as exc:
            with state.lock:
                state.message = str(exc)
            LOG.warning("OCR failed: %s", exc)
        time.sleep(0.12)


def print_frame_report(label: str, result: dict) -> None:
    table = result["table"]
    names = result["names"]
    settlement = result["settlement"]
    sit_str = format_situation_summary(table)
    print(f"\n=== {label} ===")
    print(f"牌桌画布(16:9): {result['canvas']}")
    print(f"实时场况: {sit_str} | 当前庄家: {table.get('dealer_seat')} | 东一起家: {table.get('east1_seat')}")
    seat_cn = {"left": "左家", "bottom": "下家", "right": "右家", "top": "上家"}
    for side in SEAT_CYCLE:
        s_info = settlement.get(side, {})
        wind = table["seat_winds"].get(side, "-")
        mark = "(庄)" if table.get("dealer_seat") == side else ""
        print(
            f"  [{seat_cn[side]}|{wind}{mark}] ID={names.get(side) or '—':<12} "
            f"点数={str(table['scores'].get(side)):>6}  "
            f"顺位={s_info.get('rank', '-')}位  精算={s_info.get('pt_text', '—')}"
        )


class ExclusiveHTTPServer(ThreadingHTTPServer):
    """Prevent Windows SO_REUSEADDR from letting a second instance silently shadow an old process."""
    allow_reuse_address = False

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main() -> None:
    parser = argparse.ArgumentParser(description="雀魂赛事直播本地工作台与自动比分服务")
    parser.add_argument("--test-image", type=Path, help="在单张截图上测试识别与精算，不启动服务")
    parser.add_argument("--test-dir", type=Path, help="批量测试文件夹下全部 PNG/JPG 截图")
    parser.add_argument("--rect", type=parse_rect, help="实时屏幕坐标或截图裁剪区域：x1,y1,x2,y2")
    parser.add_argument("--window-title", default="雀魂", help="游戏或浏览器窗口标题关键词")
    parser.add_argument("--list-windows", action="store_true", help="列出当前可见窗口标题")
    parser.add_argument("--init-ocr", action="store_true", help="初始化并校验本地 OCR 模型后退出")
    parser.add_argument("--no-browser", action="store_true", help="启动服务时不自动打开浏览器工作台")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    if args.init_ocr:
        RapidOCR(params={"Det.limit_side_len": 640, "Det.limit_type": "max"})
        print("OCR 识别模型已就绪。")
        return

    if args.list_windows:
        for _, title in window_list():
            print(title)
        return

    config = read_config()
    if args.test_image or args.test_dir:
        ocr = RapidOCR(params={"Det.limit_side_len": 640, "Det.limit_type": "max"})
        targets: list[Path] = []
        if args.test_image:
            targets.append(args.test_image)
        if args.test_dir:
            for ext in ("*.png", "*.jpg", "*.jpeg"):
                targets.extend(sorted(args.test_dir.glob(ext)))
        for path in targets:
            image = Image.open(path)
            if args.rect:
                image = image.crop(args.rect)
            res = analyze_frame(image, ocr, config, include_names=True)
            print_frame_report(path.name, res)
        return

    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

    ensure_clean_base_frame()
    state = ScoreState(config)
    try:
        server = ExclusiveHTTPServer(("127.0.0.1", args.port), make_handler(state))
    except OSError as exc:
        print(f"错误：端口 {args.port} 已被旧的脚本窗口占用（{exc}）。")
        print("请先关闭之前打开的「启动自动比分」黑框窗口，再重新运行。")
        sys.exit(1)
    worker = threading.Thread(target=score_loop, args=(state, args.window_title, args.rect), daemon=True)
    worker.start()
    workbench_url = f"http://127.0.0.1:{args.port}/"
    live_url = f"http://127.0.0.1:{args.port}/live"
    print(f"本地工作台：    {workbench_url}")
    print(f"直播姬单层网址：{live_url}")
    print(f"兼容叠加网址：  http://127.0.0.1:{args.port}/overlay-four")
    print("按 Ctrl+C 停止服务。")
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(workbench_url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
