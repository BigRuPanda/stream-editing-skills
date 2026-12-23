"""Sample-aligned stereo PCM for one assembly, with bounded render buffers."""

from collections import defaultdict
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path
import tempfile
import wave

from .audio import SAMPLE_RATE, sample_at
from .media import microsecond_timestamp

FRAME_BYTES = 4
BLOCK = 1024 * 1024
# A short preroll preserves codec history for dense early cuts. Avoid reading
# minutes of unused material for sparse edits later in a stream.
MAX_GAP = SAMPLE_RATE * 5
MAX_PREROLL = SAMPLE_RATE * 45


def _windows(ranges):
    group = []
    end = 0
    for i in sorted(range(len(ranges)), key=ranges.__getitem__):
        start, stop = ranges[i]
        if start < 0 or stop <= start:
            raise ValueError("Invalid PCM sample interval")
        if group and start - end > MAX_GAP:
            yield group, end
            group = []
        group.append(i)
        end = max(end, stop)
    if group:
        yield group, end


def _legacy_seek_allowed(tools, source, track):
    """Limit independent seeks to tested 48 kHz source layouts."""
    probe = tools.probe(Path(source))
    streams = probe["streams"]
    audio = [stream for stream in streams if stream["codec_type"] == "audio"]
    if track >= len(audio):
        raise ValueError("Invalid PCM track")
    selected = audio[track]
    if (selected.get("sample_rate") != str(SAMPLE_RATE) or selected.get("channels") != 2
            or selected.get("time_base") != "1/48000" or selected.get("start_time", "0") not in ("0", "0.000000")):
        return False
    # Even native 48 kHz AAC can carry state across packets. Starting the
    # decoder at a different cut must not change an existing slice.
    return ("wav" in probe["format"]["format_name"].split(",")
            and selected.get("codec_name") == "pcm_s16le")


def _continuous(tools, source, track, ranges, levels, windows, tmp):
    """Keep one resampler phase and discard whole seconds between disjoint windows."""
    floating = any(levels)
    width, fmt = (8, "f32le") if floating else (FRAME_BYTES, "s16le")
    path = tmp / "continuous.pcm"
    spans = {}
    kept = 0
    selections = []
    for group, last in windows:
        first_second = ranges[group[0]][0] // SAMPLE_RATE
        last_second = (last - 1) // SAMPLE_RATE
        selections.append(f"between(n,{first_second},{last_second})")
        for i in group:
            start, stop = ranges[i]
            offset = kept + start - first_second * SAMPLE_RATE
            spans[i] = path, offset * width, stop - start, floating
        kept += (last_second + 1 - first_second) * SAMPLE_RATE
    # asetnsamples pads only the final partial second. Each selected block is
    # exactly one second so file offsets stay independent of packet boundaries.
    script = tmp / "select.txt"
    script.write_text(f"aresample={SAMPLE_RATE}:async=1:first_pts=0,apad=whole_len={last},"
                      f"atrim=end_sample={last},asetnsamples=n={SAMPLE_RATE}:p=1,"
                      f"aselect='{'+'.join(selections)}',asetpts=N/SR/TB", encoding="ascii")
    tools.encode("-ss", "0", "-i", source, "-map", f"0:a:{track}", "-/filter:a", script,
                 "-ac", "2", "-ar", SAMPLE_RATE, "-f", fmt, path)
    if path.stat().st_size != kept * width:
        raise ValueError(f"Incorrect continuous PCM length for {source}")
    return spans


def _decode_windows(tools, source, track, ranges, levels, tmp):
    windows = list(_windows(ranges))
    sparse = len(windows) > 1 or min(ranges)[0] > MAX_PREROLL
    if sparse and not _legacy_seek_allowed(tools, source, track):
        return _continuous(tools, source, track, ranges, levels, windows, tmp)
    spans = {}
    for number, (group, last) in enumerate(windows):
        first = ranges[group[0]][0]
        # Use the established rounded seek for sparse late windows. Start
        # dense early audio at explicit zero to match read_pcm(0) priming.
        origin = 0 if first <= MAX_PREROLL else first
        seek = microsecond_timestamp(round(Fraction(origin * 1_000_000, SAMPLE_RATE)))
        filters = (f"aresample={SAMPLE_RATE}:async=1:first_pts=0,apad=whole_len={last-origin},"
                   f"atrim=start_sample={first-origin}:end_sample={last-origin}")
        # For an isolated clip apply its effects in the decoder itself.
        # A shared window needs float storage until individual clip cuts.
        if len(group) == 1 and levels[group[0]]:
            filters = ",".join([filters, "asetpts=PTS-STARTPTS", *levels[group[0]]])
        floating = len(group) > 1 and any(levels[i] for i in group)
        width, fmt = (8, "f32le") if floating else (FRAME_BYTES, "s16le")
        path = Path(tmp) / f"{number}.pcm"
        tools.encode("-ss", seek, "-i", source, "-map", f"0:a:{track}", "-af", filters,
                     "-ac", "2", "-ar", SAMPLE_RATE, "-f", fmt, path)
        if path.stat().st_size != (last - first) * width:
            raise ValueError(f"Incorrect PCM length for {source} at {seek}")
        for i in group:
            start, stop = ranges[i]
            spans[i] = path, (start - first) * width, stop - start, floating
    return spans


