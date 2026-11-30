import html
import json
import os
import re
import hashlib
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import yt_dlp
from yt_dlp.utils import DownloadError
from dotenv import load_dotenv
import genanki
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from openai import OpenAI
from pydantic import BaseModel

load_dotenv()

LLM_API_KEY = os.getenv("LLM_API_KEY")  # optional fallback, users normally bring their own
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://openrouter.ai/api/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "google/gemini-2.5-flash")
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small")
MAX_MINUTES = int(os.getenv("MAX_MINUTES", "30"))

BASE_DIR = Path(__file__).parent
app = FastAPI(title="Video -> Deutsch")

_whisper = None


# ---------------------------------------------------------------- LLM helpers
class LLMConf(BaseModel):
    key: str
    model: str


def llm(system: str, user: str, conf: LLMConf) -> str:
    client = OpenAI(api_key=conf.key, base_url=LLM_BASE_URL)
    resp = client.chat.completions.create(
        model=conf.model,
        temperature=0.3,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
    )
    return (resp.choices[0].message.content or "").strip()


def parse_json(text: str) -> dict:
    """LLMs sometimes wrap JSON in ```json fences or add chatter. Grab the {...} part."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise HTTPException(502, "The model didn't return JSON. Try again or use a different model.")
    return json.loads(text[start : end + 1])


# --------------------------------------------------------- Step 1: transcript
def parse_vtt(vtt: str) -> str:
    """Turn a .vtt subtitle file into plain text (no timestamps, no repeated lines)."""
    lines: list[str] = []
    for raw in vtt.splitlines():
        line = raw.strip()
        if not line or line == "WEBVTT" or "-->" in line or line.isdigit():
            continue
        if line.startswith(("Kind:", "Language:", "NOTE", "STYLE", "REGION")):
            continue
        line = html.unescape(re.sub(r"<[^>]+>", "", line)).strip()  # drop <c>, <00:00:01.000> tags
        # YouTube auto-captions "roll": each line shows up 2-3 times in a row. Skip repeats.
        if line and line not in lines[-3:]:
            lines.append(line)
    return re.sub(r"\s+", " ", " ".join(lines)).strip()


def pick_track(info: Any):
    """Choose the best subtitle track: the video's ORIGINAL language, human-made if possible."""
    manual = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat"}
    auto = info.get("automatic_captions") or {}
    orig = (info.get("language") or "").split("-")[0]

    if orig:
        for k, v in manual.items():
            if k.split("-")[0] == orig:
                return k, v
    for k, v in auto.items():  # YouTube marks the real (non-translated) auto track as "xx-orig"
        if k.endswith("-orig"):
            return k.removesuffix("-orig"), v
    if orig and orig in auto:
        return orig, auto[orig]
    if manual:
        return next(iter(manual.items()))
    return None


def transcribe_audio(url: str) -> tuple[str, str]:
    """Fallback when there are no subtitles: download audio, run Whisper locally."""
    global _whisper
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise HTTPException(
            400,
            "This video has no subtitles. To handle it, install the audio fallback: "
            "pip install faster-whisper",
        )
    with tempfile.TemporaryDirectory() as tmp:
        opts: Any = {"format": "bestaudio/best", "outtmpl": f"{tmp}/audio.%(ext)s",
                     "quiet": True, "noplaylist": True}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            path = ydl.prepare_filename(info)
        if _whisper is None:
            _whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
        segments, winfo = _whisper.transcribe(path, vad_filter=True)
        text = " ".join(s.text.strip() for s in segments)
    return text, winfo.language


def get_transcript(url: str) -> dict:
    try:
        opts: Any = {"quiet": True, "skip_download": True, "noplaylist": True}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            duration = info.get("duration") or 0
            if duration > MAX_MINUTES * 60:
                raise HTTPException(
                    400, f"Video is {duration // 60} min. Limit is {MAX_MINUTES} min (change MAX_MINUTES in .env)."
                )
            track = pick_track(info)
            if track:
                lang, entries = track
                vtt = next((e for e in entries if e.get("ext") == "vtt"), None)
                if vtt:
                    text = parse_vtt(ydl.urlopen(vtt["url"]).read().decode("utf-8", "replace"))
                    if len(text) > 30:
                        return {"title": info.get("title"), "language": lang,
                                "transcript": text, "source": "subtitles"}
        text, lang = transcribe_audio(url)
        return {"title": info.get("title"), "language": lang, "transcript": text, "source": "whisper"}
    except DownloadError as e:
        raise HTTPException(400, f"Couldn't read that video link: {e}")


# ------------------------------------------------------- Step 2: translation
def split_text(text: str, size: int = 5000) -> list[str]:
    """Cut long transcripts into pieces, preferably at sentence ends.
    (Auto-captions often have no punctuation, so we also cut hard if a piece gets too long.)"""
    pieces, cur = [], []
    length = 0
    for word in text.split():
        cur.append(word)
        length += len(word) + 1
        if (length > size and word[-1] in ".!?") or length > size * 1.3:
            pieces.append(" ".join(cur))
            cur, length = [], 0
    if cur:
        pieces.append(" ".join(cur))
    return pieces


TRANSLATE_PROMPT = (
    "You translate video transcripts into natural, everyday spoken German - the way a native "
    "speaker would actually say it, not stiff word-for-word German. Use 'du' unless the speaker "
    "is clearly formal. Fix obvious transcription glitches and add punctuation. "
    "Return ONLY the German text, split into short readable paragraphs."
)


