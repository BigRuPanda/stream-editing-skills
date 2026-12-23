"""Share pointer artwork between the exported video and editable project."""

from collections import defaultdict
from math import isclose

from PIL import Image

from shorts import WIDTH, HEIGHT
from zoom_effect import _position_keyframes


def prepare_marker_media(manifest, folder, *, layers=None):
    from markers import marker_image

    styles = {}
    for cue in manifest.get('markers', []):
        style = cue['shape'], cue['size']
        if style not in styles:
            path = f'media/marker-{len(styles) + 1:02d}.png'

            def draw(target):
                marker_image(*style, WIDTH, HEIGHT).save(target)

            if layers is None:
                draw(folder / path)
            else:
                layers.save(path, ('marker', style), [0, 0, WIDTH, HEIGHT], draw)
            styles[style] = path
        cue['path'] = styles[style]


def marker_preview_cues(manifest, folder, scratch):
    from markers import marker_frame

    at_frame = defaultdict(list)
    for cue in manifest.get('markers', []):
        for index, (x, y) in enumerate(cue['positions'], cue['in']):
            at_frame[index].append((cue['lane'], cue['path'], x, y))
    if not at_frame:
        return []

    scratch.mkdir(parents=True, exist_ok=True)
    style_images, variants, cues = {}, {}, []
    for index, overlays in sorted(at_frame.items()):
        key = tuple(sorted(overlays))
        if key not in variants:
            image = Image.new('RGBA', (WIDTH, HEIGHT))
            for _, path, x, y in key:
                if path not in style_images:
                    with Image.open(folder / path) as icon:
                        style_images[path] = icon.convert('RGBA')
                image.alpha_composite(marker_frame(style_images[path], x, y))
            variant = scratch / f'marker-overlay-{len(variants):04d}.png'
            image.save(variant, compress_level=1)
            variants[key] = variant.resolve()
        preview = variants[key]
        if cues and cues[-1]['path'] == preview and cues[-1]['out'] == index:
            cues[-1]['out'] += 1
        else:
            cues.append({'in': index, 'out': index + 1, 'path': preview})
    return cues


def marker_lanes(manifest):
    return 1 + max((cue['lane'] for cue in manifest.get('markers', [])), default=-1)


def marker_motion(cue):
    x, y = cue['positions'][0]
    return {'1': [x / WIDTH, y / HEIGHT], '2': 100, '3': 100, '4': True,
            '8': 0, '9': 0, '10': 0, '11': 0}


def position_keys(cue):
    positions = cue['positions']
    if all(point == positions[0] for point in positions):
        return []
    # Keep both ends of a hold and any change of velocity. The project
    # interpolates linearly over the remaining straight segments.
    keys = [(0, positions[0])]
    for index in range(1, len(positions) - 1):
        previous, current, following = positions[index - 1:index + 2]
        if any(2 * b != a + c for a, b, c in zip(previous, current, following)):
            keys.append((index, current))
    keys.append((len(positions) - 1, positions[-1]))
    return [(index, [x / WIDTH, y / HEIGHT]) for index, (x, y) in keys]


def apply_marker_position(pp, clip, cue, ticks):
    values = marker_motion(cue)
    keys = position_keys(cue)
    if not keys:
        pp.set_motion(clip, values)
        return

    _, chain = pp.component_chain(clip)
    for name in ('DefaultMotion', 'DefaultMotionComponentID'):
        pp.remove_child(chain, chain.find(name))

    def update(_, params):
        for key, value in values.items():
            params[key].value = value
        _position_keyframes(pp, params['1'], [
            (pp.Time(index * ticks), position, pp.KeyframeInterpolation.LINEAR) for index, position in keys])

    pp.copy_effect(clip, '05_features.prproj', pp.MOTION, update=update)


def verify_marker_position(pp, clip, cue, ticks):
    pp.verify_motion(clip, marker_motion(cue))
    position = clip.components.get(pp.MOTION)['Position']
    keys = position_keys(cue)
    if [key.ticks for key in position.keys] != [index * ticks for index, _ in keys]:
        raise ValueError(f'Premiere marker motion timing differs on {clip.name}.')
    for key, (_, expected) in zip(position.keys, keys, strict=True):
        if not all(isclose(a, b, abs_tol=1e-6) for a, b in zip(position.get_value_at_key(key), expected, strict=True)):
            raise ValueError(f'Premiere marker position differs on {clip.name}.')
