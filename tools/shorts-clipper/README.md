# Shorts Clip Factory

One long video in, 100 vertical clips out — each one a finished, upload-ready
MP4 with word-by-word karaoke captions burned in, a hook headline, a progress
bar, loudness-normalised audio, plus its own title, description, hashtags and
`.srt`.

```
clip_001.mp4   1080×1920 · H.264 · AAC · 30 fps · YouTube-ready
clip_001.srt   matching subtitle file
clip_001.txt   title + description + tags, ready to paste
clips.csv      all 100 clips, one row each (bulk-upload friendly)
clips.json     same, structured
index.html     review gallery: play, copy metadata, download
plan.md        every clip with its timestamp and transcript
```

| Vertical (`--layout blur`) | Landscape (`--aspect 16:9 --layout crop`) |
| --- | --- |
| ![9:16](preview/vertical-9x16.png) | ![16:9](preview/landscape-16x9.png) |

---

## 60-second quickstart

```bash
cd tools/shorts-clipper
python3 -m pip install -r requirements.txt        # yt-dlp (ffmpeg via brew/apt also fine)

# straight from a YouTube URL — downloads video + auto-captions, cuts 100 clips
python3 clipper.py --url "https://www.youtube.com/watch?v=XXXXXXXXXXX" --count 100

# or from files you already have (fully offline)
python3 clipper.py --video talk.mp4 --subs talk.srt --count 100

# check the plan + metadata before spending render time
python3 clipper.py --video talk.mp4 --subs talk.srt --count 100 --plan-only

# review
cd clips && python3 -m http.server 8080     # → http://localhost:8080
```

