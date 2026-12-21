"""Render a recorded timeline as a video with sound (Pillow frames + ffmpeg).

Each service gets a lane that scrolls its notes past a playhead:
green notes are in tune, amber notes are flat (the service is slow),
red notes are off-key (the service is failing). Underneath sits a
typical error-rate alert, so you can see the music react before the
dashboard does.
"""

from __future__ import annotations

import functools
import math
import os
import subprocess
import tempfile
from bisect import bisect_left, bisect_right

from PIL import Image, ImageDraw, ImageFont

from .engine import Note
from .score import compose, load_timeline, signals_at
from .synth import render, write_wav

BG = (13, 17, 23)
CARD = (22, 27, 34)
LINE = (48, 54, 61)
TEXT = (230, 237, 243)
MUTED = (139, 148, 158)
GREEN = (63, 185, 80)
AMBER = (210, 153, 34)
RED = (248, 81, 73)
BLUE = (88, 166, 255)

INST_LABEL = {
    "drums": "drums",
    "bass": "bass",
    "pluck": "keys",
    "pad": "strings pad",
    "bells": "bells",
}

FONT_DIRS = ["/usr/share/fonts/opentype/inter", "/usr/share/fonts/truetype/dejavu", "/Library/Fonts",
             "C:/Windows/Fonts"]


@functools.lru_cache(maxsize=64)
def _font(size: int, bold: bool = False):
    names = (["Inter-Bold.otf", "DejaVuSans-Bold.ttf", "arialbd.ttf"] if bold
             else ["Inter-Regular.otf", "DejaVuSans.ttf", "arial.ttf"])
    for d in FONT_DIRS:
        for n in names:
            p = os.path.join(d, n)
            if os.path.exists(p):
                return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def _alert_series(frames, voice: str, threshold: float = 0.05, for_s: float = 5.0):
    """(t, error_rate, firing) like a Prometheus alert with `for: 5s`."""
    out = []
    above_since = None
    for f in frames:
        err = f.voices.get(voice).errors if voice in f.voices else 0.0
        if err > threshold:
            above_since = f.t if above_since is None else above_since
        else:
            above_since = None
        out.append((f.t, err, above_since is not None and f.t - above_since >= for_s))
    return out


def _status(sig, st, has_rps: bool = True) -> tuple[str, tuple]:
    if sig.up < 1:
        return "DOWN", RED
    if has_rps and st.get("busy", 1) < 0.35 and st["err"] <= 0.05:
        return "no traffic", MUTED
    if st["err"] > 0.05:
        return "off-key", RED
    if st["slow"] > 0.3:
        return "flat", AMBER
    return "in tune", GREEN


def _fmt_stats(name: str, sig, has_rps: bool) -> str:
    if sig.up < 1:
        return "not answering"
    if not has_rps:
        return f"query {sig.latency_ms:,.1f} ms"
    return f"{sig.rps:4.0f} req/s   {sig.latency_ms:,.0f} ms   {sig.errors * 100:3.0f}% errors"


def _note_color(n: Note):
    if n.inst in ("drone", "glitch") or n.off_key:
        return RED
    if n.cents < -35:
        return AMBER
    return GREEN


