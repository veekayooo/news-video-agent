import base64
import calendar
import calendar
from concurrent.futures import ThreadPoolExecutor
import io
import os
import json
import re
import time
import urllib.parse
import requests
import feedparser
from google import genai
import render
from PIL import Image, ImageDraw, ImageFont, ImageOps

Image.ANTIALIAS = Image.Resampling.LANCZOS


GEMINI_KEY = os.environ["GEMINI_API_KEY"].strip()
TG_TOKEN = os.environ["TELEGRAM_TOKEN"].strip()
TG_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()
CUSTOM_TOPIC = os.environ.get("CUSTOM_TOPIC", "").strip()
POLLINATIONS_KEY = os.environ.get("POLLINATIONS_API_KEY", "").strip()  # optional
HISTORY_FILE = "posted.json"
FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

W, H = 1080, 1920
VOICE = "en-US-ChristopherNeural"

client = genai.Client(api_key=GEMINI_KEY)
HEADERS = {"User-Agent": "NewsVideoAgent/1.0 (https://github.com/veekayooo/news-video-agent)"}

FEEDS = {
    "Premium Times": "https://www.premiumtimesng.com/feed",
    "Punch": "https://punchng.com/feed/",
    "Vanguard": "https://www.vanguardngr.com/feed/",
    "Guardian Nigeria": "https://guardian.ng/feed/",
    "The Nation": "https://thenationonlineng.net/feed/",
    "Daily Trust": "https://dailytrust.com/feed/",
    "Channels TV": "https://www.channelstv.com/feed/",
    "TheCable": "https://www.thecable.ng/feed",
    "Daily Post": "https://dailypost.ng/feed/",
    "Leadership": "https://leadership.ng/feed/",
    "BusinessDay": "https://businessday.ng/feed/",
    "Sahara Reporters": "https://saharareporters.com/articles/rss-feed",
    "BBC Africa": "https://feeds.bbci.co.uk/news/world/africa/rss.xml",
    "BBC World": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "Al Jazeera": "https://www.aljazeera.com/xml/rss/all.xml",
    "France 24 Africa": "https://www.france24.com/en/africa/rss",
    "AllAfrica": "https://allafrica.com/tools/headlines/rdf/nigeria/headlines.rdf",
}

def read_feed(item):
    name, url = item
    for attempt in range(2):
        try:
            res = requests.get(url, headers=HEADERS, timeout=20)
            res.raise_for_status()
            titles = []
            for entry in feedparser.parse(res.content).entries:
                stamp = entry.get("published_parsed") or entry.get("updated_parsed")
                if stamp and time.time() - calendar.timegm(stamp) > 48 * 3600:
                    continue  # old news
                title = entry.get("title", "").strip()
                if title:
                    source = entry.get("source", {}).get("title") or name
                    titles.append((title, source))
            return name, titles
        except Exception as e:
            print(f"{name} failed: {str(e)[:120]}")
            time.sleep(3)
    return name, []

FEEDS = {
    "Premium Times": "https://www.premiumtimesng.com/feed",
    "Punch": "https://punchng.com/feed/",
    "Vanguard": "https://www.vanguardngr.com/feed/",
    "The Guardian Nigeria": "https://guardian.ng/feed/",
    "Daily Trust": "https://dailytrust.com/feed/",
    "TheCable": "https://www.thecable.ng/feed",
    "Channels TV": "https://www.channelstv.com/feed/",
    "The Nation": "https://thenationonlineng.net/feed/",
    "BusinessDay": "https://businessday.ng/feed/",
    "Sahara Reporters": "https://saharareporters.com/rss.xml",
    "BBC Africa": "https://feeds.bbci.co.uk/news/world/africa/rss.xml",
    "BBC World": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "Al Jazeera": "https://www.aljazeera.com/xml/rss/all.xml",
}
SOURCE_REPORT = []

def recent_entries(url):
    """Entries dated within the last 24 hours. Undated ones are dropped."""
    res = requests.get(url, headers=HEADERS, timeout=15)
    res.raise_for_status()
    now = time.time()
    fresh = []
    for entry in feedparser.parse(res.content).entries:
        stamp = entry.get("published_parsed") or entry.get("updated_parsed")
        if stamp and -3600 <= now - calendar.timegm(stamp) <= 86400:
            fresh.append(entry)
    return fresh

