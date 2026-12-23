"""Map source-timed markers onto the edited picture and draw their shared artwork."""

from bisect import bisect_right
from itertools import groupby
from math import isfinite, sqrt

from PIL import Image, ImageDraw

from zoom_effect import _envelope


DEFAULT_SIZE = 38
YELLOW = '#ffdf28'
OUTLINE = '#17130b'


def _nonnegative_number(value):
    return type(value) in (int, float) and value >= 0 and isfinite(value)


def _validate_artwork(shape, size):
    if shape not in ('ring', 'arrow'):
        raise ValueError('Shape must be ring or arrow.')
    if type(size) is not int or size < 1:
        raise ValueError('Size must be a positive integer in output pixels.')


def _parse(item, frame_at):
    if not isinstance(item, dict) or not {'in', 'out', 'shape', 'layer', 'points'} <= item.keys():
        raise ValueError('Provide in, out, shape, layer and points.')
    start, end = frame_at(item['in']), frame_at(item['out'])
    if start >= end:
        raise ValueError('The interval must cover at least one frame.')
    shape, size = item['shape'], item.get('size', DEFAULT_SIZE)
    _validate_artwork(shape, size)
    layer = item['layer']
    if layer not in ('game', 'inset'):
        raise ValueError('Layer must be game or inset.')
    points = item['points']
    if not isinstance(points, list) or not points or any(
            not isinstance(point, list) or len(point) != 3 or
            not all(_nonnegative_number(value) for value in point) for point in points):
        raise ValueError('Use [[source time, source x, source y], ...] with finite, nonnegative values.')
    if any(left[0] >= right[0] for left, right in zip(points, points[1:])):
        raise ValueError('Point times must increase strictly.')
    return start, end, shape, size, layer, points


def _interpolate(points, times, time):
    index = bisect_right(times, time)
    if index == 0:
        return points[0][1:]
    if index == len(times):
        return points[-1][1:]
    a, x, y = points[index - 1]
    b, next_x, next_y = points[index]
    fraction = (time - a) / (b - a)
    return x + (next_x - x) * fraction, y + (next_y - y) * fraction


def _mapped_point(point, geometry, frame, zooms):
    (x, y, w, h), (left, top, width, height) = geometry
    u, v = (point[0] - x) / w, (point[1] - y) / h
    if not (0 <= u < 1 and 0 <= v < 1):
        return None
    for zoom in zooms:
        start, peak, release, stop = _envelope(zoom)
        if start <= frame <= stop:
            strength = min(1, (frame - start) / (peak - start), (stop - frame) / (stop - release))
            magnification = strength * (zoom['scale'] - 1)
            focus_x, focus_y = zoom['focus']
            u += (u - focus_x) * magnification
            v += (v - focus_y) * magnification
            break
    if 0 <= u < 1 and 0 <= v < 1:
        return [left + min(width - 1, round(u * width)), top + min(height - 1, round(v * height))]
    return None


def _marker_cues(marker, cuts, fps):
    start, end, shape, size, layer, points = marker
    times = [point[0] for point in points]
    for cut in cuts:
        hold = cut.get('hold', cut['out'] - 1)
        if layer == 'game':
            spans = [(cut['in'], cut['out'], cut['game'])]
            zooms = [zoom for zoom in cut.get('zooms', []) if zoom['layer'] == 'game']
        else:
            spans = [(inset['in'], inset['out'], inset['geometry']) for inset in cut['insets']]
            zooms = []
        for layer_start, layer_end, geometry in spans:
            first, last = max(start, layer_start), min(end, layer_end)
            if first >= last or first > hold:
                continue
            mapped = []
            for frame in range(first, last):
                source_frame = min(frame, hold)
                point = _interpolate(points, times, source_frame / fps)
                mapped.append(_mapped_point(point, geometry, source_frame, zooms))
            output_start = cut['at'] + first - cut['in']
            mapped_frames = enumerate(mapped, output_start)
            for visible, run in groupby(mapped_frames, key=lambda pair: pair[1] is not None):
                if visible:
                    cue_start, point = next(run)
                    positions = [point, *(xy for _, xy in run)]
                    yield {'in': cue_start, 'out': cue_start + len(positions), 'positions': positions,
                           'shape': shape, 'size': size}


def normalize_markers(recipe, cuts, frame_at):
    """Return half-open output frame cues with one output pixel anchor per frame."""
    items = recipe.get('markers', [])
    if not isinstance(items, list):
        raise ValueError('Provide markers as a list of source-timed intervals.')
    cues = []
    fps = frame_at(1)
    for index, item in enumerate(items, 1):
        try:
            marker = _parse(item, frame_at)
            parts = list(_marker_cues(marker, cuts, fps))
            if not parts:
                raise ValueError('No marker point is visible in the selected layer and retained frames.')
        except ValueError as exc:
            raise ValueError(f'Marker {index}: {exc}') from exc
        cues.extend(parts)
    lane_ends = []
    cues.sort(key=lambda cue: cue['in'])
    for cue in cues:
        for lane, end in enumerate(lane_ends):
            if end <= cue['in']:
                lane_ends[lane] = cue['out']
                break
        else:
            lane = len(lane_ends)
            lane_ends.append(cue['out'])
        cue['lane'] = lane
    return cues


def marker_image(shape, size, width, height):
    """Draw RGBA artwork at frame center, anchored at ring center or arrow tip."""
    _validate_artwork(shape, size)
    center_x, center_y = width // 2, height // 2
    stroke = max(1, round(size * .13))
    border = max(2, round(stroke / 2))
    margin = 2 * size + stroke + border + 3
    left, top = max(0, center_x - margin), max(0, center_y - margin)
    right, bottom = min(width, center_x + margin + 1), min(height, center_y + margin + 1)
    scale = 4
    region = Image.new('RGBA', ((right - left) * scale, (bottom - top) * scale))
    draw = ImageDraw.Draw(region)
    x, y = (center_x - left) * scale, (center_y - top) * scale
    if shape == 'ring':
        for extra, color in ((border, OUTLINE), (0, YELLOW)):
            radius = (size + stroke / 2 + extra) * scale
            draw.ellipse((x - radius, y - radius, x + radius, y + radius),
                         outline=color, width=(stroke + 2 * extra) * scale)
    else:
        vector = size * scale / sqrt(2)
        outline = [(x + (side - back) * vector, y - (back + side) * vector) for back, side in (
            (0, 0), (.7, .33), (.7, .14), (1.6, .14), (1.6, -.14), (.7, -.14), (.7, -.33),
        )]
        draw.polygon(outline, fill=YELLOW, outline=OUTLINE, width=border * scale)
    canvas = Image.new('RGBA', (width, height))
    canvas.paste(region.resize((right - left, bottom - top), Image.Resampling.LANCZOS), (left, top))
    return canvas


def marker_frame(image, x, y):
    """Translate centered artwork without wrapping it around frame edges."""
    width, height = image.size
    canvas = Image.new('RGBA', image.size)
    bounds = image.getbbox()
    if bounds:
        canvas.paste(image.crop(bounds), (x - width // 2 + bounds[0], y - height // 2 + bounds[1]))
    return canvas
