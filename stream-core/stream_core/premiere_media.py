"""Import complete movies into the bundled Premiere writer on their playback clock."""
from fractions import Fraction
import json
import mmap
from pathlib import Path
import struct
import subprocess

from . import read_json
from .export_common import require
from .media_identity import file_identity
from .original import describe, number, tracks
from .time_map import TICKS, movie_candidate, verified_trial


VIDEO_DISPLAY = {
    Fraction(24000, 1001): 110, Fraction(24): 100, Fraction(25): 101,
    Fraction(30000, 1001): 103, Fraction(30): 104, Fraction(50): 105,
    Fraction(60000, 1001): 107, Fraction(60): 108,
}


def frame_ticks(fps):
    rate = Fraction(fps)
    require(rate > 0, "Premiere frame rate must be positive")
    ticks = TICKS / rate
    require(ticks.denominator == 1, f"Premiere cannot represent {fps} FPS exactly")
    return int(ticks)


def trial_movie(source, fps):
    """New timelines use elapsed time. Only an existing saved clock requests the old proof."""
    return None


def legacy_trial(source, fps, saved):
    from py_premiere.models import media_import

    candidate = movie_candidate(Path(source), Fraction(fps), media_import, legacy=saved is not None)
    return verified_trial(candidate, saved)


def _header(source, api):
    # Read the timecode, field order and clip ID when the library understands the header.
    # A long recording stays on disk even when the MP4 sample table is at the end.
    with source.open("rb") as media, mmap.mmap(media.fileno(), 0, access=mmap.ACCESS_READ) as data:
        suffix = source.suffix.lower()
        if suffix == ".avi":
            width, height, rate, frames, codec = api.read_avi_info(data)
            return api.MovieInfo(width, height, rate, 1, frames, codec, 0, False, 0, None)
        return api.read_mxf_info(data) if suffix == ".mxf" else api.read_mp4_info(data)


def _metadata(source, config):
    ffprobe = read_json(config)["ffprobe"]
    result = subprocess.run([ffprobe, "-v", "error", "-protocol_whitelist", "file",
                             "-show_streams", "-show_format", "-of", "json", source], capture_output=True)
    if result.returncode:
        message = result.stderr.decode("utf-8", "replace").strip()
        raise ValueError(f"Cannot read Premiere source {source.name}: {message}")
    return json.loads(result.stdout)


def _video_profile(api, container, video, header):
    # A fourcc alone is insufficient. Verify the decoder and use only profiles
    # which the bundled writer can actually serialize for this container.
    tag = video.get("codec_tag_string")
    name = video.get("codec_name")
    if container == "mov":
        codec = tag
        if tag == "hev1" and name == "hevc":
            # The Premiere field for either HEVC sample entry is literally 'HEVC'.
            codec = "hvc1"
    else:
        codec = header.codec if header else tag
    expected = {"avc1": "h264", "hvc1": "hevc", "apch": "prores", "AVdh": "dnxhd",
                "DIB ": "rawvideo", "MJPG": "mjpeg", "MPEG": "mpeg2video"}
    require((container, codec) in api.MOVIE_STREAM_PROFILES and expected.get(codec) == name,
            f"Premiere project writer has no supported {container} video profile for {name} ({tag})")
    return codec


def _playback(source, timeline, embedded, config, api, container, header):
    data = _metadata(source, config)
    require(container in data["format"]["format_name"].split(","),
            f"Premiere source container disagrees with its extension: {source.name}")
    audio_ref = timeline.get("audio") or {}
    index = audio_ref.get("track", 0)
    fps = Fraction(timeline["fps"])
    info = describe(data, index, fps)
    video, audio = tracks(data, index)
    route = audio_ref.get("route")
    if route:
        from .original import audio_route
        require(route['mode']==('embedded' if embedded else 'wav'), 'Wrong audio reference type')
        bounds=audio_route(info,[])
        require(all(route[k]==bounds[k] for k in ('available_end','offset_samples')),
                'Actual sound duration differs from prepared source')
        if embedded:
            require(bounds==route, 'Incompatible embedded audio')
    require((info["width"], info["height"], info["frames"], Fraction(info["fps"])) ==
            (timeline["width"], timeline["height"], timeline["source_frames"], fps),
            "Premiere source metadata differs from the prepared timeline")
    reference = timeline.get("source", {})
    require(reference.get("video_index", video["index"]) == video["index"],
            "Premiere source video track differs from the prepared timeline")
    require(info["rotation"] in (0, 90, 180, 270), "Unsupported Premiere source rotation")
    codec = _video_profile(api, container, video, header)
    rate = Fraction(info["native_fps"])
    duration = Fraction(info["duration_exact"])
    # Exclusive ends are rounded on the sequence grid. Keep the entire original
    # duration when the final partial frame rounds down.
    require(abs(duration * fps - info["frames"]) <= Fraction(1, 2),
            "Premiere source duration differs from the playback grid")
    ticks = max(round(duration * TICKS), info["frames"] * frame_ticks(fps))
    sound = None
    if embedded:
        require(index == 0 and container == "mov" and audio.get("codec_name") == "aac",
                "Premiere needs a separate synchronized mix for this audio track")
        sound = api.MovieAudioInfo(info["audio_sample_rate"], info["audio_channels"],
                                   int(number(audio.get("nb_frames"))))
    if header:
        # A regular source preserves the reader's timecode and field metadata.
        return header._replace(width=info["width"], height=info["height"], codec=codec,
                               audio=sound), rate, ticks
    # The wheel rejects variable stts runs, fractional AVI rates and some
    # fragmented files. The playback duration is independent of sample count.
    field = {"tt": 1, "bt": 1, "bb": 2, "tb": 2}.get(video.get("field_order"), 0)
    movie = api.MovieInfo(info["width"], info["height"], rate.numerator, rate.denominator,
                          info["frames"], codec, 0, False, field, sound)
    return movie, rate, ticks


