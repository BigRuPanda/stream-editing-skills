"""Export calculations shared by both adapters. Track selection stays format-specific."""
from array import array
from fractions import Fraction

from .audio import SAMPLE_RATE, sample_at
from .pcm import BLOCK as CHUNK_BYTES, FRAME_BYTES as BYTES_PER_SAMPLE


def clip_frames(clip):
    return (clip["out"] - clip["in"]) * (2 if clip.get("replay") else 1)


def crop_filter(crop):
    return f"crop={crop['width']}:{crop['height']}:{crop['left']}:{crop['top']}:exact=1"


def write_silence(track, samples):
    if samples < 0:
        raise ValueError("Overlapping audio on a single track")
    remaining = samples * BYTES_PER_SAMPLE
    block = bytes(min(remaining, CHUNK_BYTES))
    while remaining:
        count = min(remaining, len(block))
        track.write(block[:count])
        remaining -= count


def audio_position(frame, fps):
    return sample_at(frame, fps)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fade_keys(spec, gain):
    if spec.get("gain_keys"):
        return {spec["in"]+t:v for t,v in spec["gain_keys"]}
    start, end = spec["in"], spec["out"]
    fade_in, fade_out = spec.get("fade_in", 0), spec.get("fade_out", 0)
    require(0 <= fade_in and 0 <= fade_out and fade_in + fade_out <= end - start,
            "Invalid audio fade lengths")
    if not (fade_in or fade_out):
        return {}
    keys = {start: 0.0 if fade_in else gain, end: 0.0 if fade_out else gain}
    if fade_in:
        keys[start + fade_in] = gain
    if fade_out:
        keys[end - fade_out] = gain
    return dict(sorted(keys.items()))


def mix_window(tools, folder, audio, tracks, fps, first, last):
    mix = [0] * (2 * (last - first))
    for clips, unit in tracks:
        rate = SAMPLE_RATE if unit == "samples" else fps
        for clip in clips:
            at = sample_at(clip["at"], rate)
            end = sample_at(clip["at"] + clip["out"] - clip["in"], rate)
            begin, finish = max(first, at), min(last, end)
            if begin >= finish:
                continue
            file = folder / clip["path"] if "path" in clip else audio
            skip, length = begin - at, finish - begin
            offset = 2 * (begin - first)
            fade_in = sample_at(clip["at"] + clip.get("fade_in", 0), rate) - at
            fade_out = end - sample_at(clip["at"] + clip["out"] - clip["in"] - clip.get("fade_out", 0), rate)
            source = Fraction(clip["in"]) / rate + Fraction(skip, SAMPLE_RATE)
            samples = array("h", tools.read_pcm(file, source, length))
            volume = 10 ** (clip.get("gain_db", 0) / 20)
            for i in range(length):
                position = skip + i
                gain = volume
                if fade_in and position < fade_in:
                    gain *= position / fade_in
                remaining = end - at - position
                if fade_out and remaining < fade_out:
                    gain *= remaining / fade_out
                if clip.get("gain_keys"):
                    from .gain import gain_at
                    gain=gain_at(clip,position)
                mix[offset + 2 * i] += round(samples[2 * i] * gain)
                mix[offset + 2 * i + 1] += round(samples[2 * i + 1] * gain)
    return mix


def merged_windows(events, total):
    windows = []
    for event in events:
        a = max(0, event["at"] - (event["in"] - event["word_in"]) - 4800)
        b = min(total, event["end"] + (event["word_out"] - event["out"]) + 4800)
        windows.append((a, b, event))
    groups = []
    for a, b, event in sorted(windows, key=lambda window: window[:2]):
        if groups and a <= groups[-1][1] and max(b, groups[-1][1]) - groups[-1][0] <= 5 * SAMPLE_RATE:
            first, last, members = groups[-1]
            members.append((a, b, event))
            groups[-1] = (first, max(b, last), members)
        else:
            groups.append((a, b, [(a, b, event)]))
    return groups
