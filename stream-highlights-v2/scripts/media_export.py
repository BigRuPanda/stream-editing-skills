import json
import shutil
import subprocess
import tempfile
from collections import deque
from copy import deepcopy
from fractions import Fraction
from pathlib import Path

import _stream_core
from stream_core.export_common import (
    BYTES_PER_SAMPLE, CHUNK_BYTES, clip_frames, crop_filter, write_silence, audio_position,
)
from censor_audio import SAMPLE_RATE, audio_tracks, sample_at
from decode_receipt import verify_full_decode
from zoom_motion import affine_axis, progress_expression, zoom_source_bounds

from stream_core.pcm import render_pcm_tracks
from stream_core.media import microsecond_timestamp, timestamp, stream_duration
from stream_core.original import describe
from stream_core.video_window import video_window


class MediaTools:
    def __init__(self, ffmpeg, ffprobe, *, blind=False):
        self.blind = blind
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe

    def probe(self, path):
        result = subprocess.run([self.ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json",
                                 str(path.resolve(strict=True))], check=True, capture_output=True)
        return json.loads(result.stdout)

    def on_frame_grid(self, path, index, fps, ranges):
        """Check only merged source ranges for seeks equivalent to a continuous decode."""
        try:
            data = self.probe(path)
            container = data["format"]
            # Other demuxers can seek ahead to a keyframe despite exact packet timestamps.
            if "mov" not in container["format_name"].split(","):
                return False
            stream = next((s for s in data["streams"] if s["index"] == index), {})
            if (stream.get("codec_name") not in ("h264", "hevc")
                    or Fraction(stream["start_time"]) != 0 or Fraction(container["start_time"]) != 0
                    or Fraction(stream["avg_frame_rate"]) != fps or Fraction(stream["r_frame_rate"]) != fps):
                return False
            step = 1 / (fps * Fraction(stream["time_base"]))
            if step.denominator != 1 or step <= 0:
                return False
            ticks = int(step)
            for first, last in ranges:
                # Read only this range and a small margin for keyframe seeking and packet reordering.
                start = timestamp(max(0, first / fps - 1))
                end = timestamp(last / fps + 1)
                result = subprocess.run([self.ffprobe, "-v", "error", "-select_streams", str(index),
                                         "-read_intervals", f"{start}%{end}", "-show_entries", "packet=pts",
                                         "-of", "csv=p=0", str(path)], check=True, capture_output=True)
                points = (int(line.split(b",", 1)[0]) for line in result.stdout.splitlines() if line)
                # Include any neighboring packet close enough to be snapped onto the checked frames.
                lower, upper = (2 * first - 1) * ticks, (2 * last - 1) * ticks
                found = sorted(point for point in points if lower <= 2 * point < upper)
                if found != list(range(first * ticks, last * ticks, ticks)):
                    return False
        except (KeyError, ValueError, ZeroDivisionError, OSError, subprocess.CalledProcessError):
            return False
        return True

    def encode(self, *args):
        subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *map(str, args)], check=True,
                       stderr=subprocess.PIPE if self.blind else None)

    def source_info(self, path, audio_index, fps=None):
        return describe(self.probe(path), audio_index, fps)

    def prepare_audio(self, source, target, index, duration=None):
        filters = "aresample=48000:async=1:first_pts=0"
        if duration is not None:
            samples = round(duration * SAMPLE_RATE)
            filters += f",apad=whole_len={samples},atrim=end_sample={samples}"
        self.encode("-i", source, "-map", f"0:a:{index}", "-af", filters, "-ac", "2", "-ar", SAMPLE_RATE,
                    "-c:a", "pcm_s16le", "-rf64", "auto", target)

    def audio_duration(self, path):
        probe = self.probe(path)
        audio = next((s for s in probe["streams"] if s["codec_type"] == "audio"), None)
        if audio is None:
            raise ValueError(f"No audio stream in {path}")
        duration = stream_duration(audio) or stream_duration(probe["format"])
        if duration is None or duration <= 0:
            raise ValueError(f"Unable to determine audio duration in {path}")
        return duration

    def audio_samples(self, path):
        return int(self.audio_duration(path) * SAMPLE_RATE)

    def read_pcm(self, path, start, length, *, rate=SAMPLE_RATE, channels=2, audio_track=0):
        filters = f"aresample={rate}:async=1:first_pts=0,apad=whole_len={length},atrim=end_sample={length}"
        seek = microsecond_timestamp(round(start * 1_000_000))
        duration = microsecond_timestamp(round(Fraction(length * 1_000_000, rate)))
        result = subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                                 "-ss", seek, "-i", str(path), "-map", f"0:a:{audio_track}",
                                 "-af", filters, "-t", duration, "-ac", str(channels), "-ar", str(rate),
                                 "-f", "s16le", "-"], check=True, capture_output=True)
        if len(result.stdout) != length * channels * 2:
            raise ValueError(f"Could not decode the planned PCM window in {path} at {seek}")
        return result.stdout


