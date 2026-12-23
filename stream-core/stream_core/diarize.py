"""Join source-time GigaAM words with local speaker diarization."""

import argparse
from bisect import bisect_right
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from .onnx_speech import CONTEXT, RATE
from .transcribe import source_sample


MIN_COVERAGE = 0.5
MIN_MARGIN = 0.2
UTTERANCE_PAUSE = 0.8
NEMOTRON_SPEAKER_LIMIT = 8


def read_transcripts(paths):
    transcripts = [json.loads(path.read_text(encoding="utf-8-sig")) for path in paths]
    source = Path(transcripts[0]["source"]).resolve()
    track = transcripts[0]["audio_track"]
    ranges = []
    for transcript in transcripts:
        if transcript.get("engine") != "gigaam" or transcript.get("model") != "gigaam-v4-rnnt":
            raise ValueError("Provide GigaAM v4 RNN-T transcripts")
        if Path(transcript["source"]).resolve() != source or transcript["audio_track"] != track:
            raise ValueError("Transcripts must have the same source and audio track")
        ranges.extend((source_sample(r["in"]), source_sample(r["out"])) for r in transcript["ranges"])
    ranges.sort()
    previous_end = 0
    for start, end in ranges:
        if start < previous_end or end <= start:
            raise ValueError("Use non-overlapping positive source ranges from the first GigaAM pass")
        previous_end = end
    if not ranges:
        raise ValueError("No audio ranges in the GigaAM transcripts")
    return transcripts, source, track, ranges


def infer(config_path, source, track, origin, end, device_override):
    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    if "diarization" not in config:
        raise ValueError("Set the local diarization executable and model in the runtime configuration")
    diarization = config["diarization"]
    device = device_override or diarization["device"]
    executable = diarization["executable"]
    if device == "cpu":
        executable = diarization.get("cpu_executable", executable)
    executable = Path(executable).resolve(strict=True)
    model = Path(diarization["model"]).resolve(strict=True)
    # Keep the CLI's input in system temp, away from Cyrillic project paths
    # that the Windows native loader may fail to open.
    with tempfile.TemporaryDirectory(prefix="stream-diarize-") as directory:
        audio = Path(directory) / "audio.wav"
        subprocess.run(
            [config["ffmpeg"], "-hide_banner", "-loglevel", "error", "-nostdin",
             "-ss", f"{origin / RATE:.8f}", "-i", str(source), "-map", f"0:a:{track}",
             "-t", f"{(end + CONTEXT - origin) / RATE:.8f}",
             "-af", f"aresample={RATE}:async=1:first_pts=0", "-ar", str(RATE), "-ac", "1",
             "-c:a", "pcm_s16le", str(audio)],
            check=True,
        )
        result = subprocess.run(
            [str(executable), "diarize", str(audio), "--model", str(model), "--device", device,
             "--preset", "v3-offline", "--format", "rttm"],
            cwd=directory, capture_output=True, encoding="utf-8", errors="replace",
        )
        if result.returncode:
            raise RuntimeError(f"Nemotron diarization failed on {device}: {result.stderr.strip()}")
        origin_seconds = origin / RATE
        turns = parse_turns(result.stdout, origin_seconds)
        speakers = len({turn["speaker"] for turn in turns})
        report = {"engine": "nemotron-3", "model": model.name, "device": device,
                  "origin": origin_seconds, "nemotron_speaker_count": speakers}
        if speakers == NEMOTRON_SPEAKER_LIMIT:
            turns = recheck_with_community_one(config, audio, turns, report)
    return turns, report


def recheck_with_community_one(config, audio, turns, report):
    print("Nemotron reached 8 speakers. Rechecking the same audio with pyannote Community-1.",
          file=sys.stderr, flush=True)
    try:
        settings = config["diarization"].get("community_1", {})
        if not settings.get("model"):
            raise ValueError("Set diarization.community_1.model to the local Community-1 snapshot")
        model = Path(settings["model"]).resolve(strict=True)
        command = [
            config.get("python", sys.executable), "-B", "-X", "utf8",
            str(Path(__file__).with_name("community_one.py")), str(audio), str(model),
        ]
        if settings.get("packages"):
            command.extend(["--packages", str(Path(settings["packages"]).resolve(strict=True))])
        result = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace")
        if result.returncode:
            detail = result.stderr.strip().rsplit("\n", 1)[-1] or f"exit code {result.returncode}"
            raise RuntimeError(detail)
        alternate = json.loads(result.stdout)
        checked_device = alternate["device"]
        checked_turns = parse_turns(alternate["rttm"], report["origin"])
        if not checked_turns:
            raise ValueError("Community-1 returned no speaker turns")
    except (OSError, KeyError, ValueError, RuntimeError) as error:
        report["community_1"] = {"status": "failed", "error": str(error)}
        print(f"Community-1 recheck unavailable. Using Nemotron: {error}", file=sys.stderr, flush=True)
        return turns

    speakers = len({turn["speaker"] for turn in checked_turns})
    report["community_1"] = {"status": "complete", "speaker_count": speakers, "device": checked_device}
    if speakers > NEMOTRON_SPEAKER_LIMIT:
        report.update(engine="pyannote-community-1", model="pyannote-community-1", device=checked_device)
        turns = checked_turns
    print(f"Community-1 found {speakers} speakers. Using {report['engine']}.", file=sys.stderr, flush=True)
    return turns


