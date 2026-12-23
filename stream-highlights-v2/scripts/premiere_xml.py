import xml.etree.ElementTree as ET
from fractions import Fraction


TICKS_PER_SECOND = 254_016_000_000


def element(parent, name, value=None, **attrs):
    node = ET.SubElement(parent, name, {key: str(value) for key, value in attrs.items()})
    if value is not None:
        node.text = str(value)
    return node


def rate(parent, fps):
    info = element(parent, "rate")
    element(info, "timebase", round(fps))
    element(info, "ntsc", "TRUE" if fps.denominator == 1001 else "FALSE")


def timecode(parent, fps):
    tc = element(parent, "timecode")
    rate(tc, fps)
    element(tc, "string", "00:00:00:00")
    element(tc, "frame", 0)
    element(tc, "displayformat", "NDF")


def video_format(parent, fps, width, height):
    samples = element(parent, "samplecharacteristics")
    rate(samples, fps)
    element(samples, "width", width)
    element(samples, "height", height)
    element(samples, "anamorphic", "FALSE")
    element(samples, "pixelaspectratio", "square")
    element(samples, "fielddominance", "none")


def audio_format(parent, sample_rate):
    samples = element(parent, "samplecharacteristics")
    element(samples, "depth", 16)
    element(samples, "samplerate", sample_rate)


def file_uri(path):
    uri = path.as_uri()
    if uri.startswith("file:///") and len(path.drive) == 2:
        uri = uri.replace(f"/{path.drive}/", f"/{path.drive[0]}%3a/", 1)
    return uri.replace("file:///", "file://localhost/", 1)


class FileReferences:
    def __init__(self, fps):
        self.fps = fps
        self.ids = {}

    def add(self, parent, path, frames, size=None, channels=0, sample_rate=48000):
        if path in self.ids:
            element(parent, "file", id=self.ids[path])
            return
        file_id = f"file-{len(self.ids) + 1}"
        self.ids[path] = file_id
        node = element(parent, "file", id=file_id)
        element(node, "name", path.name)
        element(node, "pathurl", file_uri(path))
        rate(node, self.fps)
        element(node, "duration", frames)
        timecode(node, self.fps)
        media = element(node, "media")
        if size:
            video_format(element(media, "video"), self.fps, *size)
        if channels:
            audio = element(media, "audio")
            audio_format(audio, sample_rate)
            element(audio, "channelcount", channels)


def clip_item(track, identifier, name, span, fps, source_frames, channel_type=None):
    attrs = {"premiereChannelType": channel_type.lower()} if channel_type else {}
    item = element(track, "clipitem", id=identifier, **attrs)
    element(item, "name", name)
    element(item, "enabled", "TRUE")
    element(item, "duration", source_frames)
    rate(item, fps)
    element(item, "start", span["at"])
    element(item, "end", span["at"] + span["out"] - span["in"])
    element(item, "in", span["in"])
    element(item, "out", span["out"])
    element(item, "pproTicksIn", round(span["in"] * TICKS_PER_SECOND / fps))
    element(item, "pproTicksOut", round(span["out"] * TICKS_PER_SECOND / fps))
    return item


def effect(item, name, effect_id, category, media_type):
    node = element(element(item, "filter"), "effect")
    element(node, "name", name)
    element(node, "effectid", effect_id)
    element(node, "effectcategory", category)
    element(node, "effecttype", category)
    element(node, "mediatype", media_type)
    return node


def parameter(parent, key, name, value):
    node = element(parent, "parameter", authoringApp="PremierePro")
    element(node, "parameterid", key)
    element(node, "name", name)
    return element(node, "value", value)


def motion(item, crop, width, height):
    node = effect(item, "Basic Motion", "basic", "motion", "video")
    scale_x, scale_y = width / crop["width"], height / crop["height"]
    parameter(node, "scale", "Scale", f"{100 * scale_y:.8f}")
    if scale_x != scale_y:
        parameter(node, "scalewidth", "Scale Width", f"{100 * scale_x:.8f}")
        parameter(node, "uniformscale", "Uniform Scale", "FALSE")
    position = parameter(node, "center", "Center", None)
    x = (width / 2 - crop["left"] - crop["width"] / 2) * scale_x / width
    y = (height / 2 - crop["top"] - crop["height"] / 2) * scale_y / height
    element(position, "horiz", f"{x:.8f}")
    element(position, "vert", f"{y:.8f}")


def link(item, clip_id, media_type, track_index, clip_index):
    node = element(item, "link")
    element(node, "linkclipref", clip_id)
    element(node, "mediatype", media_type)
    element(node, "trackindex", track_index)
    element(node, "clipindex", clip_index)
    if media_type == "audio":
        element(node, "groupindex", 1)


