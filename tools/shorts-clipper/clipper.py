#!/usr/bin/env python3
"""
Shorts Clip Factory
===================

Turn one long video (a YouTube URL, or a local file) into N ready-to-upload
vertical clips (default 100) with burned-in word-by-word karaoke captions,
a hook title, a progress bar, loudness-normalised audio, plus per-clip
title / description / hashtags / .srt files.

Examples
--------
  # straight from YouTube (needs yt-dlp + network access to youtube.com)
  python3 clipper.py --url "https://www.youtube.com/watch?v=XXXXXXXXXXX" --count 100

  # from files you already have (works fully offline)
  python3 clipper.py --video talk.mp4 --subs talk.srt --count 100

  # see the plan + metadata first, render nothing
  python3 clipper.py --video talk.mp4 --subs talk.srt --count 100 --plan-only

  # quick taste: 3 clips, then open clips/index.html
  python3 clipper.py --video talk.mp4 --subs talk.srt --count 100 --limit 3

Outputs (default ./clips)
-------------------------
  clip_001.mp4  ... 1080x1920 H.264/AAC, YouTube-ready
  clip_001.srt  ... matching subtitle file
  clip_001.txt  ... title + description + tags, paste-and-post
  clips.csv / clips.json / index.html
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Iterable, Sequence

# --------------------------------------------------------------------------- #
# ffmpeg discovery
# --------------------------------------------------------------------------- #

ASPECT_DIMS = {
    "9:16": (1080, 1920),
    "16:9": (1920, 1080),
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
}


def find_ffmpeg(explicit: str | None = None) -> str:
    """System ffmpeg first, then the static build shipped by imageio-ffmpeg."""
    if explicit:
        return explicit
    env = os.environ.get("FFMPEG_BIN")
    if env and Path(env).exists():
        return env
    system = shutil.which("ffmpeg")
    if system:
        return system
    try:  # pip install imageio-ffmpeg
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    sys.exit(
        "ffmpeg not found.\n"
        "  macOS:         brew install ffmpeg\n"
        "  Ubuntu/Debian: sudo apt install ffmpeg\n"
        "  anywhere:      pip install imageio-ffmpeg\n"
    )


def run(cmd: Sequence[str], cwd: Path | None = None, quiet: bool = True) -> subprocess.CompletedProcess:
    if not quiet:
        print("  $", " ".join(str(c) for c in cmd)[:300])
    proc = subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE if quiet else None,
        stderr=subprocess.PIPE if quiet else None,
        text=True,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()[-12:]
        raise RuntimeError("command failed:\n  " + " ".join(str(c) for c in cmd) + "\n" + "\n".join(detail))
    return proc


# --------------------------------------------------------------------------- #
# Source acquisition
# --------------------------------------------------------------------------- #

@dataclass
class Source:
    video: Path
    subs: Path | None
    title: str
    duration: float
    channel: str = ""


def probe_duration(ffmpeg: str, path: Path) -> float:
    ffprobe = shutil.which("ffprobe") or str(Path(ffmpeg).with_name("ffprobe"))
    if Path(ffprobe).exists():
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True,
        )
        try:
            return float(proc.stdout.strip())
        except ValueError:
            pass
    proc = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", proc.stderr)
    if match:
        h, m, s = match.groups()
        return int(h) * 3600 + int(m) * 60 + float(s)
    return 0.0


def fetch_youtube(url: str, work: Path, subs_lang: str, max_height: int) -> Source:
    binary = shutil.which("yt-dlp")
    if binary is None:
        try:
            import yt_dlp  # noqa: F401
        except Exception:
            sys.exit("yt-dlp not found. Install it with:  pip install -U yt-dlp")
        binary = [sys.executable, "-m", "yt_dlp"]
    else:
        binary = [binary]
    work.mkdir(parents=True, exist_ok=True)
    cmd = list(binary) + [
        "-f", f"bv*[height<={max_height}][ext=mp4]+ba[ext=m4a]/b[height<={max_height}]/b",
        "--merge-output-format", "mp4",
        "--write-auto-subs", "--write-subs",
        "--sub-langs", subs_lang, "--sub-format", "vtt/srt/best",
        "--write-info-json",
        "--no-playlist", "--restrict-filenames",
        "-o", str(work / "source.%(ext)s"),
        url,
    ]
    print("→ downloading source (yt-dlp)…")
    run(cmd, quiet=False)

    video = next(iter(sorted(work.glob("source.mp4"))), None) or next(iter(sorted(work.glob("source.*"))), None)
    if video is None:
        sys.exit("yt-dlp did not produce a video file.")
    subs = next(iter(sorted(work.glob("source*.vtt"))), None) or next(iter(sorted(work.glob("source*.srt"))), None)

    title, channel = video.stem, ""
    info_path = next(iter(work.glob("source*.info.json")), None)
    if info_path:
        try:
            info = json.loads(info_path.read_text(encoding="utf-8"))
            title = info.get("title") or title
            channel = info.get("uploader") or info.get("channel") or ""
        except Exception:
            pass
    return Source(video=video, subs=subs, title=title, duration=0.0, channel=channel)


def local_source(video: Path, subs: Path | None) -> Source:
    if not video.exists():
        sys.exit(f"video not found: {video}")
    return Source(video=video, subs=subs, title=video.stem, duration=0.0)


# --------------------------------------------------------------------------- #
# Captions → word-level timings
# --------------------------------------------------------------------------- #

@dataclass
class Word:
    text: str
    start: float
    end: float
    cue_end: bool = False   # last word of a subtitle cue (a natural pause)

    @property
    def dur(self) -> float:
        return max(0.01, self.end - self.start)


@dataclass
class Cue:
    start: float
    end: float
    text: str


TIMESTAMP = re.compile(r"(\d+):(\d{1,2}):(\d{1,2})[.,](\d{1,3})")
WORD_TAG = re.compile(r"<(\d{2}:\d{2}:\d{2}[.,]\d{3})>")
TAG_STRIP = re.compile(r"<[^>]+>|\{[^}]*\}")


def _seconds(stamp: str) -> float:
    m = TIMESTAMP.search(stamp)
    if not m:
        return 0.0
    h, mi, s, ms = m.groups()
    return int(h) * 3600 + int(mi) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000.0


def parse_subtitles(path: Path) -> list[Cue]:
    raw = path.read_text(encoding="utf-8", errors="replace").replace("\r", "")
    blocks = re.split(r"\n{2,}", raw)
    cues: list[Cue] = []
    for block in blocks:
        lines = [ln for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        timing_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if timing_idx is None:
            continue
        left, _, right = lines[timing_idx].partition("-->")
        start, end = _seconds(left), _seconds(right)
        body = " ".join(lines[timing_idx + 1:])
        # YouTube auto-captions repeat the previous line; keep unique text only.
        if not body.strip():
            continue
        cues.append(Cue(start=start, end=max(end, start + 0.2), text=body))
    cues.sort(key=lambda c: c.start)
    # de-duplicate rolling captions (auto-subs repeat lines)
    deduped: list[Cue] = []
    seen: set[str] = set()
    for cue in cues:
        key = TAG_STRIP.sub("", cue.text).strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(cue)
    return deduped


def words_from_vtt_autosubs(path: Path) -> list[Word]:
    """
    YouTube auto-captions carry inline <00:00:01.234> word timings — use them
    verbatim, they are the most accurate timing source available.
    """
    raw = path.read_text(encoding="utf-8", errors="replace").replace("\r", "")
    words: list[Word] = []
    for block in re.split(r"\n{2,}", raw):
        lines = [ln for ln in block.split("\n") if ln.strip()]
        timing_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if timing_idx is None:
            continue
        left, _, right = lines[timing_idx].partition("-->")
        block_end = _seconds(right)
        body = " ".join(lines[timing_idx + 1:])
        if "<" not in body:
            continue
        parts = WORD_TAG.split(body)
        # parts: [text, stamp, text, stamp, ...]
        stamps = [None] + parts[1::2]
        texts = parts[0::2]
        for i, chunk in enumerate(texts):
            clean = TAG_STRIP.sub(" ", chunk)
            clean = re.sub(r"\s+", " ", clean).strip()
            if not clean:
                continue
            start = _seconds(stamps[i]) if stamps[i] else (words[-1].end if words else 0.0)
            nxt = _seconds(stamps[i + 1]) if i + 1 < len(stamps) and stamps[i + 1] else block_end
            for w in clean.split(" "):
                words.append(Word(text=w, start=start, end=nxt))
    return words


def words_from_cues(cues: list[Cue], duration: float, wpm: float = 165.0) -> list[Word]:
    """
    Distribute each cue's words across the cue span, weighted by word length.
    Cue boundaries are sentence-ish pauses, which is what we need for cutting.
    """
    words: list[Word] = []
    prev_end = 0.0
    for cue in cues:
        text = TAG_STRIP.sub(" ", cue.text)
        text = re.sub(r"\s+", " ", text).strip()
        if not text:
            continue
        tokens = [t for t in text.split(" ") if t]
        start = max(cue.start, prev_end)
        end = max(cue.end, start + 0.25)
        # If the cue is suspiciously long for its text, cap to a natural reading rate.
        max_span = max(1.2, len(tokens) / (wpm / 60.0) * 1.9)
        if end - start > max_span:
            end = start + max_span
        weights = [max(2.0, len(re.sub(r"[^\w]", "", t)) or 3.0) + 1.4 for t in tokens]
        total = sum(weights)
        cursor = start
        for i, (tok, w) in enumerate(zip(tokens, weights)):
            span = (end - start) * (w / total)
            w_start = cursor
            w_end = cursor + span
            if i == len(tokens) - 1:
                w_end = end
            words.append(Word(text=tok, start=round(w_start, 3), end=round(w_end, 3), cue_end=(i == len(tokens) - 1)))
            cursor = w_end
        prev_end = end
    return words


def transcribe_whisper(video: Path, model_size: str) -> list[Word]:
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except Exception:
        sys.exit(
            "No subtitles found. Either pass --subs file.srt/.vtt, "
            "or install offline transcription:  pip install faster-whisper"
        )
    print(f"→ transcribing with faster-whisper ({model_size})…")
    model = WhisperModel(model_size, device="auto", compute_type="int8")
    segments, _ = model.transcribe(str(video), word_timestamps=True, vad_filter=True)
    words: list[Word] = []
    for seg in segments:
        ws = list(seg.words or [])
        for i, w in enumerate(ws):
            words.append(
                Word(
                    text=w.word.strip(),
                    start=float(w.start),
                    end=float(w.end),
                    cue_end=(i == len(ws) - 1),
                )
            )
    return [w for w in words if w.text]


def build_words(source: Source, ffmpeg: str, whisper_model: str) -> list[Word]:
    if source.subs and source.subs.exists():
        print(f"→ captions: {source.subs.name}")
        if source.subs.suffix.lower() == ".vtt":
            words = words_from_vtt_autosubs(source.subs)
            if len(words) > 20:
                print(f"   using {len(words)} inline word timings")
                return words
        cues = parse_subtitles(source.subs)
        if cues:
            print(f"   using {len(cues)} cues → word timings")
            return words_from_cues(cues, source.duration)
    return transcribe_whisper(source.video, whisper_model)


# --------------------------------------------------------------------------- #
# Segmentation
# --------------------------------------------------------------------------- #

FILLER_START = {"so", "and", "but", "um", "uh", "yeah", "okay", "like", "anyway", "right", "now"}
HOOK_STARTERS = {
    "how", "why", "what", "when", "the", "this", "that", "you", "your", "most",
    "nobody", "everyone", "stop", "never", "always", "if", "here", "imagine",
}
POWER_WORDS = {
    "secret", "truth", "mistake", "mistakes", "never", "always", "best", "worst",
    "money", "free", "fast", "easy", "proof", "because", "actually", "nobody",
    "everyone", "you", "your", "how", "why", "biggest", "first", "one", "zero",
    "million", "billion", "years", "learned", "failed", "won", "rich", "growth",
    "framework", "system", "step", "instantly", "simple", "proven",
}


@dataclass
class ClipPlan:
    index: int
    start: float
    end: float
    text: str
    score: float
    words: list[Word] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return self.end - self.start


def is_sentence_end(words: Sequence[Word], i: int) -> bool:
    """
    A real sentence end: terminal punctuation, or a clear pause before a
    mid-sentence cue split (auto-captions break lines every few words, so cue
    ends alone are not trustworthy).
    """
    if i + 1 >= len(words):
        return True
    w, nxt = words[i], words[i + 1]
    if re.search(r"[.!?][\"')\]]?$", w.text):
        return True
    gap = nxt.start - w.end
    if gap >= 0.55:
        return True
    if gap >= 0.30 and re.match(r"[A-Z0-9\u2018\u201c\"']", nxt.text):
        return True
    return False


def sentence_starts(words: list[Word]) -> list[int]:
    starts = [0]
    for i in range(len(words) - 1):
        if is_sentence_end(words, i):
            starts.append(i + 1)
    return [i for i in starts if i < len(words)]


def clean_span_text(words: Sequence[Word]) -> str:
    text = " ".join(w.text for w in words)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    return text


def score_span(span: Sequence[Word], min_dur: float, max_dur: float, ends_clean: bool = False) -> float:
    if not span:
        return -1.0
    dur = span[-1].end - span[0].start
    if dur < min_dur or dur > max_dur:
        return -1.0
    text = clean_span_text(span)
    tokens = [re.sub(r"[^\w']", "", w.text.lower()) for w in span]
    tokens = [t for t in tokens if t]
    if len(tokens) < 12:
        return -1.0

    score = 0.0
    first = tokens[0]
    if first in HOOK_STARTERS:
        score += 1.1
    if first in FILLER_START:
        score -= 0.9
    if re.match(r"[A-Z0-9]", span[0].text):
        score += 0.2
    if "?" in text:
        score += 0.7
    score += sum(1.0 for t in set(tokens) if t in POWER_WORDS) * 0.32
    score += min(1.0, len(set(tokens)) / max(1, len(tokens)) * 0.6)   # variety
    if any(ch.isdigit() for ch in text):
        score += 0.35
    score += min(0.6, len(tokens) / 70.0)                            # substance
    if re.search(r"(um|uh|erm)\b", text.lower()):
        score -= 0.5
    if ends_clean:
        score += 0.9                                                 # clean exit
    elif re.search(r"[.!?]$", span[-1].text):
        score += 0.3
    if dur < min_dur + 3:
        score += 0.15                                                # punchy
    return round(score, 3)


def plan_clips(words: list[Word], count: int, min_dur: float, max_dur: float,
               overlap: float = 0.0, candidates_per_start: int = 4) -> list[ClipPlan]:
    """
    Greedy high-score + non-overlap selection, biased to spread clips across the
    whole video so a 2-hour podcast does not produce 100 clips from minute 3.
    """
    heads = sentence_starts(words)
    scored: list[ClipPlan] = []
    for h in heads:
        for k in range(1, candidates_per_start + 1):
            span_start = h
            # walk forward until we have k sentence-ish chunks inside the window
            pieces = 0
            j = span_start
            clean = False
            while j < len(words) and words[j].end - words[span_start].start <= max_dur:
                if is_sentence_end(words, j):
                    pieces += 1
                    if pieces == k:
                        clean = True
                        break
                j += 1
            if j >= len(words):
                continue
            if not clean:
                # back off to the last real sentence end that still honours --clip-min
                for back in range(j, span_start, -1):
                    if is_sentence_end(words, back) and words[back].end - words[span_start].start >= min_dur:
                        j, clean = back, True
                        break
            span = words[span_start:j + 1]
            s = score_span(span, min_dur, max_dur, ends_clean=clean)
            if s <= 0:
                continue
            scored.append(
                ClipPlan(index=-1, start=round(span[0].start, 3), end=round(span[-1].end, 3),
                         text=clean_span_text(span), score=s, words=list(span))
            )

    if not scored:
        sys.exit(
            "Could not find any clip of %.0f–%.0fs with clean sentence boundaries. "
            "Try --clip-min 12 --clip-max 35." % (min_dur, max_dur)
        )

    scored.sort(key=lambda c: c.score, reverse=True)
    video_end = max(w.end for w in words)

    # Bucketed selection: divide the timeline into `count` zones and take the best
    # available clip per zone, then relax if zones run dry.
    chosen: list[ClipPlan] = []
    taken = [False] * len(scored)

    def conflicts(c: ClipPlan) -> bool:
        for other in chosen:
            if c.start < other.end - overlap and other.start < c.end - overlap:
                return True
        return False

    for zone in range(count):
        lo = video_end * zone / count
        hi = video_end * (zone + 1) / count
        best_idx = None
        best_score = -1e9
        for idx, cand in enumerate(scored):
            if taken[idx] or conflicts(cand):
                continue
            if not (cand.start >= lo and cand.start < hi):
                continue
            if cand.score > best_score:
                best_score, best_idx = cand.score, idx
        if best_idx is None:
            continue
        taken[best_idx] = True
        chosen.append(scored[best_idx])

    if len(chosen) < count:
        for idx, cand in enumerate(scored):
            if len(chosen) >= count:
                break
            if taken[idx] or conflicts(cand):
                continue
            taken[idx] = True
            chosen.append(cand)

    chosen.sort(key=lambda c: c.start)
    chosen = chosen[:count]
    for i, clip in enumerate(chosen, start=1):
        clip.index = i
    return chosen


# --------------------------------------------------------------------------- #
# Metadata
# --------------------------------------------------------------------------- #

STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "you", "your", "have", "from",
    "they", "will", "what", "when", "how", "why", "are", "was", "were", "but",
    "not", "can", "just", "like", "about", "into", "them", "then", "than",
    "there", "here", "because", "would", "could", "should", "really", "very",
    "much", "some", "more", "most", "got", "get", "going", "gonna", "it's",
    "i'm", "don't", "doesn't", "didn't", "let's", "we're", "you're", "yeah",
    "okay", "actually", "thing", "things", "stuff", "know", "think", "want",
}


def title_case_hook(text: str, max_chars: int = 62) -> str:
    text = re.sub(r"\s+", " ", text).strip(" ,.;:-")
    text = re.sub(r"^(so|and|but|um|uh|yeah|okay|like|anyway|right|now)[ ,]+", "", text, flags=re.I)
    if not text:
        return "Untitled clip"
    if len(text) > max_chars:
        cut = text[:max_chars]
        space = cut.rfind(" ")
        text = cut[: space if space > max_chars * 0.55 else max_chars].rstrip(" ,.;:-")
        text = text + "…"
    return text[0].upper() + text[1:]


def keywords_for(text: str, limit: int = 8) -> list[str]:
    tokens = re.findall(r"[A-Za-z][A-Za-z'\-]{2,}", text)
    counts: dict[str, int] = {}
    for tok in tokens:
        low = tok.lower()
        if low in STOPWORDS:
            continue
        counts[low] = counts.get(low, 0) + 1
    # longer, repeated, non-generic words make the best tags
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], -len(kv[0])))
    return [w for w, _ in ranked[:limit]]


def hashtag_words(text: str, limit: int = 3) -> list[str]:
    tags = [w for w in keywords_for(text, 10) if len(w) >= 5]
    return tags[:limit]


def build_metadata(clip: ClipPlan, source: Source, default_tags: list[str]) -> dict:
    hook = title_case_hook(clip.text)
    title = f"{hook} #Shorts" if not hook.endswith("#Shorts") else hook
    if len(title) > 100:
        title = title[:97].rstrip() + "…"
    keys = keywords_for(clip.text)
    tags = list(dict.fromkeys(default_tags + keys))[:22]
    hashtags = ["#Shorts"] + ["#" + t.replace(" ", "").replace("-", "") for t in hashtag_words(clip.text)]
    credit = f'\n\nClip from "{source.title}"' + (f" by {source.channel}" if source.channel else "") + "."
    body = clip.text.strip()
    description = body + credit + "\n\n" + " ".join(hashtags)
    if len(description) > 4900:
        description = description[:4900]
    return {
        "id": clip.index,
        "file": f"clip_{clip.index:03d}.mp4",
        "start": round(clip.start, 2),
        "end": round(clip.end, 2),
        "duration": round(clip.duration, 2),
        "hook": hook,
        "title": title,
        "description": description,
        "tags": tags,
        "hashtags": hashtags,
        "transcript": clip.text,
    }


# --------------------------------------------------------------------------- #
# Caption rendering (ASS / libass)
# --------------------------------------------------------------------------- #

TRAILING_CONNECTORS = {
    "and", "or", "but", "the", "a", "an", "to", "of", "with", "for", "that", "if",
    "on", "in", "at", "as", "is", "was", "be", "so", "because", "then", "than",
}


def ass_time(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def ass_escape(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def group_words(words: Sequence[Word], max_words: int, max_chars: int) -> list[list[Word]]:
    groups: list[list[Word]] = []
    current: list[Word] = []
    chars = 0
    for w in words:
        growth = len(w.text) + 1
        if current and (len(current) >= max_words or chars + growth > max_chars or current[-1].cue_end):
            groups.append(current)
            current, chars = [], 0
        current.append(w)
        chars += growth
    if current:
        groups.append(current)
    return groups


def wrap_lines(text: str, max_chars: int = 22, max_lines: int = 2) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for w in words:
        candidate = f"{current} {w}".strip()
        if current and len(candidate) > max_chars:
            lines.append(current)
            current = w
        else:
            current = candidate
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(" ,.;:-")
    return lines


def write_ass(path: Path, clip: ClipPlan, args: argparse.Namespace) -> None:
    highlight = args.caption_color            # &HBBGGRR&
    base = "&H00FFFFFF&"
    width, height = ASPECT_DIMS[args.aspect]
    k = height / 1920.0                        # metric scale: sizes are authored for 1920 tall
    cap_size = max(18, round(args.caption_size * k))
    cap_outline = max(2.0, round(args.caption_outline * k, 1))
    cap_margin = round(args.caption_margin * k)
    hook_size = max(18, round(args.hook_size * k))
    side = round(80 * k)
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{args.font},{cap_size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,{cap_outline},0,2,{side},{side},{cap_margin},1
Style: Hook,{args.font},{hook_size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,{max(3.0, round(7 * k, 1))},0,8,{side},{side},{round(150 * k)},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]

    # Hook title at the top for the first seconds
    if args.hook_titles:
        hook_end = min(clip.duration, max(1.8, args.hook_seconds))
        hook_raw = title_case_hook(clip.text, args.hook_chars).upper()
        hook_lines = wrap_lines(hook_raw, 20, 2)
        if len(hook_lines) == 2:
            while hook_lines[1] and hook_lines[1].split()[-1].lower().strip(",.") in TRAILING_CONNECTORS:
                hook_lines[1] = " ".join(hook_lines[1].split()[:-1])
        hook_text = "\\N".join(ass_escape(line) for line in hook_lines if line)
        lines.append(
            f"Dialogue: 0,{ass_time(0)},{ass_time(hook_end)},Hook,,0,0,0,,"
            f"{{\\fad(220,220)}}{hook_text}\n"
        )

    groups = group_words(clip.words, args.caption_words, args.caption_chars)
    for group in groups:
        g_start = group[0].start - clip.start
        g_end = group[-1].end - clip.start
        for i, active in enumerate(group):
            ev_start = max(0.0, (active.start - clip.start))
            ev_end = min(clip.duration, (active.end - clip.start))
            if ev_end - ev_start < 0.04:
                ev_end = ev_start + 0.12
            if i + 1 < len(group):
                ev_end = min(ev_end, group[i + 1].start - clip.start)
            if ev_end <= ev_start:
                continue
            rendered = []
            for w in group:
                token = ass_escape(w.text.upper() if args.caption_uppercase else w.text)
                if w is active:
                    rendered.append(f"{{\\c{highlight}\\fscx107\\fscy107}}{token}{{\\c{base}\\fscx100\\fscy100}}")
                else:
                    rendered.append(token)
            text = " ".join(rendered)
            if i == 0:
                fade = "{\\fad(70,0)}"
            elif i == len(group) - 1:
                fade = "{\\fad(0,70)}"
            else:
                fade = ""
            lines.append(
                f"Dialogue: 0,{ass_time(ev_start)},{ass_time(max(ev_end, ev_start + 0.08))},Cap,,0,0,0,,"
                f"{fade}{text}\n"
            )
    path.write_text("".join(lines), encoding="utf-8")


def write_srt(path: Path, clip: ClipPlan) -> None:
    def ts(t: float) -> str:
        t = max(0.0, t)
        h = int(t // 3600); m = int((t % 3600) // 60); s = int(t % 60); ms = int(round((t - int(t)) * 1000))
        if ms == 1000:
            s, ms = s + 1, 0
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    groups = group_words(clip.words, 9, 52)
    out = []
    for i, g in enumerate(groups, start=1):
        start = max(0.0, g[0].start - clip.start)
        end = max(start + 0.4, g[-1].end - clip.start)
        out.append(f"{i}\n{ts(start)} --> {ts(end)}\n{clean_span_text(g)}\n")
    path.write_text("\n".join(out), encoding="utf-8")


# --------------------------------------------------------------------------- #
# Render
# --------------------------------------------------------------------------- #

def ffmpeg_escape_path(p: Path) -> str:
    return str(p).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def render_clip(ffmpeg: str, source: Source, clip: ClipPlan, out_dir: Path,
                ass_name: str, args: argparse.Namespace) -> Path:
    width, height = ASPECT_DIMS[args.aspect]
    dur = clip.duration
    out_path = out_dir / f"clip_{clip.index:03d}.mp4"

    if args.layout == "crop":
        # Fill the frame from the source, focused on --crop-focus (0=left, 1=right)
        focus = min(0.98, max(0.02, args.crop_focus))
        vchain = (
            f"[0:v]scale=-2:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height}:x='max(0,min(iw-{width},(iw-{width})*{focus}))':y='(ih-{height})/2',"
            f"setsar=1[base]"
        )
    else:
        # Full source visible in the middle, blurred zoom behind it
        vchain = (
            f"[0:v]split=2[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
            f"gblur=sigma={args.blur_sigma},eq=brightness=-0.16:saturation=0.85[bgz];"
            f"[fg]scale={width}:-2[fgz];"
            f"[bgz][fgz]overlay=(W-w)/2:(H-h)*0.42,setsar=1[base]"
        )

    overlay_bits = []
    if args.progress_bar:
        color = args.progress_color
        overlay_bits.append(
            f"drawbox=x=0:y=ih-{args.progress_height}:w='iw*t/{dur:.3f}':h={args.progress_height}:"
            f"color={color}@0.95:t=fill"
        )

    chain = f"{vchain};[base]ass={ass_name}:fontsdir={ffmpeg_escape_path(Path(args.font_dir).resolve()) if args.font_dir else ''}"
    # libass path is relative; drop empty fontsdir
    chain = chain.replace(":fontsdir=", "" if not args.font_dir else ":fontsdir=")
    if overlay_bits:
        chain += "," + ",".join(overlay_bits)
    chain += ",format=yuv420p[v]"

    afilter = f"loudnorm=I=-14:TP=-1.5:LRA=11,afade=t=in:st=0:d=0.20,afade=t=out:st={max(0.0, dur-0.30):.2f}:d=0.30[a]"

    cmd = [
        ffmpeg, "-hide_banner", "-y", "-loglevel", "error",
        "-ss", f"{clip.start:.3f}", "-t", f"{dur:.3f}", "-i", str(source.video.resolve()),
        "-filter_complex", chain + ";" + f"[0:a]{afilter}",
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", args.preset, "-crf", str(args.crf),
        "-profile:v", "high", "-level", "4.2", "-pix_fmt", "yuv420p",
        "-r", str(args.fps), "-g", str(args.fps * 2),
        "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart", "-shortest",
        str(out_path),
    ]
    run(cmd, cwd=out_dir)
    return out_path


# --------------------------------------------------------------------------- #
# Gallery
# --------------------------------------------------------------------------- #

def write_gallery(out_dir: Path, items: list[dict], source_title: str) -> None:
    cards = []
    for it in items:
        cards.append(f"""
    <article class="card">
      <video src="{html.escape(it['file'])}" controls preload="metadata" playsinline></video>
      <div class="meta">
        <span class="idx">#{it['id']:03d}</span>
        <span class="time">{it['start']:.1f}s – {it['end']:.1f}s · {it['duration']:.1f}s</span>
      </div>
      <h2>{html.escape(it['title'])}</h2>
      <p class="hook">{html.escape(it['hashtags'] and ' '.join(it['hashtags']) or '')}</p>
      <details><summary>Description</summary><pre>{html.escape(it['description'])}</pre></details>
      <div class="links">
        <a href="{html.escape(it['file'])}" download>Download MP4</a>
        <a href="{html.escape(it['file'].replace('.mp4', '.srt'))}" download>.srt</a>
        <a href="{html.escape(it['file'].replace('.mp4', '.txt'))}">Metadata</a>
      </div>
    </article>""")

    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Clip Factory — {html.escape(source_title)}</title>
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; background:#0b0b0d; color:#f4f4f5; font:15px/1.5 ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; }}
  header {{ padding:32px 24px 8px; }}
  h1 {{ margin:0 0 6px; font-size:22px; letter-spacing:-.02em; }}
  header p {{ margin:0; color:#a1a1aa; font-size:13px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(260px,1fr)); gap:20px; padding:24px; }}
  .card {{ background:#141417; border:1px solid #232329; border-radius:14px; overflow:hidden; display:flex; flex-direction:column; }}
  .card video {{ width:100%; aspect-ratio:9/16; background:#000; }}
  .meta {{ display:flex; justify-content:space-between; padding:10px 12px 0; font-size:12px; color:#a1a1aa; }}
  .idx {{ color:#c9f31d; font-weight:700; }}
  h2 {{ margin:6px 12px 4px; font-size:14px; line-height:1.35; }}
  .hook {{ margin:0 12px 8px; font-size:11px; color:#7dd3fc; word-break:break-word; }}
  details {{ margin:0 12px 10px; font-size:11px; color:#a1a1aa; }}
  pre {{ white-space:pre-wrap; font-size:11px; margin:6px 0 0; color:#d4d4d8; }}
  .links {{ margin-top:auto; display:flex; gap:8px; padding:0 12px 12px; flex-wrap:wrap; }}
  .links a {{ font-size:11px; text-decoration:none; color:#0b0b0d; background:#c9f31d; padding:5px 9px; border-radius:999px; font-weight:600; }}
  .links a:nth-child(n+2) {{ background:#27272a; color:#e4e4e7; }}
</style></head>
<body>
<header>
  <h1>Clip Factory — {len(items)} clips ready to upload</h1>
  <p>{html.escape(source_title)} · 1080×1920 · burned-in captions · copy title + description from each card</p>
</header>
<div class="grid">{''.join(cards)}
</div>
</body></html>
"""
    (out_dir / "index.html").write_text(doc, encoding="utf-8")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Turn one long video into ready-to-post vertical clips.")
    src = p.add_argument_group("source")
    src.add_argument("--url", help="YouTube (or any yt-dlp supported) URL")
    src.add_argument("--video", type=Path, help="local video file")
    src.add_argument("--subs", type=Path, help="local .srt/.vtt captions (word-accurate if YouTube auto-subs)")
    src.add_argument("--sub-lang", default="en.*", help="subtitle language for --url (default en.*)")
    src.add_argument("--max-height", type=int, default=1080, help="download height cap for --url")
    src.add_argument("--whisper-model", default="small", help="faster-whisper model if no subs exist")

    out = p.add_argument_group("output")
    out.add_argument("--out", type=Path, default=Path("clips"), help="output folder (default ./clips)")
    out.add_argument("--count", type=int, default=100, help="target number of clips (default 100)")
    out.add_argument("--limit", type=int, default=0, help="render at most N clips (0 = all)")
    out.add_argument("--aspect", default="9:16", choices=["9:16", "16:9", "1:1", "4:5"])
    out.add_argument("--layout", default="blur", choices=["blur", "crop"],
                     help="blur = full frame on blurred bed, crop = fill the frame")
    out.add_argument("--crop-focus", type=float, default=0.5, help="0=left … 1=right (crop layout)")
    out.add_argument("--blur-sigma", type=float, default=32.0)
    out.add_argument("--plan-only", action="store_true", help="write plan + metadata, render nothing")

    seg = p.add_argument_group("segmentation")
    seg.add_argument("--clip-min", type=float, default=15.0)
    seg.add_argument("--clip-max", type=float, default=30.0)
    seg.add_argument("--overlap", type=float, default=0.0, help="allowed overlap in seconds")

    cap = p.add_argument_group("captions")
    cap.add_argument("--font", default="Anton", help="installed font family (Anton, Montserrat, Arial Black…)")
    cap.add_argument("--font-dir", default="", help="extra font folder for libass")
    cap.add_argument("--caption-size", type=int, default=96)
    cap.add_argument("--caption-outline", type=float, default=7.0)
    cap.add_argument("--caption-margin", type=int, default=400, help="distance from bottom (Shorts UI safe area)")
    cap.add_argument("--caption-words", type=int, default=3, help="words per caption line")
    cap.add_argument("--caption-chars", type=int, default=18)
    cap.add_argument("--caption-color", default="&H0032F3C9&", help="highlight colour, ASS &HBBGGRR&")
    cap.add_argument("--hook-titles", action="store_true", default=True)
    cap.add_argument("--no-hook-titles", dest="hook_titles", action="store_false")
    cap.add_argument("--hook-size", type=int, default=58)
    cap.add_argument("--hook-chars", type=int, default=46)
    cap.add_argument("--caption-uppercase", action="store_true", default=True)
    cap.add_argument("--no-caption-uppercase", dest="caption_uppercase", action="store_false")
    cap.add_argument("--hook-seconds", type=float, default=2.6)
    cap.add_argument("--progress-bar", action="store_true", default=True)
    cap.add_argument("--no-progress-bar", dest="progress_bar", action="store_false")
    cap.add_argument("--progress-color", default="0xC9F31D")
    cap.add_argument("--progress-height", type=int, default=12)

    enc = p.add_argument_group("encoding")
    enc.add_argument("--crf", type=int, default=20)
    enc.add_argument("--preset", default="veryfast")
    enc.add_argument("--fps", type=int, default=30)
    enc.add_argument("--ffmpeg", default=None)

    meta = p.add_argument_group("metadata")
    meta.add_argument("--tags", default="", help="extra tags, comma separated")
    meta.add_argument("--hashtags", default="#Shorts", help="always-include hashtags")

    args = p.parse_args(list(argv) if argv is not None else None)
    if not args.url and not args.video:
        p.error("give --url or --video")
    return args


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    ffmpeg = find_ffmpeg(args.ffmpeg)
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    work = args.out / ".work"
    work.mkdir(exist_ok=True)

    # 1. source
    if args.url:
        source = fetch_youtube(args.url, work, args.sub_lang, args.max_height)
        if args.subs:
            source.subs = args.subs
    else:
        source = local_source(args.video.resolve(), args.subs.resolve() if args.subs else None)
    source.duration = source.duration or probe_duration(ffmpeg, source.video)
    print(f"→ source: {source.video.name}  ({source.duration/60:.1f} min)")

    # 2. captions
    words = build_words(source, ffmpeg, args.whisper_model)
    if len(words) < 40:
        sys.exit("Not enough caption text to build clips. Check your .srt/.vtt file.")
    print(f"→ {len(words)} words, {words[-1].end/60:.1f} min of speech")

    # 3. segmentation
    plans = plan_clips(words, args.count, args.clip_min, args.clip_max, args.overlap)
    print(f"→ planned {len(plans)} clips ({args.clip_min:.0f}–{args.clip_max:.0f}s)")
    if len(plans) < args.count:
        print(f"   note: only {len(plans)} non-overlapping clips fit; "
              f"raise --overlap 1.5 or lower --clip-min to reach {args.count}")

    default_tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    items = [build_metadata(c, source, default_tags) for c in plans]

    # 4. write plan + metadata
    (args.out / "clips.json").write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    with (args.out / "clips.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["id", "file", "start", "end", "duration", "title", "description", "tags", "hashtags"])
        writer.writeheader()
        for it in items:
            row = dict(it)
            row["tags"] = ", ".join(it["tags"])
            row["hashtags"] = " ".join(it["hashtags"])
            writer.writerow({k: row[k] for k in writer.fieldnames})
    (args.out / "plan.md").write_text(
        "# Clip plan\n\n" + "\n".join(
            f"{it['id']:03d}. `{it['start']:.1f}s → {it['end']:.1f}s` ({it['duration']:.0f}s) — **{it['title']}**\n"
            f"     > {it['transcript'][:180]}" for it in items
        ) + "\n", encoding="utf-8")

    limit = args.limit or len(plans)
    to_render = plans[:limit]
    if args.plan_only:
        print(f"→ plan written to {args.out/'plan.md'} ({len(items)} clips). Nothing rendered (--plan-only).")
        return 0

    # 5. render
    ok = 0
    for n, clip in enumerate(to_render, start=1):
        ass_name = f"clip_{clip.index:03d}.ass"
        write_ass(args.out / ass_name, clip, args)
        write_srt(args.out / f"clip_{clip.index:03d}.srt", clip)
        txt = next(i for i in items if i["id"] == clip.index)
        (args.out / f"clip_{clip.index:03d}.txt").write_text(
            f"TITLE:\n{txt['title']}\n\nDESCRIPTION:\n{txt['description']}\n\n"
            f"TAGS:\n{', '.join(txt['tags'])}\n", encoding="utf-8")
        try:
            render_clip(ffmpeg, source, clip, args.out, ass_name, args)
            ok += 1
            print(f"  [{n}/{len(to_render)}] clip_{clip.index:03d}.mp4  {clip.duration:.1f}s  {txt['title'][:52]}")
        except Exception as exc:
            print(f"  [{n}/{len(to_render)}] FAILED clip_{clip.index:03d}: {exc}")
        finally:
            (args.out / ass_name).unlink(missing_ok=True)

    write_gallery(args.out, [i for i in items if i["id"] <= to_render[-1].index], source.title)
    total_mb = sum(f.stat().st_size for f in args.out.glob("*.mp4")) / 1e6
    print(f"\n✓ {ok} clips in {args.out}  ({total_mb:.0f} MB)")
    print(f"  review:  cd {args.out} && python3 -m http.server 8080   → open index.html")
    print(f"  metadata: clips.csv / clips.json / per-clip .txt")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
