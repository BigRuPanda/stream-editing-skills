"""Build and read back an editable Premiere project from a prepared timeline."""

from contextlib import contextmanager
from copy import deepcopy
from fractions import Fraction
from functools import lru_cache
import gzip
import json
from math import isclose
import os
from pathlib import Path
from struct import unpack, unpack_from
import sys
from threading import RLock
from uuid import uuid4
from xml.etree import ElementTree as ET

import _stream_core
from stream_core.export_common import require, fade_keys
from censor_audio import SAMPLE_RATE, audio_tracks
from stream_core.time_map import verify_trial_clip
from stream_core.premiere_media import (
    VIDEO_DISPLAY, audio_stream, frame_ticks, legacy_trial, movie_probe as _movie_probe,
    trial_movie, verify_movie_stream,
)
from zoom_motion import affine_axis


ASSETS = Path(__file__).resolve().parent.parent / "assets" / "premiere-native"
WHEEL = ASSETS / "py_premiere-0.1.0-py3-none-any.whl"
PREFERENCES = ASSETS / "default-preferences.xml"
sys.path.insert(0, str(WHEEL))
try:
    import py_premiere
    from py_premiere import TICKS_PER_SECOND, Time
    from py_premiere.enums import KeyframeInterpolation
    from py_premiere.models import project as project_model
    from py_premiere.models.component import ComponentParam
    from py_premiere.models.media_import import WavInfo
    from py_premiere.models.sequence_builder import FORMATS
    from py_premiere.xml.mutations import append_child, append_leaf, insert_leaf_before, remove_child
finally:
    sys.path.remove(str(WHEEL))


BUILD_LOCK = RLock()
PRESET = "stream-highlights"
MOTION = "AE.ADBE Motion"
TINT = "AE.ADBE Tint"
VOLUME = {1: "Internal Volume Mono", 2: "Internal Volume Stereo"}
AUDIO_TRACK_NAMES = ("Звук стрима", "Звуковые эффекты", "Музыка", "Запикивания")
FULL_FRAME = {"left": 0, "top": 0}


@lru_cache(maxsize=3)
def template(name):
    root = ET.fromstring(gzip.decompress((ASSETS / name).read_bytes()))
    return root, {element.get("ObjectID"): element for element in root if element.get("ObjectID")}


def restore_settings(project, display):
    # The empty project has these four references but no compile settings objects.
    document = project._document
    _, donor = template("05_features.prproj")
    settings = document.root.find("ProjectSettings")
    extra_ids = {old: document.add_object(deepcopy(donor[old])) for old in ("28", "29")}
    for tag in ("VideoSettings", "AudioSettings", "VideoCompileSettings", "AudioCompileSettings"):
        clone = deepcopy(donor[settings.find(tag).get("ObjectRef")])
        for element in clone.iter():
            if ref := element.get("ObjectRef"):
                element.set("ObjectRef", extra_ids[ref])
        document.attach_object(clone)
    settings.find("VideoTimeDisplay").text = str(display)
    settings.find("VideoTimeDisplayInitial").text = str(display)


def movie_probe(source, timeline, embedded_audio):
    return _movie_probe(source, timeline, embedded_audio, Path(__file__).with_name("asr-local.json"))


def check_source(source, timeline):
    """Validate a source against prepared timeline metadata without reading its media payload."""
    source = Path(source).resolve(strict=True)
    movie_probe(source, timeline, embedded_audio=not timeline["audio"].get("path"))


@contextmanager
def custom_movie_probe(source, probe, fmt):
    # This library release reads both the preset and the movie probe from its
    # module. Limit the overrides to sequence creation and this one import.
    with BUILD_LOCK:
        original = project_model._probe_movie
        old_format = FORMATS.get(PRESET)
        FORMATS[PRESET] = fmt
        project_model._probe_movie = lambda path: probe if path == source else original(path)
        try:
            yield
        finally:
            project_model._probe_movie = original
            if old_format is None:
                del FORMATS[PRESET]
            else:
                FORMATS[PRESET] = old_format