def render_timeline(timeline: str, out: str, fps: int = 30, size: int = 1080, title: str = "Production Orchestra",
                    seed: int = 7, outro: str | None = None, outro_sub: str | None = None) -> None:
    meta, frames = load_timeline(timeline)
    instruments: dict[str, str] = meta["instruments"]
    t0 = frames[0].t
    frames = [type(f)(t=f.t - t0, voices=f.voices, label=f.label) for f in frames]
    duration = frames[-1].t
    notes, moods = compose(frames, instruments, seed=seed)
    audio = render(notes, duration)

    if out.endswith(".wav"):
        write_wav(out, audio)
        return

    tmp = tempfile.mkdtemp(prefix="orchestra-")
    wav = os.path.join(tmp, "audio.wav")
    write_wav(wav, audio)

    has_rps = {name: any(f.voices.get(name) and f.voices[name].rps > 0 for f in frames) for name in instruments}
    by_voice: dict[str, list[Note]] = {name: [] for name in instruments}
    for n in notes:
        by_voice.setdefault(n.voice, []).append(n)
    starts = {k: [n.t for n in v] for k, v in by_voice.items()}
    mood_t = [m[0] for m in moods]
    alert_voice = next((n for n, i in instruments.items() if has_rps[n]), next(iter(instruments)))
    alert = _alert_series(frames, alert_voice)
    alert_t = [a[0] for a in alert]

    W = H = size
    s = size / 1080.0
    f_title = _font(int(46 * s), True)
    f_cap = _font(int(34 * s), True)
    f_name = _font(int(30 * s), True)
    f_small = _font(int(22 * s))
    f_tiny = _font(int(19 * s))
    f_pill = _font(int(20 * s), True)
    f_out = _font(int(56 * s), True)
    f_out2 = _font(int(30 * s))

    margin = int(40 * s)
    lane_top = int(250 * s)
    lane_h = int(134 * s)
    gap = int(12 * s)
    names = list(instruments)
    roll_x0 = int(420 * s)
    roll_x1 = W - margin - int(16 * s)
    window_past, window_future = 4.0, 1.0
    play_x = roll_x0 + (roll_x1 - roll_x0) * window_past / (window_past + window_future)
    dash_top = lane_top + len(names) * (lane_h + gap) + int(6 * s)

    ff = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
         "-r", str(fps), "-i", "-", "-i", wav, "-c:v", "libx264", "-preset", "medium", "-crf", "20",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", out],
        stdin=subprocess.PIPE)

    n_frames = int(duration * fps)
    for i in range(n_frames):
        t = i / fps
        img = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(img)
        sig = signals_at(frames, t)
        mi = max(0, min(len(moods) - 1, bisect_right(mood_t, t) - 1))
        stress = moods[mi][1].stress
        tempo = moods[mi][1].tempo
        label = frames[max(0, bisect_right([f.t for f in frames], t) - 1)].label

        # header
        d.text((margin, int(36 * s)), title, font=f_title, fill=TEXT)
        d.text((margin, int(96 * s)), "Every service plays an instrument from its live metrics.   Sound on.",
               font=f_small, fill=MUTED)
        worst = max((max(v["err"], v["down"]) for v in stress.values()), default=0)
        cap_col = RED if worst > 0.05 else AMBER if any(v["slow"] > 0.3 for v in stress.values()) else GREEN
        d.rounded_rectangle((margin, int(146 * s), W - margin, int(222 * s)), radius=int(14 * s), fill=CARD,
                            outline=cap_col, width=max(2, int(3 * s)))
        cap_font = f_cap
        for size_pt in (34, 31, 28, 25, 22):
            cap_font = _font(int(size_pt * s), True)
            if d.textlength(label or " ", font=cap_font) <= W - 2 * margin - int(44 * s):
                break
        d.text((margin + int(22 * s), int(184 * s)), label or " ", font=cap_font, fill=cap_col, anchor="lm")

        # lanes
        for li, name in enumerate(names):
            y0 = lane_top + li * (lane_h + gap)
            y1 = y0 + lane_h
            sg = sig.get(name)
            st = stress.get(name, {"err": 0, "slow": 0, "down": 0})
            status, col = _status(sg, st, has_rps[name])
            recent = by_voice.get(name, [])
            k0 = bisect_left(starts[name], t - 0.12)
            k1 = bisect_right(starts[name], t)
            hit = any(recent[k].t <= t for k in range(k0, k1))
            d.rounded_rectangle((margin, y0, W - margin, y1), radius=int(16 * s), fill=CARD,
                                outline=col if hit else LINE, width=max(2, int(3 * s)) if hit else 1)
            d.text((margin + int(22 * s), y0 + int(14 * s)), name, font=f_name, fill=TEXT)
            d.text((margin + int(22 * s), y0 + int(52 * s)), INST_LABEL.get(instruments[name], instruments[name]),
                   font=f_small, fill=MUTED)
            d.text((margin + int(22 * s), y0 + int(92 * s)), _fmt_stats(name, sg, has_rps[name]), font=f_tiny,
                   fill=TEXT if sg.up >= 1 else RED)
            # status pill
            pw = d.textlength(status, font=f_pill) + int(28 * s)
            px1 = roll_x0 - int(24 * s)
            d.rounded_rectangle((px1 - pw, y0 + int(16 * s), px1, y0 + int(50 * s)), radius=int(17 * s), fill=col)
            d.text((px1 - pw + int(14 * s), y0 + int(21 * s)), status, font=f_pill, fill=BG)

            # piano roll
            ry0, ry1 = y0 + int(14 * s), y1 - int(14 * s)
            d.line((play_x, ry0, play_x, ry1), fill=LINE, width=max(1, int(2 * s)))
            lo = bisect_left(starts[name], t - window_past - 2.5)
            hi = bisect_right(starts[name], t + window_future)
            for n in recent[lo:hi]:
                x_a = play_x + (n.t - t) / (window_past + window_future) * (roll_x1 - roll_x0)
                length = min(n.dur, 2.4) if n.inst in ("pad", "drone") else min(n.dur, 0.5)
                x_b = x_a + max(6 * s, length / (window_past + window_future) * (roll_x1 - roll_x0))
                if x_b < roll_x0 or x_a > roll_x1:
                    continue
                x_a, x_b = max(roll_x0, x_a), min(roll_x1, x_b)
                c = _note_color(n)
                playing = n.t <= t <= n.t + max(0.12, length)
                if not playing and n.t > t:
                    c = tuple(int(v * 0.45) for v in c)
                elif not playing:
                    c = tuple(int(v * 0.7) for v in c)
                if n.inst == "drums" or n.inst == "glitch":
                    row = {"kick": 0.8, "snare": 0.5, "hat": 0.2}.get(n.drum, 0.35)
                    yy = ry0 + (ry1 - ry0) * row
                    r = (7 if n.drum == "kick" else 5 if n.drum == "snare" else 3) * s * (1.6 if playing else 1)
                    if n.inst == "glitch":
                        d.line((x_a - r, yy - r, x_a + r, yy + r), fill=c, width=max(2, int(3 * s)))
                        d.line((x_a - r, yy + r, x_a + r, yy - r), fill=c, width=max(2, int(3 * s)))
                    else:
                        d.ellipse((x_a - r, yy - r, x_a + r, yy + r), fill=c)
                    continue
                if n.inst == "drone":
                    d.rounded_rectangle((x_a, ry0 + 6 * s, x_b, ry1 - 6 * s), radius=int(8 * s),
                                        fill=tuple(int(v * 0.35) for v in RED), outline=c, width=2)
                    continue
                midi = 69 + 12 * math.log2(max(20.0, n.freq * 2 ** (n.cents / 1200)) / 440)
                pos = (midi - 28) / (96 - 28)
                yy = ry1 - (ry1 - ry0) * max(0.02, min(0.98, pos))
                hh = 5 * s if n.inst != "pad" else 4 * s
                d.rounded_rectangle((x_a, yy - hh, x_b, yy + hh), radius=int(hh), fill=c)

        # dashboard
        d.rounded_rectangle((margin, dash_top, W - margin, H - margin), radius=int(16 * s), fill=CARD, outline=LINE)
        d.text((margin + int(22 * s), dash_top + int(16 * s)), "Your dashboard", font=f_name, fill=TEXT)
        d.text((margin + int(22 * s), dash_top + int(56 * s)), f"{alert_voice} error rate, alert above 5% for 5s",
               font=f_tiny, fill=MUTED)
        ai = max(0, bisect_right(alert_t, t) - 1)
        firing = alert[ai][2]
        pill = "ALERT FIRING" if firing else "ALL GREEN"
        pc = RED if firing else GREEN
        pw = d.textlength(pill, font=f_pill) + int(30 * s)
        d.rounded_rectangle((W - margin - int(22 * s) - pw, dash_top + int(18 * s), W - margin - int(22 * s),
                             dash_top + int(54 * s)), radius=int(18 * s), fill=pc)
        d.text((W - margin - int(22 * s) - pw + int(15 * s), dash_top + int(24 * s)), pill, font=f_pill, fill=BG)
        gx0, gx1 = margin + int(22 * s), W - margin - int(22 * s)
        gy0, gy1 = dash_top + int(92 * s), H - margin - int(18 * s)
        if gy1 - gy0 > 20:
            span = 30.0
            thr_y = gy1 - (gy1 - gy0) * 0.05
            d.line((gx0, thr_y, gx1, thr_y), fill=(110, 60, 60), width=1)
            pts = []
            for t_a, err, _ in alert[max(0, bisect_left(alert_t, t - span)): ai + 1]:
                x = gx1 - (t - t_a) / span * (gx1 - gx0)
                pts.append((x, gy1 - (gy1 - gy0) * min(1.0, err)))
            if len(pts) > 1:
                d.line(pts, fill=pc, width=max(2, int(3 * s)))
        d.text((W - margin - int(200 * s), int(100 * s)), f"{tempo:4.0f} bpm", font=f_small, fill=MUTED)

        # outro
        if outro and t > duration - 4.5:
            a = min(1.0, (t - (duration - 4.5)) / 0.8)
            overlay = Image.new("RGB", (W, H), BG)
            img = Image.blend(img, overlay, 0.9 * a)
            d = ImageDraw.Draw(img)
            fill = tuple(int(v * a + BG[k] * (1 - a)) for k, v in enumerate(TEXT))
            lines = outro.split("\n")
            y = H / 2 - len(lines) * 40 * s
            for line in lines:
                d.text(((W - d.textlength(line, font=f_out)) / 2, y), line, font=f_out, fill=fill)
                y += 72 * s
            if outro_sub:
                sub_fill = tuple(int(v * a + BG[k] * (1 - a)) for k, v in enumerate(BLUE))
                d.text(((W - d.textlength(outro_sub, font=f_out2)) / 2, y + 30 * s), outro_sub, font=f_out2,
                       fill=sub_fill)

        ff.stdin.write(img.tobytes())
    ff.stdin.close()
    if ff.wait() != 0:
        raise RuntimeError("ffmpeg failed")
