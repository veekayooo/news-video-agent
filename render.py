"""Dark, cinematic documentary renderer: maps, moving photos, number cards, titles."""
import base64, io, json, math, os, subprocess, urllib.request
import numpy as np, soundfile as sf
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
from kokoro_onnx import Kokoro

W, H, FPS = 1080, 1920, 24
BG, LAND, LINE, AMBER, RED, WHITE = (10,10,10), (30,30,30), (85,85,80), (226,214,90), (226,214,90), (242,240,234)
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

CINZEL = "Cinzel.ttf"

def F(size):
    if not os.path.exists(CINZEL):
        try:
            urllib.request.urlretrieve("https://raw.githubusercontent.com/google/fonts/main/ofl/cinzel/Cinzel%5Bwght%5D.ttf", CINZEL)
        except Exception as e:
            print(f"Font download failed: {e}")
            return ImageFont.truetype(FONT, size)
    font = ImageFont.truetype(CINZEL, size)
    font.set_variation_by_axes([800])
    return font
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
    """Black-and-white film look that keeps only the warm yellow accents."""
    im = ImageOps.fit(Image.open(path).convert("RGB"), (W, H), Image.Resampling.LANCZOS)
    hsv = np.asarray(im.convert("HSV"))
    keep = (hsv[:, :, 0] > 25) & (hsv[:, :, 0] < 55) & (hsv[:, :, 1] > 90)
    grey = np.asarray(ImageOps.grayscale(im).convert("RGB"), np.float32) * .85
    out = np.where(keep[:, :, None], np.asarray(im, np.float32), grey)
    return Image.fromarray(out.astype(np.uint8))

def illustrated(sc, u, dur):
    """Slow push in or pull out, with a quick settle on each cut and drifting dust."""
    p = u / dur
    k = 1.04 + .12 * (p if sc["index"] % 2 == 0 else 1 - p) + .07 * (1 - ease(u * 4))
    cw, ch = W / k, H / k
    x = (W - cw) * (.5 + .3 * (p - .5) * (1 if sc["index"] % 4 < 2 else -1))
    y = (H - ch) * .45
    im = sc["image"].resize((W, H), Image.Resampling.BILINEAR, box=(x, y, x+cw, y+ch))
    d = ImageDraw.Draw(im)
    for n in range(28):
        px = (n * 397 + u * (12 + n % 5 * 6)) % W
        py = (n * 683 - u * (25 + n % 7 * 5)) % H
        d.ellipse((px, py, px + 3 + n % 3, py + 3 + n % 3), fill=(215, 205, 150))
    if sc["ai"]: d.text((40, 60), "AI ILLUSTRATION", font=F(28), fill=WHITE, stroke_width=3, stroke_fill="black")
    return im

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

SR = 24000
VOICE_USED = []
VOICE_ERRORS = []

STYLE = "Confident, warm news presenter. Natural conversational pace, clear emphasis, short pauses."