def parse_turns(rttm, origin):
    records = []
    recording = None
    for line in rttm.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        columns = line.split()
        if len(columns) < 9 or columns[0] != "SPEAKER":
            raise ValueError(f"Invalid RTTM speaker row: {line}")
        file_channel = (columns[1], columns[2])
        if recording is not None and recording != file_channel:
            raise ValueError("Use a single recording and channel per RTTM")
        recording = file_channel
        start, duration = map(float, columns[3:5])
        source_sample(start)
        if source_sample(duration) <= 0:
            raise ValueError("RTTM speech duration must be positive")
        records.append((round(origin + start, 3), round(origin + start + duration, 3), columns[7]))
    labels = {}
    turns = []
    for start, end, label in sorted(records):
        labels.setdefault(label, f"SPEAKER_{len(labels) + 1:02}")
        turns.append({"start": start, "end": end, "speaker": labels[label]})
    return turns


def index_turns(turns):
    by_speaker = {}
    for turn in turns:
        spans = by_speaker.setdefault(turn["speaker"], [])
        start, end = turn["start"], turn["end"]
        if spans and start <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(end, spans[-1][1]))
        else:
            spans.append((start, end))
    return {speaker: (spans, [end for _, end in spans])
            for speaker, spans in by_speaker.items()}


def tag_word(word, turns_by_speaker):
    start, end = word["start"], word["end"]
    duration = end - start
    coverage = []
    active_spans = []
    for speaker, (spans, ends) in turns_by_speaker.items():
        coverage_seconds = 0
        for index in range(bisect_right(ends, start), len(spans)):
            left, right = spans[index]
            if left >= end:
                break
            left, right = max(start, left), min(end, right)
            if left < right:
                active_spans.append((left, right))
                coverage_seconds += right - left
        if coverage_seconds:
            coverage.append((coverage_seconds, speaker))

    last_end = start
    overlap = False
    for left, right in sorted(active_spans):
        overlap |= left < last_end
        last_end = max(last_end, right)
    coverage.sort(reverse=True)
    speaker = None
    if coverage:
        covered, strongest = coverage[0]
        second = coverage[1][0] if len(coverage) > 1 else 0
        if covered >= duration * MIN_COVERAGE and covered - second >= duration * MIN_MARGIN:
            speaker = strongest
    return {**word, "speaker": speaker, "speaker_overlap": overlap}


def group_utterances(segments):
    words = sorted((word for segment in segments for word in segment["words"]),
                   key=lambda word: (word["start"], word["end"]))
    utterances = []
    seen = set()
    for word in words:
        key = (word["start"], word["end"], word["text"])
        if key in seen:
            continue
        seen.add(key)
        last = utterances[-1] if utterances else None
        if (last and last["speaker"] == word["speaker"]
                and word["start"] - last["end"] < UTTERANCE_PAUSE):
            last["end"] = max(last["end"], word["end"])
            last["words"].append(word["text"])
            last["speaker_overlap"] |= word["speaker_overlap"]
        else:
            utterances.append({
                "start": word["start"], "end": word["end"], "speaker": word["speaker"],
                "speaker_overlap": word["speaker_overlap"], "words": [word["text"]],
            })
    for utterance in utterances:
        utterance["text"] = " ".join(utterance.pop("words"))
    return utterances


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("transcripts", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runtime-config", type=Path, required=True)
    parser.add_argument("--device", help="Override the local Nemotron device, e.g. cpu or vulkan:0")
    parser.add_argument("--rttm", type=Path, help="Reuse a single-track RTTM for the same source")
    parser.add_argument("--rttm-origin", type=float, help="Absolute source time of the external RTTM's zero")
    args = parser.parse_args()
    try:
        transcripts, source, track, ranges = read_transcripts(args.transcripts)
        output = args.output.resolve()
        inputs = [source, args.runtime_config.resolve(), *(path.resolve() for path in args.transcripts)]
        if args.rttm:
            inputs.append(args.rttm.resolve())
        if output in inputs:
            raise ValueError("Choose a separate output for the speaker transcript")
        if bool(args.rttm) != (args.rttm_origin is not None) or (args.rttm and args.device):
            raise ValueError("Use --rttm and --rttm-origin together, or run the local model")

        start, end = ranges[0][0], ranges[-1][1]
        if args.rttm:
            rttm = args.rttm.read_text(encoding="utf-8-sig")
            diarization = {"rttm": str(args.rttm.resolve()),
                           "origin": source_sample(args.rttm_origin) / RATE}
            turns = parse_turns(rttm, diarization["origin"])
        else:
            turns, diarization = infer(args.runtime_config, source, track, max(0, start - CONTEXT),
                                       end, args.device)
        turns_by_speaker = index_turns(turns)
        segments = []
        for transcript in transcripts:
            for segment in transcript["segments"]:
                words = [tag_word(word, turns_by_speaker) for word in segment["words"]]
                segments.append({**segment, "words": words})
        segments.sort(key=lambda segment: (segment["start"], segment["end"]))
        result = {
            **transcripts[0],
            "offset": start / RATE,
            "duration": (end - start) / RATE,
            "ranges": [{"in": left / RATE, "out": right / RATE} for left, right in ranges],
            "segments": segments,
            "diarization": diarization,
            "speaker_turns": turns,
            "speaker_utterances": group_utterances(segments),
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="stream-speakers-", dir=output.parent) as directory:
            pending = Path(directory) / output.name
            pending.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            pending.replace(output)
        print(f"Saved {len(result['speaker_utterances'])} speaker utterances to {output}")
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"diarize: {error}\n")


if __name__ == "__main__":
    if __package__:
        from .cli_text import configure_text_streams
    else:
        from cli_text import configure_text_streams
    configure_text_streams()
    main()
