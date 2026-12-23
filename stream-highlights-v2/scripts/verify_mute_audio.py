from array import array
from bisect import bisect_right
from fractions import Fraction
from pathlib import Path
import tempfile

import _stream_core
from stream_core.export_common import mix_window, merged_windows
from stream_core.mute_check import pcm, squared_error, align_window
from censor_audio import SAMPLE_RATE, audio_tracks, merge_intervals, sample_at, source_audio_spans
from media_export import mix_inputs, mix_output, render_mix_inputs
from stream_core.mix_check import check_delivery


def verify_episode_audio(tools, folder, path, timeline, audio, episode):
    """Keep the independent censor/transition checks, even on a reused export."""
    verify_mute_audio(tools, folder, path, timeline, audio, episode)
    fps = Fraction(timeline["fps"])
    total = sample_at(episode["frames"], fps)
    audio_info = timeline["audio"]
    track = 0 if "path" in audio_info else audio_info.get("track", 0)
    if path.samefile(audio):
        raise ValueError("The export cannot be its own audio reference")
    with tempfile.TemporaryDirectory(prefix="verify-mix-") as temp:
        inputs = render_mix_inputs(tools, Path(temp), folder, fps, audio, episode, track, total)
        mix = [*mix_inputs(inputs), *mix_output(len(inputs), 0)]
        check_delivery(tools.ffmpeg, path, mix, total, "256k")


def check_source_gaps(episode, cuts):
    if "source_audio" not in episode:
        raise ValueError("Missing sample-aligned source audio")
    for clips in (episode["source_audio"], episode.get("source_audio_alt", [])):
        ends = [clip["at"] + clip["out"] - clip["in"] for clip in clips]
        for start, end in cuts:
            index = bisect_right(ends, start)
            if start >= end or index < len(clips) and clips[index]["at"] < end:
                raise ValueError(f"Source audio overlaps a mute interval at {start / SAMPLE_RATE:.3f}")


def decoded_window(tools, path, expected, first, last, total):
    before, after = max(0, first - 240), min(total, last + 240)
    decoded = array("h", tools.read_pcm(path, Fraction(before, SAMPLE_RATE), after - before))
    return align_window(expected, decoded)


def verify_source_transitions(tools, folder, path, audio, episode, fps, total, transitions):
    tracks = audio_tracks(episode)
    for transition in transitions:
        at, end = transition["at"], transition["end"]
        fade_end = transition.get("fade_end", end)
        if not 0 <= at < fade_end <= end <= total:
            raise ValueError(f"Invalid compiled audio transition in {episode['id']}")
        first, last = max(0, at - 4800), min(total, end + 4800)
        expected = pcm(mix_window(tools, folder, audio, tracks, fps, first, last))
        actual = decoded_window(tools, path, expected, first, last, total)
        edges = (first, at, fade_end, end, last)
        for start, stop in zip(edges, edges[1:]):
            if start == stop:
                continue
            left, right = 2 * (start - first), 2 * (stop - first)
            reference = expected[left:right]
            error = squared_error(reference, actual[left:right])
            energy = sum(value * value for value in reference)
            if error > max(len(reference) * 96 ** 2, energy * .22):
                raise ValueError(f"Exported audio differs from the planned audio transition at {at / SAMPLE_RATE:.3f}")
    if transitions:
        print(f"{episode['id']}: verified {len(transitions)} audio transitions and their context", flush=True)


def unmuted_spans(episode,fps):
    from stream_core.gain import compile_gain
    return compile_gain(episode,source_audio_spans(episode['clips'],fps),fps)['tracks']


def verify_mute_audio(tools, folder, path, timeline, audio, episode):
    events = [event for event in episode.get("censors", []) if event.get("mode") == "mute"]
    transitions = [entry for entry in episode.get("audio_transition_report", []) if entry["status"] == "applied"]
    if not (events or transitions):
        return
    fps = Fraction(timeline["fps"])
    total = sample_at(episode["frames"], fps)
    verify_source_transitions(tools, folder, path, audio, episode, fps, total, transitions)
    if not events:
        return
    cuts = merge_intervals((event["at"], event["end"]) for event in events)
    check_source_gaps(episode, cuts)
    source = [(unmuted_spans(episode, fps), "samples")]
    tracks = audio_tracks(episode)
    overlays = tracks[1:3]
    for first, last, members in merged_windows(events, total):
        dry = mix_window(tools, folder, audio, source, fps, first, last)
        added = mix_window(tools, folder, audio, overlays, fps, first, last)
        unmuted = pcm(a + b for a, b in zip(dry, added, strict=True))
        expected = unmuted[:]
        for a, b in cuts:
            left, right = 2 * (max(first, a) - first), 2 * (min(last, b) - first)
            if left < right:
                expected[left:right] = pcm(added[left:right])
        edited = [(max(first, item["at"]), min(last, item["end"])) for item in transitions
                  if item["at"] < last and first < item["end"]]
        if edited:
            planned_mix = pcm(mix_window(tools, folder, audio, tracks, fps, first, last))
            for a, b in edited:
                left, right = 2 * (a - first), 2 * (b - first)
                expected[left:right] = planned_mix[left:right]
        actual = decoded_window(tools, path, expected, first, last, total)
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