def audio_tracks(parent, channels):
    kind = "Stereo" if channels == 2 else "Mono"
    return [element(parent, "track", premiereTrackType=kind, currentExplodedTrackIndex=channel,
                    totalExplodedTrackCount=channels) for channel in range(channels)]


def add_audio_items(tracks, refs, path, span, label, source_frames, sample_rate, clip_index, track_start, group):
    items = []
    channels = len(tracks)
    channel_type = "Stereo" if channels == 2 else "Mono"
    for channel, track in enumerate(tracks, 1):
        identifier = f"{group}-{clip_index}-{channel}"
        item = clip_item(track, identifier, label, span, refs.fps, source_frames, channel_type)
        refs.add(item, path, source_frames, channels=channels, sample_rate=sample_rate)
        source_track = element(item, "sourcetrack")
        element(source_track, "mediatype", "audio")
        element(source_track, "trackindex", channel)
        if span.get("gain_db"):
            volume = effect(item, "Audio Levels", "audiolevels", "audiolevels", "audio")
            parameter(volume, "level", "Level", f"{10 ** (span['gain_db'] / 20):.8f}")
        items.append((item, identifier, "audio", track_start + channel - 1))
    return items


def link_group(items, clip_index):
    for item, *_ in items:
        for _, identifier, kind, track_index in items:
            link(item, identifier, kind, track_index, clip_index)


def finish_audio_tracks(tracks):
    for channel, track in enumerate(tracks, 1):
        element(track, "enabled", "TRUE")
        element(track, "locked", "FALSE")
        element(track, "outputchannelindex", channel)


def write_xml(path, timeline, source, audio, folder, episode):
    fps = Fraction(timeline["fps"])
    width, height = timeline["width"], timeline["height"]
    source_frames = timeline["source_frames"]
    channels = timeline["audio"]["channels"]
    sample_rate = timeline["audio"]["sample_rate"]
    refs = FileReferences(fps)
    root = ET.Element("xmeml", version="4")
    sequence = element(root, "sequence", id="sequence-1", explodedTracks="true")
    element(sequence, "name", episode["title"])
    element(sequence, "duration", episode["frames"])
    rate(sequence, fps)
    media = element(sequence, "media")
    video = element(media, "video")
    video_format(element(video, "format"), fps, width, height)
    video_track = element(video, "track")
    audio_element = element(media, "audio")
    element(audio_element, "numOutputChannels", 2)
    audio_format(element(audio_element, "format"), 48000)
    outputs = element(audio_element, "outputs")
    for i in (1, 2):
        group = element(outputs, "group")
        element(group, "index", i)
        element(group, "numchannels", 1)
        element(group, "downmix", 0)
        element(element(group, "channel"), "index", i)
    base_tracks = audio_tracks(audio_element, channels)

    for i, clip in enumerate(episode["clips"], 1):
        identifier = f"video-{i}"
        item = clip_item(video_track, identifier, source.name, clip, fps, source_frames)
        element(item, "alphatype", "none")
        element(item, "pixelaspectratio", "square")
        refs.add(item, source, source_frames, (width, height), channels if source == audio else 0, sample_rate)
        if crop := clip.get("crop"):
            motion(item, crop, width, height)
        group = add_audio_items(base_tracks, refs, audio, clip, audio.name, source_frames, sample_rate, i, 1, "base")
        link_group([(item, identifier, "video", 1), *group], i)
    element(video_track, "enabled", "TRUE")
    element(video_track, "locked", "FALSE")
    finish_audio_tracks(base_tracks)

    next_track = channels + 1
    for kind in ("sfx", "music"):
        overlays = [item for item in episode["overlays"] if item["kind"] == kind]
        if overlays:
            tracks = audio_tracks(audio_element, 2)
            for i, item in enumerate(overlays, 1):
                asset = timeline["assets"][item["path"]]
                group = add_audio_items(tracks, refs, folder / asset["path"], item, item["label"], asset["frames"],
                                        48000, i, next_track, kind)
                link_group(group, i)
            finish_audio_tracks(tracks)
            next_track += len(tracks)

    timecode(sequence, fps)
    for chapter in episode["chapters"]:
        marker = element(sequence, "marker")
        element(marker, "name", chapter["title"])
        element(marker, "comment", "")
        element(marker, "in", chapter["at"])
        element(marker, "out", -1)
    ET.indent(root, space="  ")
    path.write_bytes(b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + ET.tostring(root, encoding="utf-8") + b"\n")
