"""Read the clock of the selected original. No media is written by this module."""
from fractions import Fraction
import json
from pathlib import Path
from struct import error as StructError
import subprocess

from . import read_json
from .media_identity import file_identity
from .original import describe, duration_of, number, start, tracks, rate_for
from .time_map import classify_pts, clock_digest, mp4_pts, pack_pts


def _clock(ffprobe, source, video, base, rate):
    def packets():
        raw = subprocess.check_output([ffprobe, "-v", "error", "-select_streams", str(video["index"]),
                                       "-show_entries", "packet=pts", "-of", "csv=p=0", source],
                                      stderr=subprocess.PIPE)
        return sorted(int(x.split(b",")[0]) for x in raw.splitlines() if x.strip())

    for method, read in (("table", lambda: mp4_pts(source, video, base)), ("ffprobe", packets)):
        try:
            if base <= 0:
                break
            pts = read()
            declared = number(video.get("nb_frames"))
            if not pts or (declared and len(pts) != declared):
                continue
            kind = classify_pts(pts, base, rate)
            return method, kind, pts, clock_digest(pts, base), pack_pts(pts)
        except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, StructError,
                OSError, subprocess.SubprocessError):
            continue
    return "duration", "estimated", [], None, None


def probe(config: Path, source: Path, track: int) -> dict:
    cfg = read_json(config)
    source = source.resolve(strict=True)
    identity = file_identity(source)
    raw = subprocess.check_output([cfg["ffprobe"], "-v", "error", "-show_streams", "-show_format",
                                   "-of", "json", source])
    data = json.loads(raw)
    info = describe(data, track)
    video, audio = tracks(data, track)
    origin = number(data.get("format", {}).get("start_time"))
    audio_origin = start(audio, origin)
    base = number(video.get("time_base"))
    rate = Fraction(info["native_fps"])
    method, kind, pts, digest, deltas = _clock(cfg["ffprobe"], source, video, base, rate)
    video_origin = pts[0]*base if pts else start(video, origin)
    if file_identity(source) != identity:
        raise ValueError("Source changed during probe")
    return dict(source=str(source), source_id=identity, duration=info["duration"],
                duration_exact=info["duration_exact"], container_origin=str(origin),
                video_origin=str(video_origin), audio_origin=str(audio_origin),
                pts_kind=kind, pts_method=method, pts_deltas=deltas, pts_digest=digest,
                packet_count=len(pts) if pts else None, source_frames=info["frames"],
                fps=str(rate), trial_import=False, audio_duration=str(duration_of(audio)),
                audio_rate_hz=info["audio_sample_rate"], audio_channels=info["audio_channels"],
                audio_codec=audio.get("codec_name"), config=str(config.resolve()), audio_track=track,
                audio_index=audio["index"], video_index=video["index"], origin=float(origin),
                video_offset=float(video_origin-origin), audio_offset=float(audio_origin-origin),
                video_base=str(base), audio_base=audio.get("time_base"), rate=str(rate),
                variable=kind!="cfr", requires_cfr=False, rotation=info["rotation"], sar=info["sar"],
                width=info["width"], height=info["height"], raw_width=info["raw_width"],
                raw_height=info["raw_height"], premiere_error="")


def prepare_source(info: dict, run: Path, fps: Fraction) -> dict:
    """Bind the sequence to the original, even if its presentation clock is incomplete."""
    original = Path(info["source"])
    if file_identity(original) != info["source_id"]:
        raise ValueError("Source changed during preparation")
    fps = rate_for(fps)
    frames = max(1, round(Fraction(info["duration_exact"]) * fps))
    return dict(editing_source=str(original), editing_id=info["source_id"], editing_route="original",
                analysis_track=info["audio_track"], analysis_audio_index=info["audio_index"],
                analysis_source=str(original), fps=str(fps), analysis_video_index=info["video_index"],
                source_frames=frames, analysis_pts_digest=info["pts_digest"],
                analysis_trial_import=False, analysis_pts_deltas=None,
                analysis_container_origin=info["container_origin"], analysis_video_origin=info["video_origin"],
                analysis_audio_origin=info["audio_origin"], analysis_video_base=info["video_base"],
                analysis_audio_base=info["audio_base"], analysis_pts_kind=info["pts_kind"])
