#!/usr/bin/env python3
"""Render video.html into a vertical MP4 story with a generated beat.

Run wrapped.py first: the video reads out/data.js.

    python3 video.py              # out/wrapped-<year>.mp4 and a cover image
    python3 video.py --preview    # contact sheet of key frames, no video
"""
import argparse
import json
import math
import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np
from scipy.signal import butter, sosfilt

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
FPS = 30
SR = 44100
BPM = 120


def open_page(p):
    from playwright.sync_api import Error

    try:
        browser = p.chromium.launch()
    except Error:
        browser = p.chromium.launch(channel="chrome")
    page = browser.new_page(viewport={"width": 1080, "height": 1920})
    page.goto((HERE / "video.html").as_uri())
    page.evaluate("window.ready")
    return browser, page


def render_video(path, cover):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser, page = open_page(p)
        duration = page.evaluate("window.DURATION")
        timeline = page.evaluate("window.TIMELINE")
        frames = round(duration * FPS)
        ff = subprocess.Popen(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(FPS), "-i", "-",
             "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", str(path)],
            stdin=subprocess.PIPE,
        )
        for i in range(frames):
            page.evaluate(f"seek({i / FPS})")
            ff.stdin.write(page.screenshot(type="png"))
            if i % (FPS * 5) == 0:
                print(f"  frame {i}/{frames}", flush=True)
        ff.stdin.close()
        if ff.wait():
            raise SystemExit("ffmpeg failed")
        page.evaluate(f"seek({duration - 0.05})")
        page.screenshot(path=str(cover))
        browser.close()
    return duration, timeline


def preview(path, times):
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
        browser, page = open_page(p)
        timeline = page.evaluate("window.TIMELINE")
        if not times:
            times = [s["start"] + s["dur"] * 0.85 for s in timeline]
        shots = []
        for t in times:
            page.evaluate(f"seek({t})")
            shot = Path(tmp) / f"{t:07.2f}.png"
            page.screenshot(path=str(shot))
            shots.append(str(shot))
        browser.close()
        subprocess.run(["magick", "montage", *shots, "-tile", "6x", "-geometry", "360x640+8+8",
                        "-background", "#222", str(path)], check=True)


# The beat: four-on-the-floor house loop over I-V-vi-IV in C, with plucked
# chords ducked by the kick, a filtered intro, a whoosh into every cut and a
# crash on the summary card.

def t_axis(seconds):
    return np.arange(int(seconds * SR)) / SR


def add(buf, start, sig, gain=1.0):
    i = int(start * SR)
    if i >= len(buf):
        return
    sig = sig[: len(buf) - i]
    buf[i:i + len(sig)] += gain * sig


def filt(sig, kind, freq, order=2):
    return sosfilt(butter(order, freq, btype=kind, fs=SR, output="sos"), sig)


def kick():
    t = t_axis(0.45)
    freq = 48 + 120 * np.exp(-t * 32)
    body = np.sin(2 * np.pi * np.cumsum(freq) / SR) * np.exp(-t * 7.5)
    click = np.random.default_rng(1).standard_normal(len(t)) * np.exp(-t * 400) * 0.3
    return body + click


def clap():
    t = t_axis(0.3)
    noise = filt(np.random.default_rng(2).standard_normal(len(t)), "bandpass", [900, 2600])
    env = np.exp(-t * 18)
    for offset in (0.0, 0.011, 0.022):
        env = env + (t >= offset) * np.exp(-np.maximum(t - offset, 0) * 160) * 0.8
    return noise * env * 0.6


def hat(length=0.06):
    t = t_axis(length)
    noise = filt(np.random.default_rng(3).standard_normal(len(t)), "highpass", 7500)
    return noise * np.exp(-t * (60 if length < 0.1 else 14))


def saw(freq, t, harmonics, decay=0.0):
    out = np.zeros_like(t)
    for k in range(1, harmonics + 1):
        if freq * k > 12000:
            break
        out += np.sin(2 * np.pi * freq * k * t) / k * np.exp(-t * decay * k)
    return out


def pluck(freqs, length, brightness):
    t = t_axis(length)
    out = np.zeros_like(t)
    for f in freqs:
        for cents in (-7, 7):
            out += saw(f * 2 ** (cents / 1200), t, brightness, decay=4.0)
    return out * np.exp(-t * 5.5) / len(freqs)


def pad(freqs, length):
    t = t_axis(length)
    out = np.zeros_like(t)
    for f in freqs:
        for cents in (-9, 0, 9):
            out += saw(f * 2 ** (cents / 1200), t, 6)
    env = np.minimum(1, t / 0.6) * np.minimum(1, (length - t) / 1.2).clip(0)
    return filt(out, "lowpass", 1800) * env / len(freqs)


def bass(freq, length=0.24):
    t = t_axis(length)
    return (np.sin(2 * np.pi * freq * t) + 0.35 * saw(freq, t, 5)) * np.exp(-t * 7) * np.minimum(1, t / 0.004)


