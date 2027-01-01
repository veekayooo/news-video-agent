import io
import os
import json
import time
import asyncio
import urllib.parse
import requests
import feedparser
import edge_tts
from google import genai
from faster_whisper import WhisperModel
from PIL import Image, ImageDraw, ImageFont

Image.ANTIALIAS = Image.Resampling.LANCZOS

from moviepy.editor import (
    ImageClip,
    AudioFileClip,
    TextClip,
    CompositeVideoClip,
    concatenate_videoclips,
)

GEMINI_KEY = os.environ["GEMINI_API_KEY"].strip()
TG_TOKEN = os.environ["TELEGRAM_TOKEN"].strip()
TG_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()
CUSTOM_TOPIC = os.environ.get("CUSTOM_TOPIC", "").strip()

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

def generate_story_package(headlines):
    prompt = f"""
You are an elite investigative visual storyteller blending Johnny Harris's curiosity-driven hooks with Tayo Aina's relatable, high-energy clarity.

HEADLINES:
{headlines}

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
    for model_name in ["gemini-3.5-flash-lite", "gemini-helium", "gemini-3.8-flash"]:
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config={"response_mime_type": "application/json"},
            )
            return json.loads(response.text)
        except Exception as e:
            last_err = e
    raise last_err

async def make_voiceover(text, out_path):
    communicate = edge_tts.Communicate(text, VOICE, rate="+6%")
    await communicate.save(out_path)

def save_image(url, path, timeout):
    """Download url and save it as JPEG only if it really is an image."""
    try:
        res = requests.get(url, headers=HEADERS, timeout=timeout)
        res.raise_for_status()
        Image.open(io.BytesIO(res.content)).convert("RGB").save(path, "JPEG", quality=92)
        return True
    except Exception as e:
        print(f"Image failed ({url[:60]}...): {type(e).__name__}: {str(e)[:150]}")
        return False

def make_plain_background(path):
    """Last resort: a dark gradient, so one bad download never kills the video."""
    gradient = Image.linear_gradient("L").resize((W, H))
    top = Image.new("RGB", (W, H), (12, 18, 38))
    bottom = Image.new("RGB", (W, H), (90, 20, 35))
    Image.composite(bottom, top, gradient).save(path, "JPEG", quality=92)

def fetch_visual(query, caricature_prompt, index):
    img_path = f"scene_{index}.jpg"
    wiki_api = "https://" + "commons.wikimedia.org/w/api.php"
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": f"filetype:bitmap {query}",
        "gsrnamespace": 6,
        "gsrlimit": 5,
        "prop": "imageinfo",
        "iiprop": "url|size",
        "iiurlwidth": 1080,
        "format": "json",
    }
    try:
        res = requests.get(wiki_api, params=params, headers=HEADERS, timeout=15).json()
        for page in res.get("query", {}).get("pages", {}).values():
            info = page.get("imageinfo", [{}])[0]
            thumb_url = info.get("thumburl") or info.get("url")
            if thumb_url and info.get("width", 0) >= 600:
                if save_image(thumb_url, img_path, 25):
                    return img_path
    except Exception as e:
        print(f"Wikimedia search failed: {e}")

    styled_prompt = (
        "Editorial political cartoon caricature illustration, bold ink lines, "
        "expressive exaggerated features, vibrant news magazine art style, "
        f"vertical 9:16 composition, no text: {caricature_prompt}"
    )
    img_url = (
        "https://" + "image.pollinations.ai/prompt/"
        f"{urllib.parse.quote(styled_prompt, safe='')}"
        f"?width=1080&height=1920&nologo=true&seed={index + 42}"
    )
    for attempt in range(3):
        if save_image(img_url, img_path, 90):
            return img_path
        if attempt < 2:
            time.sleep(16)

    print(f"Scene {index}: using plain background")
    make_plain_background(img_path)
    return img_path

def create_thumbnail(bg_image_path, thumb_text, out_path="thumbnail.jpg"):
    img = Image.open(bg_image_path).convert("RGB").resize((W, H))
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 115))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 110)
    except Exception:
        font = ImageFont.load_default()
    words = thumb_text.upper().split()
    lines, cur = [], ""
    for w in words:
        if len(cur + " " + w) <= 14:
            cur = (cur + " " + w).strip()
        else:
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
    full_narration = " ".join(s["narration"] for s in story["scenes"])
    asyncio.run(make_voiceover(full_narration, "voice.mp3"))
    audio = AudioFileClip("voice.mp3")
    total_dur = audio.duration
    char_total = sum(len(s["narration"]) for s in story["scenes"])
    clips = []
    first_thumb_source = None
    for idx, scene in enumerate(story["scenes"]):
        seg_dur = max(2.0, (len(scene["narration"]) / char_total) * total_dur)
        path = fetch_visual(scene["search_query"], scene["caricature_prompt"], idx)
        if first_thumb_source is None:
            first_thumb_source = path
        raw = Image.open(path).convert("RGB")
        target_ratio = W / H
        src_ratio = raw.width / raw.height
        if src_ratio > target_ratio:
            new_w = int(raw.height * target_ratio)
            left = (raw.width - new_w) // 2
            raw = raw.crop((left, 0, left + new_w, raw.height))
        else:
            new_h = int(raw.width / target_ratio)
            top = (raw.height - new_h) // 2
            raw = raw.crop((0, top, raw.width, top + new_h))
        cropped_path = f"cropped_{idx}.jpg"
        raw.resize((W, H)).save(cropped_path)
        ic = (
            ImageClip(cropped_path)
            .set_duration(seg_dur)
            .resize(lambda t: 1 + 0.08 * (t / seg_dur))
            .set_position("center")
        )
        clips.append(ic)
    base_video = concatenate_videoclips(clips, method="compose").set_duration(total_dur)
    whisper = WhisperModel("tiny", device="cpu", compute_type="int8")
    segments, _ = whisper.transcribe("voice.mp3", word_timestamps=True)
    caption_clips = []
    for seg in segments:
        for word in seg.words:
            txt = (
                TextClip(
                    word.word.strip().upper(),
                    fontsize=88,
                    color="yellow",
                    font="DejaVu-Sans-Bold",
                    stroke_color="black",
                    stroke_width=5,
                )
                .set_position(("center", H * 0.72))
                .set_start(word.start)
                .set_duration(max(0.15, word.end - word.start))
            )
            caption_clips.append(txt)
    final = CompositeVideoClip([base_video] + caption_clips).set_audio(audio)
    final.write_videofile("final_news.mp4", fps=24, codec="libx264", audio_codec="aac", threads=4)
    create_thumbnail(first_thumb_source, story["thumbnail_text"], "thumbnail.jpg")

def check_telegram(res):
    # no raise_for_status(): its message would include the bot token
    if not res.ok:
        raise RuntimeError(f"Telegram error {res.status_code}: {res.text[:200]}")

def send_to_telegram(story):
    tg_base = "https://" + f"api.telegram.org/bot{TG_TOKEN}"
    caption = f"🎬 {story['title']}\n\n{story['hashtags']}"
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

if __name__ == "__main__":
    headlines = get_verified_news()
    story = generate_story_package(headlines)
    build_video(story)
    send_to_telegram(story)
