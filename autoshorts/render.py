"""Built-in renderer: animated gradient scenes + on-screen text + voice + burned captions.

Pure Pillow + ffmpeg, no browser and no GPU, so it runs on a free GitHub Actions runner.
Optional: Pexels portrait stock clips as backgrounds (set PEXELS_API_KEY and render.stock_footage: true).
"""
from __future__ import annotations

import hashlib
import pathlib
import random
import shutil
import subprocess

import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .util import dget, env, log, run

W, H, FPS = 1080, 1920, 30
SS = 1.5  # background supersampling for smooth zoom

PALETTES = [
    {"name": "midnight", "bg": [(10, 14, 40), (48, 22, 100)], "accent": (255, 214, 10), "glow": (120, 90, 255)},
    {"name": "ocean", "bg": [(2, 30, 48), (8, 96, 118)], "accent": (255, 150, 70), "glow": (40, 200, 210)},
    {"name": "ember", "bg": [(30, 8, 12), (120, 26, 44)], "accent": (255, 228, 150), "glow": (255, 96, 64)},
    {"name": "forest", "bg": [(8, 32, 24), (24, 90, 62)], "accent": (255, 236, 120), "glow": (80, 224, 144)},
    {"name": "dusk", "bg": [(22, 16, 48), (156, 62, 104)], "accent": (255, 255, 255), "glow": (255, 150, 200)},
]


# ---------- fonts ----------
def find_font(cfg: dict, size: int) -> ImageFont.FreeTypeFont:
    cands = [dget(cfg, "video.text_font_path"), "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
             "DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"]
    for c in cands:
        if not c:
            continue
        try:
            return ImageFont.truetype(c, size)
        except OSError:
            continue
    p = subprocess.run(["fc-match", "-f", "%{file}", "sans:bold"], capture_output=True, text=True)
    if p.returncode == 0 and p.stdout:
        try:
            return ImageFont.truetype(p.stdout.strip(), size)
        except OSError:
            pass
    return ImageFont.load_default(size)