def animated_crop_filter(clip, size):
    crop = clip["crop"]
    progress = progress_expression(clip["motion"], clip["in"], "on-1")
    x_options, y_options = [], []
    for axis, source_start, source_size, size_px, options in (
            ("x", crop["left"], crop["width"], size[0], x_options),
            ("y", crop["top"], crop["height"], size[1], y_options)):
        scale, offset = affine_axis(source_start, source_size, 0, size_px)
        maximum_delta = offset + size_px * (scale - 1)
        first = f"'{offset:.12g}*({progress})'"
        last = f"'{size_px}+({maximum_delta:.12g})*({progress})'"
        # A fixed-size affine warp lets the full recorded frame cover the output
        # throughout the animation and permits independent horizontal scaling.
        values = (first, last, first, last) if axis == "x" else (first, first, last, last)
        options.extend(f"{axis}{index}={value}" for index, value in enumerate(values))
    return "perspective=sense=destination:eval=frame:interpolation=cubic:" + ":".join(x_options + y_options)


def webcam_filters(webcam, fps):
    crop, box = webcam["crop"], webcam["box"]
    keys = webcam.get("motion")
    full_chroma = bool(keys) or any(value % 2 for rectangle in (crop, box) for value in rectangle.values())
    pixel_format = "yuv444p" if full_chroma else "yuv420p"
    overlay_format = "yuv444" if full_chroma else "yuv420"
    if keys:
        placement_frame = f"round(t*{fps.numerator}/{fps.denominator})"
        scale_frame = f"if(isnan(t),0,{placement_frame})"
        scale_progress = progress_expression(keys, webcam["in"], scale_frame)
        placement_progress = progress_expression(keys, webcam["in"], placement_frame)

        def dimension(key, progress):
            return f"'round({crop[key]}+({box[key] - crop[key]})*({progress}))'"

        scale = f"scale={dimension('width', scale_progress)}:{dimension('height', scale_progress)}:eval=frame"
        overlay = f"overlay=x={dimension('left', placement_progress)}:y={dimension('top', placement_progress)}"
    else:
        scale = f"scale={box['width']}:{box['height']}"
        overlay = f"overlay=x={box['left']}:y={box['top']}"
    return pixel_format, (
        f"[copy]{crop_filter(crop)},{scale}:flags=bicubic,setsar=1[webcam];"
        f"[base][webcam]{overlay}:format={overlay_format}:shortest=1:repeatlast=0,format=yuv420p[video]"
    )


class CutTimingError(ValueError):
    """An encoded piece does not match the requested frame range."""


