import io
import os
import json
import re
import time
import asyncio
import urllib.parse
import requests
import feedparser
import edge_tts
from google import genai
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

Image.ANTIALIAS = Image.Resampling.LANCZOS

from moviepy.editor import (
    ImageClip,
    AudioFileClip,
    CompositeVideoClip,
)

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

def get_verified_news():
    base_rss = "https://news.google.com/rss"
    if CUSTOM_TOPIC:
        query = urllib.parse.quote(CUSTOM_TOPIC)
        rss_url = f"{base_rss}/search?q={query}&hl=en-NG&gl=NG&ceid=NG:en"
    else:
        rss_url = f"{base_rss}?hl=en-NG&gl=NG&ceid=NG:en"
    res = requests.get(rss_url, headers=HEADERS, timeout=20)
    res.raise_for_status()
    feed = feedparser.parse(res.content)
    headlines = []
    for entry in feed.entries[:15]:
        source_name = entry.get("source", {}).get("title", "News")
        headlines.append(f"- {entry.title} ({source_name})")
    if not headlines:
        raise RuntimeError("No headlines fetched; stopping so no story gets invented.")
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
1. Pick the single most impactful breaking story from the list above. Cross-check details across multiple headlines so ONLY verified facts are used.
2. Write a 45-to-55 second vertical video script (approx. 115-135 words).
   - Start with a sharp 3-second hook that creates instant curiosity or urgency.
   - Use short, punchy, spoken sentences. Explain WHY this matters to everyday people.
   - End with a thought-provoking question to spark comments.
3. Break the script into 5 to 7 visual scenes. For each scene, provide:
   - "narration": exact spoken words for that segment
   - "search_query": 2-3 simple keywords for real Wikimedia news/landmark/person photos (e.g., "Lagos skyline", "Central Bank of Nigeria", "crude oil refinery")
   - "caricature_prompt": a vivid editorial cartoon / satirical caricature illustration prompt describing the scene if a real photo is unavailable.
4. Generate a click-worthy title (max 60 chars), 4-to-5 word punchy thumbnail text, and 6 viral hashtags.