def movie_probe(source, timeline, embedded_audio, config):
    from py_premiere.models import media_import as api, project

    source = Path(source).resolve(strict=True)
    suffix = source.suffix.lower()
    require(suffix in api.MOVIE_CONTAINERS,
            f"Premiere project writer does not support the original {suffix} container: {source.name}")
    container = api.MOVIE_CONTAINERS[suffix]
    identity = file_identity(source)
    audio_ref = timeline.get("audio") or {}
    require(audio_ref.get("identity", identity) == identity, "Premiere source changed since preparation")
    saved = timeline.get("source", {}).get("clock", audio_ref.get("clock"))
    fps = Fraction(timeline["fps"])
    if saved is not None:
        candidate = movie_candidate(source, fps, api, legacy=True)
        verified_trial(candidate, saved)
        header = candidate[0]
    else:
        try:
            header = _header(source, api)
        except (NotImplementedError, ValueError, struct.error, IndexError):
            header = None
    if saved is None and (audio_ref or not header or header.timescale != fps * header.frame_duration):
        movie, rate, duration = _playback(source, timeline, embedded_audio, config, api, container, header)
    else:
        # Existing clock proofs and video-only generated graphics keep their
        # original, exact frame-count contract.
        movie = header
        rate = Fraction(movie.timescale, movie.frame_duration)
        require(rate == fps and (movie.width, movie.height, movie.frames) ==
                (timeline["width"], timeline["height"], timeline["source_frames"]),
                "Premiere source metadata differs from the prepared timeline")
        duration = movie.frames * frame_ticks(rate)
    require((container, movie.codec) in api.MOVIE_STREAM_PROFILES,
            f"Unsupported Premiere {suffix} codec {movie.codec}")
    audio = movie.audio if embedded_audio else None
    if embedded_audio:
        require(audio is not None and audio.channels in (1, 2),
                "Premiere needs a separate synchronized mono or stereo mix for this source")
        require((audio.channels, audio.sample_rate) == (audio_ref["channels"], audio_ref["sample_rate"]),
                "Premiere source audio differs from the prepared timeline")
        require(audio.sample_rate > 0 and TICKS % audio.sample_rate == 0,
                "Premiere source audio needs a standard sample rate")
    require(file_identity(source) == identity, "Premiere source changed during probe")
    ticks = frame_ticks(rate)
    display = api.TIMECODE_FORMATS.get((ticks, movie.drop_frame), VIDEO_DISPLAY.get(rate, 109))
    return project._MovieProbe(movie.width, movie.height, ticks, duration, container, movie.codec,
                               audio, movie.field_order, movie.clip_id, movie.start_timecode * ticks, display)


def audio_stream(document, media):
    stream = document.resolve(media.find("AudioStream"))
    channels = len(json.loads(stream.findtext("AudioChannelLayout")))
    sample_rate, remainder = divmod(TICKS, int(stream.findtext("FrameRate")))
    require(remainder == 0 and channels in (1, 2), "Unexpected Premiere audio channel layout or sample rate")
    return channels, sample_rate


def verify_movie_stream(document, media, probe):
    """Compare the saved master and stream objects with the full on-disk input."""
    from py_premiere.models.media_import import new_movie_video_stream

    require(media.find("VideoStream") is not None, "Premiere lost the original video stream")
    stream = document.resolve(media.find("VideoStream"))
    expected = new_movie_video_stream(probe.width, probe.height, probe.frame_rate, probe.duration,
                                      probe.container, probe.codec, probe.field_order)
    for tag in ("FrameRate", "Duration", "FrameRect", "CodecType", "OriginalFieldType"):
        require(stream.findtext(tag) == expected.findtext(tag),
                f"Premiere media clock or video profile differs from source ({tag})")
    require((media.find("AudioStream") is not None) == (probe.audio is not None),
            "Unexpected Premiere embedded audio configuration")
    if probe.audio:
        audio = document.resolve(media.find("AudioStream"))
        require(int(audio.findtext("Duration", "0")) == probe.duration and
                audio_stream(document, media) == (probe.audio.channels, probe.audio.sample_rate),
                "Premiere embedded audio differs from source")
    for kind in (("Video", "Audio") if probe.audio else ("Video",)):
        masters = [master for master in document.root.findall(kind + "MediaSource")
                   if document.resolve(master.find("MediaSource/Media")) is media]
        require(len(masters) == 1 and int(masters[0].findtext("OriginalDuration", "0")) == probe.duration,
                f"Premiere {kind} master duration differs from source")