Then upload. If you want to batch it programmatically, see
[Bulk upload](#bulk-upload-youtube-data-api) — read the quota note first.

Requires Python 3.10+ and ffmpeg with libass (every current brew/apt build has it).
If ffmpeg is missing, `pip install imageio-ffmpeg` provides a static binary and the
script picks it up automatically.

---

## Getting the source and captions

**With yt-dlp (what `--url` does for you):**

```bash
yt-dlp -f "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080]" --merge-output-format mp4 \
       --write-auto-subs --write-subs --sub-langs "en.*" --sub-format vtt \
       -o "source.%(ext)s" "https://www.youtube.com/watch?v=XXXXXXXXXXX"
```

YouTube auto-captions (`.vtt`) carry **per-word timestamps**, and the tool reads them
directly — that is the most accurate timing source available and it gives the
tightest karaoke sync. Hand-made `.srt` files also work; word times are then
distributed inside each cue proportionally to word length.

**No subtitles at all?** `pip install faster-whisper` and the tool transcribes the
audio itself with word timestamps (`--whisper-model small` by default).

> Private, age-restricted or members-only videos need cookies:
> `yt-dlp --cookies-from-browser chrome ...` — export `cookies.txt` and add
> `--cookies cookies.txt` to the download, or just download with yt-dlp yourself
> and pass `--video`.

---

## How clips are chosen

The tool does not slide a fixed window blindly:

1. Sentences are found from cue boundaries and punctuation.
2. Every sentence start in the video is expanded into 1–4 sentence windows.
3. Each window is scored on hook strength (question / "you" / "most people" /
   numbers / power words), substance, lexical variety and a clean exit.
4. The timeline is divided into `--count` zones and the best non-overlapping clip
   per zone wins, so 100 clips come from the **whole** video — not 100 clips from
   minute three — and no two clips overlap.
5. Filler openers ("so…", "um…") are penalised, so clips start on a real sentence.

If your video is short you get fewer than 100 clips and a warning telling you
which knob to turn. Roughly: **25 seconds of source per clip**, so 100 clips needs
about 45 minutes of talking.

---

## Every flag that matters

### Source
| Flag | Default | Meaning |
| --- | --- | --- |
| `--url` | – | YouTube (or any yt-dlp supported) URL |
| `--video` | – | local video file |
| `--subs` | – | local `.srt` / `.vtt` captions |
| `--sub-lang` | `en.*` | subtitle language for `--url` |
| `--max-height` | `1080` | download resolution cap |
| `--whisper-model` | `small` | faster-whisper model when no subs exist |

### Output
| Flag | Default | Meaning |
| --- | --- | --- |
| `--count` | `100` | target number of clips |
| `--out` | `./clips` | output folder |
| `--limit` | `0` (all) | render only N clips — handy for a style test |
| `--plan-only` | off | write plan/metadata, render nothing |
| `--aspect` | `9:16` | `9:16` `16:9` `1:1` `4:5` |
| `--layout` | `blur` | `blur` = whole frame on a blurred bed · `crop` = fill the frame |
| `--crop-focus` | `0.5` | `0` = left … `1` = right (with `--layout crop`) |

### Segmentation
| Flag | Default | Meaning |
| --- | --- | --- |
| `--clip-min` / `--clip-max` | `15` / `30` | clip length window in seconds |
| `--overlap` | `0` | allowed overlap between clips |

### Captions
| Flag | Default | Meaning |
| --- | --- | --- |
| `--font` | `Anton` | installed font family — see [Fonts](#fonts) |
| `--font-dir` | – | folder with extra `.ttf`/`.otf` files for libass |
| `--caption-size` | `96` | font size authored for a 1920-tall frame (scaled per aspect) |
| `--caption-words` / `--caption-chars` | `3` / `18` | words and characters per caption line |
| `--caption-color` | `&H0032F3C9&` | active-word colour, ASS `&HBBGGRR&` |
| `--caption-margin` | `400` | distance from bottom — keeps clear of Shorts UI |
| `--no-caption-uppercase` | – | keep original casing |
| `--hook-titles` / `--no-hook-titles` | on | headline at the top for the first ~2.6 s |
| `--progress-bar` / `--no-progress-bar` | on | lime progress bar along the bottom |

### Encoding
`--crf 20` (lower = better/larger), `--preset veryfast`, `--fps 30`, `--ffmpeg PATH`.

### Metadata
`--tags "startup,habits"` adds fixed tags to every clip;
`--hashtags "#Shorts"` sets the always-included hashtag.

---

## Fonts

`--font` takes a font **installed on your machine** (`Anton`, `Montserrat`,
`Arial Black`, `Impact`…). Anton is the classic Shorts look and is free from
Google Fonts; download `Anton-Regular.ttf`, then either install it, or keep it in
a folder and pass `--font-dir ./fonts`. If the font is missing, libass silently
falls back to its default sans — the render still works, it just looks generic.

---

## What you get per clip

`clip_007.txt`:

```
TITLE:
Nobody tells you that shipping beats planning #Shorts

DESCRIPTION:
Nobody tells you that shipping beats planning and that is the whole point.

Clip from "How I ship every week" by Some Channel.

#Shorts #shipping #planning #point

TAGS:
shipping, planning, point, nobody, tells, whole
```

Title ≤ 100 chars with `#Shorts`, description carries the transcript, a credit
line, and hashtags. Every clip is indexed `clip_001…clip_100` so the CSV maps
1:1 onto a bulk upload.

---

## Bulk upload (YouTube Data API)

`upload_to_youtube.py` reads `clips.csv` and inserts each clip:

```bash
python3 -m pip install google-api-python-client google-auth-oauthlib
# one-time: Google Cloud project → enable "YouTube Data API v3" →
#           create OAuth client (Desktop) → save client_secret.json here
python3 upload_to_youtube.py --csv clips/clips.csv --privacy unlisted
python3 upload_to_youtube.py --csv clips/clips.csv --privacy private --limit 3   # trial run
```

**Quota reality check:** an upload costs **1600 quota units** and a fresh project
gets **10,000 per day** — that is **6 uploads a day**, not 100. Options: request a
quota increase in Google Cloud, upload from the YouTube Studio web UI in batches,
or spread the batch over ~16 days. `--privacy unlisted` is the sane default while
you check each clip.

---

## Cost, size, time

Measured on a 2-core sandbox with a 15 s clip, `--preset veryfast --crf 20`:

| | |
| --- | --- |
| Render | ~6 s per 15 s clip (real footage is slower — budget 10–20 s) |
| 100 clips | ~15–30 minutes, single process |
| File size | ~2–6 MB per 15 s clip at CRF 20 (≈300–600 MB for 100) |

Run it sequentially; each clip is an independent ffmpeg process, so nothing
explodes in memory. Interrupting is safe — rerun with `--limit` or delete the
clips you already have.

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `yt-dlp not found` | `python3 -m pip install -U yt-dlp` |
| Download fails / 403 | Video is private, region-locked or age-gated — pass cookies, or download manually and use `--video` |
| `Could not find any clip of 15–30s` | Captions have no sentence boundaries — try `--clip-min 12 --clip-max 40` |
| `only N non-overlapping clips fit` | Video is too short for `--count 100`; lower `--clip-min`, allow `--overlap 1.5`, or use a longer video |
| Captions missing | No `.srt`/`.vtt` found → `pip install faster-whisper` |
| Captions look plain | Install the Anton font (see [Fonts](#fonts)) |
| Wrong word highlighted | Your `.srt` is coarse; use YouTube's `.vtt` auto-captions (word-level) or whisper |
| `Error initializing filter 'ass'` | ffmpeg built without libass → install a full build (`brew install ffmpeg` / `apt install ffmpeg`) |
| Text clipped at the sides | Fewer `--caption-words`, smaller `--caption-size` |

---

## Verify your install

```bash
python3 selftest.py
```

Checks caption parsing (SRT + YouTube VTT word timings), 100-clip planning across
a 45-minute talk (non-overlap, duration window, timeline spread), metadata rules
and ASS generation. No video, network or ffmpeg required.
