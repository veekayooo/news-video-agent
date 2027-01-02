"""Dark, cinematic documentary renderer: maps, moving photos, number cards, titles."""
import json, math, subprocess
import numpy as np, soundfile as sf
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
from kokoro_onnx import Kokoro

W, H, FPS = 1080, 1920, 24
BG, LAND, LINE, AMBER, RED, WHITE = (7,10,18), (24,30,44), (70,82,105), (255,184,28), (230,57,70), (242,240,234)
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

def F(size): return ImageFont.truetype(FONT, size)
def ease(p): p = min(max(p, 0), 1); return p * p * (3 - 2 * p)

def data(name): 
    with open(f"assets/{name}") as f: return json.load(f)["features"]

COUNTRIES, PLACES = [], {}

def load_maps():
    if COUNTRIES: return
    for f in data("countries.json"):
        g = f["geometry"]
        polys = [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]
        COUNTRIES.append((f["properties"]["ADMIN"], [p[0] for p in polys]))
    for f in sorted(data("places.json"), key=lambda f: ((f["properties"].get("adm0name") == "Nigeria"), f["properties"].get("pop_max", 0))):
        PLACES[f["properties"]["name"].lower()] = tuple(f["geometry"]["coordinates"][:2])

def locate(name):
    """Coordinates come only from Natural Earth data, never from the AI."""
    load_maps()
    for country, rings in COUNTRIES:
        if country.lower() == name.lower():
            ring = max(rings, key=len)
            return (tuple(np.mean(ring, axis=0)), country)
    p = PLACES.get(name.lower())
    return (p, None) if p else None

def fit_text(d, y, text, size, fill, box=None):
    while size > 30 and F(size).getlength(text) > W - 120: size -= 4
    w = F(size).getlength(text)
    if box: d.rectangle((W/2-w/2-20, y-size*.65, W/2+w/2+20, y+size*.65), fill=box)
    d.text((W/2, y), text, font=F(size), fill=fill, anchor="mm")

def wrap(text, size, width=W-140):
    lines = [""]
    for word in text.split():
        trial = (lines[-1] + " " + word).strip()
        if F(size).getlength(trial) <= width or not lines[-1]: lines[-1] = trial
        else: lines.append(word)
    return lines[:4]

def title(d, text, highlight, y, u):
    for i, line in enumerate(wrap(text.upper(), 104)):
        a = ease((u - i * .18) * 2.5)
        if a > 0:
            hit = any(w in line.split() for w in highlight.upper().split())
            fit_text(d, y + i*140 + (1-a)*70, line, 104, AMBER if hit else WHITE)

def grade(path):
    """Darken and desaturate a photo for a consistent film look."""
    im = ImageOps.fit(Image.open(path).convert("RGB"), (W, H), Image.Resampling.LANCZOS)
    return ImageEnhance.Brightness(ImageEnhance.Color(im).enhance(.6)).enhance(.65)

def photo_frame(sc, u, dur):
    k = 1 + .14 * u / dur
    cw, ch = W / k, H / k
    x = (W - cw) * (u / dur if sc["index"] % 2 else 1 - u / dur)
    im = sc["image"].resize((W, H), Image.Resampling.BILINEAR, box=(x, (H-ch)/2, x+cw, (H-ch)/2+ch))
    d = ImageDraw.Draw(im)
    d.rectangle((70, 1250, 70 + 200*ease(u), 1262), fill=AMBER)
    for i, line in enumerate(wrap(sc["headline"].upper(), 72)[:3]):
        d.text((70, 1300 + i*90), line, font=F(72), fill=WHITE, stroke_width=4, stroke_fill="black")
    if sc["ai"]: d.text((W-40, 60), "AI ILLUSTRATION", font=F(32), fill=WHITE, anchor="ra", stroke_width=3, stroke_fill="black")
    return im

