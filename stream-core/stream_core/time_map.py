"""Original presentation clock and readback of legacy Premiere timing proofs."""
from base64 import b64encode, b64decode
from bisect import bisect_right
from fractions import Fraction
from hashlib import sha256
from itertools import accumulate, pairwise, repeat
import mmap
from struct import iter_unpack, pack, unpack_from
import zlib

TICKS = 254016000000


def classify_pts(pts: list[int], base: Fraction, rate: Fraction) -> str:
    """Compare global phase against an integer number of rational frame periods."""
    if not pts or any(type(t) is not int for t in pts) or base <= 0 or rate <= 0:
        raise ValueError("Missing video timestamps or invalid timebase")
    ordered = sorted(pts)
    if any(a == b for a, b in pairwise(ordered)):
        raise ValueError("Ambiguous duplicate video timestamps")
    step = 1 / (Fraction(base) * rate)
    n, d = step.numerator, step.denominator
    # Some capture tools mux millisecond timestamps into a much finer timebase.
    # Bound the entire residual range, not just each successive delta.
    tolerance = max(d, round(d / (1000 * base)))
    low = high = 0
    prev = -1
    gap = False
    for point in ordered:
        elapsed = (point - ordered[0]) * d
        slot = (2 * elapsed + n) // (2 * n)
        residual = elapsed - slot * n
        low, high = min(low, residual), max(high, residual)
        if slot <= prev or high - low > tolerance:
            return "variable"
        gap |= slot > prev + 1
        prev = slot
    return "gap" if gap else "rounded" if high != low else "cfr"


def pack_pts(pts):
    """Delta coding keeps the complete ordered clock small in run/timebase JSON."""
    deltas = [pts[0], *(b - a for a, b in pairwise(pts))]
    return b64encode(zlib.compress(pack(f"<{len(deltas)}q", *deltas))).decode("ascii")


def unpack_pts(mapping):
    if not mapping.get("pts_deltas"):
        return []
    data = zlib.decompress(b64decode(mapping["pts_deltas"]))
    return list(accumulate(d for d, in iter_unpack("<q", data)))


def clock_digest(pts, base):
    raw = pack(f"<{len(pts)}q", *pts)
    return sha256(str(base).encode() + b":" + raw).hexdigest()


def source_ticks(mapping: dict, frame: int, fps: Fraction) -> int:
    """Boundary on the playback clock, shared by video and audio, including exclusive out."""
    if (type(frame) is not int or not 0 <= frame <= mapping["source_frames"] or fps <= 0
            or Fraction(mapping["fps"]) != fps):
        raise ValueError("Invalid source boundary or frame rate")
    return round(Fraction(frame * TICKS, 1) / fps)


