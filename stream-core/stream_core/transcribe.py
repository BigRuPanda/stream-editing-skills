import argparse
import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

from .onnx_speech import CONTEXT, CORE, GigaAMSession, MODEL_ID, RATE, recognize_ranges
from .original import describe, number, tracks


def source_sample(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(f"Expected nonnegative source seconds, got {value!r}")
    return round(value * RATE)


def retained_ranges(path, episode_id):
    plan = json.loads(path.read_text(encoding="utf-8-sig"))
    matches = [episode for episode in plan["episodes"] if episode["id"] == episode_id]
    if len(matches) != 1 or not matches[0]["keep"]:
        raise ValueError(f"Choose a draft episode with retained source audio: {episode_id}")
    ranges = []
    for start, end in sorted((source_sample(clip["in"]), source_sample(clip["out"]))
                             for clip in matches[0]["keep"]):
        if start >= end:
            raise ValueError("The draft contains an empty source interval")
        if ranges and start <= ranges[-1][1]:
            ranges[-1] = (ranges[-1][0], max(end, ranges[-1][1]))
        else:
            ranges.append((start, end))
    return ranges


def _pad_video_tail(ffprobe, source, track, raw, origin, limit, end):
    """Only extend a complete decode past a known end of the selected track."""
    data = json.loads(subprocess.check_output([ffprobe, "-v", "error", "-show_streams", "-show_format",
                                               "-of", "json", source]))
    try:
        _, audio = tracks(data, track)
    except ValueError:  # Audio-only inputs have no picture to pad to.
        return limit
    if (number(data.get("format", {}).get("start_time"), None) is None
            or all(number(audio.get(k), None) is None for k in ("start_pts", "start_time"))):
        return limit
    info = describe(data, track)
    # first_pts=0 already places samples relative to the seek on the playback
    # clock. The offset belongs only in this check, never in the word times.
    audio_end = round((info["audio_offset"] + info["audio_duration"]) * RATE)
    if info["audio_duration"] <= 0 or limit < audio_end:
        return limit
    picture_end = source_sample(info["duration"])
    target = min(end, picture_end) if end is not None else picture_end
    if target > limit:
        with raw.open("r+b") as pcm:
            pcm.truncate((target - origin) * 2)
        return target
    return limit


def transcribe(args, source, temp, *, session=None):
    session = session or GigaAMSession(args.runtime_config, args.device or "cuda", args.model)
    recognizer, frame_step = session.load()
    ranges = retained_ranges(args.plan, args.episode) if args.plan else None
    start = ranges[0][0] if ranges else source_sample(args.start)
    end = ranges[-1][1] if ranges else None
    if args.duration is not None:
        end = start + source_sample(args.duration)
    origin = max(0, start - CONTEXT)
    raw = Path(temp) / "input.pcm"
    extraction = [args.ffmpeg or session.config.get("ffmpeg", "ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin",
                  "-xerror", "-ss", f"{origin / RATE:.8f}", "-i", str(source), "-map", f"0:a:{args.audio_track}"]
    if end is not None:
        extraction.extend(["-t", f"{(end + CONTEXT - origin) / RATE:.8f}"])
    extraction.extend(["-af", f"aresample={RATE}:async=1:first_pts=0", "-ar", str(RATE), "-ac", "1",
                       "-f", "s16le", str(raw)])
    subprocess.run(extraction, check=True)
    limit = origin + raw.stat().st_size // 2
    if (end is None or limit < end) and session.config.get("ffprobe"):
        limit = _pad_video_tail(session.config["ffprobe"], source, args.audio_track, raw, origin, limit, end)
    if ranges and limit < end:
        raise ValueError(f"Missing retained source audio after {limit / RATE:.6f} s")
    end = min(end, limit) if end is not None else limit
    if start >= end:
        raise ValueError("No audio at the requested source interval")
    ranges = ranges or [(start, end)]
    records = recognize_ranges(recognizer, frame_step, raw, origin, ranges, CORE // 2 if args.shift_windows else 0)
    return {"source": str(source), "offset": start / RATE, "duration": (end - start) / RATE,
            "engine": "gigaam", "model": MODEL_ID, "device": session.device, "audio_track": args.audio_track,
            "language": "auto", "timestamps": "token-estimates",
            "ranges": [{"in": a / RATE, "out": b / RATE} for a, b in ranges], "segments": records}


def validated_source(args):
    if args.start < 0 or (args.duration is not None and args.duration <= 0) or args.audio_track < 0:
        raise ValueError("Provide a nonnegative start and audio track, and a positive duration")
    if bool(args.plan) != bool(args.episode) or (args.plan and (args.start or args.duration is not None)):
        raise ValueError("Use --plan and --episode together, or use --start and --duration")
    source = args.source.resolve(strict=True)
    if args.output.resolve() in (source, args.plan.resolve() if args.plan else None):
        raise ValueError("Transcript output must differ from its inputs")
    return source


def save_transcript(args, source, *, session=None):
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="stream-asr-", dir=args.output.parent) as temp:
        result = transcribe(args, source, temp, session=session)
        output = Path(temp) / "transcript.json"
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        output.replace(args.output)
    return result


def main():
    parser = argparse.ArgumentParser(description="Transcribe a local stream with absolute timestamps")
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--engine", choices=("gigaam",), default="gigaam")
    parser.add_argument("--model", type=Path, help="Override the local GigaAM v4 RNN-T weights directory")
    parser.add_argument("--runtime-config", type=Path, required=True)
    parser.add_argument("--device", choices=("cpu", "cuda"))
    parser.add_argument("--start", type=float, default=0)
    parser.add_argument("--duration", type=float)
    parser.add_argument("--audio-track", type=int, default=0)
    parser.add_argument("--plan", type=Path, help="Recognize only original audio retained by the draft")
    parser.add_argument("--episode", help="Draft episode to read from --plan")
    parser.add_argument("--shift-windows", action="store_true", help="Move ONNX recognition boundaries by half a window")
    parser.add_argument("--ffmpeg")
    args = parser.parse_args()
    try:
        source = validated_source(args)
    except ValueError as error:
        parser.error(str(error))
    result = save_transcript(args, source)
    print(f"{MODEL_ID} ({result['device']}): "
          f"saved {len(result['segments'])} segments to {args.output}")


if __name__ == "__main__":
    if __package__:
        from .cli_text import configure_text_streams
    else:
        from cli_text import configure_text_streams
    configure_text_streams()
    try:
        main()
    except (OSError, KeyError, TypeError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"transcribe: {error}")
