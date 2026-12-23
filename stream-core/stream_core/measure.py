"""Collect local audio measurements on the source clock."""

from array import array
from contextlib import suppress
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile


BLOCK_SECONDS = 30
AUDIO_RATE, AUDIO_STEP = 16000, 0.125
def _measurement_json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def _measurement_digest(value):
    return hashlib.sha256(_measurement_json(value).encode('utf-8')).hexdigest()


def measurement_key(run: dict, span: tuple, settings: dict) -> str:
    """Identify a measurement of one verified source revision in one run."""
    return _measurement_digest({
        'run': run['run_id'], 'config': run['config_hash'],
        'source': run['analysis_source'], 'source_id': run.get('editing_id') or run['source_id'],
        'video_stream': run['analysis_video_index'], 'audio_stream': run.get('analysis_audio_index',run['analysis_track']),
        'audio_track': run['analysis_track'], 'span': [float(point) for point in span],
        'source_clock': run.get('analysis_pts_digest', run.get('pts_digest')), 'run_fps': run['fps'],
        'settings': settings,
    })


def cached_measurement(directory, run, span, settings, collect):
    """Reuse a single measurement and give fresh and replayed results the same shape."""
    if directory is None:
        return collect()[0]

    def rows(metadata):
        value, complete = collect()
        metadata['complete'] = complete
        yield value

    result, = measurement_rows(directory, run, span, settings, rows, {})
    return result


def _replay_measurement(path, key, metadata):
    if path.is_symlink():
        return False
    try:
        file = path.open('rb')
    except OSError:
        return False
    with file:
        digest = hashlib.sha256()
        for line in file:
            if line.startswith(b'{'):
                try:
                    trailer = json.loads(line)
                    saved = trailer['metadata']
                    if (trailer['key'] != key or saved['complete'] is not True or file.read(1)
                            or trailer['digest'] != _measurement_digest([digest.hexdigest(), saved])):
                        return False
                except (KeyError, TypeError, ValueError):
                    return False
                break
            digest.update(line)
        else:
            return False
        metadata.update(saved)
        file.seek(0)
        for line in file:
            if line.startswith(b'{'):
                break
            yield json.loads(line)[0]
    return True


def _measurement_path(directory, key):
    with suppress(OSError, RuntimeError):
        folder = directory.resolve() / 'measurements'
        if folder.resolve() == folder:
            return folder / f'{key}.jsonl'
    return None


def measurement_rows(directory, run, span, settings, collect, metadata):
    """Stream JSON rows and reuse them only after a complete, verified write."""
    if directory is None:
        yield from collect(metadata)
        return
    key = measurement_key(run, span, settings)
    path = _measurement_path(directory, key)
    emitted = 0
    file = None
    if path is not None:
        saved = {}
        replay = _replay_measurement(path, key, saved)
        while True:
            try:
                row = next(replay)
            except StopIteration as end:
                if end.value:
                    metadata.update(saved)
                    return
                break
            except OSError:
                break
            emitted += 1
            yield row

        with suppress(OSError):
            path.parent.mkdir(exist_ok=True)
            file = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)

    digest = hashlib.sha256()
    saving = file is not None
    try:
        for index, row in enumerate(collect(metadata)):
            line = (_measurement_json([row]) + '\n').encode('utf-8')
            if saving:
                try:
                    file.write(line)
                    digest.update(line)
                except OSError:
                    saving = False
            # A read error can follow a verified prefix. Decode again without repeating it.
            if index >= emitted:
                yield json.loads(line)[0]
        if saving and metadata.get('complete') is True:
            trailer = {'key': key, 'metadata': metadata,
                       'digest': _measurement_digest([digest.hexdigest(), metadata])}
            with suppress(OSError):
                file.write((_measurement_json(trailer) + '\n').encode('utf-8'))
                file.flush()
                os.fsync(file.fileno())
                file.close()
                Path(file.name).replace(path)
    finally:
        if file is not None:
            with suppress(OSError):
                file.close()
            with suppress(OSError):
                Path(file.name).unlink(missing_ok=True)


@dataclass(frozen=True)
class Window:
    start: float
    end: float

    @property
    def duration(self):
        return self.end - self.start

    def blocks(self):
        for offset in range(0, math.ceil(self.duration), BLOCK_SECONDS):
            start = self.start + offset
            yield Window(start, min(self.end, start + BLOCK_SECONDS))

    def overlap(self, start, end):
        return start < self.end and (end > self.start or start == end == self.start)


