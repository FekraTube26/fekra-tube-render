#!/usr/bin/env python3
"""Fekra Tube renderer: runs inside GitHub Actions (ffmpeg + Pillow).
Input: env JOB = JSON manifest from n8n. Output: out/video.mp4, out/chapters.txt, out/job_id.txt
"""
import json, os, shutil, subprocess, sys, time, urllib.request

from PIL import Image, ImageDraw, ImageFont, features

job = json.loads(os.environ["JOB"])
VERTICAL = bool(job.get("vertical"))
W, H = (720, 1280) if VERTICAL else (1280, 720)
FPS = 25
GAP_REC = 0.5      # pause between recitation and narration
GAP_END = 0.7      # pause at the end of each scene
MAX_CLIP = 6.0     # seconds per background clip
WORK, OUT = "work", "out"
os.makedirs(WORK, exist_ok=True)
os.makedirs(OUT, exist_ok=True)


def sh(cmd):
    print("+", " ".join(str(c) for c in cmd)[:400], flush=True)
    subprocess.run(cmd, check=True)


def dl(url, path):
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=180) as r, open(path, "wb") as f:
                shutil.copyfileobj(r, f)
            if os.path.getsize(path) < 1000:
                raise RuntimeError("downloaded file is too small")
            return path
        except Exception as e:  # noqa
            last = e
            time.sleep(3)
    raise RuntimeError(f"Download failed: {url[:120]} -> {last}")


def dur(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path]
    ).decode().strip()
    return float(out)


# ---------------- fonts / text images ----------------
if not features.check("raqm"):
    sys.exit("Pillow has no RAQM support: Arabic text would be rendered disconnected. Install libraqm0 + libfribidi0.")


def find_font():
    if os.environ.get("FONT"):
        return os.environ["FONT"]
    p = subprocess.run(["fc-match", "-f", "%{file}", "Amiri"], capture_output=True, text=True).stdout.strip()
    if "miri" not in p:
        sys.exit("Amiri font not found. The workflow installs fonts-hosny-amiri; check the apt step.")
    return p


FONT = find_font()
AR_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")


def wrap(d, font, text, maxw):
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if cur and d.textlength(t, font=font, direction="rtl", language="ar") > maxw:
            lines.append(cur)
            cur = w
        else:
            cur = t
    if cur:
        lines.append(cur)
    return lines


def make_png(path, paragraphs, size, cy_frac):
    font = ImageFont.truetype(FONT, size, layout_engine=ImageFont.Layout.RAQM)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    maxw = int(W * 0.8)
    lines = []
    for p in paragraphs:
        lines += wrap(d, font, p, maxw) + [""]
    lines = lines[:-1]
    lh = int(size * 1.6)
    total = lh * len(lines)
    top = int(H * cy_frac) - total // 2
    pad = int(size * 0.55)
    widest = max([d.textlength(ln, font=font, direction="rtl", language="ar") for ln in lines if ln] or [0])
    half = int(widest / 2) + pad * 2
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(
        [W // 2 - half, top - pad, W // 2 + half, top + total + pad], radius=24, fill=(0, 0, 0, 105)
    )
    img = Image.alpha_composite(img, layer)
    d = ImageDraw.Draw(img)
    y = top
    for ln in lines:
        if ln:
            d.text((W // 2, y + lh // 2), ln, font=font, fill=(255, 255, 255, 255), anchor="mm",
                   direction="rtl", language="ar", stroke_width=1, stroke_fill=(0, 0, 0, 255))
        y += lh
    img.save(path)
    return path


def ayah_size(n):
    base = 40 if VERTICAL else 64
    if n > 70:
        return int(base * 0.75)
    if n > 40:
        return int(base * 0.88)
    return base


# ---------------- timeline ----------------
def norm_audio(src, dst):
    """Decode to 44.1k stereo wav so durations are exact and mixing is trivial."""
    sh(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-vn", "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", dst])
    if dur(dst) < 0.3:
        sys.exit(f"Audio file is empty or invalid: {src}")
    return dst


def silence(sec, dst):
    sh(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
        "-t", f"{sec:.3f}", "-c:a", "pcm_s16le", dst])
    return dst


scenes = job["scenes"]
t = 0.0
tl = []
audio_parts = []          # strictly in playback order
gap_rec = silence(GAP_REC, f"{WORK}/gap_rec.wav")
gap_end = silence(GAP_END, f"{WORK}/gap_end.wav")
for i, s in enumerate(scenes):
    narr_raw = dl(s["narr_url"], f"{WORK}/{i:02d}_narr_raw")
    narr = norm_audio(narr_raw, f"{WORK}/{i:02d}_narr.wav")
    nd = dur(narr)
    rd = 0.0
    start = t
    rec_start = None
    if s.get("type") == "ayah":
        rec_raw = dl(s["rec_url"], f"{WORK}/{i:02d}_rec_raw")
        rec = norm_audio(rec_raw, f"{WORK}/{i:02d}_rec.wav")
        rd = dur(rec)
        rec_start = t
        audio_parts += [rec, gap_rec]
        t += rd + GAP_REC
    narr_start = t
    audio_parts += [narr, gap_end]
    t += nd + GAP_END
    print(f"scene {s['id']}: start={start:.2f} rec={rd:.2f} narr={nd:.2f} end={t:.2f}", flush=True)
    tl.append(dict(s=s, i=i, start=start, end=t, rec_start=rec_start, rec_dur=rd,
                   narr_start=narr_start, narr_dur=nd))
TOTAL = round(t, 2)
print(f"Total duration: {TOTAL}s ({TOTAL / 60:.2f} min)", flush=True)
with open(f"{WORK}/audio_list.txt", "w") as f:
    for p in audio_parts:
        f.write(f"file '{os.path.abspath(p)}'\n")
sh(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", f"{WORK}/audio_list.txt",
    "-c:a", "pcm_s16le", f"{WORK}/audio_all.wav"])
print(f"Audio file duration: {dur(WORK + '/audio_all.wav'):.2f}s", flush=True)

# ---------------- background ----------------
pieces = []
pc = 0
for sc in tl:
    clips = sc["s"].get("clips") or []
    if not clips:
        sys.exit(f"Scene {sc['s']['id']} has no background clips.")
    files = []
    for k, u in enumerate(clips):
        try:
            files.append(dl(u, f"{WORK}/{sc['i']:02d}_clip{k}.mp4"))
        except Exception as e:  # noqa
            print("skip clip:", e)
    if not files:
        sys.exit(f"No background clip could be downloaded for scene {sc['s']['id']}.")
    need = sc["end"] - sc["start"]
    fdur = [dur(f) for f in files]
    cur, k = 0.0, 0
    while cur < need - 0.05:
        idx = k % len(files)
        rounds = k // len(files)
        avail = fdur[idx]
        seek = min(rounds * 4.0, max(0.0, avail - 2.0))   # on reuse start from a different point
        L = min(MAX_CLIP, avail - seek, need - cur)
        if need - cur - L < 1.0:
            L = min(need - cur, avail - seek)
        if L < 0.5:
            k += 1
            if k > 400:
                sys.exit("could not build the background timeline")
            continue
        src = files[idx]
        p = f"{WORK}/seg{pc:03d}.mp4"
        fade = min(0.5, L / 4)
        vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},format=yuv420p,"
              f"fade=t=in:st=0:d={fade:.2f},fade=t=out:st={L - fade:.2f}:d={fade:.2f}")
        sh(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{seek:.2f}", "-i", src,
            "-t", f"{L:.3f}", "-an", "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", p])
        pieces.append(p)
        pc += 1
        cur += L
        k += 1