def _spans(tools, source, track, ranges, levels):
    """Provide seekable slices in map order, retaining float headroom for effects."""
    if track < 0:
        raise ValueError("Invalid PCM track")
    if not ranges:
        return
    with tempfile.TemporaryDirectory(prefix="pcm-") as tmp:
        spans = _decode_windows(tools, source, track, ranges, levels, Path(tmp))
        for i in range(len(ranges)):
            path, offset, length, floating = spans[i]
            if floating:
                # Read only this edit from the float spool. Apply fades relative
                # to its own sample zero, then quantize to signed 16-bit stereo.
                filtered = Path(tmp) / "filtered.pcm"
                filters = [f"atrim=end_sample={length}", "asetpts=PTS-STARTPTS", *levels[i]]
                tools.encode("-f", "f32le", "-ar", SAMPLE_RATE, "-ac", "2", "-skip_initial_bytes",
                             offset, "-i", path, "-af", ",".join(filters), "-f", "s16le", filtered)
                if filtered.stat().st_size != length * FRAME_BYTES:
                    raise ValueError("Audio filters changed the sample count")
                path, offset = filtered, 0
            with path.open("rb") as stream:
                stream.seek(offset)
                yield i, stream, length


def _copy(stream, length, write):
    remaining = length * FRAME_BYTES
    while remaining:
        block = stream.read(min(BLOCK, remaining))
        if not block:
            raise ValueError("Short PCM spool read")
        write(block)
        remaining -= len(block)


def pcm_ranges(tools, source: Path, track: int,
               ranges: list[tuple[int, int]], *, levels=None) -> Iterator[tuple[int, bytes]]:
    """Return one s16le stereo slice per request, in edit order."""
    for i, stream, length in _spans(tools, source, track, ranges, levels or [()] * len(ranges)):
        yield i, stream.read(length * FRAME_BYTES)


def write_pcm_waves(tools, source, track, ranges, targets):
    """Stream prepared Shorts media without materializing a whole group in RAM."""
    for i, stream, length in _spans(tools, source, track, ranges, [()] * len(ranges)):
        with wave.open(str(targets[i]), "wb") as out:
            out.setparams((2, 2, SAMPLE_RATE, length, "NONE", "not compressed"))
            _copy(stream, length, out.writeframesraw)


def _levels(length, gain, fade_in, fade_out):
    if isinstance(gain,dict):
        from .gain import filters
        return filters(gain)
    filters = []
    if gain:
        filters.append(f"volume={gain}dB")
    if fade_in:
        filters.append(f"afade=t=in:ss=0:ns={fade_in}:curve=tri")
    if fade_out:
        filters.append(f"afade=t=out:ss={length-fade_out}:ns={fade_out}:curve=tri")
    return filters


def render_pcm_tracks(tools, lanes, folder, fps, source, index):
    """Plan positions once, then fill disjoint parts of each zero-initialized lane."""
    batches = defaultdict(list)
    for target, clips, unit, total in lanes:
        rate = SAMPLE_RATE if unit == "samples" else fps
        cursor = 0
        for item in sorted(clips, key=lambda clip: clip["at"]):
            first = item["at"]
            last = first + item["out"] - item["in"]
            start, end = sample_at(first, rate), sample_at(last, rate)
            if start < cursor:
                raise ValueError("Overlapping audio on a single track")
            cursor = end
            fade_in = sample_at(first + item.get("fade_in", 0), rate) - start
            fade_out = end - sample_at(last - item.get("fade_out", 0), rate)
            key = (folder / item["path"], 0) if "path" in item else (source, index)
            origin = sample_at(item["in"], rate)
            interval = origin, origin + end - start
            batches[key].append((interval, target, start, item if item.get("gain_keys") else item.get("gain_db", 0), fade_in, fade_out))
        if total is not None and total < cursor:
            raise ValueError("Audio extends beyond track")
        with target.open("wb") as track:
            track.truncate((cursor if total is None else total) * FRAME_BYTES)
    for (path, stream), edits in batches.items():
        ranges = [edit[0] for edit in edits]
        levels = [_levels(b - a, gain, fi, fo) for (a, b), _, _, gain, fi, fo in edits]
        for i, stream_in, length in _spans(tools, path, stream, ranges, levels):
            _, target, start, *_ = edits[i]
            with target.open("r+b") as track:
                track.seek(start * FRAME_BYTES)
                _copy(stream_in, length, track.write)