def event(kind, start, end, confidence, **evidence):
    return {"kind": kind, "start": start, "end": end,
            "confidence": round(confidence, 3) if confidence is not None else None,
            "evidence": evidence}


def run_tool(command, timeout=60, input_data=None):
    result = subprocess.run(command, input=input_data, capture_output=True, timeout=timeout, check=False)
    if result.returncode:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"{Path(command[0]).name} exited with code {result.returncode}: {message[-1800:]}")
    return result


def ffmpeg_window(ffmpeg, source, window, loglevel="error"):
    return [ffmpeg, "-hide_banner", "-loglevel", loglevel, "-nostats", "-nostdin", "-protocol_whitelist", "file",
            "-ss", f"{window.start:.9f}", "-t", f"{window.duration:.9f}", "-i", str(source)]


def dbfs(level):
    return 20 * math.log10(max(1e-6, level / 32768))


def audio_measurements(ffmpeg, source, window, track, channels):
    samples_per_window = round(AUDIO_STEP * AUDIO_RATE) * channels
    measurements = []
    for block in window.blocks():
        pcm = run_tool(ffmpeg_window(ffmpeg, source, block) + [
            "-map", f"0:a:{track}", "-af", f"aresample={AUDIO_RATE}:async=1:first_pts=0",
            "-ar", str(AUDIO_RATE), "-ac", str(channels), "-f", "s16le", "pipe:1",
        ]).stdout
        samples = array("h", pcm)
        if sys.byteorder != "little":
            samples.byteswap()
        del samples[round(block.duration * AUDIO_RATE) * channels:]
        if len(samples)//channels+1 < round(block.duration*AUDIO_RATE):
            raise ValueError(f'Incomplete audio at {block.start}..{block.end} on track {track}')
        for offset in range(0, len(samples), samples_per_window):
            frame = samples[offset:offset + samples_per_window]
            peak = max(map(abs, frame))
            channel_samples = [frame[index::channels] for index in range(min(channels, len(frame)))]
            rms = max(math.sqrt(sum(sample * sample for sample in lane) / len(lane)) for lane in channel_samples)
            start = block.start + offset / (AUDIO_RATE * channels)
            end = min(block.end, start + len(frame) / (AUDIO_RATE * channels))
            measurements.append((start, end, dbfs(rms), dbfs(peak)))
    return measurements


def audio_events(measurements):
    hits = []
    for index, (start, end, rms, peak) in enumerate(measurements):
        neighbors = measurements[max(0, index - 16):index + 17]
        baseline = median(item[2] for item in neighbors)
        baseline_peak = median(item[3] for item in neighbors)
        rms_detected = rms >= -32 and rms - baseline >= 9
        peak_detected = peak >= -12 and peak - baseline_peak >= 12
        if rms_detected or peak_detected:
            hits.append((start, end, max(rms - baseline - 9 if rms_detected else 0,
                                         peak - baseline_peak - 12 if peak_detected else 0), {
                "rms_dbfs": round(rms, 1), "peak_dbfs": round(peak, 1),
                "baseline_rms_dbfs": round(baseline, 1), "baseline_peak_dbfs": round(baseline_peak, 1),
                "trigger": "rms_and_peak" if rms_detected and peak_detected else "rms" if rms_detected else "peak",
            }))
    result = []
    for group in consecutive_hits(hits, AUDIO_STEP * 0.1):
        start, _, excess, evidence = max(group, key=lambda hit: hit[2])
        result.append(event(
            "audio_spike", group[0][0], group[-1][1], min(0.9, 0.55 + excess / 50),
            method="relative_sample_level_dbfs", strongest_window_start=round(start, 6), **evidence,
        ))
    return result


def consecutive_hits(hits, gap):
    group = []
    for hit in hits:
        if group and hit[0] - group[-1][1] > gap:
            yield group
            group = []
        group.append(hit)
    if group:
        yield group


def save_report(output, report):
    if output.exists():
        raise FileExistsError(f"output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(report, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
        # Windows rename and POSIX hard-link creation both fail if the target already exists.
        if os.name == "nt":
            temporary.rename(output)
        else:
            os.link(temporary, output)
    except FileExistsError as error:
        raise FileExistsError(f"output already exists: {output}") from error
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