def cut_video(tools, source, path, clip, fps, size, index, *, webcam=None, preview=False, encoder="cpu", nvdec=False):
    count = clip_frames(clip)
    seek, filters = video_window(clip["in"], fps)
    if not nvdec:
        # FFmpeg autorotates on decode. Apply display geometry before any
        # crop, zoom or webcam placement measured on that same canvas.
        filters.append(f"scale={size[0]}:{size[1]}:flags=bicubic")
    if clip.get("motion"):
        filters.extend(("format=yuv444p", animated_crop_filter(clip, size)))
    elif crop := clip.get("crop"):
        filters.append(crop_filter(crop))
        filters.append(f"scale={size[0]}:{size[1]}:flags=bicubic")
    if clip.get("replay"):
        # Trim before slowing down, then duplicate each retained frame at the original FPS.
        filters.extend((f"trim=end_frame={count // 2}", "setpts=2*PTS", f"fps={fps}:start_time=0", "hue=s=0"))
    filters.append("setsar=1")
    if webcam is None:
        video_filter = ["-map", f"0:{index}", "-vf", ",".join(filters)]
    else:
        # Subsampled compositing snaps odd coordinates to chroma sample boundaries.
        pixel_format, overlay = webcam_filters(webcam, fps)
        graph = (
            f"[0:{index}]{','.join(filters)},format={pixel_format},split[base][copy];"
            f"{overlay}"
        )
        video_filter = ["-filter_complex", graph, "-map", "[video]"]
    if encoder == "nvenc":
        codec = ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", "25.5", "-b:v", "0"]
    else:
        preset, quality = ("superfast", "24") if preview else ("fast", "18")
        codec = ["-c:v", "libx264", "-preset", preset, "-crf", quality]
    decoder = ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"] if nvdec else []
    pixel_format = "cuda" if nvdec else "yuv420p"
    # Independent pieces, including one-frame cuts, need the same decode delay
    # when concatenated by stream copy. B-frames make that delay depend on length.
    tools.encode(*decoder, *seek, "-i", source, *video_filter, "-an", "-sn", "-dn",
                 "-frames:v", count, *codec, "-bf", "0", "-pix_fmt", pixel_format,
                 "-video_track_timescale", fps.numerator, path)
    video = tools.probe(path)["streams"][0]
    expected_duration = count / fps
    if int(video.get("nb_frames", 0)) != count or stream_duration(video) != expected_duration:
        raise CutTimingError(f"Source cut at frame {clip['in']} did not produce {count} frames at {fps} FPS")