def get_verified_news():
    region = "hl=en-NG&gl=NG&ceid=NG:en"
    google = "https://news.google.com/rss"
    if CUSTOM_TOPIC:
        query = urllib.parse.quote(CUSTOM_TOPIC + " when:1d")
        sources = {"Google News": f"{google}/search?q={query}&{region}"}
    else:
        sources = {"Google News": f"{google}?{region}"}
    sources.update(FEEDS)
    topic = CUSTOM_TOPIC.lower().split()
    seen, batches = set(), []
    for name, url in sources.items():
        entries = None
        for attempt in range(2):
            try:
                entries = recent_entries(url)
                break
            except Exception as e:
                print(f"{name} failed: {str(e)[:120]}")
                time.sleep(3)
        if entries is None:
            SOURCE_REPORT.append(f"{name}: failed")
            continue
        batch = []
        for entry in entries:
            title = entry.get("title", "").strip()
            key = re.sub(r"\W+", "", title.split(" - ")[0].lower())
            if topic and name != "Google News" and not all(w in title.lower() for w in topic):
                continue
            if key and key not in seen:
                seen.add(key)
                outlet = entry.get("source", {}).get("title", name)
                batch.append(f"- {title} ({outlet})")
        SOURCE_REPORT.append(f"{name}: {len(batch)}")
        batches.append(batch)
    # take turns between sources so no single outlet dominates
    headlines = [b[n] for n in range(15) for b in batches if n < len(b)][:60]
    if not headlines:
        raise RuntimeError("No news from the last 24 hours. " + ", ".join(SOURCE_REPORT))
    return "\n".join(headlines)

def load_history():
    try:
        with open(HISTORY_FILE) as f:
            return json.load(f)[-30:]
    except (OSError, ValueError):
        return []

def generate_story_package(headlines):
    posted = "\n".join(load_history()) or "(none)"
    prompt = f"""
You are an elite investigative visual storyteller blending Johnny Harris's curiosity-driven hooks with Tayo Aina's relatable, high-energy clarity.

HEADLINES:
{headlines}

ALREADY COVERED (do NOT pick these stories again):
{posted}

TASK:
1. Pick the single most impactful story, strongly preferring one that at least two different outlets report. Use ONLY facts stated in the headlines. Never add figures, quotes, causes or names that are not there.
First draft five different hooks privately and keep only the strongest. The opening sentence must be under 10 words, state the most surprising fact or stake from the headlines, and make a viewer need the next line. No "In a surprising move", "Big news" or other filler. Every sentence adds something new; keep the viewer asking what happens next.
2. Write a 45-to-55 second narration (115-135 words) in a calm, cinematic documentary voice: a sharp hook, short sentences, why it matters, a closing question.
3. Split it into 6 to 8 scenes. Give each a "type":
   - "title": big headline text (use for the first and last scene)
   - "map": only if real places are central; "places" lists 1-3 city or country names in plain English
   - "number": only for a figure written in the headlines; "number" is the digits as written, "unit" says what it counts
   - "photo": people, buildings, objects, events
   Use at least two photo scenes, and a map whenever a place is named.
4. Every scene needs "narration", "headline" (max 6 words), "highlight" (one word from the headline), "search_query" (2-3 words for Wikimedia Commons) "image_prompts" (3 different shots: wide, close-up, detail) and "image_prompt" (a simple cartoon scene showing the idea with generic characters doing something, never a real or named person, no text).
5. Add "title" (max 60 chars), "thumbnail_text" (4-5 words) and 6 "hashtags".

Return ONLY JSON: {{"title": "...", "thumbnail_text": "...", "hashtags": "...", "scenes": [{{"type": "...", "narration": "...", "headline": "...", "highlight": "...", "places": [], "number": "", "unit": "", "search_query": "...", "image_prompt": "...", "image_prompts": ["...", "...", "..."]}}]}}
"""
    last_err = None
    for attempt in range(3):
        for model_name in ["gemini-3.8-flash", "gemini-3.5-flash", "gemini-3.5-flash-lite"]:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config={"response_mime_type": "application/json"},
                )
                return check_story(json.loads(response.text), headlines)
            except Exception as e:
                last_err = e
                print(f"{model_name} failed: {str(e)[:150]}")
        time.sleep(20 * (attempt + 1))
    raise last_err

def check_story(story, headlines):
    scenes = [s for s in story["scenes"] if str(s.get("narration", "")).strip()]
    if len(scenes) < 3:
        raise ValueError("Story has fewer than 3 usable scenes")
    known = set(re.findall(r"\d+(?:\.\d+)?", headlines.replace(",", "")))
    for i, sc in enumerate(scenes):
        sc["index"] = i
        sc["narration"] = str(sc["narration"])
        for key, default in (("type", "photo"), ("headline", ""), ("highlight", ""), ("number", ""),
                             ("unit", ""), ("search_query", "Nigeria"), ("image_prompt", "city at night")):
            sc[key] = str(sc.get(key) or default)
        # a figure is shown only if the headlines contain it
        if sc["type"] == "number" and sc["number"].replace(",", "") not in known:
            sc["type"] = "photo"
        if sc["type"] == "map":
            found = [(n, render.locate(str(n))) for n in (sc.get("places") or [])[:3]]
            sc["places"] = [(str(n), hit) for n, hit in found if hit]
            if not sc["places"]:
                sc["type"] = "photo"
    story["scenes"] = scenes
    story.setdefault("title", "News update")
    story.setdefault("thumbnail_text", story["title"])
    story.setdefault("hashtags", "#news")
    return story

