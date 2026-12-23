from censor_audio import merge_intervals, sample_at, source_audio_spans


J_CUT_FADE = sample_at(60, 1000)
PROTECTED_CLIPS = {"watch", "watch-excerpt"}


def timeline_end(clip):
    return clip["at"] + clip["out"] - clip["in"]


def intersects(start, end, intervals):
    return any(start < right and left < end for left, right in intervals)


def censor_word_intervals(censors):
    for mark in censors:
        start = mark["at"] - (mark["in"] - mark.get("word_in", mark["in"]))
        end = mark["end"] + (mark.get("word_out", mark["out"]) - mark["out"])
        yield start, end


def compile_audio_transitions(clips, fps, transitions, *, source_audio=None, censors=(), blocked_source=()):
    """Compile reviewed source handles into two sample-aligned, individually disjoint lanes.

    Each request identifies the incoming picture by its source frame. Its duration
    and reviewed source handle bounds are already normalized to 48 kHz samples.
    The supplied source_audio lane has already had its censor gaps removed.
    """
    if not transitions:
        return {}
    joins = {right["in"]: (left, right) for left, right in zip(clips, clips[1:])}
    base = [dict(span) for span in (source_audio_spans(clips, fps) if source_audio is None else source_audio)]
    start_spans = {span["at"]: span for span in base}
    end_spans = {timeline_end(span): span for span in base}
    censor_words = list(censor_word_intervals(censors))
    blocked_source = merge_intervals(blocked_source)
    alternate = []
    report = []
    last_applied_end = 0
    for request in sorted(transitions, key=lambda item: item["source"]):
        kind, source, duration = request["kind"], request["source"], request["duration"]
        entry = {"kind": kind, "source": source, "duration": duration, "status": "skipped"}
        report.append(entry)
        join = joins.get(source)
        if not join:
            entry["reason"] = "not_a_discontinuous_join"
            continue
        previous, following = join
        if any(clip.get("replay") or clip.get("kind") in PROTECTED_CLIPS for clip in join):
            entry["reason"] = "protected_clip"
            continue
        if previous["out"] >= following["in"] or timeline_end(previous) != following["at"]:
            entry["reason"] = "not_a_discontinuous_join"
            continue

        cut = sample_at(following["at"], fps)
        if kind == "crossfade" and duration >= 2:
            before, after, fade = duration // 2, duration - duration // 2, duration
        elif kind == "j_cut" and duration >= 1:
            before, after, fade = duration, 0, min(duration, J_CUT_FADE)
        else:
            entry["reason"] = "invalid_transition"
            continue
        start, end = cut - before, cut + after
        if start < sample_at(previous["at"], fps) or end > sample_at(timeline_end(following), fps):
            entry["reason"] = "insufficient_retained_audio"
            continue
        if start < last_applied_end:
            entry["reason"] = "overlapping_transition"
            continue
        if intersects(start, end, censor_words):
            entry["reason"] = "protected_censor"
            continue

        left, right = end_spans.get(cut), start_spans.get(cut)
        if left is None or right is None or left["at"] > start or timeline_end(right) < end:
            entry["reason"] = "insufficient_retained_audio"
            continue
        left_end, right_start = left["out"], right["in"]
        if right_start - left_end < before + after:
            entry["reason"] = "insufficient_source_handle"
            continue
        if (intersects(left_end - before, left_end + after, blocked_source)
                or intersects(right_start - before, right_start + after, blocked_source)):
            entry["reason"] = "protected_source"
            continue
        handles = [(right_start - before, right_start)]
        if after:
            handles.append((left_end, left_end + after))
        reviewed = merge_intervals(request.get("handles", ()))
        if not all(any(a <= begin and finish <= b for a, b in reviewed) for begin, finish in handles):
            entry["reason"] = "unverified_source_handle"
            continue

        left.update(out=left_end - before + fade, fade_out=fade)
        right.update({"at": end, "in": right_start + after})
        alternate.append({"in": right_start - before, "out": right_start + after, "at": start, "fade_in": fade})
        last_applied_end = end
        entry.update(status="applied", at=start, cut=cut, end=end, fade_end=start + fade)

    result = {"audio_transition_report": report}
    if alternate:
        result.update(source_audio=[span for span in base if span["in"] < span["out"]], source_audio_alt=alternate)
    return result