def picture_at(mapping, frame, points=None):
    """Rank of original picture on the nearest-frame FFmpeg fps grid, holding over gaps."""
    fps = Fraction(mapping["fps"])
    source_ticks(mapping, frame, fps)
    if frame == mapping["source_frames"]:
        raise ValueError("Exclusive end is not a picture")
    pts = unpack_pts(mapping) if points is None else points
    if not pts:
        return frame
    limit = (Fraction(mapping["container_origin"]) + Fraction(2*frame+1, 2) / fps) / Fraction(mapping["video_base"])
    # The half-frame tie rounds up. The fps filter clones the first picture at a leading gap.
    return max(0, bisect_right(pts, (limit.numerator-1)//limit.denominator)-1)


def _runs(data, box, count, composition=False):
    """Expand a bounded stts/ctts table, checking every run against stsz."""
    if not box:
        if composition:
            yield from repeat(0, count)
            return
        raise ValueError("Missing stts")
    i, end = box
    if end-i < 8 or data[i] not in ((0, 1) if composition else (0,)):
        raise ValueError("Invalid sample timing header")
    size = unpack_from(">I", data, i+4)[0]
    if end-i != 8 + size*8:
        raise ValueError("Invalid sample timing table size")
    for run, value in iter_unpack(">Ii" if data[i] else ">II", data[i+8:end]):
        if not 0 < run <= count or not (composition or value):
            raise ValueError("Invalid sample timing run")
        count -= run
        yield from repeat(value, run)
    if count:
        raise ValueError("Incomplete sample timing table")


def _edit(data, box, moov, track, scale, *, audio=False):
    """Only an optional initial empty edit and a single unretimed media edit."""
    edit = box(data, *track, b"edts", b"elst")
    if not edit:
        return 0, None
    header = box(data, *moov, b"mvhd")
    i, end = edit
    if not header or end-i < 8 or data[i] not in (0, 1):
        raise ValueError("Invalid MP4 edit list")
    h = header[0]
    movie_scale = unpack_from(">I", data, h+(20 if data[h] else 12))[0]
    size = unpack_from(">I", data, i+4)[0]
    if audio and size != 1:
        raise ValueError("Unsupported MP4 audio edit list")
    if not movie_scale or size not in (1, 2) or end-i != 8 + size*(20 if data[i] else 12):
        raise ValueError("Unsupported MP4 edit list")
    edits = list(iter_unpack(">QqI" if data[i] else ">IiI", data[i+8:end]))
    duration, start, _ = edits[-1]
    # A single AAC priming interval is the only supported audio trim.
    if audio and (start not in (0, 1024) or edits[0][2] != 65536):
        raise ValueError("Unsupported MP4 audio edit rate or trim")
    if (start < 0 or (size == 2 and edits[0][1] != -1)
            or any(speed != 65536 for _, _, speed in edits)):
        raise ValueError("Unsupported MP4 edit rate or trim")
    delay = Fraction(edits[0][0]*scale, movie_scale) if size == 2 else 0
    return round(delay)-start, Fraction(duration, movie_scale)


def _boxes(data, left, end):
    """Walk MP4 atom headers without reading mdat. Reject malformed or truncated tables."""
    while left < end:
        if end - left < 8:
            raise ValueError("Incomplete atom header")
        size, tag = unpack_from(">I4s", data, left)
        header = 8
        if size == 1:
            size, = unpack_from(">Q", data, left + 8)
            header = 16
        elif size == 0:
            size = end - left
        if size < header or size > end - left:
            raise ValueError("Invalid atom size")
        yield tag, left + header, left + size
        left += size


def _box(data, left, end, *tags):
    for tag in tags:
        match = next(((a, b) for name, a, b in _boxes(data, left, end) if name == tag), None)
        if not match:
            return None
        left, end = match
    return left, end


def _sample_pts(data, table, count, delay, box):
    if not table or not 0 < count <= len(data):
        raise ValueError("Invalid sample table")
    steps = _runs(data, box(data, *table, b"stts"), count)
    offsets = _runs(data, box(data, *table, b"ctts"), count, True)
    pts, time = [], 0
    for step, offset in zip(steps, offsets, strict=True):
        pts.append(time + offset + delay)
        time += step
    pts.sort()
    return pts, time


def mp4_pts(source, video, base):
    """Read a complete, unfragmented sample clock only when it matches the selected track."""
    if source.suffix.lower() not in (".mp4", ".mov", ".m4v"):
        raise ValueError("Use packet timestamps for this container")
    with source.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        moov = _box(data, 0, len(data), b"moov")
        if not moov or _box(data, *moov, b"mvex"):
            raise ValueError("Missing or fragmented sample table")
        spans = []
        for tag, a, b in _boxes(data, *moov):
            if tag != b"trak":
                continue
            handler = _box(data, a, b, b"mdia", b"hdlr")
            if handler and data[handler[0]+8:handler[0]+12] == b"vide":
                spans.append((a, b))
        if len(spans) != 1:
            raise ValueError("Ambiguous video track")
        span = spans[0]
        i, end = _box(data, *span, b"mdia", b"mdhd")
        if end-i < 20 or data[i] not in (0, 1):
            raise ValueError("Unknown media header")
        scale, = unpack_from(">I", data, i+(20 if data[i] else 12))
        if not scale or base * scale != 1:
            raise ValueError("Inconsistent timescale")
        table = _box(data, *span, b"mdia", b"minf", b"stbl")
        i, end = _box(data, *table, b"stsz")
        fixed, count = unpack_from(">II", data, i+4)
        if end-i != 12 + (0 if fixed else count*4) or count != int(video["nb_frames"]):
            raise ValueError("Mismatched sample count")
        delay, duration = _edit(data, _box, moov, span, scale)
        pts, elapsed = _sample_pts(data, table, count, delay, _box)
        if (pts[0] != int(video['start_pts']) or
                (duration is not None and abs(duration - elapsed*base) > Fraction(1, 1000))):
            raise ValueError("Mismatched MP4 edit list")
        return pts


def _movie(data, api, fps):
    moov = api._box(data, 0, len(data), b"moov")
    if not moov or api._box(data, *moov, b"mvex"):
        raise ValueError("Need one complete MP4 sample table")
    tracks = [(api._read_track(data, a, b), (a, b))
              for kind, a, b in api._boxes(data, *moov) if kind == b"trak"]
    if sorted(t.handler for t, _ in tracks) != [b"soun", b"vide"]:
        raise ValueError("Trial needs one video and one audio track")
    video, span = next(item for item in tracks if item[0].handler == b"vide")
    audio, audio_span = next(item for item in tracks if item[0].handler == b"soun")
    if (not video.timescale or not 0 < video.samples <= len(data) or video.field_order
            or video.format != b"avc1" or audio.format != b"mp4a"):
        raise ValueError("Unsupported video or audio profile for trial")
    if not audio.timescale or audio.timescale != audio.sample_rate:
        raise ValueError("Unsupported MP4 audio clock")
    trim, audio_duration = _edit(data, api._box, moov, audio_span, audio.timescale, audio=True)
    if audio_duration is not None:
        audio_table = api._box(data, *audio_span, b"mdia", b"minf", b"stbl")
        samples = sum(_runs(data, api._box(data, *audio_table, b"stts"), audio.samples))
        if not audio_duration or abs(audio_duration-Fraction(samples+trim, audio.timescale)) > Fraction(1, 1000):
            raise ValueError("Inconsistent MP4 audio edit duration")
    scale = video.timescale
    table = api._box(data, *span, b"mdia", b"minf", b"stbl")
    delay, duration = _edit(data, api._box, moov, span, scale)
    pts, time = _sample_pts(data, table, video.samples, delay, api._box)
    base = Fraction(1, scale)
    kind = classify_pts(pts, base, fps)
    if kind == "variable" or not 0 <= pts[0]*base <= 1/fps:
        raise ValueError("Unapproved PTS class or leading offset")
    frames = round(((duration or time*base) + pts[0]*base)*fps)
    if (abs(frames - pts[-1]*base*fps - 1) > Fraction(1, 2)
            or abs((duration or time*base) - time*base) > Fraction(1, 1000)):
        raise ValueError("Inconsistent edit duration or final PTS")
    info = api.MovieInfo(video.width, video.height, fps.numerator, fps.denominator, frames,
                         "avc1", 0, False, 0, api.MovieAudioInfo(audio.sample_rate, audio.channels, audio.samples))
    mapping = dict(source_frames=frames, fps=str(fps), container_origin="0", video_base=str(base),
                   pts_digest=clock_digest(pts, base), pts_kind=kind)
    return info, mapping, pts


def movie_candidate(source, fps, api, *, legacy=False):
    if legacy and source.suffix.lower() in (".mp4", ".mov"):
        with source.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            # Leave standard single-run media to the existing reader.
            try:
                api.read_mp4_info(data)
            except NotImplementedError as error:
                if "stts runs" in str(error):
                    return _movie(data, api, fps)
                raise ValueError(str(error)) from error
    return None


def verify_candidate_info(candidate, video, audio, fmt, frames, duration, fps):
    movie, mapping, points = candidate
    base = Fraction(mapping["video_base"])
    if (video.get("start_pts") != points[0] or len(points) != frames
            or Fraction(video["time_base"]) != base or Fraction(fmt.get("start_time", "0")) != 0
            or Fraction(audio.get("start_time", "0")) != 0
            or abs((duration + points[0]*base)*fps - movie.frames) > 1):
        raise ValueError("MP4 timing differs from FFprobe")
    return movie.frames, {"pts_digest": mapping["pts_digest"], "pts_deltas": pack_pts(points),
                          "video_base": mapping["video_base"]}


def project_clock(info, run_meta=None):
    """Freeze the checked analysis clock in the project for later standalone verification."""
    if not info.get("pts_digest"):
        if run_meta and run_meta.get("analysis_trial_import"):
            raise ValueError("Missing trial PTS evidence")
        return None
    clock = dict(fps=info["fps"], source_frames=info["frames"], video_base=info["video_base"],
                 container_origin="0", pts_deltas=info["pts_deltas"], analysis_pts_digest=info["pts_digest"])
    if run_meta is not None:
        expected = dict(fps=run_meta["fps"], source_frames=run_meta["source_frames"],
                        video_base=run_meta["analysis_video_base"], container_origin=run_meta["analysis_container_origin"],
                        pts_deltas=run_meta.get("analysis_pts_deltas") or run_meta["pts_deltas"],
                        analysis_pts_digest=run_meta["analysis_pts_digest"])
        if clock != expected:
            raise ValueError("Project PTS differ from the analysis run")
    return clock


def verified_trial(trial, saved):
    """Bind the full current sample table to the saved analysis before checking individual cuts."""
    if trial is None and saved is None:
        return None
    if not trial or not saved:
        raise ValueError("Missing project or current PTS clock")
    _, mapping, points = trial
    frozen = unpack_pts(saved)
    digest = saved["analysis_pts_digest"]
    if (mapping["pts_digest"] != digest or clock_digest(frozen, Fraction(saved["video_base"])) != digest
            or any(saved[k] != mapping[k] for k in ("video_base", "source_frames", "container_origin", "fps"))):
        raise ValueError("Current MP4 PTS differ from saved analysis PTS")
    # Convert the actual table to displayed frame slots once. The reference lookup instead
    # queries the independent saved timestamps at an exact half-frame boundary.
    step = Fraction(mapping["video_base"])*Fraction(mapping["fps"])
    slots = [(2*t*step.numerator+step.denominator)//(2*step.denominator) for t in points]
    return saved, frozen, slots


def verify_trial_clip(trial, stream, media_duration, core, spec):
    """Read back the project media clock and both included pictures for this edit."""
    mapping, frozen, slots = trial
    fps = Fraction(mapping["fps"])
    ticks = int(stream.findtext("FrameRate", "0"))
    if (ticks*fps != TICKS or media_duration != mapping["source_frames"]*ticks
            or int(stream.findtext("Duration", "0")) != media_duration):
        raise ValueError("Premiere media clock differs from MP4 presentation timing")
    for key, tag, delta in (("in", "InPoint", 0), ("out", "OutPoint", -1)):
        stamp = int(core.findtext(tag, "0"))
        expected = source_ticks(mapping, spec[key], fps)
        actual = max(0, bisect_right(slots, stamp//ticks + delta) - 1)
        if stamp != expected or actual != picture_at(mapping, spec[key]+delta, frozen):
            raise ValueError("Premiere presentation trim differs from MP4")