def append_audio(tools, track, source, scratch, start, samples, gain_db=0, *, fade_in=0, fade_out=0, audio_track=0,
                 sample_aligned=False):
    filters = [f"aresample={SAMPLE_RATE}:async=1:first_pts=0", f"apad=whole_len={samples}",
               f"atrim=end_sample={samples}"]
    if gain_db:
        filters.append(f"volume={gain_db}dB")
    if fade_in:
        filters.append(f"afade=t=in:ss=0:ns={fade_in}:curve=tri")
    if fade_out:
        filters.append(f"afade=t=out:ss={samples - fade_out}:ns={fade_out}:curve=tri")
    # r_frame_rate may be fractional. Round sample-based seeks to microseconds instead of truncating.
    seek = microsecond_timestamp(round(start * 1_000_000)) if sample_aligned else timestamp(start)
    tools.encode("-ss", seek, "-i", source, "-map", f"0:a:{audio_track}", "-af", ",".join(filters), "-ac", "2",
                 "-ar", SAMPLE_RATE, "-f", "s16le", scratch)
    actual_bytes = scratch.stat().st_size
    if actual_bytes % BYTES_PER_SAMPLE or actual_bytes > samples * BYTES_PER_SAMPLE:
        raise ValueError(f"Audio cut at {float(start):.3f} in {source} has an invalid sample count")
    with scratch.open("rb") as chunk:
        shutil.copyfileobj(chunk, track, CHUNK_BYTES)
    write_silence(track, samples - actual_bytes // BYTES_PER_SAMPLE)


def render_audio_track(tools, target, clips, scratch, folder, fps, source, index, unit, total=None):
    render_pcm_tracks(tools, [(target, clips, unit, total)], folder, fps, source, index)


def render_mix_inputs(tools, scratch, folder, fps, audio, episode, audio_track, total=None):
    lanes = []
    if total is None:
        total = audio_position(episode["frames"], fps)
    for index, (clips, unit) in enumerate(audio_tracks(episode)):
        if index and not clips:
            continue
        path = scratch / f"audio-{index}.pcm"
        lanes.append((path, clips, unit, total if index == 0 else None))
    render_pcm_tracks(tools, lanes, folder, fps, audio, audio_track)
    return [lane[0] for lane in lanes]


def mix_inputs(inputs):
    args = []
    for track in inputs:
        args.extend(["-f", "s16le", "-ar", SAMPLE_RATE, "-ac", "2", "-i", track])
    return args


def mix_output(count, first):
    if count == 1:
        return ["-map", f"{first}:a:0"]
    mix = "".join(f"[{i}:a:0]" for i in range(first, first + count))
    mix += f"amix=inputs={count}:duration=first:normalize=0[mix]"
    return ["-filter_complex", mix, "-map", "[mix]"]


def render_audio_preview(tools, folder, fps, audio, episode, output, audio_track, *, samples):
    with tempfile.TemporaryDirectory(prefix="audio-preview-", dir=folder) as temp:
        inputs = render_mix_inputs(tools, Path(temp), folder, fps, audio, episode, audio_track, samples)
        tools.encode(*mix_inputs(inputs), *mix_output(len(inputs), 0), "-c:a", "pcm_s16le", output)


def video_sections(clip, webcams):
    """Split an affected clip at webcam boundaries, keeping each filter graph small."""
    clip_end = clip["at"] + clip_frames(clip)
    if not webcams or webcams[0]["at"] >= clip_end:
        if keys := clip.get("motion"):
            hold = [frame for frame, progress in keys if progress == 1]
            first, end = hold[0], hold[-1] + 1
            zoom_in, zoom_out = zoom_source_bounds(clip)
            ramp_in, ramp_out = min(first, zoom_in + 1), max(end, zoom_out - 1)
            crop = {"crop": clip["crop"]}
            motion = {**crop, "motion": keys}
            # Keep identity footage unfiltered and retain the established crop on the hold.
            for start, stop, transform in ((clip["in"], ramp_in, {}), (ramp_in, first, motion),
                                           (first, end, crop), (end, ramp_out, motion), (ramp_out, clip["out"], {})):
                # A preview may start or end inside a ramp. Retain its full motion curve.
                start, stop = max(start, clip["in"]), min(stop, clip["out"])
                if start < stop:
                    yield {"in": start, "out": stop, **transform}, None
        else:
            yield clip, None
        return

    cursor = clip["in"]
    while webcams and webcams[0]["at"] < clip_end:
        webcam = webcams.popleft()
        if (clip.get("replay") or clip.get("crop") or not cursor <= webcam["in"] < webcam["out"] <= clip["out"]
                or webcam["at"] != clip["at"] + webcam["in"] - clip["in"]):
            raise ValueError("Webcam must align with one unzoomed, normal-speed clip")
        if cursor < webcam["in"]:
            yield {"in": cursor, "out": webcam["in"]}, None
        yield {"in": webcam["in"], "out": webcam["out"]}, webcam
        cursor = webcam["out"]
    if cursor < clip["out"]:
        yield {"in": cursor, "out": clip["out"]}, None


def _render_sections(episode, *, coalesce):
    webcams = deque(episode.get("webcams", []))
    transition_joins = {item["source"] for item in episode.get("audio_transition_report", [])
                        if item["status"] == "applied"}
    sections = []
    previous_static = False
    for clip in episode["clips"]:
        parts = list(video_sections(clip, webcams))
        # Additional clip fields can carry local effects. Only editorial kind and static crop are safe here.
        static = (coalesce and clip.keys() <= {"in", "out", "at", "kind", "crop"}
                  and len(parts) == 1 and parts[0][1] is None)
        if (static and previous_static and sections[-1]["out"] == clip["in"]
                and sections[-1]["at"] + clip_frames(sections[-1]) == clip["at"]
                and sections[-1].get("crop") == clip.get("crop") and clip["in"] not in transition_joins):
            sections[-1].update(out=clip["out"], coalesced=True)
        else:
            for part, webcam in parts:
                section = deepcopy(part)
                section["at"] = clip["at"] + section["in"] - clip["in"]
                if webcam is not None:
                    section["webcam"] = deepcopy(webcam)
                sections.append(section)
        previous_static = static
    if webcams:
        raise ValueError("Webcam falls outside the episode's clips")
    return sections


def render_sections(episode: dict) -> list[dict]:
    """Build FFmpeg sections without modifying the edit map or its local effects."""
    return _render_sections(episode, coalesce=True)


def can_use_nvdec(tools, source, episode, index):
    # fps and setsar can work on CUDA frames. The effects below use software pixel filters.
    if episode.get("webcams") or any(
            any(clip.get(effect) for effect in ("crop", "motion", "replay")) for clip in episode["clips"]):
        return False
    stream = next((video for video in tools.probe(source)["streams"] if video["index"] == index), {})
    return (stream.get("codec_name") in ("h264", "hevc") and stream.get("pix_fmt") in ("yuv420p", "nv12")
            and stream.get("sample_aspect_ratio") in (None, "1:1", "N/A")
            and not (stream.get("width", 0) % 2 or stream.get("height", 0) % 2)
            and not stream.get("tags", {}).get("rotate")
            and not any(side.get("rotation") for side in stream.get("side_data_list", ())))


def render_video_cuts(tools, scratch, source, episode, fps, size, index, *, encoder, nvdec, preview):
    sections = render_sections(episode)
    merged_ranges = [(section["in"], section["out"]) for section in sections if section.get("coalesced")]
    if merged_ranges and not tools.on_frame_grid(source, index, fps, merged_ranges):
        sections = _render_sections(episode, coalesce=False)
    concat = ["ffconcat version 1.0"]
    video_frames = 0
    video_microseconds = 0
    for i, section in enumerate(sections, 1):
        piece = f"clip-{i:06}.mp4"
        cut_video(tools, source, scratch / piece, section, fps, size, index,
                  webcam=section.get("webcam"), preview=preview, encoder=encoder, nvdec=nvdec)
        video_frames += clip_frames(section)
        # The concat demuxer uses microseconds. Round absolute boundaries to avoid drift across cuts.
        section_end = round(video_frames * 1_000_000 / fps)
        duration = microsecond_timestamp(section_end - video_microseconds)
        concat.extend([f"file {piece}", f"duration {duration}"])
        video_microseconds = section_end
        if i == 1 or i % 20 == 0 or i == len(sections):
            print(f"{episode['id']}: {i}/{len(sections)} cuts encoded", flush=True)
    playlist = scratch / "cuts.ffconcat"
    playlist.write_text("\n".join(concat) + "\n", encoding="ascii")
    return playlist


def video_playlist(tools, scratch, source, episode, fps, size, index, *, encoder, preview):
    if encoder == "cpu":
        return render_video_cuts(tools, scratch, source, episode, fps, size, index,
                                 encoder="cpu", nvdec=False, preview=preview)
    routes = [("nvenc", False)]
    if not (preview and episode.get("id")=="draft") and can_use_nvdec(tools, source, episode, index):
        routes.insert(0, ("nvenc", True))
    if encoder == "auto":
        routes.append(("cpu", False))
    for attempt, (mode, nvdec) in enumerate(routes, 1):
        name = "NVDEC + NVENC" if nvdec else "NVENC (CPU decode)" if mode == "nvenc" else "libx264"
        try:
            playlist = render_video_cuts(tools, scratch, source, episode, fps, size, index,
                                         encoder=mode, nvdec=nvdec, preview=preview)
        except (subprocess.CalledProcessError, CutTimingError) as error:
            if attempt == len(routes):
                raise
            print(f"{episode['id']}: {name} failed ({error}). Retrying all video cuts.", flush=True)
        else:
            print(f"{episode['id']}: video encoded with {name}", flush=True)
            return playlist


def render(tools, folder, timeline, source, audio, episode, *, destination=None, audio_track=0, preview=False,
           reuse_video=None, reuse_audio=None, encoder="cpu", quiet=False):
    fps = Fraction(timeline["fps"])
    size = (timeline["width"], timeline["height"])
    stem = episode["id"]
    video_index = timeline["source"]["video_index"]
    with tempfile.TemporaryDirectory(prefix=f"render-{stem}-", dir=folder) as temp:
        scratch = Path(temp)
        if reuse_video is None:
            playlist = video_playlist(tools, scratch, source, episode, fps, size, video_index,
                                      encoder=encoder, preview=preview)
            video_args = ["-f", "concat", "-i", playlist]
        else:
            video_args = ["-i", reuse_video]
        if reuse_audio is None:
            inputs = render_mix_inputs(tools, scratch, folder, fps, audio, episode, audio_track)
            audio_inputs = mix_inputs(inputs)
            audio_output = [*mix_output(len(inputs), 1), "-c:a", "aac", "-b:a", "256k"]
        else:
            audio_inputs = ["-i", reuse_audio]
            audio_output = ["-map", "1:a:0", "-c:a", "copy"]
        out = scratch / "export.mp4"
        tools.encode(*video_args, *audio_inputs, "-map", "0:v:0", *audio_output, "-c:v", "copy",
                     "-video_track_timescale", fps.numerator, "-movflags", "+faststart", out)
        verify_video(tools, out, timeline, episode)
        final = destination if destination is not None else folder / f"{stem}.mp4"
        out.replace(final)
        if not quiet:
            print(final, flush=True)


def comparison_video(tools, folder, window):
    path = folder / 'comparison.mp4'
    tools.encode('-i',folder/'original.mp4','-i',folder/'zoom.mp4',
                 '-filter_complex','[0:v:0][1:v:0]hstack=inputs=2[v]',
                 '-map','[v]','-map','0:a:0','-c:a','copy','-c:v','libx264',
                 '-preset','fast','-crf','18','-pix_fmt','yuv420p',path)
    verify_video(tools,path,dict(width=2*window['width'],height=window['height'],fps=window['fps']),
                 dict(frames=window['last']-window['first']))


def verify_video(tools, path, timeline, episode, decode=False, *, force_decode=False):
    fps = Fraction(timeline["fps"])
    info = tools.probe(path)
    videos = [s for s in info["streams"] if s["codec_type"] == "video"
              and not s.get("disposition", {}).get("attached_pic")]
    tracks = [s for s in info["streams"] if s["codec_type"] == "audio"]
    if len(videos) != 1 or len(tracks) != 1 or "mp4" not in info["format"]["format_name"].split(","):
        raise ValueError(f"Expected an MP4 with one video and one audio stream: {path}")
    video, audio = videos[0], tracks[0]
    if (video["width"], video["height"]) != (timeline["width"], timeline["height"]):
        raise ValueError(f"Export dimensions do not match the timeline: {path}")
    if video.get("nb_frames") not in (None, "N/A") and int(video["nb_frames"]) != episode["frames"]:
        raise ValueError(f"Exported frame count does not match the timeline: {path}")
    expected = episode["frames"] / fps
    if abs(stream_duration(video) - expected) > 1 / fps:
        raise ValueError(f"Video duration does not match the timeline: {path}")
    if abs(stream_duration(audio) - expected) > max(1 / fps, Fraction(1, 20)):
        raise ValueError(f"Audio duration does not match the timeline: {path}")
    if decode:
        verify_full_decode(path, lambda: tools.encode(
            "-xerror", "-i", path, "-map", "0:V:0", "-map", "0:a:0", "-f", "null", "-"),
            force=force_decode)


def audio_peak(tools, path):
    result = subprocess.run([tools.ffmpeg, "-hide_banner", "-nostdin", "-i", str(path), "-vn", "-af",
                             "volumedetect", "-f", "null", "-"], check=True, capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    for line in result.stderr.splitlines():
        if "max_volume:" in line:
            return float(line.rsplit("max_volume:", 1)[1].split()[0])
    raise ValueError(f"Unable to measure audio peak: {path}")


def protect_additions(tools,folder,fps,audio,track,episode):
    from stream_core.gain import cue_groups,mix_adjustments
    from stream_core.levels import measure_levels
    cues=episode.get('overlays',[])
    if not cues:
        return
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        scratch=Path(temp)
        dry=render_mix_inputs(tools,scratch,folder,fps,audio,dict(episode,overlays=[]),track)
        # Reuse the dry lanes. Each measurement decodes only one overlay group.
        for start,end,group in cue_groups(cues):
            first,last=sample_at(start,fps),sample_at(end,fps)
            def measure(base,items):
                args=[]
                lanes=[]
                for path in base:
                    if path.stat().st_size>first*4:
                        args.extend(['-skip_initial_bytes',first*4,'-t',f'{(last-first)/48000:.9f}',*mix_inputs([path])])
                count=sum(arg=='-i' for arg in args)
                for i,item in enumerate(items):
                    at=item['at']; stop=at+item['out']-item['in']
                    begin=sample_at(item['in'],fps)
                    spec=dict(item,at=sample_at(at,fps)-first,**{'in':begin,'out':begin+sample_at(stop,fps)-sample_at(at,fps)})
                    spec['fade_in']=sample_at(at+item.get('fade_in',0),fps)-sample_at(at,fps)
                    spec['fade_out']=sample_at(stop,fps)-sample_at(stop-item.get('fade_out',0),fps)
                    lanes.append((scratch/f'cue-{i}.pcm',[spec],'samples',last-first))
                if lanes:
                    render_pcm_tracks(tools,lanes,folder,fps,audio,track)
                path=scratch/'measure.wav'
                tools.encode(*args,*mix_inputs([row[0] for row in lanes]),*mix_output(count+len(lanes),0),
                             '-c:a','pcm_f32le',path)
                peak=measure_levels(tools,path,0,None,finished=True)[0]['true_dbtp']
                return -120 if peak is None else peak
            limit=-1.1 if any(x['kind']=='sfx' for x in group) else -1
            adjusted=mix_adjustments(dry,group,target_db=limit,measure=measure)['additions']
            for row,replacement in zip(group,adjusted,strict=True):
                row.update(replacement)
