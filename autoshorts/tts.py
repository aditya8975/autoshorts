"""Text-to-speech. Kokoro (ONNX, CPU, free) first; espeak-ng as an emergency fallback."""
from __future__ import annotations

import pathlib
import shutil
import subprocess

import numpy as np
import requests
import soundfile as sf

from .util import ROOT, dget, log

MODEL_DIR = ROOT / "models"
KOKORO_BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
FILES = {"kokoro-v1.0.onnx": f"{KOKORO_BASE}/kokoro-v1.0.onnx", "voices-v1.0.bin": f"{KOKORO_BASE}/voices-v1.0.bin"}
_kokoro = None


def _download(url: str, dest: pathlib.Path) -> None:
    log.info("downloading %s", dest.name)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with requests.get(url, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    tmp.replace(dest)


def _get_kokoro():
    global _kokoro
    if _kokoro is None:
        from kokoro_onnx import Kokoro  # imported lazily: heavy

        MODEL_DIR.mkdir(exist_ok=True)
        for name, url in FILES.items():
            if not (MODEL_DIR / name).exists():
                _download(url, MODEL_DIR / name)
        _kokoro = Kokoro(str(MODEL_DIR / "kokoro-v1.0.onnx"), str(MODEL_DIR / "voices-v1.0.bin"))
    return _kokoro


def _speak_kokoro(text: str, voice: str, speed: float) -> tuple[np.ndarray, int]:
    k = _get_kokoro()
    lang = "en-gb" if voice.startswith("b") else "en-us"
    samples, sr = k.create(text, voice=voice, speed=speed, lang=lang)
    return np.asarray(samples, dtype=np.float32), int(sr)


def _speak_espeak(text: str, speed: float) -> tuple[np.ndarray, int]:
    exe = shutil.which("espeak-ng") or shutil.which("espeak")
    if not exe:
        raise RuntimeError("no TTS engine available (Kokoro failed and espeak-ng is not installed)")
    tmp = ROOT / "out" / "_espeak.wav"
    tmp.parent.mkdir(exist_ok=True)
    subprocess.run([exe, "-v", "en-us", "-s", str(int(165 * speed)), "-w", str(tmp), text], check=True)
    data, sr = sf.read(str(tmp), dtype="float32")
    return (data if data.ndim == 1 else data[:, 0]), int(sr)


def synthesize(cfg: dict, scenes: list[dict], out_wav: pathlib.Path, voice: str, speed: float) -> dict:
    """Render all scenes into one wav. Returns timing info used by captions + video."""
    pad = dget(cfg, "voice.scene_pad_seconds", 0.20)
    tail = dget(cfg, "voice.tail_seconds", 0.7)
    chunks, timings, t = [], [], 0.0
    sr_out = 24000
    for i, sc in enumerate(scenes):
        try:
            audio, sr = _speak_kokoro(sc["narration"], voice, speed)
        except Exception as e:  # noqa: BLE001
            log.warning("kokoro failed (%s); falling back to espeak-ng", e)
            audio, sr = _speak_espeak(sc["narration"], speed)
        sr_out = sr
        dur = len(audio) / sr
        gap = tail if i == len(scenes) - 1 else pad
        chunks += [audio, np.zeros(int(sr * gap), dtype=np.float32)]
        timings.append({"start": t, "speech": dur, "length": dur + gap})
        t += dur + gap
    sf.write(str(out_wav), np.concatenate(chunks), sr_out)
    log.info("voice %s speed %.2f -> %.1fs", voice, speed, t)
    return {"wav": str(out_wav), "scenes": timings, "total": t}
