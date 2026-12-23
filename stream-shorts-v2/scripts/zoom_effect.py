"""Source-timed panel zooms for FFmpeg and Premiere's editable Motion."""

from math import isclose


def normalize_zooms(recipe, cuts, frame_at):
    raw = recipe.get('zooms', [])
    if not isinstance(raw, list):
        raise ValueError('Provide zooms as a list of source-timed intervals.')
    edits = []
    for item in raw:
        if not isinstance(item, dict) or not {'in', 'out', 'layer'} <= item.keys():
            raise ValueError('Each zoom needs in, out and layer.')
        layer = item['layer']
        if layer != 'game':
            raise ValueError('New shorts allow zooms only on the game layer.')
        start, end = frame_at(item['in']), frame_at(item['out'])
        if end - start < 3:
            raise ValueError('A zoom needs three frames to enter and return to its original scale.')
        cut = next((cut for cut in cuts if cut['in'] <= start < end <= cut['out']), None)
        if cut is None:
            raise ValueError('A zoom must fit within one retained cut.')
        if 'hold' in cut and end > cut['hold'] + 1:
            raise ValueError('A zoom cannot continue past a held frame.')
        if cut[layer] is None:
            raise ValueError(f'The {layer} panel is absent in the zoom cut.')
        scale = item.get('scale', 1.2)
        if type(scale) not in (int, float) or not 1 < scale < float('inf'):
            raise ValueError('Zoom scale must be a finite number greater than one.')
        (_, _, w, h), (_, _, dw, dh) = cut[layer]
        upper_scale = 100 / max(dw / w, dh / h)  # Premiere Motion's 10,000% scale bound.
        if scale > upper_scale:
            raise ValueError('Zoom scale exceeds the editable range for its panel.')
        focus = item.get('focus', [0.5, 0.5])
        if not isinstance(focus, list) or len(focus) != 2 or any(
                type(value) not in (int, float) or not 0 <= value <= 1 for value in focus):
            raise ValueError('Zoom focus must be [x, y] in the range from 0 to 1.')
        edits.append((cut, {'in': start, 'out': end, 'layer': layer, 'scale': scale, 'focus': list(focus)}))
    edits.sort(key=lambda edit: edit[1]['in'])
    if any(left['out'] > right['in'] for (_, left), (_, right) in zip(edits, edits[1:])):
        raise ValueError('Zoom intervals cannot overlap.')
    for cut, zoom in edits:
        cut.setdefault('zooms', []).append(zoom)