CREDITS = []
used_urls = set()
good_images = []

def save_image(url, path, timeout, headers=HEADERS):
    """Download url and save it as JPEG only if it really is an image."""
    try:
        res = requests.get(url, headers=headers, timeout=timeout)
        res.raise_for_status()
        Image.open(io.BytesIO(res.content)).convert("RGB").save(path, "JPEG", quality=92)
        return True
    except Exception as e:
        # reason first, so it is visible in the narrow log view
        print(f"Image failed: {str(e)[:120]}")
        return False

def wikimedia_photo(query, path):
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": f"filetype:bitmap {query}",
        "gsrnamespace": 6,
        "gsrlimit": 10,
        "prop": "imageinfo",
        "iiprop": "url|size|extmetadata",
        "iiurlwidth": 1280,
        "format": "json",
    }
    try:
        res = requests.get("https://" + "commons.wikimedia.org/w/api.php",
                           params=params, headers=HEADERS, timeout=20)
        res.raise_for_status()
        pages = res.json().get("query", {}).get("pages", {}).values()
    except Exception as e:
        print(f"Wikimedia search failed: {str(e)[:120]}")
        return False
    for page in sorted(pages, key=lambda p: p.get("index", 0)):
        info = page.get("imageinfo", [{}])[0]
        url = info.get("thumburl") or info.get("url")
        if not url or url in used_urls or info.get("width", 0) < 600:
            continue
        if save_image(url, path, 25):
            used_urls.add(url)
            meta = info.get("extmetadata", {})
            artist = re.sub("<[^>]+>", "", meta.get("Artist", {}).get("value", "Unknown")).strip()
            licence = meta.get("LicenseShortName", {}).get("value", "see source")
            CREDITS.append(f"{artist[:60]}, {licence}: {info.get('descriptionurl', url)}")
            return True
    return False

def ai_image(prompt, path):
    account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    if not (account and token):
        return False
    try:
        res = requests.post(
            "https://" + f"api.cloudflare.com/client/v4/accounts/{account}/ai/run/@cf/black-forest-labs/flux-1-schnell",
            headers={"Authorization": f"Bearer {token}"},
            json={"prompt": f"flat 2D cartoon illustration, simple rounded characters with dot eyes, thick clean lines, dark charcoal grey room and clothes, one warm yellow lamp light and yellow accents, cinematic, vertical composition, no text, no real people: {prompt}"[:900], "steps": 4},
            timeout=90,
        )
        res.raise_for_status()
        raw = base64.b64decode(res.json()["result"]["image"])
        Image.open(io.BytesIO(raw)).convert("RGB").save(path, "JPEG", quality=92)
        return True
    except Exception as e:
        print(f"AI image failed: {type(e).__name__}")
        return False

REPORT = []

def openverse_photo(query, path):
    """Second free source: openly licensed photos, no key needed."""
    try:
        res = requests.get("https://" + "api.openverse.org/v1/images/", headers=HEADERS, timeout=20,
                           params={"q": query, "license_type": "commercial", "page_size": 8})
        res.raise_for_status()
        results = res.json().get("results", [])
    except Exception as e:
        REPORT.append(f"Openverse: {str(e)[:80]}")
        return False
    for item in results:
        url = item.get("url")
        if url and url not in used_urls and save_image(url, path, 25):
            used_urls.add(url)
            CREDITS.append(f"{item.get('creator') or 'Unknown'}, CC {item.get('license')}: {item.get('foreign_landing_url')}")
            return True
    return False

