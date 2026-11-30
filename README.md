# Deutsch learning made easier 

<img width="977" height="728" alt="image" src="https://github.com/user-attachments/assets/a4a60cd9-0025-42b3-8e34-8c9a48441722" />

Learn German from any video. Paste a link, and you get:

- **the video translated into natural spoken German**
- **words** with der/die/das + plural, and verbs with their Perfekt form
- **chunks**: Nomen-Verb-Verbindungen, verbs with prepositions (+ case), prefix verbs, connectors…
- **phrases** you can reuse when you speak

Everything you learn is **saved automatically** in one growing list with no duplicates.
You can **search** it, **delete** items, and **download Anki decks** for one video or for everything.

No account and no database: your list lives in your own browser (`localStorage`).


## Features

| Tab | What you can do |
|---|---|
| **Translate** | Paste a link, pick your level (A2–C1), and get the German version + learning cards. Click a card to reveal its meaning. |
| **My list** | Every word, chunk and phrase from all your videos, merged with no duplicates. Search, filter, sort, hide meanings to quiz yourself, delete, and export as an Anki deck or CSV. |
| **Videos** | Your history. Re-open a video, download its Anki deck, or delete it. |
| **Settings** | Your OpenRouter API key, the model to use, and backup / restore / delete everything. |

## Setup

You need Python 3.10+ and an [OpenRouter API key](https://openrouter.ai/keys). The key goes into the
app's Settings page, not into the code.

```bash
git clone https://github.com/vsdoe/video-deutsch.git
cd video-deutsch
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app:app --reload
```

Open **http://localhost:8000**, go to ⚙️ **Settings**, paste your key, and start translating.

### Recommended extras

- **[Deno](https://deno.com)**: YouTube needs it to work properly with yt-dlp.
  `curl -fsSL https://deno.land/install.sh | sh` (macOS/Linux)
- **Videos without subtitles**: `pip install faster-whisper "av<19"` transcribes the audio on your computer.

## How it works

1. **[yt-dlp](https://github.com/yt-dlp/yt-dlp)** fetches the video's subtitles in their original language.
   If there are none, it downloads the audio and **faster-whisper** turns it into text.
2. An LLM (through OpenRouter) translates the text into everyday German. Long videos are cut into pieces
   and translated in parallel. German videos skip this step.
3. A second LLM call picks words, chunks and phrases that fit your level.
4. The browser merges the new items into your list. "Auf jeden Fall!" and "auf jeden fall" count as the same item.
5. Anki decks are built by the server with **[genanki](https://github.com/kerrickstaley/genanki)**.
   Re-importing a deck **updates** the cards instead of creating duplicates.

## Privacy

- Your API key is saved **only in your browser**. Each request sends it to the app's server, which passes it to OpenRouter. It is never stored on the server or written to logs.
- Your word list and videos stay in your browser. Use ⚙️ Settings → **Export backup** from time to time,
  because clearing browser data deletes them.
- If you host this for other people, they're trusting your server with their key. Use HTTPS.