def _envelope(zoom):
    start, stop = zoom['in'], zoom['out'] - 1
    ramp = max(1, (zoom['out'] - start) // 4)
    return start, start + ramp, stop - ramp, stop


def _layer_zooms(cut, layer):
    if any(zoom.get('layer') != 'game' for zoom in cut.get('zooms', [])):
        raise ValueError('Shorts only support game zooms')
    return [zoom for zoom in cut.get('zooms', []) if zoom['layer'] == layer]


def zoom_filter(geometry, cut, layer):
    """Append a fixed-size transform after the layer has been cropped and scaled."""
    filters = []
    for zoom in _layer_zooms(cut, layer):
        start, peak, release, stop = (frame - cut['in'] for frame in _envelope(zoom))
        # FFmpeg's perspective input frame counter is one-based. The filter's
        # standard timeline expression uses the zero-based frame number n.
        frame = '(in-1)'
        power = f'max(0,min(1,min(({frame}-{start})/{peak-start},({stop}-{frame})/{stop-release})))'
        fx, fy = zoom['focus']
        _, (_, _, width, height) = geometry
        dx = width * (zoom['scale'] - 1)
        dy = height * (zoom['scale'] - 1)
        x0, x1 = f'{-fx * dx:.15g}*{power}', f'W+{(1 - fx) * dx:.15g}*{power}'
        y0, y1 = f'{-fy * dy:.15g}*{power}', f'H+{(1 - fy) * dy:.15g}*{power}'
        filters.append(f",perspective=x0='{x0}':y0='{y0}':x1='{x1}':y1='{y0}':"
                       f"x2='{x0}':y2='{y1}':x3='{x1}':y3='{y1}':"
                       f"sense=destination:interpolation=cubic:eval=frame:enable='between(n,{start},{stop})'")
    return ''.join(filters)


def _zoom_motion_keys(geometry, cut, layer, source, motion, base):
    keys = {}
    (x, y, w, h), panel = geometry
    for zoom in _layer_zooms(cut, layer):
        start, peak, release, stop = _envelope(zoom)
        frames = sorted(set(range(start, peak + 1)) | set(range(release, stop + 1)))
        fx, fy = zoom['focus']
        for frame in frames:
            strength = min(1, (frame - start) / (peak - start), (stop - frame) / (stop - release))
            scale = 1 + strength * (zoom['scale'] - 1)
            cw, ch = w / scale, h / scale
            roi = [x + (w - cw) * fx, y + (h - ch) * fy, cw, ch]
            values = motion([roi, panel], source)
            # Position and Scale interpolate linearly. Crop percentages are
            # reciprocal in scale, so store each ramp frame to fix the edges.
            for key, value in values.items():
                if key in ('8', '9', '10', '11') or (
                        frame in (start, peak, release, stop) and key in ('1', '2', '3')):
                    keys.setdefault(key, {})[frame] = value
    return {key: values for key, values in keys.items() if any(value != base[key] for value in values.values())}


def _position_keyframes(pp, param, keys):
    # Native point keys carry the same 14 fields as the template's point.
    # Linear temporal and spatial interpolation uses zeroed tangent fields.
    element = param._element
    fields = element.findtext('StartKeyframe').split(',')
    param._create_time_varying_flag()
    rows = [','.join([str(time.ticks), param._encode_static_value(point), *fields[2:]])
            for time, point, _ in keys]
    pp.append_leaf(element, 'Keyframes', ';'.join(rows) + ';')


def apply_zoom_motion(pp, clip, spec, geometry, cut, layer, source, ticks, motion):
    base = motion(geometry, source)
    keys = _zoom_motion_keys(geometry, cut, layer, source, motion, base)
    if not keys:
        pp.set_motion(clip, base)
        return

    _, chain = pp.component_chain(clip)
    for name in ('DefaultMotion', 'DefaultMotionComponentID'):
        pp.remove_child(chain, chain.find(name))

    def update(_, params):
        for key, value in base.items():
            params[key].value = value
        for key, frames in keys.items():
            native = [(pp.Time((spec['in'] + frame - cut['in']) * ticks), value, pp.KeyframeInterpolation.LINEAR)
                      for frame, value in frames.items()]
            if key == '1':
                _position_keyframes(pp, params[key], native)
            else:
                params[key].set_keyframes(native)

    pp.copy_effect(clip, '05_features.prproj', pp.MOTION, update=update)


def verify_zoom_motion(pp, clip, spec, geometry, cut, layer, source, ticks, motion):
    base = motion(geometry, source)
    pp.verify_motion(clip, base)
    keys = _zoom_motion_keys(geometry, cut, layer, source, motion, base)
    if not keys:
        return
    component = clip.components.get(pp.MOTION)
    for key in base:
        param = component.properties[int(key) - 1]
        wanted = keys.get(key, {})
        expected_ticks = [(spec['in'] + frame - cut['in']) * ticks for frame in wanted]
        pp.require([time.ticks for time in param.keys] == expected_ticks,
                   f'Premiere zoom parameter {key} timing differs on {clip.name}.')
        for time, value in zip(param.keys, wanted.values(), strict=True):
            actual = param.get_value_at_key(time)
            if isinstance(value, list):
                match = all(isclose(a, b, rel_tol=1e-6, abs_tol=1e-6) for a, b in zip(actual, value, strict=True))
            else:
                match = isclose(actual, value, rel_tol=1e-6, abs_tol=1e-6)
            pp.require(match and param.get_interpolation_at_key(time) == pp.KeyframeInterpolation.LINEAR,
                       f'Premiere zoom parameter {key} value differs on {clip.name}.')