def add_visual(sc):
    path = f"scene_{sc['index']}.jpg"
    words = sc["search_query"].split()
    queries = list(dict.fromkeys([sc["search_query"], " ".join(words[:2]), words[0] if words else "Nigeria"]))
    sc["ai"] = False
    source = None
    if ai_image(sc["image_prompt"], path):
        source, sc["ai"] = "AI", True
    elif any(wikimedia_photo(q, path) for q in queries):
        source = "Wikimedia"
    elif any(openverse_photo(q, path) for q in queries):
        source = "Openverse"
    elif good_images:
        previous = good_images[-1]
        path, source = previous, "reused"
    REPORT.append(f"{sc['index'] + 1}. {sc['type']} '{sc['search_query']}': {source or 'NO PICTURE'}")
    if not source:
        if sc["type"] == "photo":
            sc["type"] = "title"
        return None
    good_images.append(path)
    sc["image"] = render.grade(path)
    # a new picture about every 3 seconds (roughly 7 spoken words)
    wanted = min(3, max(1, round(len(sc["narration"].split()) / 7)))
    extra = sc.get("image_prompts") or []
    sc["shots"] = [sc["image"]]
    for k in range(1, wanted):
        prompt = extra[k] if k < len(extra) else f"{sc['image_prompt']}, {('close-up', 'detail of hands and objects')[k - 1]}"
        shot = f"scene_{sc['index']}_{k}.jpg"
        if ai_image(str(prompt), shot):
            sc["shots"].append(render.grade(shot))
            sc["ai"] = True
    # if a picture could not be made, reframe the first one so the shot still changes
    while len(sc["shots"]) < wanted:
        w, h = sc["image"].size
        sc["shots"].append(sc["image"].crop((w//8, h//8, w*7//8, h*7//8)).resize((w, h)))
    sc["raw"] = Image.open(path).convert("RGB")
    return path

def create_thumbnail(bg_image_path, thumb_text, out_path="thumbnail.jpg"):
    img = Image.open(bg_image_path).convert("RGB").resize((W, H))
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 115))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(img)
    try:
        longest = max(thumb_text.upper().split() or [""], key=len)
        size = 110
        while size > 50 and ImageFont.truetype(FONT_PATH, size).getlength(longest) > W - 80:
            size -= 5
        font = ImageFont.truetype(FONT_PATH, size)
    except Exception:
        font = ImageFont.load_default()
    words = thumb_text.upper().split()
    lines, cur = [], ""
    for w in words:
        if len(cur + " " + w) <= 14:
            cur = (cur + " " + w).strip()
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    y = H // 2 - (len(lines) * 70)
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        tw = bbox[2] - bbox[0]
        x = (W - tw) // 2
        draw.text((x + 6, y + 6), line, font=font, fill=(0, 0, 0))
        draw.text((x, y), line, font=font, fill=(255, 220, 0))
        y += 140
    img.save(out_path, quality=92)

def build_video(story):
    render.load_maps()
    pictures = [add_visual(sc) for sc in story["scenes"] if sc["type"] != "map"]
    render.render(story["scenes"])
    thumb = next((p for p in pictures if p), None)
    if not thumb:
        thumb = "thumb_bg.jpg"
        Image.new("RGB", (W, H), render.BG).save(thumb)
    create_thumbnail(thumb, story["thumbnail_text"], "thumbnail.jpg")

def check_telegram(res):
    # no raise_for_status(): its message would include the bot token
    if not res.ok:
        raise RuntimeError(f"Telegram error {res.status_code}: {res.text[:200]}")

def send_to_telegram(story):
    tg_base = "https://" + f"api.telegram.org/bot{TG_TOKEN}"
    caption = f"🎬 {story['title']}\n\n{story['hashtags']}"[:1000]
    with open("thumbnail.jpg", "rb") as img:
        res = requests.post(
            f"{tg_base}/sendPhoto",
            data={"chat_id": TG_CHAT_ID, "caption": f"🖼 Thumbnail\n\n{caption}"},
            files={"photo": img},
            timeout=60,
        )
        check_telegram(res)
    with open("final_news.mp4", "rb") as vid:
        res = requests.post(
            f"{tg_base}/sendVideo",
            data={"chat_id": TG_CHAT_ID, "caption": caption, "supports_streaming": True},
            files={"video": vid},
            timeout=300,
        )
        check_telegram(res)

def send_message(text):
    res = requests.post("https://" + f"api.telegram.org/bot{TG_TOKEN}/sendMessage",
                        data={"chat_id": TG_CHAT_ID, "text": text[:4000]}, timeout=30)
    check_telegram(res)

def main():
    story = generate_story_package(get_verified_news())
    build_video(story)
    send_to_telegram(story)
    try:
        send_message(f"Voice: {', '.join(render.VOICE_USED)}\nScene report:\n" + "\n".join(REPORT + render.VOICE_ERRORS + ["News from last 24h: " + ", ".join(SOURCE_REPORT)]))
    except Exception as e:
        print(f"Could not send report: {type(e).__name__}")
    history = load_history()
    with open(HISTORY_FILE, "w") as f:
        json.dump(history + [story["title"]], f)
    if CREDITS:
        try:
            send_message("Photo credits (add to your post):\n" + "\n".join(CREDITS))
        except Exception as e:
            print(f"Could not send credits: {type(e).__name__}")

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        reason = f"{type(e).__name__}: {e}".replace(TG_TOKEN, "***").replace(GEMINI_KEY, "***")
        try:
            send_message(f"⚠️ News video run failed\n{reason[:500]}")
        except Exception:
            print("Could not send the failure alert")
        raise
