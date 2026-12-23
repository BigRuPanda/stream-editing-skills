"""Use the same title animation curves for MP4 and Premiere."""

from bisect import bisect_right
from math import isclose

from PIL import Image

from graphic_assets import digest
from shorts import WIDTH, HEIGHT
from zoom_effect import _position_keyframes


OPACITY = 'AE.ADBE Opacity'
FADE_FRAMES = 20


def animated_value(keys, frame):
    index = bisect_right(keys, (frame, float('inf'), float('inf'))) - 1
    before, y, opacity = keys[index]
    if index == len(keys) - 1 or before == frame:
        return y, opacity
    after, next_y, next_opacity = keys[index + 1]
    weight = (frame - before) / (after - before)
    return y + weight * (next_y - y), opacity + weight * (next_opacity - opacity)


def animation_keys(cue):
    if cue.get('animation') != 'rise-fade':
        return []
    end = cue['animation_frames'] - 1
    fade = min(FADE_FRAMES, end // 2)
    if fade == 0:
        return []

    def ease(frame):
        x = frame / fade
        return x * x * (3 - 2 * x)

    ramp = sorted({*range(0, fade, 4), fade})
    curve = [(frame, 24 * (1 - ease(frame)), 100 * ease(frame)) for frame in ramp]
    curve.extend((end - fade + frame, -14 * ease(frame), 100 * (1 - ease(frame))) for frame in ramp
                 if end - fade + frame > fade)
    start, finish = cue['in'], cue['out'] - 1
    frames = sorted({start, finish, *(frame for frame, _, _ in curve if start < frame < finish)})
    return [(frame - start, *animated_value(curve, frame)) for frame in frames]


def hook_preview_cues(hooks, folder, scratch):
    cues = []
    variants = {}
    for index, hook in enumerate(hooks):
        keys = animation_keys(hook)
        if not keys:
            cues.append(hook)
            continue
        with Image.open(folder / hook['path']) as source:
            image = source.convert('RGBA')
        left, top, right, bottom = image.getchannel('A').getbbox()
        ink = image.crop((left, top, right, bottom))
        artwork = digest(folder / hook['path'])
        for frame in range(hook['out'] - hook['in']):
            y, opacity = animated_value(keys, frame)
            offset, alpha = round(y), round(opacity * 255 / 100)
            if alpha == 0:
                continue
            key = artwork, offset, alpha
            if (offset, alpha) == (0, 255):
                path = hook['path']
            else:
                if key not in variants:
                    overlay = Image.new('RGBA', (WIDTH, HEIGHT))
                    layer = ink.copy()
                    layer.putalpha(layer.getchannel('A').point([round(i * alpha / 255) for i in range(256)]))
                    overlay.alpha_composite(layer, (left, top + offset))
                    target = scratch / f'hook-{index:02d}-animated-{len(variants):02d}.png'
                    overlay.save(target, compress_level=1)
                    variants[key] = target.resolve()
                path = variants[key]
            start = hook['in'] + frame
            if cues and cues[-1]['path'] == path and cues[-1]['out'] == start:
                cues[-1]['out'] += 1
            else:
                cues.append({'in': start, 'out': start + 1, 'path': path})
    return cues


def apply_hook_animation(pp, clip, cue, ticks):
    keys = animation_keys(cue)
    if not keys:
        return
    _, chain = pp.component_chain(clip)
    for name in ('DefaultMotion', 'DefaultMotionComponentID', 'DefaultOpacity', 'DefaultOpacityComponentID'):
        flag = chain.find(name)
        if flag is not None:
            pp.remove_child(chain, flag)

    linear = pp.KeyframeInterpolation.LINEAR

    def opacity(_, params):
        params['1'].set_keyframes([(pp.Time(frame * ticks), alpha, linear) for frame, _, alpha in keys])

    def move(_, params):
        params['2'].value = 100
        _position_keyframes(pp, params['1'], [
            (pp.Time(frame * ticks), [0.5, 0.5 + offset / HEIGHT], linear)
            for frame, offset, _ in keys])

    pp.copy_effect(clip, '05_features.prproj', OPACITY, update=opacity)
    pp.copy_effect(clip, '05_features.prproj', pp.MOTION, update=move)


def verify_hook_animation(pp, clip, cue, ticks):
    keys = animation_keys(cue)
    if not keys:
        return
    opacity = clip.components.get(OPACITY)
    movement = clip.components.get(pp.MOTION)
    pp.require(opacity is not None and movement is not None, 'Animated hook lacks editable effects.')
    pp.require(isclose(movement.properties[1].value, 100), 'Premiere hook scale differs from its final frame.')
    for param in (movement.properties[0], opacity.properties[0]):
        pp.require([time.ticks for time in param.keys] == [frame * ticks for frame, _, _ in keys],
                   'Premiere hook keyframe timing differs from its animation.')
    for frame, offset, alpha in keys:
        time = pp.Time(frame * ticks)
        x, y = movement.properties[0].get_value_at_key(time)
        pp.require(isclose(x, .5) and isclose(y, .5 + offset / HEIGHT, abs_tol=1e-6) and
                   isclose(opacity.properties[0].get_value_at_key(time), alpha, abs_tol=1e-5),
                   'Premiere hook keyframe values differ from its animation.')
