"""Compare the edit to the decoded delivery in bounded, sample-aligned blocks."""
from collections.abc import Iterable
from contextlib import contextmanager
from pathlib import Path
import subprocess
import tempfile

from .audio import SAMPLE_RATE


FRAME_BYTES = 4  # one signed 16-bit sample in each channel
WINDOW = SAMPLE_RATE // 50  # 20 ms


class _SignalMismatch(ValueError):
    """Only waveform or level differences can be explained by codec artifacts."""


def _mismatch(start, stop, reason, error=ValueError):
    raise error(f"Audio mix differs at {start / SAMPLE_RATE:.6f}–{stop / SAMPLE_RATE:.6f} s ({reason})")


def _blocks(stream, samples, label):
    """Retain incomplete stereo frames, even when the pipe splits a single int16."""
    remaining = samples * FRAME_BYTES
    block = bytearray()
    for chunk in stream:
        view = memoryview(chunk)
        while view:
            if not remaining:
                _mismatch(samples, samples + max(1, len(view) // FRAME_BYTES), f"extra {label} PCM")
            # Keep a sub-window fractional-frame tail with the previous second.
            size = (remaining if remaining < (SAMPLE_RATE + WINDOW) * FRAME_BYTES
                    else SAMPLE_RATE * FRAME_BYTES)
            take = min(len(view), size - len(block))
            block.extend(view[:take])
            view = view[take:]
            if len(block) == size:
                yield block
                remaining -= size
                block = bytearray()
    if remaining:
        _mismatch(samples - remaining // FRAME_BYTES + len(block) // FRAME_BYTES, samples, f"short {label} PCM")


def compare_mix(expected: Iterable[bytes], actual: Iterable[bytes], samples: int) -> None:
    """Compare synchronous stereo s16le at 48 kHz, with no search for a better offset."""
    import numpy as np

    if samples <= 0:
        raise ValueError("An audio mix must have a positive sample count")
    for number, (a, b) in enumerate(zip(_blocks(expected, samples, "reference"),
                                       _blocks(actual, samples, "delivered"), strict=True)):
        if a == b:
            continue
        ref, decoded = (np.frombuffer(data, dtype="<i2").astype(np.float32).reshape(-1, 2)
                        for data in (a, b))
        edges = np.arange(0, len(ref), WINDOW)
        # A tiny final window alone can be dominated by AAC ringing.
        if len(edges) > 1 and len(ref) - edges[-1] < WINDOW // 2:
            edges = edges[:-1]
        lengths = np.diff(np.append(edges, len(ref)))[:, None]

        def power(data):
            return np.add.reduceat(data * data, edges, axis=0) / lengths

        energy = power(ref)
        level = np.sqrt(energy)
        decoded_power = power(decoded)
        level_delta = np.abs(level - np.sqrt(decoded_power))
        error = decoded - ref
        # AAC can discard a substantial part of broadband noise. Also check
        # the waveform averaged over 8 samples, where speech survives coding.
        padded = np.pad(error, ((0, -len(error) % 8), (0, 0)))
        low = padded.reshape(-1, 8, 2).mean(axis=1)
        low_error = np.add.reduceat(low * low, edges // 8, axis=0) * 8 / lengths
        # On the reference stream AAC transients reached 40% of local RMS
        # at low levels, but only 12% over one second. Keep a tighter limit
        # for clearly audible, short missing effects even in a loud mix.
        bad = ((level_delta > np.maximum(128, .36 * level)) |
               (low_error > np.maximum(128 ** 2, .50 ** 2 * energy)) |
               (low_error > np.maximum(512 ** 2, .24 ** 2 * energy)) |
               (power(error) > np.maximum(96 ** 2, 1.05 ** 2 * energy)))
        if bad.any():
            i, channel = np.argwhere(bad)[0]
            start = number * SAMPLE_RATE + edges[i]
            _mismatch(start, start + lengths[i, 0], f"channel {channel + 1}", _SignalMismatch)
        if len(ref) >= SAMPLE_RATE // 4:
            start = number * SAMPLE_RATE
            mean_error = (low_error * lengths).sum(axis=0) / len(ref)
            mean_power = (energy * lengths).sum(axis=0) / len(ref)
            # The 8-sample mean cancels tones at multiples of 6 kHz.
            # Full-band RMS drift over one second peaked at 6.2% on the
            # reference stream (with the same quiet-level floor).
            rms = np.sqrt(mean_power)
            decoded_rms = np.sqrt((decoded_power * lengths).sum(axis=0) / len(ref))
            if (np.abs(rms - decoded_rms) > np.maximum(80, .18 * rms)).any():
                _mismatch(start, start + len(ref), "sustained level error", _SignalMismatch)
            if (mean_error > np.maximum(80 ** 2, .18 ** 2 * mean_power)).any():
                _mismatch(start, start + len(ref), "sustained waveform error", _SignalMismatch)


@contextmanager
def pcm_pipe(ffmpeg, *inputs):
    """Stream one FFmpeg output and reap the child even on an early mismatch."""
    args = [ffmpeg, "-nostdin", "-v", "error", "-xerror", *map(str, inputs),
            "-ac", "2", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"]
    with subprocess.Popen(args, stdout=subprocess.PIPE) as process:
        try:
            yield iter(lambda: process.stdout.read(65536), b"")
            if status := process.wait():
                raise subprocess.CalledProcessError(status, args)
        finally:
            if process.poll() is None:
                process.kill()


def _decode(ffmpeg, path):
    # Decode once from playback zero. Let the demuxer consume codec priming
    # according to MP4 timestamps. Never pad a short tail to the expected size.
    # The s16le muxer accepts exactly one stream. Map every delivery track so
    # a second default track cannot hide behind an otherwise correct track 0.
    return pcm_pipe(ffmpeg, "-i", path, "-map", "0:a", "-af", "aresample=48000:async=1:first_pts=0")


def check_delivery(ffmpeg, path, inputs, samples, bitrate):
    """Use only the approved edit inputs for both PCM and codec references."""
    try:
        with pcm_pipe(ffmpeg, *inputs) as expected, _decode(ffmpeg, path) as actual:
            compare_mix(expected, actual, samples)
    except _SignalMismatch:
        # A hard cut from near full scale to silence can produce AAC ringing.
        # Only accept a reproducible artifact if the entire decoded track
        # matches an independent encode byte-for-byte, with exact coverage.
        with tempfile.TemporaryDirectory(prefix="verify-aac-") as temp:
            encoded = Path(temp) / "reference.m4a"
            subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-xerror", *map(str, inputs),
                            "-c:a", "aac", "-b:a", bitrate, encoded], check=True)
            with _decode(ffmpeg, encoded) as expected, _decode(ffmpeg, path) as actual:
                for a, b in zip(_blocks(expected, samples, "reference"),
                                _blocks(actual, samples, "delivered"), strict=True):
                    if a != b:
                        raise
