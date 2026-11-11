#!/usr/bin/env python3
"""
Self-test — no video, no network, no ffmpeg needed.

    python3 selftest.py

Checks the parts that are easy to get subtly wrong: caption parsing (SRT and
YouTube auto-sub VTT), word timing, clip planning (100 non-overlapping clips
across a 45-minute talk) and metadata generation.
"""

from __future__ import annotations

import random
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import clipper  # noqa: E402

PASS, FAIL = "  ✓", "  ✗"
failures: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"{PASS} {label}")
    else:
        failures.append(label)
        print(f"{FAIL} {label} {detail}")


SAMPLE_VTT = """WEBVTT
Kind: captions
Language: en

00:00:01.000 --> 00:00:04.200
the fastest way <00:00:01.400><c>to learn</c> <00:00:02.100><c>anything</c> <00:00:03.000><c>is to build</c>

00:00:04.200 --> 00:00:07.400
<00:00:04.300><c>something</c> <00:00:05.000><c>slightly</c> <00:00:06.100><c>too hard</c>

00:00:07.400 --> 00:00:10.000
<c>for you.</c>
"""

SAMPLE_SRT = """1
00:00:00,500 --> 00:00:04,000
Nobody tells you that shipping a bad first version beats planning.

2
00:00:04,300 --> 00:00:08,000
Here is the part that actually changed my life.
"""


def test_vtt() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "auto.vtt"
        path.write_text(SAMPLE_VTT, encoding="utf-8")
        words = clipper.words_from_vtt_autosubs(path)
    texts = [w.text for w in words]
    check("vtt: word count", len(words) >= 12, f"got {len(words)}")
    check("vtt: first word", texts[:2] == ["the", "fastest"], f"got {texts[:2]}")
    check("vtt: no markup left", all("<" not in t and ">" not in t for t in texts))
    check("vtt: monotonic timing", all(b.start >= a.start for a, b in zip(words, words[1:])))
    check("vtt: positive durations", all(w.end > w.start for w in words))
    exact = next((w for w in words if w.text == "anything"), None)
    check("vtt: inline timestamp honoured", exact is not None and abs(exact.start - 2.1) < 0.05,
          f"got {getattr(exact, 'start', None)}")


def test_srt() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "talk.srt"
        path.write_text(SAMPLE_SRT, encoding="utf-8")
        cues = clipper.parse_subtitles(path)
        words = clipper.words_from_cues(cues, 8.0)
    check("srt: cue count", len(cues) == 2, f"got {len(cues)}")
    check("srt: words parsed", len(words) > 15, f"got {len(words)}")
    check("srt: last word ends inside cue", abs(words[-1].end - 8.0) < 0.05, f"got {words[-1].end}")
    check("srt: cue_end flags", sum(w.cue_end for w in words) == 2)
    check("srt: sentence order kept",
          " ".join(w.text for w in words).startswith("Nobody tells you that shipping"))


def test_planning() -> None:
    """45 minutes of speech, one sentence every ~4s → must yield 100 clean clips."""
    random.seed(3)
    words: list[clipper.Word] = []
    t = 0.0
    openers = ["The truth is", "Most people", "I learned that", "Here is why",
               "Nobody tells you", "What if", "The secret is", "You should know"]
    bodies = ["shipping beats planning", "attention follows clarity", "the room changes behaviour",
              "consistency compounds quietly", "the deadline does the work", "structure beats motivation"]
    made = 0
    while t < 45 * 60:
        sentence = f"{random.choice(openers)} {random.choice(bodies)} and that is the whole point."
        tokens = sentence.split()
        for i, tok in enumerate(tokens):
            d = 0.32 + 0.05 * random.random()
            words.append(clipper.Word(text=tok, start=round(t, 3), end=round(t + d, 3),
                                      cue_end=(i == len(tokens) - 1)))
            t += d
        t += random.uniform(0.15, 0.5)
        made += 1
    plans = clipper.plan_clips(words, 100, 15.0, 30.0)
    check("plan: requested 100 clips", len(plans) == 100, f"got {len(plans)}")
    check("plan: indexes 1..n", [p.index for p in plans] == list(range(1, len(plans) + 1)))
    check("plan: chronological", all(a.start <= b.start for a, b in zip(plans, plans[1:])))
    check("plan: no overlaps", all(a.end <= b.start for a, b in zip(plans, plans[1:])))
    check("plan: duration window", all(15.0 - 0.6 <= p.duration <= 30.6 for p in plans),
          f"min {min(p.duration for p in plans):.1f}s max {max(p.duration for p in plans):.1f}s")
    spread = plans[-1].start - plans[0].start
    check("plan: spread across the talk", spread > 45 * 60 * 0.5, f"spread {spread/60:.1f} min")
    check("plan: no filler openers", all(p.text.split()[0].lower() not in {"so", "um", "uh"} for p in plans))

    meta = clipper.build_metadata(plans[0], clipper.Source(video=Path("x.mp4"), subs=None,
                                                          title="Test talk", duration=2700, channel="Chan"),
                                  ["productivity"])
    check("meta: title <= 100 chars", len(meta["title"]) <= 100, f"{len(meta['title'])}")
    check("meta: title has #Shorts", "#Shorts" in meta["title"])
    check("meta: description has clip credit", "Test talk" in meta["description"])
    check("meta: hashtags", meta["hashtags"][0] == "#Shorts" and len(meta["hashtags"]) >= 2)
    check("meta: tags list", isinstance(meta["tags"], list) and "productivity" in meta["tags"])


def test_ass() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "c.ass"
        words = [
            clipper.Word("Here", 10.0, 10.4), clipper.Word("is", 10.4, 10.6),
            clipper.Word("the", 10.6, 10.8), clipper.Word("part.", 10.8, 11.2, cue_end=True),
        ]
        clip = clipper.ClipPlan(index=1, start=10.0, end=11.2, text="Here is the part.", score=1.0, words=words)
        args = clipper.parse_args(["--video", "x.mp4"])
        clipper.write_ass(path, clip, args)
        ass = path.read_text(encoding="utf-8")
    check("ass: script header", "[Script Info]" in ass and "PlayResY: 1920" in ass)
    check("ass: one dialogue per word", ass.count("Dialogue: 0,") >= 5, f"{ass.count('Dialogue: 0,')}")
    check("ass: karaoke highlight present", "\\c&H" in ass)
    check("ass: timings are relative to clip start", "0:00:00.00" in ass)


if __name__ == "__main__":
    print("caption parsing")
    test_vtt()
    test_srt()
    print("clip planning")
    test_planning()
    print("caption rendering")
    test_ass()
    print()
    if failures:
        print(f"✗ {len(failures)} check(s) failed: {', '.join(failures)}")
        raise SystemExit(1)
    print("✓ all checks passed")