def to_german(transcript: str, lang: str, conf: LLMConf) -> str:
    if lang.lower().startswith("de"):
        return transcript  # already German, nothing to translate
    pieces = split_text(transcript)
    with ThreadPoolExecutor(max_workers=4) as pool:  # translate pieces in parallel
        results = pool.map(lambda p: llm(TRANSLATE_PROMPT, p, conf), pieces)
    return "\n\n".join(results)


# --------------------------------------------------- Step 3: learning material
LEARN_PROMPT = """You are a German coach for a learner at level {level} (CEFR) whose explanation language is English.
From the German text below, pick learning material that ACTUALLY APPEARS in the text (base form is fine),
slightly above the learner's level, useful for everyday SPEAKING. Skip trivial words (ich, und, gut...).

Return ONLY JSON in this exact shape:
{{
  "summary": "2-3 sentence English summary of the video",
  "words": [
    {{"de": "der Termin", "extra": "die Termine", "en": "appointment", "example": "short German sentence"}}
  ],
  "chunks": [
    {{"de": "eine Entscheidung treffen", "type": "Nomen-Verb-Verbindung", "en": "to make a decision", "example": "short German sentence"}}
  ],
  "phrases": [
    {{"de": "Was hältst du davon?", "en": "What do you think about it?", "use": "when to say it, one short line"}}
  ]
}}

Rules:
- words: 10-15. Nouns ALWAYS with article (der/die/das) and plural in "extra".
  Verbs: infinitive in "de", Perfekt form in "extra" (e.g. "hat gehabt", "ist gefahren").
  Adjectives/others: "extra" = "".
- chunks: 8-12 multi-word pieces. "type" is one of:
  "Nomen-Verb-Verbindung", "Verb + Präposition" (e.g. sich freuen auf + Akk), "Präfixverb" (e.g. annehmen),
  "Redewendung", "Konnektor", "Kollokation". For "Verb + Präposition" include the case (Akk/Dat) in "de".
- phrases: 5-8 full sentences or sentence starters a learner can reuse in conversation.

German text:
{text}"""


def learning_material(german: str, level: str, conf: LLMConf) -> dict:
    prompt = LEARN_PROMPT.format(level=level, text=german[:15000])
    return parse_json(llm("You output strict JSON only.", prompt, conf))


# ------------------------------------------------------------------- the API
class Request(BaseModel):
    url: str
    level: str = "B1"


@app.get("/api/config")
def config():
    """Tells the page whether it must ask the user for a key."""
    return {"server_has_key": bool(LLM_API_KEY), "default_model": LLM_MODEL}


@app.post("/api/process")
def process(
    req: Request,
    x_api_key: str | None = Header(default=None),
    x_model: str | None = Header(default=None),
):
    key = (x_api_key or "").strip() or LLM_API_KEY
    if not key:
        raise HTTPException(401, "No API key yet. Add your OpenRouter key in ⚙️ Settings.")
    conf = LLMConf(key=key, model=(x_model or "").strip() or LLM_MODEL)

    t = get_transcript(req.url.strip())
    german = to_german(t["transcript"], t["language"], conf)
    learn = learning_material(german, req.level, conf)
    return {**t, "german": german, "learn": learn}


# ----------------------------------------------------------------- Anki deck
def stable_id(text: str) -> int:
    """Anki needs fixed numeric IDs. Same name -> same ID, so re-imports update instead of duplicating."""
    return int(hashlib.sha1(text.encode()).hexdigest()[:8], 16)


ANKI_MODEL = genanki.Model(
    stable_id("video-deutsch-model-v1"),
    "Video-Deutsch",
    fields=[{"name": n} for n in ("German", "Extra", "Type", "English", "Example", "Source")],
    templates=[{
        "name": "German -> English",
        "qfmt": "<div class=type>{{Type}}</div><div class=de>{{German}}</div><div class=extra>{{Extra}}</div>",
        "afmt": "{{FrontSide}}<hr id=answer><div class=en>{{English}}</div>"
                "<div class=ex>{{Example}}</div><div class=src>{{Source}}</div>",
    }],
    css=".card{font-family:system-ui,sans-serif;text-align:center;font-size:20px;padding:12px}"
        ".de{font-size:28px;font-weight:600}.type{font-size:13px;color:#a07400}"
        ".extra{color:#777;font-size:16px}.en{font-size:22px}.ex{font-style:italic;color:#444;margin-top:8px}"
        ".src{font-size:12px;color:#999;margin-top:10px}",
)


class AnkiItem(BaseModel):
    de: str
    extra: str = ""
    type: str = ""
    en: str = ""
    example: str = ""
    source: str = ""


class AnkiRequest(BaseModel):
    name: str
    items: list[AnkiItem]


@app.post("/api/anki")
def anki(req: AnkiRequest):
    deck = genanki.Deck(stable_id("deck:" + req.name), req.name)
    for it in req.items:
        fields = [html.escape(v, quote=False) for v in (it.de, it.extra, it.type, it.en, it.example, it.source)]
        # guid from the German text -> importing again updates the card instead of adding a copy
        deck.add_note(genanki.Note(model=ANKI_MODEL, fields=fields, guid=genanki.guid_for(it.de.lower())))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "deck.apkg"
        genanki.Package(deck).write_to_file(path)
        data = path.read_bytes()
    return Response(data, media_type="application/octet-stream")


# Serve the web page (must come after the API routes)
app.mount("/", StaticFiles(directory=BASE_DIR / "static", html=True), name="static")