def wav_info(path):
    # Read only the format header. A full-stream mix can exceed 4 GB and use
    # RF64, whose 64-bit data length is in ds64 instead of the data header.
    with path.open("rb") as audio:
        header = audio.read(12)
        require(header[:4] in (b"RIFF", b"RF64") and header[8:] == b"WAVE", f"Invalid WAV: {path.name}")
        end = os.fstat(audio.fileno()).st_size
        data_size64 = None
        format_bytes = None
        data_size = None
        while audio.tell() + 8 <= end and (format_bytes is None or data_size is None):
            kind, size = unpack("<4sI", audio.read(8))
            start = audio.tell()
            if kind == b"ds64":
                require(size >= 28 and start + size <= end, f"Invalid RF64 header: {path.name}")
                data_size64 = unpack_from("<Q", audio.read(16), 8)[0]
            elif kind == b"fmt ":
                require(size >= 16 and start + size <= end, f"Invalid WAV format: {path.name}")
                format_bytes = audio.read(min(size, 40))
            elif kind == b"data":
                if header[:4] == b"RF64" and size == 0xFFFFFFFF:
                    require(data_size64 is not None, f"Missing RF64 data length: {path.name}")
                    size = data_size64
                data_size = min(size, end - start)
            audio.seek(start + size + (size % 2))
    require(format_bytes is not None and data_size is not None, f"Missing WAV format or data: {path.name}")
    tag, channels, rate, _, block, bits = unpack_from("<HHIIHH", format_bytes)
    mask = 0
    if tag == 0xFFFE:  # WAVE_FORMAT_EXTENSIBLE: the GUID starts with the actual format code.
        require(len(format_bytes) >= 40, f"Invalid extended WAV format: {path.name}")
        mask = unpack_from("<I", format_bytes, 20)[0]
        tag = unpack_from("<H", format_bytes, 24)[0]
    require(block > 0 and rate > 0 and channels in VOLUME and TICKS_PER_SECOND % rate == 0,
            f"Use a mono or stereo WAV with a standard sample rate: {path.name}")
    return WavInfo(rate, data_size // block, channels, bits // 8, tag, mask)


class HeaderOnlyWave(type(Path())):
    """Path passed to the vendor WAV builder with a pre-read metadata header."""

    def read_bytes(self):
        return self.header


def import_media(project, media_bin, path):
    # The import computes an initial relative path and cannot do so across Windows drives.
    # save() recalculates it against the project directory after all imports.
    previous = project._path
    project._path = path.with_name("untitled.prproj")
    try:
        if path.suffix.lower() == ".wav":
            # py_premiere only calls read_bytes on this input to read metadata.
            # Give its WAV builder the pre-read header instead of a full payload.
            header_only = HeaderOnlyWave(path)
            header_only.header = wav_info(path)
            with BUILD_LOCK:
                reader = project_model.read_audio_info
                project_model.read_audio_info = lambda data, suffix: (
                    data if data is header_only.header else reader(data, suffix)
                )
                target = project._import_target
                project._import_target = media_bin
                try:
                    return project._import_audio(header_only, None)
                finally:
                    project._import_target = target
                    project_model.read_audio_info = reader
        return project.import_files([path], target_bin=media_bin)[0]
    except NotImplementedError as error:
        raise ValueError(f"Premiere cannot import {path.name}: {error}") from error
    finally:
        project._path = previous


def trim_and_place(item, spec, ticks, place):
    # Place clones the master clip's marks into independent timeline edits.
    # Scope the marks to this placement to keep the full source editable.
    marks = []
    try:
        for element in item._clip_elements:
            core = element.find("Clip")
            require(core.find("InPoint") is None and core.find("OutPoint") is None,
                    f"Unexpected marks on {item.name}")
            for tag, key in (("OutPoint", "out"), ("InPoint", "in")):
                node = insert_leaf_before(core, "ClipID", tag, str(spec[key] * ticks))
                marks.append((core, node))
        return place(item, Time(spec["at"] * ticks))
    finally:
        for core, node in marks:
            remove_child(core, node)


def component_chain(clip):
    document = clip.track.sequence.project._document
    return document, document.resolve(clip._element.find("ClipTrackItem/ComponentOwner/Components"))


def copy_effect(clip, template_name, match, field="MatchName", update=None):
    document, chain = component_chain(clip)
    root, donor = template(template_name)
    effect = deepcopy(next(element for element in root if element.findtext(field) == match))
    inner = effect.find("Component" if field == "MatchName" else "AudioComponent/Component")
    params = {}
    for ref in inner.findall("Params/Param"):
        param = deepcopy(donor[ref.get("ObjectRef")])
        ref.set("ObjectRef", document.add_object(param))
        key = param.findtext("ParameterID") or param.findtext("Name")
        params[key] = ComponentParam(param, document, clip)
    if update is not None:
        update(effect, params)
    core = chain.find("ComponentChain")
    components = core.find("Components")
    if components is None:
        components = append_child(core, ET.Element("Components", {"Version": "1"}))
    ref = ET.Element("Component", {"Index": str(len(components)), "ObjectRef": document.add_object(effect)})
    append_child(components, ref)


def motion_parameters(crop, box, width, height, crop_edges):
    sx, dx = affine_axis(crop["left"], crop["width"], box["left"], box["width"])
    sy, dy = affine_axis(crop["top"], crop["height"], box["top"], box["height"])
    values = {"1": [sx / 2 + dx / width, sy / 2 + dy / height], "2": 100 * sy, "3": 100 * sx, "4": sx == sy}
    if crop_edges:
        values.update({"8": 100 * crop["left"] / width, "9": 100 * crop["top"] / height,
                       "10": 100 * (width - crop["left"] - crop["width"]) / width,
                       "11": 100 * (height - crop["top"] - crop["height"]) / height})
    return values


def motion_state(spec, width, height, ticks):
    box = spec.get("box", dict(FULL_FRAME, width=width, height=height))
    values = motion_parameters(spec["crop"], box, width, height, crop_edges="box" in spec)
    keys = {}
    if curve := spec.get("motion"):
        x, y = values["1"]
        keys = {"1": [], "2": [], "3": []}
        for frame, progress in curve:
            time = Time(frame * ticks)
            keys["1"].append((time, [0.5 + (x - 0.5) * progress, 0.5 + (y - 0.5) * progress]))
            for key in ("2", "3"):
                keys[key].append((time, 100 + (values[key] - 100) * progress))
        values.update({key: points[0][1] for key, points in keys.items()})
    return values, keys


def set_position_keys(param, keys):
    # py_premiere writes scalar keys only. Motion Position extends the same
    # eight temporal fields with two spatial flags and four handle coordinates.
    # Collinear handles at a third of each segment keep the spatial path straight.
    element = param._element
    start = element.find("StartKeyframe")
    spatial_flags = ",".join(start.text.split(",")[8:10])
    entries = []
    for index, (time, point) in enumerate(keys):
        previous = keys[max(0, index - 1)][1]
        following = keys[min(len(keys) - 1, index + 1)][1]
        handles = [(other - value) / 3 for neighbor in (previous, following)
                   for other, value in zip(neighbor, point, strict=True)]
        spatial = ",".join(f"{coordinate:.17f}" for coordinate in handles)
        value = param._encode_static_value(point)
        entries.append(f"{time.ticks},{value},0,0,0,0.16666666666666666,0,0.16666666666666666,"
                       f"{spatial_flags},{spatial}")
    param._create_time_varying_flag()
    # The donor Position ends in StartKeyframe. Video Keyframes follow it.
    append_leaf(element, "Keyframes", ";".join(entries) + ";")


def set_motion(clip, values, keys):
    _, chain = component_chain(clip)
    for name in ("DefaultMotion", "DefaultMotionComponentID"):
        remove_child(chain, chain.find(name))

    def update(effect, params):
        for key, value in values.items():
            params[key].value = value
        if keys:
            set_position_keys(params["1"], keys["1"])
            for key in ("2", "3"):
                params[key].set_keyframes([(time, value, KeyframeInterpolation.LINEAR) for time, value in keys[key]])

    copy_effect(clip, "05_features.prproj", MOTION, update=update)


def set_replay(clip, spec, ticks):
    # Adobe's 50% fixture leaves raw Clip/InPoint and OutPoint in physical
    # media coordinates. The separate TrackItem end carries stretched time.
    # py_premiere's DOM accessors expose the speed-adjusted source positions.
    append_leaf(clip._clip_element.find("Clip"), "PlaybackSpeed", "0.5")
    clip.end = Time((spec["at"] + 2 * (spec["out"] - spec["in"])) * ticks)
    copy_effect(clip, "61_tint.prproj", TINT)


def set_volume(clip, spec, ticks):
    document, chain = component_chain(clip)
    for name in ("DefaultVol", "DefaultVolumeComponentID"):
        remove_child(chain, chain.find(name))
    media = clip_media(document, clip)
    stream = document.resolve(media.find("AudioStream"))
    layout = json.loads(stream.findtext("AudioChannelLayout"))
    channels = len(layout)
    require(channels in VOLUME, f"Use mono or stereo audio for {clip.name}")
    gain = 10 ** (spec.get("gain_db", 0) / 20)
    keys = fade_keys(spec, gain)

    def update(effect, params):
        audio = effect.find("AudioComponent")
        audio.find("FrameRate").text = stream.findtext("FrameRate")
        audio.find("AudioChannelLayout").text = stream.findtext("AudioChannelLayout")
        if channels == 2:
            audio.find("ChannelType").text = "1"
            effect.find("FilterMatchName").text = VOLUME[2]
            stereo = {"layout": [100, 101], "type": 1}
            effect.find("ChannelConfigData").text = json.dumps({
                "in": [dict(stereo, name="Stereo In")], "out": [dict(stereo, name="Stereo Out")],
            }, separators=(",", ":"))
        level = params["Level"]
        level.value = gain
        if keys:
            level.set_keyframes([(Time(frame * ticks), value, KeyframeInterpolation.LINEAR)
                                 for frame, value in keys.items()])

    copy_effect(clip, "10_audio_volume.prproj", VOLUME[1], field="FilterMatchName", update=update)


def clip_media(document, clip):
    source = document.resolve(clip._clip_element.find("Clip/Source"))
    return document.resolve(source.find("MediaSource/Media"))


def set_track_name(track, name):
    props = track._element.find("ClipTrack/Track/Node/Properties")
    append_leaf(props, "MZ.TrackName", name)


def assemble(path, folder, timeline, source, audio, episode):
    fps = Fraction(timeline["fps"])
    ticks = frame_ticks(fps)
    width, height = timeline["width"], timeline["height"]
    display = VIDEO_DISPLAY.get(fps, 109)
    from stream_core.original import premiere_episode
    episode = premiere_episode(timeline,episode)
    tracks = audio_tracks(episode)
    censored = "source_audio" in episode
    sample_ticks = TICKS_PER_SECOND // SAMPLE_RATE
    fmt = FORMATS["1080p2997"]._replace(frame_rate=ticks, width=width, height=height, time_display=display,
                                      audio_tracks=len(tracks))
    probe = movie_probe(source, timeline, source == audio)
    project = py_premiere.new(preferences_path=PREFERENCES).project
    restore_settings(project, display)
    webcams = episode.get("webcams", [])
    media_bin = project.root_item.add_bin("Медиа")
    with custom_movie_probe(source, probe, fmt):
        sequence = project.add_sequence(episode["title"], PRESET, video_tracks=2 if webcams else 1)
        source_item = import_media(project, media_bin, source)
    audio_item = source_item if source == audio else import_media(project, media_bin, audio)
    video_track = sequence.video_tracks[0]
    audio_track = sequence.audio_tracks[0]
    set_track_name(video_track, "Видео стрима")
    for index, track in enumerate(sequence.audio_tracks):
        transition_lane = index == len(tracks) - 1 and episode.get("source_audio_alt")
        set_track_name(track, "Звук стрима · переходы" if transition_lane else AUDIO_TRACK_NAMES[index])
    for spec in episode["clips"]:
        if spec.get("replay"):
            video = trim_and_place(source_item, spec, ticks, video_track.add_clip)
            set_replay(video, spec, ticks)
        elif censored:
            video = trim_and_place(source_item, spec, ticks, video_track.add_clip)
        elif source == audio:
            video, _ = trim_and_place(source_item, spec, ticks, sequence.add_linked_clip)
        else:
            video = trim_and_place(source_item, spec, ticks, video_track.add_clip)
            sound = trim_and_place(audio_item, spec, ticks, audio_track.add_clip)
            sequence._link([video, sound])
        if "crop" in spec:
            set_motion(video, *motion_state(spec, width, height, ticks))
    if webcams:
        webcam_track = sequence.video_tracks[1]
        set_track_name(webcam_track, "Веб-камера")
        for spec in sorted(webcams, key=lambda item: item["at"]):
            video = trim_and_place(source_item, spec, ticks, webcam_track.add_clip)
            set_motion(video, *motion_state(spec, width, height, ticks))
    audio_items = {audio: audio_item}
    for index in range(0 if censored else 1, len(tracks)):
        track = sequence.audio_tracks[index]
        specs, unit = tracks[index]
        unit_ticks = sample_ticks if unit == "samples" else ticks
        for spec in sorted(specs, key=lambda item: item["at"]):
            asset = (folder / spec["path"]).resolve(strict=True) if "path" in spec else audio
            if asset not in audio_items:
                audio_items[asset] = import_media(project, media_bin, asset)
            placed = trim_and_place(audio_items[asset], spec, unit_ticks, track.add_clip)
            if "label" in spec:
                placed.name = spec["label"]
            if index or any(spec.get(k) for k in ("gain_db","gain_keys","fade_in","fade_out")):
                set_volume(placed, spec, unit_ticks)
    for chapter in episode["chapters"]:
        sequence.add_marker(chapter["title"], Time(chapter["at"] * ticks))
    sequence.work_area_in = Time(0)
    sequence.work_area_out = Time(episode["frames"] * ticks)
    document = project._document
    root_project = document.resolve(document.root.find("Project"))
    append_leaf(root_project.find("Node/Properties"), "MZ.PrefixKey.OpenSequenceGuidList.0", sequence.sequence_id)
    for media in project._imported_media:
        if not Path(media.findtext("FilePath")).is_relative_to(folder):
            remove_child(media, media.find("RelativePath"))
    project.save(path)


def verify_references(document):
    for attribute in ("ObjectID", "ObjectUID"):
        identifiers = [element.get(attribute) for element in document.root if element.get(attribute)]
        require(len(identifiers) == len(set(identifiers)), f"Premiere project contains duplicate {attribute}s")
    for element in document.root.iter():
        # Premiere adds panel settings with their own ID scope when it saves.
        if id(element) in document._scoped:
            continue
        if element.get("ObjectRef") or element.get("ObjectURef"):
            try:
                document.resolve(element)
            except (KeyError, ValueError) as error:
                raise ValueError(f"Unresolved Premiere object reference in {element.tag}") from error


def verify_media(media, name, expected, path, folder):
    absolute = Path(media.findtext("FilePath", ""))
    require(absolute.is_absolute(), f"Premiere clip {name} has no absolute media path")
    relative = media.findtext("RelativePath")
    if expected.is_relative_to(folder):
        require(relative is not None and not Path(relative).is_absolute(),
                f"Premiere clip {name} has no portable media path")
        require((path.parent / relative).resolve() == expected,
                f"Relative media path differs for Premiere clip {name}")
        require(not absolute.exists() or absolute.resolve() == expected,
                f"Absolute media path points to a different file for Premiere clip {name}")
    else:
        require(absolute.resolve() == expected, f"Media path differs for Premiere clip {name}")
    actual = media.findtext("ActualMediaFilePath")
    require(actual is None or Path(actual) == absolute, f"Conflicting media paths for Premiere clip {name}")


def verify_clip(document, clip, spec, ticks, expected, path, folder, trial=None):
    replay = spec.get("replay", False)
    duration = (spec["out"] - spec["in"]) * (2 if replay else 1)
    require((clip.start.ticks, clip.end.ticks) == (spec["at"] * ticks, (spec["at"] + duration) * ticks),
            f"Premiere timeline placement differs for {clip.name}")
    require(clip.speed == (0.5 if replay else 1.0) and not clip.is_speed_reversed,
            f"Premiere clip speed differs for {clip.name}")
    core = clip._clip_element.find("Clip")
    require((int(core.findtext("InPoint", "0")), int(core.findtext("OutPoint", "0"))) ==
            (spec["in"] * ticks, spec["out"] * ticks), f"Premiere media trim differs for {clip.name}")
    require(not clip.is_disabled, f"Premiere clip is disabled: {clip.name}")
    media = document.resolve(core.find("Source"))
    media_duration = int(media.findtext("OriginalDuration", "0"))
    file = document.resolve(media.find("MediaSource/Media"))
    if trial:
        verify_trial_clip(trial, document.resolve(file.find("VideoStream")), media_duration, core, spec)
    # A separately extracted WAV may have rounded its end to the nearest sample.
    # Overlay end points have already been bounded by prepare() on the frame grid.
    slack = 0
    if clip.media_type == "Audio":
        _, sample_rate = audio_stream(document, file)
        slack = TICKS_PER_SECOND // sample_rate
    require(0 <= spec["in"] < spec["out"] and spec["out"] * ticks <= media_duration + slack,
            f"Premiere clip trim falls outside media: {clip.name}")
    verify_media(file, clip.name, expected, path, folder)


def motion_matches(current, expected):
    if isinstance(expected, list):
        return isinstance(current, list) and all(isclose(a, b, rel_tol=1e-6, abs_tol=1e-6)
                                                  for a, b in zip(current, expected, strict=True))
    if isinstance(expected, bool):
        return current is expected
    return isinstance(current, (int, float)) and isclose(current, expected, rel_tol=1e-6, abs_tol=1e-6)


def verify_motion(clip, expected, keys):
    motion = clip.components.get(MOTION)
    require(motion is not None, f"Editable Motion missing on {clip.name}")
    for key, value in expected.items():
        param = motion.properties[int(key) - 1]
        require(motion_matches(param.value, value), f"Editable Motion parameter {key} differs on {clip.name}")
        samples = keys.get(key, [])
        require([time.ticks for time in param.keys] == [time.ticks for time, _ in samples],
                f"Editable Motion keyframe times differ on {clip.name}")
        for time, sample in samples:
            require(param.get_interpolation_at_key(time) == KeyframeInterpolation.LINEAR and
                    motion_matches(param.get_value_at_key(time), sample),
                    f"Editable Motion keyframe differs on {clip.name}")


def verify_volume(document, clip, spec, ticks):
    media = clip_media(document, clip)
    channels, _ = audio_stream(document, media)
    volume = clip.components.get(VOLUME[channels])
    require(volume is not None, f"Premiere lost editable Volume on {clip.name}")
    level = volume["Level"]
    gain = 10 ** (spec.get("gain_db", 0) / 20)
    require(isclose(level.value, gain, rel_tol=1e-6), f"Premiere clip gain differs on {clip.name}")
    keys = fade_keys(spec, gain)
    require([key.ticks for key in level.keys] == [position * ticks for position in keys],
            f"Premiere audio fade timing differs on {clip.name}")
    for key, value in zip(level.keys, keys.values(), strict=True):
        require(isclose(level.get_value_at_key(key), value, rel_tol=1e-6) and
                level.get_interpolation_at_key(key) == KeyframeInterpolation.LINEAR,
                f"Premiere audio fade values differ on {clip.name}")


def verify_project(path, folder, timeline, source, audio, episode):
    """Read back a prepared timeline; raise ValueError on mismatch or OSError for I/O."""
    path, folder = Path(path).resolve(strict=True), Path(folder).resolve(strict=True)
    source, audio = Path(source).resolve(strict=True), Path(audio).resolve(strict=True)
    project = py_premiere.parse(path, preferences_path=PREFERENCES).project
    document = project._document
    verify_references(document)
    ticks = frame_ticks(timeline["fps"])
    trial = legacy_trial(source, timeline["fps"], timeline.get("source", {}).get("clock"))
    probe = movie_probe(source, timeline, source == audio)
    originals = [media for media in document.root.findall("Media") if media.find("VideoStream") is not None]
    require(len(originals) == 1, "Expected exactly one full Premiere source video")
    verify_media(originals[0], source.name, source, path, folder)
    verify_movie_stream(document, originals[0], probe)
    width, height = timeline["width"], timeline["height"]
    require(len(project.sequences) == 1, "Expected one Premiere sequence per episode")
    sequence = project.sequences[0]
    require(sequence is project.active_sequence and sequence.name == episode["title"],
            "Wrong active sequence in Premiere project")
    require(sequence.timebase == ticks and sequence.frame_size == (width, height),
            "Premiere sequence frame rate or size differs from the timeline")
    require(sequence.audio_channel_count == 2 and not any(track.is_muted for track in sequence.audio_tracks),
            "Premiere audio tracks must feed an audible stereo mix")
    end = episode["frames"] * ticks
    require((sequence.work_area_in.ticks, sequence.work_area_out.ticks, sequence.end.ticks) == (0, end, end),
            "Premiere work area does not cover the full episode")
    expected_markers = sorted((chapter["at"] * ticks, chapter["title"]) for chapter in episode["chapters"])
    require(sorted((marker.start.ticks, marker.name) for marker in sequence.markers) == expected_markers,
            "Premiere chapter markers differ from the timeline")

    videos = sequence.video_tracks[0].clips
    sounds = sequence.audio_tracks[0].clips
    from stream_core.original import premiere_episode
    episode = premiere_episode(timeline,episode)
    tracks = audio_tracks(episode)
    censored = "source_audio" in episode
    sample_ticks = TICKS_PER_SECOND // SAMPLE_RATE
    expected_sounds, _ = tracks[0]
    require(len(videos) == len(episode["clips"]) and len(sounds) == len(expected_sounds),
            "Premiere base tracks have a different clip count")
    links = {}
    for ref in sequence._element.findall("PersistentGroupContainer/LinkContainer/Links/Link"):
        pair = document.resolve(ref).findall("TrackItemGroup/TrackItems/TrackItem")
        require(len(pair) == 2 and pair[0].get("ObjectRef") not in links, "Invalid Premiere A/V link")
        links[pair[0].get("ObjectRef")] = pair[1].get("ObjectRef")
    require(len(links) == (0 if censored else len(expected_sounds)), "Premiere has a different number of linked edits")
    if sounds:
        expected_audio = timeline["audio"]
        require(audio_stream(document, clip_media(document, sounds[0])) == (
            expected_audio["channels"], expected_audio["sample_rate"]),
            "Premiere original audio channel count or rate differs from the timeline")
    next_sound = iter(sounds)
    for spec, video in zip(episode["clips"], videos, strict=True):
        verify_clip(document, video, spec, ticks, source, path, folder, trial)
        if spec.get("replay"):
            tint = video.components.get(TINT)
            require(tint is not None and tint["Map Black To"].value == 0 and
                    tint["Map White To"].value == 280379743338240 and tint["Amount to Tint"].value == 100.0,
                    "Premiere replay lost its editable grayscale effect")
            require(int(video.time_interpolation_type) == 0, "Premiere replay interpolation differs")
        elif not censored:
            sound = next(next_sound)
            verify_clip(document, sound, spec, ticks, audio, path, folder)
            require(links.get(video._element.get("ObjectID")) == sound._element.get("ObjectID"),
                    "Premiere original audio is not linked to its video")
        if "crop" in spec:
            verify_motion(video, *motion_state(spec, width, height, ticks))

    webcams = sorted(episode.get("webcams", []), key=lambda item: item["at"])
    require(len(sequence.video_tracks) == (2 if webcams else 1), "Unexpected Premiere video track layout")
    if webcams:
        clips = sequence.video_tracks[1].clips
        require(len(clips) == len(webcams), "Premiere webcam track has a different clip count")
        for spec, clip in zip(webcams, clips, strict=True):
            verify_clip(document, clip, spec, ticks, source, path, folder, trial)
            verify_motion(clip, *motion_state(spec, width, height, ticks))

    require(len(sequence.audio_tracks) == len(tracks), "Unexpected Premiere audio track layout")
    for index in range(0 if censored else 1, len(tracks)):
        specs, unit = tracks[index]
        specs = sorted(specs, key=lambda item: item["at"])
        clips = sequence.audio_tracks[index].clips
        unit_ticks = sample_ticks if unit == "samples" else ticks
        require(len(specs) == len(clips), f"Premiere A{index + 1} has a different clip count")
        for spec, clip in zip(specs, clips, strict=True):
            asset = (folder / spec["path"]).resolve(strict=True) if "path" in spec else audio
            verify_clip(document, clip, spec, unit_ticks, asset, path, folder)
            if index != 0 or spec.get("gain_db",0) != 0 or fade_keys(spec,1):
                verify_volume(document, clip, spec, unit_ticks)


def build_project(path, folder, timeline, source, audio, episode):
    """Save a verified project atomically; errors are ValueError for data, OSError for I/O."""
    path = Path(path).resolve()
    folder = Path(folder).resolve(strict=True)
    source, audio = Path(source).resolve(strict=True), Path(audio).resolve(strict=True)
    require(path.suffix.lower() == ".prproj", "Use a .prproj destination for Premiere")
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(f".{path.stem}-{uuid4().hex}.prproj")
    try:
        assemble(staging, folder, timeline, source, audio, episode)
        verify_project(staging, folder, timeline, source, audio, episode)
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)
        staging.with_name(staging.name + ".tmp").unlink(missing_ok=True)
