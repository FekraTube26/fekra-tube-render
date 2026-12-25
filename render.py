#!/usr/bin/env python3
"""Fekra Tube renderer: runs inside GitHub Actions (ffmpeg + Pillow).
Input: env JOB = JSON manifest from n8n. Output: out/video.mp4, out/chapters.txt, out/job_id.txt
"""
import json, os, shutil, subprocess, sys, time, urllib.request, re, unicodedata, textwrap

from PIL import Image, ImageDraw, ImageFont, features

job = json.loads(os.environ["JOB"])
VERTICAL = bool(job.get("vertical"))
W, H = (720, 1280) if VERTICAL else (1280, 720)
FPS = 25
GAP_REC = 0.5      # pause between recitation and narration
GAP_END = 0.7      # pause at the end of each scene
MAX_CLIP = 10.0    # seconds per background clip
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


def clip_aspect(path):
    """Display aspect (width/height) of a video, taking rotation metadata into account."""
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height:stream_side_data=rotation:stream_tags=rotate", "-of", "json", path]).decode()
        st = json.loads(out)["streams"][0]
        w, h = int(st["width"]), int(st["height"])
        rot = 0
        for sd in st.get("side_data_list", []) or []:
            if "rotation" in sd:
                rot = int(float(sd["rotation"]))
        rot = int(float((st.get("tags") or {}).get("rotate", rot)))
        if abs(rot) % 180 == 90:
            w, h = h, w
        return w / h if h else None
    except Exception as e:  # noqa
        print("could not probe clip:", e)
        return None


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
    from PIL import ImageFilter
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    y = top
    for ln in lines:
        if ln:
            sd.text((W // 2 + 2, y + lh // 2 + 3), ln, font=font, fill=(0, 0, 0, 230), anchor="mm",
                    direction="rtl", language="ar", stroke_width=3, stroke_fill=(0, 0, 0, 230))
        y += lh
    shadow = shadow.filter(ImageFilter.GaussianBlur(max(3, size // 9)))
    img = Image.alpha_composite(img, shadow)
    d = ImageDraw.Draw(img)
    y = top
    for ln in lines:
        if ln:
            d.text((W // 2, y + lh // 2), ln, font=font, fill=(255, 255, 255, 255), anchor="mm",
                   direction="rtl", language="ar", stroke_width=2, stroke_fill=(0, 0, 0, 255))
        y += lh
    img.save(path)
    return path


def make_watermark(path, corner=0):
    """Channel mark in one corner (0=top-left, 1=top-right, 2=bottom-right, 3=bottom-left).
    Uses logo.png from the repo root if present, otherwise the channel name as text."""
    from PIL import ImageFilter
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    m = int(H * 0.04)
    right = corner in (1, 2)
    bottom = corner in (2, 3)
    if os.path.exists("logo.png"):
        lg = Image.open("logo.png").convert("RGBA")
        h = int(H * 0.14)
        lg = lg.resize((max(1, int(lg.width * h / lg.height)), h))
        lg.putalpha(lg.getchannel("A").point(lambda v: int(v * 0.85)))
        x = W - m - lg.width if right else m
        y = H - m - lg.height if bottom else m
        blk = Image.new('RGBA', lg.size, (0, 0, 0, 255))
        blk.putalpha(lg.getchannel('A').point(lambda v: int(v * 0.7)))
        shd = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        shd.alpha_composite(blk, (x + 3, y + 4))
        img = Image.alpha_composite(img, shd.filter(ImageFilter.GaussianBlur(5)))
        img.alpha_composite(lg, (x, y))
    else:
        size = int(H * 0.05)
        font = ImageFont.truetype(FONT, size, layout_engine=ImageFont.Layout.RAQM)
        x = W - m if right else m
        y = H - m if bottom else m
        anchor = ("r" if right else "l") + ("d" if bottom else "a")
        sh_ = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(sh_).text((x + 2, y + 3), "فكرة تيوب", font=font, fill=(0, 0, 0, 200), anchor=anchor, direction="rtl", language="ar")
        img = Image.alpha_composite(img, sh_.filter(ImageFilter.GaussianBlur(3)))
        ImageDraw.Draw(img).text((x, y), "فكرة تيوب", font=font, fill=(255, 255, 255, 190), anchor=anchor, direction="rtl", language="ar")
    img.save(path)
    return path


def make_subscribe(path):
    """End card: red Subscribe button + bell, bottom centre."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    size = int(H * 0.055)
    font = ImageFont.truetype(FONT, size, layout_engine=ImageFont.Layout.RAQM)
    bw, bh = int(W * (0.34 if not VERTICAL else 0.5)), int(H * 0.095)
    cx, cy = W // 2, int(H * 0.84)
    gap = int(bh * 0.35)
    total_w = bw + gap + bh
    x0 = cx - total_w // 2
    d.rounded_rectangle((x0, cy - bh // 2, x0 + bw, cy + bh // 2), radius=bh // 2, fill=(204, 0, 0, 255))
    d.text((x0 + bw // 2, cy), "اشترك", font=font, fill=(255, 255, 255, 255), anchor="mm", direction="rtl", language="ar")
    bx = x0 + bw + gap + bh // 2
    d.ellipse((bx - bh // 2, cy - bh // 2, bx + bh // 2, cy + bh // 2), fill=(255, 255, 255, 255))
    r = int(bh * 0.24)
    d.pieslice((bx - r, cy - r - int(r * 0.5), bx + r, cy + r - int(r * 0.5)), 180, 360, fill=(40, 40, 40, 255))
    d.rectangle((bx - r, cy - int(r * 0.5), bx + r, cy + int(r * 0.45)), fill=(40, 40, 40, 255))
    d.rectangle((bx - int(r * 1.35), cy + int(r * 0.45), bx + int(r * 1.35), cy + int(r * 0.7)), fill=(40, 40, 40, 255))
    d.ellipse((bx - int(r * 0.3), cy + int(r * 0.7), bx + int(r * 0.3), cy + int(r * 1.15)), fill=(40, 40, 40, 255))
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
    imgs = sc['s'].get('images') or []
    if imgs:
        Q = chr(39)
        need_i = sc['end'] - sc['start']
        n_i = len(imgs)
        per_i = need_i / n_i
        for k_i, u_i in enumerate(imgs):
            ip = dl(u_i, WORK + '/' + str(sc['i']).zfill(2) + '_img' + str(k_i) + '.jpg')
            L = per_i if k_i < n_i - 1 else need_i - per_i * (n_i - 1)
            frames = max(2, int(L * FPS) + 1)
            fade = min(0.6, L / 4)
            step = str(round(0.18 / frames, 6))
            if k_i % 2 == 0:
                zexpr = 'min(zoom+' + step + ',1.18)'
            else:
                zexpr = 'if(eq(on,1),1.18,max(zoom-' + step + ',1.0))'
            vf = 'scale=' + str(W * 2) + ':' + str(H * 2) + ':force_original_aspect_ratio=increase,crop=' + str(W * 2) + ':' + str(H * 2) + ',zoompan=z=' + Q + zexpr + Q + ':x=' + Q + 'iw/2-(iw/zoom/2)' + Q + ':y=' + Q + 'ih/2-(ih/zoom/2)' + Q + ':d=' + str(frames) + ':s=' + str(W) + 'x' + str(H) + ':fps=' + str(FPS) + ',format=yuv420p,fade=t=in:st=0:d=' + str(round(fade, 2)) + ',fade=t=out:st=' + str(round(L - fade, 2)) + ':d=' + str(round(fade, 2))
            p = WORK + '/seg' + str(pc).zfill(3) + '.mp4'
            sh(['ffmpeg', '-y', '-loglevel', 'error', '-i', ip, '-t', str(round(L, 3)), '-an', '-vf', vf, '-r', str(FPS), '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', p])
            pieces.append(p)
            pc += 1
        continue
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
    # keep only clips whose shape fits the screen (a tall clip shows as a thin strip in the middle)
    target = W / H
    fit = [f for f in files if (clip_aspect(f) or target) / target >= 0.75]
    for f in files:
        if f not in fit:
            print(f"skip clip (wrong shape for the screen): {f}", flush=True)
    fill_mode = not fit            # nothing fits: use the clips but zoom them to fill the whole screen
    need_total = sc['end'] - sc['start']
    if fit:
        if len(fit) * MAX_CLIP >= need_total - 0.5:
            files = fit
        else:
            files = fit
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
        if L < 0.5 and need - cur <= 0.6:
            seek = 0.0                      # tiny remainder: take it from the start of the clip
            L = min(need - cur, avail)
        elif L < 0.5:
            k += 1
            if k > 400:
                sys.exit("could not build the background timeline")
            continue
        src = files[idx]
        p = f"{WORK}/seg{pc:03d}.mp4"
        fade = min(0.5, L / 4)
        if fill_mode:
            vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},format=yuv420p,"
                  f"fade=t=in:st=0:d={fade:.2f},fade=t=out:st={L - fade:.2f}:d={fade:.2f}")
        else:
            vf = (f"split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=25:5[bg];"
                  f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
                  f"[bg][fg]overlay=(W-w)/2:(H-h)/2,fps={FPS},format=yuv420p,"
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
        paras = [s["ayah_text"] + "  ﴿" + n + "﴾"]
        sz = ayah_size(len(s["ayah_text"]))
        big = make_png(f"{WORK}/ay{sc['i']:02d}_a.png", paras, sz, 0.5)
        overlays.append((big, sc["rec_start"], sc["rec_start"] + sc["rec_dur"] + GAP_REC))
        _orig = s.get('narr_text') or ''
        _pairs = [(ch, i) for i, ch in enumerate(_orig) if not unicodedata.combining(ch) and ch != chr(1600)]
        _plain = ''.join(c for c, _ in _pairs)
        _m = re.search('وقف[ةه] +(?:لل|ل)?تأمل', _plain)
        if _m and _plain:
            _after = _orig[_pairs[_m.end() - 1][1] + 1:].lstrip(' :،')
            if len(_after) > 8:
                _t0 = sc['narr_start'] + sc['narr_dur'] * (_m.end() / len(_plain)) - 0.2
                _lines = textwrap.wrap(_after, 46)
                tp = make_png(WORK + '/ta' + str(sc['i']) + '.png', _lines, 36 if len(_lines) <= 3 else 30, 0.72)
                overlays.append((tp, max(sc['narr_start'], _t0), sc['narr_start'] + sc['narr_dur']))
    elif s.get("type") == "intro" and title:
        p = make_png(f"{WORK}/title.png", [title], int(ayah_size(len(title)) * 0.8), 0.5)
        overlays.append((p, sc["narr_start"], sc["narr_start"] + min(5.0, sc["narr_dur"])))
    elif s.get("type") == "outro":
        p = make_png(f"{WORK}/outro.png", tagline.split("\n"), int(ayah_size(60) * 0.8), 0.5)
        ln = min(8.0, sc["narr_dur"])
        overlays.append((p, sc["narr_start"] + sc["narr_dur"] - ln, TOTAL))

# the channel mark moves to a new corner every 25 seconds and stays until the end
_t, _k = 0.0, 0
while _t < TOTAL:
    overlays.append((make_watermark(WORK + '/watermark' + str(_k) + '.png', (1, 0, 2, 3)[_k % 4]), _t, min(TOTAL, _t + 30.0)))
    _t += 30.0
    _k += 1
overlays.append((make_subscribe(f"{WORK}/subscribe.png"), max(0.0, TOTAL - 7.0), TOTAL))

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
vd = subprocess.run(["ffmpeg", "-hide_banner", "-i", f"{OUT}/video.mp4", "-vn", "-af", "volumedetect", "-f", "null", "-"],
                    capture_output=True, text=True).stderr
print("\n".join(l for l in vd.splitlines() if "volume" in l), flush=True)
if "mean_volume" not in vd or "mean_volume: -inf" in vd:
    sys.exit("The final video has no audible sound.")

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