# ---------- frame art ----------
def make_bg(path: pathlib.Path, palette: dict, seed: int) -> None:
    rng = random.Random(seed)
    w, h = int(W * SS), int(H * SS)
    c1, c2 = np.array(palette["bg"][0], float), np.array(palette["bg"][1], float)
    yy = np.linspace(0, 1, h)[:, None]
    xx = np.linspace(0, 1, w)[None, :]
    t = np.clip(0.75 * yy + 0.25 * (xx if seed % 2 else 1 - xx), 0, 1)[..., None]
    arr = (c1 * (1 - t) + c2 * t).astype(np.uint8)
    base = Image.fromarray(arr, "RGB").convert("RGBA")

    # soft glow blobs + thin rings (drawn small, then scaled up: cheap)
    gw, gh = 540, 960
    blobs = Image.new("RGBA", (gw, gh), (0, 0, 0, 0))
    d = ImageDraw.Draw(blobs)
    for _ in range(rng.randint(3, 5)):
        r = rng.randint(90, 230)
        cx, cy = rng.randint(0, gw), rng.randint(0, gh)
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*palette["glow"], rng.randint(110, 170)))
    blobs = blobs.filter(ImageFilter.GaussianBlur(40)).resize((w, h), Image.BILINEAR)
    base = Image.alpha_composite(base, blobs)

    rings = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rings)
    for _ in range(3):
        rr = rng.randint(int(w * 0.22), int(w * 0.62))
        cx, cy = rng.randint(0, w), rng.randint(int(h * 0.45), h)
        rd.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=(*palette["accent"], 60), width=5)
    base = Image.alpha_composite(base, rings)

    # faint dot grid for texture
    dots = Image.new("RGBA", (W // 6, H // 6), (0, 0, 0, 0))
    dd = ImageDraw.Draw(dots)
    for gy in range(0, H // 6, 14):
        for gx in range(0, W // 6, 14):
            dd.point((gx, gy), fill=(255, 255, 255, 38))
    base = Image.alpha_composite(base, dots.resize((w, h), Image.NEAREST))

    # vignette
    v = np.ones((h, w), np.float32)
    ry, rx = np.linspace(-1, 1, h)[:, None], np.linspace(-1, 1, w)[None, :]
    v = 1 - 0.38 * np.clip(rx**2 * 0.6 + ry**2 * 0.5, 0, 1)
    arr = np.asarray(base.convert("RGB"), np.float32) * v[..., None]
    Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB").save(path, "PNG", compress_level=3)


def _wrap(draw, text, font, max_w):
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if draw.textlength(trial, font=font) <= max_w:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def make_text_png(path: pathlib.Path, cfg: dict, text: str, palette: dict, channel: str) -> None:
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # channel tag (top, inside safe area)
    tag_font = find_font(cfg, 40)
    if channel:
        tw = d.textlength(channel.upper(), font=tag_font)
        d.text(((W - tw) / 2, 230), channel.upper(), font=tag_font, fill=(255, 255, 255, 170))
    if not text:
        img.save(path)
        return
    size, lines, font = 128, [], None
    while size >= 62:
        font = find_font(cfg, size)
        lines = _wrap(d, text.upper(), font, 900)
        if len(lines) <= 4:
            break
        size -= 8
    lh = int(size * 1.18)
    y = 400
    for ln in lines:
        lw = d.textlength(ln, font=font)
        d.text(((W - lw) / 2, y), ln, font=font, fill=(255, 255, 255, 255), stroke_width=9, stroke_fill=(0, 0, 0, 235))
        y += lh
    bar_w = 230
    d.rounded_rectangle([(W - bar_w) / 2, y + 26, (W + bar_w) / 2, y + 40], radius=7, fill=(*palette["accent"], 255))
    img.save(path, "PNG")


# ---------- optional stock footage ----------
def fetch_pexels(query: str, dest: pathlib.Path) -> bool:
    key = env("PEXELS_API_KEY")
    if not key or not query:
        return False
    try:
        r = requests.get("https://api.pexels.com/videos/search", headers={"Authorization": key},
                         params={"query": query, "orientation": "portrait", "size": "medium", "per_page": 8}, timeout=30)
        r.raise_for_status()
        for v in r.json().get("videos", []):
            files = [f for f in v["video_files"] if f.get("width", 0) >= 720 and f.get("height", 0) > f.get("width", 0)]
            if files:
                url = sorted(files, key=lambda f: f["width"])[0]["link"]
                with requests.get(url, stream=True, timeout=120) as resp:
                    resp.raise_for_status()
                    with open(dest, "wb") as fh:
                        for ch in resp.iter_content(1 << 20):
                            fh.write(ch)
                return True
    except Exception as e:  # noqa: BLE001
        log.warning("pexels failed for %r: %s", query, e)
    return False


# ---------- segments ----------
def _segment(work: pathlib.Path, i: int, dur: float, zoom_in: bool, stock: pathlib.Path | None) -> pathlib.Path:
    out = work / f"seg_{i:02d}.mp4"
    n = max(1, int(round(dur * FPS)))
    if stock:
        fc = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},eq=brightness=-0.22:saturation=0.9,"
              f"fps={FPS},format=yuv420p[bg];[1:v]format=rgba,fade=t=in:st=0.05:d=0.35:alpha=1[tx];"
              f"[bg][tx]overlay=0:0:format=auto,format=yuv420p[v]")
        cmd = ["ffmpeg", "-y", "-stream_loop", "-1", "-i", stock, "-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}",
               "-i", work / f"text_{i:02d}.png"]
    else:
        z = f"1+0.10*on/{n}" if zoom_in else f"1.10-0.10*on/{n}"
        fc = (f"[0:v]zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={n}:s={W}x{H}:fps={FPS},format=yuv420p[bg];"
              f"[1:v]format=rgba,fade=t=in:st=0.05:d=0.35:alpha=1[tx];[bg][tx]overlay=0:0:format=auto,format=yuv420p[v]")
        cmd = ["ffmpeg", "-y", "-i", work / f"bg_{i:02d}.png", "-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}",
               "-i", work / f"text_{i:02d}.png"]
    cmd += ["-filter_complex", fc, "-map", "[v]", "-t", f"{dur:.3f}", "-r", str(FPS), "-c:v", "libx264",
            "-preset", "ultrafast", "-crf", "18", "-an", out]
    run(cmd)
    return out


def render(cfg: dict, script: dict, tts_info: dict, ass_path: str, work: pathlib.Path, out_path: pathlib.Path,
           seed_text: str) -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    seed = int(hashlib.sha1(seed_text.encode()).hexdigest()[:8], 16)
    rng = random.Random(seed)
    palette = rng.choice(PALETTES)
    channel = dget(cfg, "channel.name", "")
    use_stock = bool(dget(cfg, "render.stock_footage", False) and env("PEXELS_API_KEY"))
    log.info("render palette=%s stock=%s", palette["name"], use_stock)

    segs = []
    for i, (sc, tm) in enumerate(zip(script["scenes"], tts_info["scenes"])):
        stock = None
        if use_stock:
            dest = work / f"stock_{i:02d}.mp4"
            stock = dest if fetch_pexels(sc.get("visual", ""), dest) else None
        if not stock:
            make_bg(work / f"bg_{i:02d}.png", palette, seed + i * 7919)
        make_text_png(work / f"text_{i:02d}.png", cfg, sc.get("on_screen", ""), palette, channel)
        segs.append(_segment(work, i, tm["length"], zoom_in=(i % 2 == 0), stock=stock))
        log.info("scene %d/%d rendered (%.1fs)", i + 1, len(script["scenes"]), tm["length"])

    lst = work / "list.txt"
    lst.write_text("".join(f"file '{s.name}'\n" for s in segs))
    silent = work / "silent.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst.name, "-c", "copy", silent.name], cwd=work)

    # final pass: captions + voice (+ optional ducked music) + loudness normalisation
    music = _pick_music(cfg, rng)
    ass_rel = pathlib.Path(ass_path)
    shutil.copy(ass_rel, work / "cap.ass")
    vf = "[0:v]subtitles=cap.ass[v]"
    total = tts_info["total"]
    inputs = ["-i", "silent.mp4", "-i", pathlib.Path(tts_info["wav"]).resolve()]
    if music:
        inputs += ["-stream_loop", "-1", "-i", music]
        af = (f"[2:a]volume=0.20,atrim=0:{total:.2f},asetpts=PTS-STARTPTS[m];[1:a]asplit=2[v1][v2];"
              f"[m][v1]sidechaincompress=threshold=0.04:ratio=10:attack=15:release=500[duck];"
              f"[v2][duck]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-16:TP=-1.5:LRA=11[a]")
    else:
        af = "[1:a]loudnorm=I=-16:TP=-1.5:LRA=11[a]"
    cmd = ["ffmpeg", "-y", *inputs, "-filter_complex", f"{vf};{af}", "-map", "[v]", "-map", "[a]",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(FPS),
           "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-movflags", "+faststart", "-t", f"{total:.3f}", out_path.resolve()]
    run(cmd, cwd=work)
    run(["ffmpeg", "-y", "-i", out_path, "-vf", "fps=1/6,scale=270:-1,tile=6x1", "-frames:v", "1",
         out_path.with_name("contact.jpg")], check=False)
    return out_path


def _pick_music(cfg: dict, rng: random.Random):
    d = pathlib.Path(dget(cfg, "render.music_dir", "assets/music"))
    if not d.is_absolute():
        from .util import ROOT
        d = ROOT / d
    files = [p for p in d.glob("*") if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg")] if d.exists() else []
    return rng.choice(files).resolve() if files else None
