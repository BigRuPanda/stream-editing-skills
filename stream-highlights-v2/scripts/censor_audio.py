import _stream_core
from stream_core.audio import (
    SAMPLE_RATE, MUTE_BOUNDS, sample_at, source_audio_spans, merge_intervals, mute_bounds,
    retained_words, split_source_audio, compile_mutes, slice_audio,
)


def audio_tracks(episode):
    base = episode.get("source_audio")
    source_unit = "samples" if base is not None else "frames"
    if base is None:
        base = [clip for clip in episode["clips"] if not clip.get("replay")]
    tracks = [(base, source_unit)]
    for kind in ("sfx", "music"):
        tracks.append(([clip for clip in episode["overlays"] if clip["kind"] == kind], "frames"))
    if episode.get("censor_audio"):
        tracks.append((episode["censor_audio"], "samples"))
    if episode.get("source_audio_alt"):
        tracks.append((episode["source_audio_alt"], "samples"))
    return tracks
