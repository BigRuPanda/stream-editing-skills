import json
from collections import Counter, defaultdict
from fractions import Fraction
from pathlib import Path

from .audio import SAMPLE_RATE, mute_bounds
from .find_profanity import TOKEN, match_key, normalized_word
from .onnx_speech import CONTEXT, CORE, GigaAMSession, MODEL_ID, RATE, recognize_pcm


RATIO = SAMPLE_RATE // RATE
TIME_TOLERANCE = round(SAMPLE_RATE * .08)


def context_window(word, limit, before, after):
    start, end = word["word_in"] // RATIO, (word["word_out"] + RATIO - 1) // RATIO
    return max(0, start - round(before * RATE)), min(limit, end + round(after * RATE))


def batch_windows(words, limit):
    windows = []
    for word in words:
        start, end = context_window(word, limit, 2, 2)
        if windows:
            (first, last), group = windows[-1]
            if start <= last and max(last, end) - first <= CORE + 2 * CONTEXT:
                group.append(word)
                windows[-1] = ((first, max(last, end)), group)
                continue
        windows.append(((start, end), [word]))
    return windows


def key_matches(recognized, words, spellings):
    matches = defaultdict(set)
    for text, first, last in recognized:
        keys = {key for match in TOKEN.finditer(text)
                if (key := match_key(match.group(), spellings)) is not None}
        if not keys:
            continue
        possible = []
        mid = (first + last) // 2
        for word in words:
            left, right = word["word_in"], word["word_out"]
            overlap = min(last, right) - max(first, left)
            if overlap >= -TIME_TOLERANCE:
                score = (overlap > 0, left <= mid < right, overlap, -abs(first + last - left - right))
                possible.append((score, word["id"]))
        if possible:
            _, word_id = max(possible)
            matches[word_id].update(keys)
    return matches


def earlier_windows(paths, source, track, words, limit, spellings):
    windows = {}
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if Path(data["source"]).resolve() != source:
            raise ValueError(f"Transcript is from a different source: {path}")
        if data.get("audio_track", 0) != track or data.get("engine") != "gigaam":
            continue
        for segment in data["segments"]:
            if "window" not in segment:
                continue
            window = segment["window"]
            first, last = round(window["in"] * RATE), round(window["out"] * RATE)
            last = min(last, limit)
            if not 0 <= first < last <= first + CORE + 2 * CONTEXT:
                continue
            nearby = [word for word in words if first * RATIO <= word["word_in"]
                      and min(word["word_out"], limit * RATIO) <= last * RATIO]
            if not nearby:
                continue
            recognized = [(word["text"], round(word["start"] * SAMPLE_RATE), round(word["end"] * SAMPLE_RATE))
                          for word in segment.get("words", [])]
            for word_id in key_matches(recognized, nearby, spellings):
                previous = windows.get(word_id)
                if previous is None or last - first < previous[1] - previous[0]:
                    windows[word_id] = (first, last)
    return windows


class SpeechReview:
    def __init__(self, tools, source, track, session, words):
        self.tools, self.source, self.track, self.device = tools, source, track, session.device
        self.words = words
        self.spellings = {normalized_word(word["text"]) for word in words if word.get("text")}
        self.audio = {}
        self.before = {}
        try:
            self.model, self.frame_step = session.load()
        except (OSError, RuntimeError, ValueError) as error:
            raise RuntimeError(f"{MODEL_ID} ({self.device}): {error}") from error

    def pcm(self, window):
        if window in self.audio:
            return self.audio[window]
        first, last = window
        for (a, b), audio in self.audio.items():
            if a <= first and last <= b:
                return audio[2 * (first - a):2 * (last - a)]
        audio = self.tools.read_pcm(self.source, Fraction(first, RATE), last - first,
                                    rate=RATE, channels=1, audio_track=self.track)
        self.audio[window] = audio
        return audio

    def recognize(self, audio, start):
        import numpy as np

        pcm = np.frombuffer(audio, dtype="<i2").astype(np.float32) / 32768
        try:
            return [(word, start + round(first * SAMPLE_RATE), start + round(last * SAMPLE_RATE))
                    for word, first, last in recognize_pcm(self.model, self.frame_step, pcm)]
        except Exception as error:
            raise RuntimeError(f"{MODEL_ID} ({self.device}): {error}") from error

    def compare(self, window, decisions):
        start, end = window
        audio = self.pcm(window)
        edited = bytearray(audio)
        left, right = start * RATIO, end * RATIO
        nearby = [word for word in self.words if word["word_in"] < right and left < word["word_out"]]
        for word in nearby:
            first, last = mute_bounds(word, decisions[word["id"]])
            a = max(start, first // RATIO)
            b = min(end, (last + RATIO - 1) // RATIO)
            if a < b:
                edited[2 * (a - start):2 * (b - start)] = bytes(2 * (b - a))
        if window not in self.before:
            self.before[window] = key_matches(self.recognize(audio, left), nearby, self.spellings)
        after = key_matches(self.recognize(edited, left), nearby, self.spellings)
        return self.before[window], after


def review_mutes(tools, source, track, source_samples, words, transcripts, runtime_config, device, episode_id,
                 *, session=None):
    limit = (source_samples + RATIO - 1) // RATIO
    batches = batch_windows(words, limit)
    print(f"{episode_id}: checking {len(words)} words in {len(batches)} audio windows on {device}", flush=True)
    review = SpeechReview(tools, source, track, session or GigaAMSession(runtime_config, device), words)
    decisions = {word["id"]: "cut" if word["cut"] else "standard" for word in words}
    primary = {}
    for window, group in batches:
        before, after = review.compare(window, decisions)
        for word in group:
            key = word["id"]
            primary[key] = (window, before[key], after[key])

    unconfirmed = [word for word in words if not word["cut"] and not primary[word["id"]][1]]
    references = earlier_windows(transcripts, source, track, unconfirmed, limit, review.spellings) if unconfirmed else {}
    results = {}
    for word in words:
        key = word["id"]
        if word["cut"]:
            results[key] = {"decision": "cut", "reason": "Слово на склейке"}
            continue
        window, before, after = primary[key]
        if not before:
            window = references.get(key, context_window(word, limit, 3, 1))
            check_before, check_after = review.compare(window, decisions)
            before, after = check_before[key], check_after[key]
            if not before:
                decisions[key] = "full"
                results[key] = {"decision": "full", "reason": "Исходное слово не подтвердилось в проверочных окнах"}
                continue
        reason = "Проверка GigaAM до и после глушения"
        if before & after:
            shorter = context_window(word, limit, .65, .65)
            check_before, check_after = review.compare(shorter, decisions)
            if check_before[key]:
                window, before, after = shorter, check_before[key], check_after[key]
            if before & after:
                decisions[key] = "expanded"
                _, check_after = review.compare(window, decisions)
                reason = "Повторное совпадение на исходном окне глушения"
                if before & check_after[key]:
                    decisions[key] = "full"
                    reason = "Повторное совпадение после расширения"
        results[key] = {"decision": decisions[key], "reason": reason}
    counts = Counter(item["decision"] for item in results.values())
    print(f"{episode_id}: checked source audio ({', '.join(f'{kind}={count}' for kind, count in sorted(counts.items()))})",
          flush=True)
    return results