def whoosh(length=0.5):
    t = t_axis(length)
    noise = np.random.default_rng(4).standard_normal(len(t))
    low, high = filt(noise, "bandpass", [300, 1200]), filt(noise, "bandpass", [2500, 8000])
    k = t / length
    return ((1 - k) * low + k * high) * k ** 2.2


def beat(duration, timeline):
    note = {"C2": 65.41, "G2": 98.0, "A2": 110.0, "F2": 87.31,
            "A3": 220.0, "B3": 246.94, "C4": 261.63, "D4": 293.66, "E4": 329.63, "F4": 349.23, "G4": 392.0}
    chords = [("C2", ["C4", "E4", "G4"]), ("G2", ["B3", "D4", "G4"]), ("A2", ["A3", "C4", "E4"]), ("F2", ["A3", "C4", "F4"])]
    beat_len, bar_len = 60 / BPM, 4 * 60 / BPM
    drop = timeline[1]["start"]
    outro = timeline[-1]["start"]

    drums, music = np.zeros(int((duration + 2) * SR)), np.zeros(int((duration + 2) * SR))
    sidechain = np.ones_like(drums)
    k, c, h = kick(), clap(), hat()

    # The bar grid starts before 0 so that the drop lands on a downbeat.
    origin = drop - math.ceil(drop / bar_len) * bar_len
    step = 0
    while origin + step * beat_len / 4 < duration:
        t = origin + step * beat_len / 4
        bar, pos = step // 16, step % 16
        if t < 0:
            step += 1
            continue
        root, triad = chords[bar % 4]
        freqs = [note[n] for n in triad]
        if pos == 0 and t < outro:
            add(music, t, pad(freqs, bar_len), 0.14 if t < drop else 0.12)
        if drop <= t < outro:
            if pos % 4 == 0:
                add(drums, t, k, 0.72)
                i = int(t * SR)
                n = min(int(0.35 * SR), len(sidechain) - i)
                sidechain[i:i + n] = np.minimum(sidechain[i:i + n], 1 - 0.65 * np.exp(-np.arange(n) / SR / 0.09))
            if pos in (4, 12):
                add(drums, t, c, 0.55)
            if pos % 4 == 2:
                add(music, t, bass(note[root]), 0.36)
                add(music, t + beat_len / 4, bass(note[root] * 2, 0.1), 0.14)
        if pos % 4 == 2 and t < outro:
            add(drums, t, h, 0.26 if t >= drop else 0.12)
        if pos in (0, 3, 6, 10, 12) and t < outro:
            add(music, t, pluck(freqs, 0.4, 14 if t >= drop else 4), 0.62 if t >= drop else 0.4)
        step += 1

    for scene in timeline[1:]:
        w = whoosh()
        add(drums, scene["start"] - len(w) / SR, w, 0.18)
    add(drums, outro, k, 0.9)
    add(drums, outro, filt(np.random.default_rng(5).standard_normal(int(2.5 * SR)), "highpass", 4000) * np.exp(-t_axis(2.5) * 2.2), 0.22)
    root, triad = chords[int((outro - origin) // bar_len) % 4]
    add(music, outro, pad([note[n] for n in triad] + [note[root] * 2], duration - outro + 0.5), 0.22)

    mix = (drums + music * sidechain)[: int(duration * SR)]
    fade = int(1.5 * SR)
    mix[-fade:] *= np.linspace(1, 0, fade) ** 1.5
    mix = np.tanh(1.3 * mix / np.max(np.abs(mix)))
    mix *= 0.89 / np.max(np.abs(mix))
    return mix


def write_wav(path, mix):
    pcm = (mix * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--preview", action="store_true", help="write out/preview.png and stop")
    ap.add_argument("--at", type=float, nargs="*", default=[], help="preview these seconds instead of one frame per scene")
    ap.add_argument("--silent", action="store_true", help="skip the generated beat")
    ap.add_argument("--remix", action="store_true", help="keep the rendered picture, regenerate only the beat")
    args = ap.parse_args()

    year = json.loads((OUT / "data.json").read_text())["year"]
    if args.preview:
        preview(OUT / "preview.png", args.at)
        print("wrote", OUT / "preview.png")
        return

    final = OUT / f"wrapped-{year}.mp4"
    cover = OUT / f"wrapped-{year}-cover.png"
    with tempfile.TemporaryDirectory() as tmp:
        picture = Path(tmp) / "picture.mp4"
        if args.remix:
            from playwright.sync_api import sync_playwright

            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(final), "-map", "0:v", "-c", "copy",
                            str(picture)], check=True)
            with sync_playwright() as p:
                browser, page = open_page(p)
                duration, timeline = page.evaluate("window.DURATION"), page.evaluate("window.TIMELINE")
                browser.close()
        else:
            duration, timeline = render_video(picture, cover)
        if args.silent:
            picture.replace(final)
        else:
            audio = Path(tmp) / "beat.wav"
            write_wav(audio, beat(duration, timeline))
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(picture), "-i", str(audio),
                            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart",
                            str(final)], check=True)
    print("wrote", final, "and", cover)


if __name__ == "__main__":
    main()
