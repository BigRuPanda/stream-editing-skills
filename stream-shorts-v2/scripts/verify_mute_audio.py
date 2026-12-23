from array import array
from bisect import bisect_right
from fractions import Fraction

import _stream_core
from stream_core.export_common import mix_window, merged_windows
from stream_core.mute_check import pcm, squared_error, align_window
from censor_audio import SAMPLE_RATE, audio_tracks, merge_intervals, sample_at, source_audio_spans


def check_source_gaps(episode, cuts):
    clips = episode.get("source_audio")
    if clips is None:
        raise ValueError("Missing sample-aligned source audio")
    ends = [clip["at"] + clip["out"] - clip["in"] for clip in clips]
    for start, end in cuts:
        index = bisect_right(ends, start)
        if start >= end or index < len(clips) and clips[index]["at"] < end:
            raise ValueError(f"Source audio overlaps a mute interval at {start / SAMPLE_RATE:.3f}")


def verify_mute_audio(tools, folder, path, timeline, audio, episode):
    events = [event for event in episode.get("censors", []) if event.get("mode") == "mute"]
    if not events:
        return
    fps = Fraction(timeline["fps"])
    total = sample_at(episode["frames"], fps)
    cuts = merge_intervals((event["at"], event["end"]) for event in events)
    check_source_gaps(episode, cuts)
    source = [(source_audio_spans(episode["clips"], fps), "samples")]
    overlays = audio_tracks(episode)[1:3]
    for first, last, members in merged_windows(events, total):
        dry = mix_window(tools, folder, audio, source, fps, first, last)
        added = mix_window(tools, folder, audio, overlays, fps, first, last)
        unmuted = pcm(a + b for a, b in zip(dry, added, strict=True))
        expected = unmuted[:]
        for a, b in cuts:
            left, right = 2 * (max(first, a) - first), 2 * (min(last, b) - first)
            if left < right:
                expected[left:right] = pcm(added[left:right])
        before, after = max(0, first - 240), min(total, last + 240)
        decoded = array("h", tools.read_pcm(path, Fraction(before, SAMPLE_RATE), after - before))
        actual = align_window(expected, decoded)
        for a, b, event in members:
            at, end = event["at"], event["end"]
            # Check the interior separately from the codec's response to hard edges.
            guard = min(480, (end - at) // 5)
            for start, stop in ((a, at - guard), (at + guard, end - guard), (end + guard, b)):
                if start >= stop:
                    continue
                left, right = 2 * (start - first), 2 * (stop - first)
                reference = expected[left:right]
                measured = actual[left:right]
                error = squared_error(reference, measured)
                energy = sum(value * value for value in reference)
                if error > max(len(reference) * 96 ** 2, energy * .22):
                    raise ValueError(f"Exported audio differs from the planned mute or its context: {event['id']}")
                if start == at + guard:
                    background = unmuted[left:right]
                    changed = squared_error(reference, background)
                    if changed > len(reference) * 96 ** 2 and error >= squared_error(background, measured):
                        raise ValueError(f"Export still contains source audio at {event['id']}")
    print(f"{episode['id']}: verified {len(events)} source-audio mute intervals and their context", flush=True)
