"""Karaoke-style captions as an ASS file (burned in with ffmpeg/libass).

Timing is estimated per word inside each scene from the real audio length of that scene,
which is accurate enough for 3-word chunks without needing a forced-alignment model.
"""
from __future__ import annotations

import re

from .util import dget

HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},&H0000E5FF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,2,2,90,90,{marginv},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _ts(sec: float) -> str:
    cs = int(round(sec * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def _weight(w: str) -> float:
    base = max(2, len(re.sub(r"\W", "", w)))
    if w.endswith((",", ";", ":")):
        base += 3
    if w.endswith((".", "?", "!")):
        base += 6
    return base


def words_with_times(scenes: list[dict], timings: list[dict]) -> list[tuple[str, float, float]]:
    out = []
    for sc, tm in zip(scenes, timings):
        words = sc["narration"].split()
        if not words:
            continue
        weights = [_weight(w) for w in words]
        total = sum(weights)
        t = tm["start"]
        for w, wt in zip(words, weights):
            d = tm["speech"] * wt / total
            out.append((w, t, t + d))
            t += d
    return out


def build_ass(cfg: dict, scenes: list[dict], timings: list[dict], path) -> str:
    font = dget(cfg, "video.caption_font", "DejaVu Sans")
    size = dget(cfg, "video.caption_size", 84)
    marginv = dget(cfg, "video.caption_margin_v", 520)  # keeps captions clear of Reels/Shorts UI
    upper = dget(cfg, "video.caption_uppercase", True)
    words = words_with_times(scenes, timings)

    groups, cur = [], []
    for w in words:
        # flush first if adding this word would make the chunk too wide for the screen
        if cur and len(" ".join(x[0] for x in cur + [w])) > 15:
            groups.append(cur)
            cur = []
        cur.append(w)
        if len(cur) >= 3 or w[0].endswith((".", "?", "!", ",")):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)

    lines = []
    for gi, g in enumerate(groups):
        start, end = g[0][1], g[-1][2]
        if gi + 1 < len(groups):
            end = min(max(end, start + 0.25), groups[gi + 1][0][1])
        parts = []
        for w, a, b in g:
            clean = re.sub(r"[{}\\]", "", w)
            clean = clean.upper() if upper else clean
            parts.append(f"{{\\kf{max(1, int(round((b - a) * 100)))}}}{clean}")
        lines.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Cap,,0,0,0,,{' '.join(parts)}")
    ass = HEADER.format(font=font, size=size, marginv=marginv) + "\n".join(lines) + "\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write(ass)
    return str(path)