Return ONLY valid JSON in this exact format:
{{
  "title": "...",
  "thumbnail_text": "...",
  "hashtags": "#news #breaking ...",
  "scenes": [
    {{
      "narration": "...",
      "search_query": "...",
      "caricature_prompt": "..."
    }}
  ]
}}
"""
    last_err = None
    for attempt in range(3):
        for model_name in ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.5-flash"]:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config={"response_mime_type": "application/json"},
                )
                return check_story(json.loads(response.text))
            except Exception as e:
                last_err = e
                print(f"{model_name} failed: {str(e)[:150]}")
        time.sleep(20 * (attempt + 1))
    raise last_err

def check_story(story):
    scenes = [s for s in story["scenes"] if str(s.get("narration", "")).strip()]
    if len(scenes) < 3:
        raise ValueError("Story has fewer than 3 usable scenes")
    for s in scenes:
        s.setdefault("search_query", "Nigeria")
        s.setdefault("caricature_prompt", s["narration"])
    story["scenes"] = scenes
    story.setdefault("title", "News update")
    story.setdefault("thumbnail_text", story["title"])
    story.setdefault("hashtags", "#news")
    return story

async def make_voiceover(text, out_path):
    """Save the audio and return (word, start, end) timings from the voice itself."""
    communicate = edge_tts.Communicate(text, VOICE, rate="+6%", boundary="WordBoundary")
    words = []
    with open(out_path, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / 1e7
                words.append((chunk["text"], start, start + chunk["duration"] / 1e7))
    return words

def voiceover_with_retry(text, out_path):
    for attempt in range(3):
        try:
            return asyncio.run(make_voiceover(text, out_path))
        except Exception as e:
            print(f"Voiceover attempt {attempt + 1} failed: {e}")
            if attempt == 2:
                raise
            time.sleep(10)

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

def ai_image(prompt, path, seed):
    styled = (
        "Editorial political cartoon illustration, bold ink lines, vibrant news "
        f"magazine style, vertical 9:16, no text: {prompt}"
    )[:600]
    quoted = urllib.parse.quote(styled, safe="")
    query = f"?width=1080&height=1920&seed={seed}"
    if POLLINATIONS_KEY:
        url = "https://" + f"gen.pollinations.ai/image/{quoted}{query}"
        headers = {**HEADERS, "Authorization": f"Bearer {POLLINATIONS_KEY}"}
    else:
        url = "https://" + f"image.pollinations.ai/prompt/{quoted}{query}&nologo=true"
        headers = HEADERS
    for attempt in range(2):
        if save_image(url, path, 90, headers):
            return True
        time.sleep(16)
    return False

def make_plain_background(path):
    gradient = Image.linear_gradient("L").resize((W, H))
    top = Image.new("RGB", (W, H), (12, 18, 38))
    bottom = Image.new("RGB", (W, H), (90, 20, 35))
    Image.composite(bottom, top, gradient).save(path, "JPEG", quality=92)

def fetch_visual(query, caricature_prompt, index):
    path = f"scene_{index}.jpg"
    # exact search, then broader ones
    words = query.split()
    for q in dict.fromkeys([query, " ".join(words[:2]), words[0] if words else "Nigeria"]):
        if wikimedia_photo(q, path):
            good_images.append(path)
            return path
    if ai_image(caricature_prompt, path, index + 42):
        good_images.append(path)
        return path
    if good_images:
        print(f"Scene {index}: reusing an earlier picture")
        return good_images[index % len(good_images)]
    print(f"Scene {index}: using plain background")
    make_plain_background(path)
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

def caption_image(text):
    """Draw one caption word with Pillow (no ImageMagick needed)."""
    size = 88
    font = ImageFont.truetype(FONT_PATH, size)
    while size > 40 and font.getlength(text) > W - 100:
        size -= 4
        font = ImageFont.truetype(FONT_PATH, size)
    img = Image.new("RGBA", (W, 160), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((W / 2, 80), text, font=font, anchor="mm",
                             fill=(255, 230, 0), stroke_width=6, stroke_fill="black")
    return np.array(img)

def crop_to_frame(path, out_path):
    raw = Image.open(path).convert("RGB")
    ImageOps.fit(raw, (W, H), Image.Resampling.LANCZOS).save(out_path, quality=92)

def build_video(story):
    scenes = story["scenes"]
    words = voiceover_with_retry(" ".join(s["narration"] for s in scenes), "voice.mp3")
    audio = AudioFileClip("voice.mp3")
    total = audio.duration
    chars = sum(len(s["narration"]) for s in scenes)
    clips, start, thumb_source = [], 0.0, None
    for idx, scene in enumerate(scenes):
        dur = len(scene["narration"]) / chars * total
        path = fetch_visual(scene["search_query"], scene["caricature_prompt"], idx)
        thumb_source = thumb_source or path
        cropped = f"cropped_{idx}.jpg"
        crop_to_frame(path, cropped)
        clips.append(
            ImageClip(cropped)
            .set_start(start)
            .set_duration(dur)
            .resize(lambda t, d=dur: 1 + 0.08 * t / d)
            .set_position("center")
        )
        start += dur
    for i, (word, begin, end) in enumerate(words):
        # hold each word until the next begins, so captions never overlap
        if i + 1 < len(words):
            end = min(max(end, begin + 0.15), words[i + 1][1])
        clips.append(
            ImageClip(caption_image(word.upper()))
            .set_start(begin)
            .set_duration(max(0.05, min(end, total) - begin))
            .set_position(("center", int(H * 0.70)))
        )
    final = CompositeVideoClip(clips, size=(W, H)).set_duration(total).set_audio(audio)
    # the bitrate keeps a one-minute video well under Telegram's 50 MB bot limit
    final.write_videofile("final_news.mp4", fps=24, codec="libx264", audio_codec="aac",
                          bitrate="3500k", threads=4, ffmpeg_params=["-pix_fmt", "yuv420p"],
                          logger=None)
    create_thumbnail(thumb_source, story["thumbnail_text"], "thumbnail.jpg")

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