with open(f"{WORK}/list.txt", "w") as f:
    for p in pieces:
        f.write(f"file '{os.path.abspath(p)}'\n")
sh(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", f"{WORK}/list.txt", "-c", "copy", f"{WORK}/bg.mp4"])

# ---------------- text overlays ----------------
overlays = []  # (png, start, end)
title = job.get("title", "")
tagline = job.get("tagline", "فكرة تيوب\nمعرفة توسّع الأفق، وتدبّر ينير القلب والعقل.")
for sc in tl:
    s = sc["s"]
    if s.get("type") == "ayah":
        n = str(s["ayah_number"]).translate(AR_DIGITS)
        paras = [s["ayah_text"], "﴿" + n + "﴾"]
        sz = ayah_size(len(s["ayah_text"]))
        big = make_png(f"{WORK}/ay{sc['i']:02d}_a.png", paras, sz, 0.5)
        small = make_png(f"{WORK}/ay{sc['i']:02d}_b.png", paras, int(sz * 0.62), 0.2)
        overlays.append((big, sc["rec_start"], sc["rec_start"] + sc["rec_dur"] + GAP_REC))
        overlays.append((small, sc["narr_start"], sc["end"]))
    elif s.get("type") == "intro" and title:
        p = make_png(f"{WORK}/title.png", [title], int(ayah_size(len(title)) * 0.8), 0.5)
        overlays.append((p, sc["narr_start"], sc["narr_start"] + min(5.0, sc["narr_dur"])))
    elif s.get("type") == "outro":
        p = make_png(f"{WORK}/outro.png", tagline.split("\n"), int(ayah_size(60) * 0.8), 0.5)
        ln = min(8.0, sc["narr_dur"])
        overlays.append((p, sc["narr_start"] + sc["narr_dur"] - ln, TOTAL))

# ---------------- final mix ----------------
inputs = ["-i", f"{WORK}/bg.mp4"]
for p, _, _ in overlays:
    inputs += ["-i", p]
inputs += ["-i", f"{WORK}/audio_all.wav"]
fc = []
prev = "0:v"
for k, (_, a, b) in enumerate(overlays):
    nxt = f"v{k}"
    fc.append(f"[{prev}][{k + 1}:v]overlay=0:0:enable='between(t,{a:.2f},{b:.2f})'[{nxt}]")
    prev = nxt
aidx = 1 + len(overlays)
sh(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", ";".join(fc),
    "-map", f"[{prev}]", "-map", f"{aidx}:a", "-t", f"{TOTAL + 0.5:.2f}",
    "-c:v", "libx264", "-preset", "veryfast", "-crf", "27", "-pix_fmt", "yuv420p", "-r", str(FPS),
    "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", f"{OUT}/video.mp4"])
print("Final video duration:", dur(f"{OUT}/video.mp4"), flush=True)

# ---------------- chapters ----------------
rows = []
for sc in tl:
    s = sc["s"]
    m, sec = int(sc["start"] // 60), int(sc["start"] % 60)
    label = ("الآية " + str(s["ayah_number"])) if s.get("type") == "ayah" else ("المقدمة" if s.get("type") == "intro" else "الخاتمة")
    rows.append(f"{m:02d}:{sec:02d} {label}")
rows[0] = rows[0].replace("00:00", "00:00")
open(f"{OUT}/chapters.txt", "w", encoding="utf-8").write("\n".join(rows) + "\n")
open(f"{OUT}/job_id.txt", "w").write(str(job["job_id"]))
size = os.path.getsize(f"{OUT}/video.mp4") / 1e6
print(f"Done: {TOTAL}s, {size:.1f} MB", flush=True)
