from bisect import bisect_right


SAMPLE_RATE = 48000
MUTE_BOUNDS = {"standard": (15, 75), "expanded": (10, 85), "full": (0, 100), "cut": (0, 100)}


def sample_at(position, rate):
    return round(position * SAMPLE_RATE / rate)


def source_audio_spans(clips, fps):
    joined = []
    for clip in clips:
        if clip.get("replay"):
            continue
        if (joined and joined[-1]["out"] == clip["in"]
                and joined[-1]["at"] + joined[-1]["out"] - joined[-1]["in"] == clip["at"]):
            joined[-1]["out"] = clip["out"]
        else:
            joined.append({key: clip[key] for key in ("in", "out", "at")})
    spans = []
    # A fractional last sample must not extend Premiere's sequence past the video.
    picture_end = max((clip["at"] + clip["out"] - clip["in"] for clip in clips), default=0)
    limit = int(picture_end * SAMPLE_RATE / fps)
    for clip in joined:
        start, at = sample_at(clip["in"], fps), sample_at(clip["at"], fps)
        end = min(limit, sample_at(clip["at"] + clip["out"] - clip["in"], fps))
        spans.append({"in": start, "out": start + end - at, "at": at})
    return spans


def merge_intervals(intervals):
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def mute_bounds(word, decision):
    start, end = word["word_in"], word["word_out"]
    first, last = MUTE_BOUNDS[decision]
    return start + round((end - start) * first / 100), start + round((end - start) * last / 100)


def retained_words(spans, events):
    ends = [span["out"] for span in spans]
    result = []
    for event in events:
        start, end = event["word_in"], event["word_out"]
        parts = []
        for index in range(bisect_right(ends, start), len(spans)):
            span = spans[index]
            if span["in"] >= end:
                break
            parts.append(span)
        if parts:
            cut = len(parts) != 1 or not (parts[0]["in"] <= start and end <= parts[0]["out"])
            result.append({**event, "parts": parts, "cut": cut})
    return sorted(result, key=lambda word: (word["word_in"], word["word_out"], word["id"]))


def split_source_audio(spans, cuts):
    result = []
    ends = [end for _, end in cuts]
    for span in spans:
        start, end = span["at"], span["at"] + span["out"] - span["in"]
        origin, cursor = span["in"] - start, start
        for index in range(bisect_right(ends, start), len(cuts)):
            cut_start, cut_end = cuts[index]
            if cut_start >= end:
                break
            if cut_start > cursor:
                result.append({"in": origin + cursor, "out": origin + cut_start, "at": cursor})
            cursor = max(cursor, cut_end)
            if cursor >= end:
                break
        if cursor < end:
            result.append({"in": origin + cursor, "out": origin + end, "at": cursor})
    return result


def compile_mutes(spans, words, decisions):
    marks = []
    for word in words:
        review = decisions[word["id"]]
        decision = "cut" if word["cut"] else review["decision"]
        start, end = mute_bounds(word, decision)
        for span in word["parts"]:
            first, last = max(start, span["in"]), min(end, span["out"])
            if first >= last:
                continue
            at = span["at"] + first - span["in"]
            marks.append({"id": word["id"], "mode": "mute", "decision": decision,
                          "in": first, "out": last, "at": at, "end": at + last - first,
                          "word_in": max(word["word_in"], span["in"]),
                          "word_out": min(word["word_out"], span["out"]),
                          "review": review["reason"]})
    cuts = merge_intervals((mark["at"], mark["end"]) for mark in marks)
    if not cuts:
        return {}
    return {"source_audio": split_source_audio(spans, cuts), "censors": sorted(marks, key=lambda mark: mark["at"])}


def slice_audio(clips, first, last):
    result = []
    for clip in clips:
        start = max(first, clip["at"])
        end = min(last, clip["at"] + clip["out"] - clip["in"])
        if start < end:
            source = clip["in"] + start - clip["at"]
            result.append({"in": source, "out": source + end - start, "at": start - first})
    return result