def gemini_voice(text):
    from google import genai
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options={"api_version": "v1beta"})
    for model in ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", "gemini-3.1-flash-tts-preview"):
        try:
            # 3.8 reads the text word for word, so the delivery style travels separately
            part = {"type": "text", "text": text}
            if "3.8" in model:
                part["annotations"] = [{"type": "speech_metadata", "style": STYLE}]
            res = client.interactions.create(
                model=model,
                input=[{"type": "user_input", "content": [part]}],
                response_format={"type": "audio"},
                generation_config={"speech_config": [{"voice": "Charon"}]},
            )
            raw = base64.b64decode(res.output_audio.data)
            if raw[:4] == b"RIFF":
                audio, sr = sf.read(io.BytesIO(raw), dtype="float32")
            else:
                sr = SR
                audio = np.frombuffer(raw[:len(raw)//2*2], np.int16).astype(np.float32) / 32768
            if sr != SR:
                audio = np.interp(np.arange(0, len(audio), sr / SR), np.arange(len(audio)), audio)
            if len(audio) <= SR * 5:
                VOICE_ERRORS.append(f"{model}: audio too short")
                continue
            VOICE_USED.append(model)
            return audio
        except Exception as e:
            print(f"{model} failed: {str(e)[:150]}")
            VOICE_ERRORS.append(f"{model}: {str(e)[:180]}")
    return None

def synth(scenes):
    text = " ".join(sc["narration"].strip() for sc in scenes)
    audio = gemini_voice(text)
    if audio is None:
        audio, sr = Kokoro("assets/kokoro.onnx", "assets/voices.bin").create(text, voice="am_michael", speed=1.0, lang="en-us")
        VOICE_USED.append("Kokoro (backup)")
    total = len(audio) / SR
    # one take: place each cut at the quietest moment near where the sentence should end
    hop = SR // 50
    loud = np.array([np.abs(audio[i:i+hop]).mean() for i in range(0, len(audio), hop)])
    chars = np.cumsum([len(sc["narration"]) for sc in scenes])
    cuts = [0.0]
    for c in chars[:-1]:
        guess = int(c / chars[-1] * len(loud))
        lo, hi = max(0, guess - 60), min(len(loud), guess + 60)
        best = lo + int(np.argmin(loud[lo:hi] + np.abs(np.arange(lo, hi) - guess) * .0002))
        cuts.append(max(cuts[-1] + .5, best / 50))
    cuts.append(total + .5)
    for sc, a, b in zip(scenes, cuts, cuts[1:]):
        sc["start"], sc["dur"] = a, b - a
    # a short breath before the first word, so players do not clip it
    lead = .6
    scenes[0]["lead"] = lead
    scenes[0]["dur"] += lead
    for sc in scenes[1:]:
        sc["start"] += lead
    audio = np.concatenate([np.zeros(int(SR * lead)), audio, np.zeros(int(SR * .5))])
    x = np.arange(len(audio)) / SR
    bed = sum(np.sin(2*np.pi*f*x) for f in (110, 130.8, 164.8)) / 3 * .045 * (.7 + .3*np.sin(2*np.pi*x/9))
    for i in range(int(x[-1] / 2)):  # soft piano-like notes
        s, m = i * 2 * SR, int(1.8 * SR)
        f = (440, 523.3, 392, 329.6)[i % 4]
        t = np.arange(len(bed[s:s+m])) / SR
        bed[s:s+m] += np.sin(2*np.pi*f*t) * np.exp(-t*3) * .035
    bed *= np.clip(x, 0, 1) * np.clip(x[-1] - x, 0, 1)
    sf.write("mix.wav", np.clip(audio + bed, -1, 1), SR)
    return len(audio) / SR

def captions(d, sc, u):
    """Short centred phrases in serif capitals, with one word in yellow."""
    lead = sc.get("lead", 0)
    if u < lead:
        return
    u -= lead
    words = sc["narration"].upper().split()
    groups = [words[i:i+4] for i in range(0, len(words), 4)]
    cum = np.cumsum([sum(len(w) + 1 for w in g) for g in groups])
    g = groups[min(int(np.searchsorted(cum, u / max(sc["dur"] - lead - .2, .1) * cum[-1])), len(groups) - 1)]
    key = max(g, key=len)
    size = 58
    while size > 30 and F(size).getlength(" ".join(g)) > W - 100: size -= 3
    x = (W - F(size).getlength(" ".join(g))) / 2
    y = 1260 if sc["type"] in ("photo", "title") else 1620
    for word in g:
        d.text((x, y), word, font=F(size), fill=AMBER if word == key else WHITE, stroke_width=5, stroke_fill=(0, 0, 0))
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
        if "image" in sc and sc["type"] in ("photo", "title"):
            draw = illustrated
        else:
            draw = map_frame if sc["type"] == "map" else card_frame
        view, vu, vdur = sc, u, sc["dur"]
        if draw is illustrated and sc.get("shots"):
            vdur = sc["dur"] / len(sc["shots"])
            k = min(int(u / vdur), len(sc["shots"]) - 1)
            view, vu = dict(sc, image=sc["shots"][k], index=sc["index"] + k), u - k * vdur
        a = np.asarray(draw(view, vu, vdur), np.float32) * vignette + np.roll(grain, n*131, 0)
        im = Image.fromarray(np.clip(a * min(1, .25 + u*5), 0, 255).astype(np.uint8))
        captions(ImageDraw.Draw(im), sc, u)
        proc.stdin.write(im.tobytes())
    proc.stdin.close()
    if proc.wait(): raise RuntimeError("FFmpeg failed")