def map_frame(sc, u, dur):
    pts = [p for _, (p, _) in sc["places"]]
    named = {c for _, (_, c) in sc["places"] if c}
    cx, cy = np.mean(pts, axis=0)
    spread = max(max(abs(p[0]-cx), abs(p[1]-cy)) for p in pts)
    target = min(100, 380 / max(spread, 3.8)) if not named else min(60, 380 / max(spread, 6))
    g = ease(u / (dur * .55))
    z = target * (.28 + .72 * g) * (1 + .06 * u / dur)
    im = Image.new("RGB", (W, H), BG); d = ImageDraw.Draw(im)
    P = lambda c: (W/2 + (c[0]-cx)*z, 900 - (c[1]-cy)*z)
    for name, rings in COUNTRIES:
        for ring in rings:
            d.polygon([P(c) for c in ring], fill=(92, 64, 18) if name in named else LAND, outline=AMBER if name in named else LINE)
    screen = [P(p) for p in pts]
    for a, b in zip(screen, screen[1:]):
        q = ease((u - dur*.35) / (dur*.4))
        if q > 0: d.line((a, (a[0]+(b[0]-a[0])*q, a[1]+(b[1]-a[1])*q)), fill=RED, width=10)
    for i, ((name, _), (x, y)) in enumerate(zip(sc["places"], screen)):
        if u > .4 + i*.5:
            r = 24 + 10 * math.sin(u*5)**2
            d.ellipse((x-r, y-r, x+r, y+r), outline=RED, width=5)
            d.ellipse((x-11, y-11, x+11, y+11), fill=AMBER)
            d.text((x, y-70), name.upper(), font=F(50), fill=WHITE, anchor="mm", stroke_width=6, stroke_fill="black")
    fit_text(d, 260, sc["headline"].upper(), 70, WHITE)
    return im

def card_frame(sc, u, dur):
    if "image" in sc:
        im = backdrop(sc, u); d = ImageDraw.Draw(im)
    else:
        im = Image.new("RGB", (W, H), BG); d = ImageDraw.Draw(im)
        for x in range(-int(u*30) % 120, W, 120): d.line((x, 0, x, H), fill=(18, 24, 38), width=2)
        for y in range(0, H, 120): d.line((0, y, W, y), fill=(18, 24, 38), width=2)
    if sc["type"] == "number":
        value = sc["number"]
        plain = value.replace(",", "")
        if plain.isdigit() and not (len(plain) == 4 and plain[:2] in ("19", "20")):
            shown = f"{int(int(plain) * ease(u/1.6)):,}"
        else:
            shown = value
        fit_text(d, 640, sc["headline"].upper(), 66, WHITE)
        fit_text(d, 900, shown, 300, AMBER)
        fit_text(d, 1120, sc["unit"].upper(), 64, WHITE)
        d.rectangle((W/2 - 350*ease(u/1.6), 1210, W/2 + 350*ease(u/1.6), 1222), fill=RED)
    else:
        title(d, sc["headline"], sc["highlight"], 650, u)
        d.rectangle((80, 1260, 80 + 920*ease(u/dur*1.5), 1270), fill=RED)
    return im

def collage(sc, u):
    """Vox-style cut-out: taped print sliding over a blurred copy, highlighter headline."""
    if "blur" not in sc:
        sc["blur"] = ImageEnhance.Brightness(sc["image"].filter(ImageFilter.GaussianBlur(18))).enhance(.45)
        card = Image.new("RGBA", (900, 1000), (238, 232, 218, 255))
        card.paste(ImageOps.fit(sc["raw"], (840, 860)), (30, 30))
        ImageDraw.Draw(card).rectangle((340, 0, 560, 55), fill=(255, 214, 90, 210))
        sc["card"] = card.rotate(4 if sc["index"] % 4 else -4, expand=True, resample=Image.Resampling.BICUBIC)
    im = sc["blur"].copy()
    card, g = sc["card"], ease(u * 1.6)
    k = .96 + .06 * ease(u / sc["dur"])
    card = card.resize((int(card.width*k), int(card.height*k)), Image.Resampling.BILINEAR)
    im.paste(card, (int((W-card.width)/2 + (1-g)*W), 250), card)
    d = ImageDraw.Draw(im)
    for i, line in enumerate(wrap(sc["headline"].upper(), 76)[:3]):
        y = 1370 + i*105
        a = ease((u - .5 - i*.25) * 2)
        if a > 0:
            d.rectangle((70, y-48, 70 + (F(76).getlength(line)+40)*a, y+48), fill=AMBER)
            d.text((90, y), line, font=F(76), fill=(15, 15, 15), anchor="lm")
    if sc["ai"]: d.text((W-40, 60), "AI ILLUSTRATION", font=F(32), fill=WHITE, anchor="ra", stroke_width=3, stroke_fill="black")
    return im

