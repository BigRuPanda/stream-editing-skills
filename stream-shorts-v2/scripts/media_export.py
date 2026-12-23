import json
import shutil
import subprocess
import tempfile
from collections import deque
from fractions import Fraction
from pathlib import Path

import _stream_core
from stream_core.export_common import (
    BYTES_PER_SAMPLE, CHUNK_BYTES, clip_frames, crop_filter, write_silence, audio_position,
)
from censor_audio import SAMPLE_RATE, audio_tracks, sample_at

from stream_core.pcm import render_pcm_tracks
from stream_core.media import microsecond_timestamp, timestamp, stream_duration
from stream_core.original import describe


class MediaTools:
    def __init__(self, ffmpeg, ffprobe):
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe

    def probe(self, path):
        result = subprocess.run([self.ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json",
                                 str(path.resolve(strict=True))], check=True, capture_output=True)
        return json.loads(result.stdout)

    def encode(self, *args):
        subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *map(str, args)], check=True)

    def source_info(self, path, audio_index):
        return describe(self.probe(path), audio_index, fps=60)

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


def cut_video(tools, source, path, clip, fps, size, index, *, webcam=None, preview=False):
    count = clip_frames(clip)
    filters = [f"fps={fps}:start_time=0"]
    if crop := clip.get("crop"):
        filters.append(crop_filter(crop))
        filters.append(f"scale={size[0]}:{size[1]}:flags=bicubic")
    if clip.get("replay"):
        # Trim before slowing down, then duplicate each retained frame at the original FPS.
        filters.extend((f"trim=end_frame={count // 2}", "setpts=2*PTS", f"fps={fps}:start_time=0", "hue=s=0"))
    filters.append("setsar=1")
    if webcam is None:
        video_filter = ["-map", f"0:{index}", "-vf", ",".join(filters)]
    else:
        crop, box = webcam["crop"], webcam["box"]
        # Subsampled compositing snaps odd coordinates to chroma sample boundaries.
        full_chroma = any(value % 2 for rectangle in (crop, box) for value in rectangle.values())
        pixel_format = "yuv444p" if full_chroma else "yuv420p"
        overlay_format = "yuv444" if full_chroma else "yuv420"
        graph = (
            f"[0:{index}]{','.join(filters)},format={pixel_format},split[base][copy];"
            f"[copy]{crop_filter(crop)},scale={box['width']}:{box['height']}:flags=bicubic,setsar=1[webcam];"
            f"[base][webcam]overlay=x={box['left']}:y={box['top']}:format={overlay_format}:"
            "shortest=1:repeatlast=0,format=yuv420p[video]"
        )
        video_filter = ["-filter_complex", graph, "-map", "[video]"]
    preset, quality = ("superfast", "24") if preview else ("fast", "18")
    tools.encode("-ss", timestamp(clip["in"] / fps), "-i", source, *video_filter, "-an", "-sn", "-dn",
                 "-frames:v", count, "-c:v", "libx264", "-preset", preset, "-crf", quality,
                 "-pix_fmt", "yuv420p", "-video_track_timescale", fps.numerator, path)
    video = tools.probe(path)["streams"][0]
    expected_duration = count / fps
    if int(video.get("nb_frames", 0)) != count or stream_duration(video) != expected_duration:
        raise ValueError(f"Source cut at frame {clip['in']} did not produce {count} frames at {fps} FPS")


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


def render(tools, folder, timeline, source, audio, episode, *, destination=None, audio_track=0, preview=False):
    fps = Fraction(timeline["fps"])
    size = (timeline["width"], timeline["height"])
    stem = episode["id"]
    video_index = timeline["source"]["video_index"]
    webcams = deque(episode.get("webcams", []))
    with tempfile.TemporaryDirectory(prefix=f"render-{stem}-", dir=folder) as temp:
        scratch = Path(temp)
        concat = ["ffconcat version 1.0"]
        video_pieces = 0
        video_frames = 0
        video_microseconds = 0
        for i, clip in enumerate(episode["clips"], 1):
            for section, webcam in video_sections(clip, webcams):
                video_pieces += 1
                piece = f"clip-{video_pieces:06}.mp4"
                cut_video(tools, source, scratch / piece, section, fps, size, video_index,
                          webcam=webcam, preview=preview)
                video_frames += clip_frames(section)
                # The concat demuxer uses microseconds. Round absolute boundaries to avoid drift across cuts.
                section_end = round(video_frames * 1_000_000 / fps)
                duration = microsecond_timestamp(section_end - video_microseconds)
                concat.extend([f"file {piece}", f"duration {duration}"])
                video_microseconds = section_end
            if i == 1 or i % 20 == 0 or i == len(episode["clips"]):
                print(f"{stem}: {i}/{len(episode['clips'])} cuts encoded", flush=True)
        if webcams:
            raise ValueError("Webcam falls outside the episode's clips")
        inputs = render_mix_inputs(tools, scratch, folder, fps, audio, episode, audio_track)
        playlist = scratch / "cuts.ffconcat"
        playlist.write_text("\n".join(concat) + "\n", encoding="ascii")
        out = scratch / "export.mp4"
        tools.encode("-f", "concat", "-i", playlist, *mix_inputs(inputs), "-map", "0:v:0",
                     *mix_output(len(inputs), 1), "-c:v", "copy", "-video_track_timescale", fps.numerator,
                     "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", out)
        verify_video(tools, out, timeline, episode)
        final = destination if destination is not None else folder / f"{stem}.mp4"
        out.replace(final)
        print(final, flush=True)


def verify_video(tools, path, timeline, episode, decode=False):
    fps = Fraction(timeline["fps"])
    info = tools.probe(path)
    video = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    audio = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    if video is None or audio is None or "mp4" not in info["format"]["format_name"].split(","):
        raise ValueError(f"Expected an MP4 with both picture and sound: {path}")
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
        tools.encode("-xerror", "-i", path, "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-")


def audio_peak(tools, path):
    result = subprocess.run([tools.ffmpeg, "-hide_banner", "-nostdin", "-i", str(path), "-vn", "-af",
                             "volumedetect", "-f", "null", "-"], check=True, capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    for line in result.stderr.splitlines():
        if "max_volume:" in line:
            return float(line.rsplit("max_volume:", 1)[1].split()[0])
    raise ValueError(f"Unable to measure audio peak: {path}")
