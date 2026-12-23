"""Validation of word-level censorship in a shorts montage."""

import json
import math
from fractions import Fraction
from pathlib import Path

from censor_audio import SAMPLE_RATE


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def seconds(value):
    require(type(value) in (int, float) and math.isfinite(value) and value >= 0,
            f"Expected nonnegative seconds, got {value!r}")
    return Fraction(str(value))


def frame(value, fps):
    return round(seconds(value) * fps)


def sample(value):
    return frame(value, SAMPLE_RATE)


def text_field(value, label):
    require(isinstance(value, str) and value.strip(), f"Missing {label}")
    return value.strip()


def clock(value):
    h, remainder = divmod(int(value), 3600)
    m, s = divmod(remainder, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m:02}:{s:02}"


def precise_clock(frame_number, fps):
    whole, ms = divmod(round(frame_number * 1000 / fps), 1000)
    return f"{clock(whole)}.{ms:03}"


def censor_word(event):
    word_id = text_field(event["id"], "censor ID")
    require(word_id == event["id"] and "\n" not in word_id and "\r" not in word_id,
            f"Use a single-line censor ID: {word_id!r}")
    require(set(event) == {"id", "word"}, f"Set only the word boundaries for {word_id}")
    word = event["word"]
    start, end = sample(word["in"]), sample(word["out"])
    require(start < end, f"Empty word range in {word_id}")
    result = {"id": word_id, "word_in": start, "word_out": end}
    if "text" in word:
        result["text"] = text_field(word["text"], f"word text for {word_id}")
    return result


def load_censor_candidates(paths, source):
    candidates = set()
    for path in paths:
        data = load_json(path)
        require(data.get("source") and Path(data["source"]).resolve() == source,
                f"Censorship candidates are from a different source: {path}")
        for candidate in data["candidates"]:
            start, end = (sample(candidate[key]) for key in ("in", "out"))
            require(start < end, f"Empty candidate range in {path}")
            candidates.add((start, end))
    return sorted(candidates)


def check_retained_candidates(raw, words, spans, candidates):
    handled = [(word["word_in"], word["word_out"]) for word in words]
    for item in raw.get("censor_exemptions", []):
        start, end = (sample(item[key]) for key in ("in", "out"))
        require(start < end and item["kind"] in ("player", "ordinary"),
                "Exemptions apply to definite player dialogue or ordinary words")
        text_field(item.get("reason"), "exemption reason")
        handled.append((start, end))
    retained = [(span["in"], span["out"]) for span in spans]
    missing = []
    for start, end in candidates:
        audible = [(max(start, left), min(end, right)) for left, right in retained if start < right and end > left]
        for a, b in audible:
            if not any(2 * (min(b, y) - max(a, x)) >= min(b - a, y - x) for x, y in handled):
                missing.append(precise_clock(a, SAMPLE_RATE))
                break
    require(not missing, f"{raw['id']}: retained profanity candidates need a word range or a definite explanation at "
                        + ", ".join(missing))