def backdrop(sc, u):
    """Slowly moving, darkened picture behind title and number cards."""
    k = 1 + .12 * u / sc["dur"]
    im = sc["image"].resize((W, H), Image.Resampling.BILINEAR, box=((W-W/k)/2, (H-H/k)/2, (W+W/k)/2, (H+H/k)/2))
    return ImageEnhance.Brightness(im).enhance(.5)

def synth(scenes):
    kokoro = Kokoro("assets/kokoro.onnx", "assets/voices.bin")
    parts, t = [], 0.0
    for sc in scenes:
        audio, sr = kokoro.create(sc["narration"], voice="am_michael", speed=1.02, lang="en-us")
        audio = np.concatenate([audio, np.zeros(int(sr * .35))])
        sc["start"], sc["dur"] = t, len(audio) / sr
        t += sc["dur"]; parts.append(audio)
    voice = np.concatenate(parts)
    x = np.arange(len(voice)) / sr
    # dark drone, slow heartbeat and transition whooshes, generated here (no licences)
    swell = .75 + .25 * np.sin(2*np.pi*x/8)
    bed = sum(np.sin(2*np.pi*f*x) for f in (55, 82.4, 110.3, 130.8)) / 4 * .11 * swell
    beat = x % 1.2
    bed += np.sin(2*np.pi*48*x) * np.exp(-beat*9) * .13
    rng = np.random.default_rng(1)
    for sc in scenes[1:]:
        m = int(.6*sr); i = max(0, int(sc["start"]*sr) - m//2)
        noise = np.convolve(rng.standard_normal(m), np.ones(20)/20, "same")
        bed[i:i+m] += (noise * np.sin(np.linspace(0, np.pi, m))**3 * .35)[:len(bed[i:i+m])]
    bed *= np.clip(x, 0, 1) * np.clip(x[-1] - x, 0, 1)
    sf.write("mix.wav", np.clip(voice + bed, -1, 1), sr)
    return t

def captions(d, sc, u):
    words = sc["narration"].split()
    cum = np.cumsum([len(w) + 2 for w in words])
    idx = min(int(np.searchsorted(cum, u / max(sc["dur"] - .35, .1) * cum[-1])), len(words) - 1)
    group = words[idx//3*3 : idx//3*3 + 3]
    size = 60
    while size > 30 and F(size).getlength(" ".join(group)) > W - 100: size -= 4
    x = (W - F(size).getlength(" ".join(group))) / 2
    for j, word in enumerate(group):
        d.text((x, 1640), word, font=F(size), fill=AMBER if idx//3*3 + j == idx else WHITE, stroke_width=6, stroke_fill="black")
        x += F(size).getlength(word + " ")

def render(scenes, out="final_news.mp4"):
    total = synth(scenes)
    yy, xx = np.mgrid[0:H, 0:W]
    vignette = np.clip(1.12 - .55 * (((xx-W/2)/W)**2 + ((yy-H/2)/H)**2) * 2.2, .35, 1).astype(np.float32)[:, :, None]
    grain = np.random.default_rng(2).normal(0, 4, (H, W)).astype(np.float32)[:, :, None]
    cmd = (f"ffmpeg -v error -y -f rawvideo -pix_fmt rgb24 -s {W}x{H} -r {FPS} -i - -i mix.wav "
           "-af loudnorm=I=-14:TP=-1.5 -ar 48000 -c:v libx264 -preset veryfast -crf 22 -maxrate 4M -bufsize 8M "
           f"-pix_fmt yuv420p -c:a aac -movflags +faststart -shortest {out}")
    proc = subprocess.Popen(cmd.split(), stdin=subprocess.PIPE)
    i = 0
    for n in range(int(total * FPS)):
        t = n / FPS
        while i < len(scenes) - 1 and t >= scenes[i]["start"] + scenes[i]["dur"]: i += 1
        sc = scenes[i]; u = t - sc["start"]
        draw = {"photo": photo_frame, "map": map_frame}.get(sc["type"], card_frame)
        if sc["type"] == "photo" and sc["index"] % 2 == 0:
            draw = lambda sc, u, dur: collage(sc, u)
        a = np.asarray(draw(sc, u, sc["dur"]), np.float32) * vignette + np.roll(grain, n*131, 0)
        im = Image.fromarray(np.clip(a * min(1, .25 + u*5), 0, 255).astype(np.uint8))
        captions(ImageDraw.Draw(im), sc, u)
        proc.stdin.write(im.tobytes())
    proc.stdin.close()
    if proc.wait(): raise RuntimeError("FFmpeg failed")
