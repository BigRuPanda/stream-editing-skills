"""Prepare covered picture regions shared by the final video and Premiere."""

from PIL import Image, ImageChops, ImageStat

from graphic_assets import executable_identity
from shorts import FPS, HEIGHT, WIDTH, frame_at


def normalize_privacy(raw, frames):
    if not isinstance(raw, list):
        raise ValueError('Privacy masks must be a list.')
    masks = []
    for spec in raw:
        if not isinstance(spec, dict) or not {'in', 'out', 'rect'} <= spec.keys() or spec.keys() - {
                'in', 'out', 'rect', 'mode'}:
            raise ValueError('A privacy mask needs in, out, rect and optional mode.')
        start, end = frame_at(spec['in']), frame_at(spec['out'])
        if not 0 <= start < end <= frames:
            raise ValueError('Privacy mask time must be inside the edited short.')
        rect = spec['rect']
        if not isinstance(rect, list) or len(rect) != 4 or any(type(value) is not int for value in rect):
            raise ValueError('A privacy rectangle needs four output-pixel integers.')
        x, y, w, h = rect
        if min(x, y) < 0 or min(w, h) <= 0 or x + w > WIDTH or y + h > HEIGHT:
            raise ValueError('A privacy rectangle must fit inside the vertical frame.')
        mode = spec.get('mode', 'blur')
        if mode not in ('blur', 'black'):
            raise ValueError('Privacy mode must be blur or black.')
        left, top = x - x % 2, y - y % 2
        right, bottom = x + w + (x + w) % 2, y + h + (y + h) % 2
        masks.append({'in': start, 'out': end, 'rect': [left, top, right - left, bottom - top], 'mode': mode})

    lanes = []
    masks.sort(key=lambda cue: (cue['mode'] == 'black', cue['in']))
    black_start = 0
    for cue in masks:
        # A blur may never paint over an opaque cover in a shared area.
        if cue['mode'] == 'blur':
            minimum = 0
        else:
            minimum = black_start
        lane = next((i for i in range(minimum, len(lanes)) if lanes[i] <= cue['in']), len(lanes))
        if lane == len(lanes):
            lanes.append(cue['out'])
        else:
            lanes[lane] = cue['out']
        cue['lane'] = lane
        if cue['mode'] == 'blur':
            black_start = len(lanes)
    return sorted(masks, key=lambda cue: (cue['lane'], cue['in']))


def make_privacy_media(runtime, folder, masks, picture, *, layers=None):
    encoder = None
    for index, cue in enumerate(masks, 1):
        x, y, width, height = cue['rect']
        if cue['mode'] == 'black':
            cue['path'] = f'media/cover-{index:02d}.png'

            def draw(target):
                Image.new('RGB', (width, height)).save(target)

            if layers is None:
                draw(folder / cue['path'])
            else:
                layers.save(cue['path'], 'black', cue['rect'], draw)
            continue
        cue['path'] = f'media/blur-{index:02d}.mp4'
        radius = max(10, round(min(width, height) * .28))

        def blur(target):
            runtime.tools.encode('-i', picture, '-an', '-filter_threads', 2, '-vf',
                                 f'trim=start_frame={cue["in"]}:end_frame={cue["out"]},setpts=PTS-STARTPTS,'
                                 f'crop={width}:{height}:{x}:{y}:exact=1,gblur=sigma={radius}:steps=3',
                                 '-c:v', 'libx264', '-threads:v', 2, '-preset', 'veryfast', '-crf', '12',
                                 '-r', FPS, '-pix_fmt', 'yuv420p', target)

        if layers is None:
            blur(folder / cue['path'])
        else:
            if encoder is None:
                encoder = executable_identity(runtime.tools.ffmpeg)
            layers.save(cue['path'], ('blur', cue['in'], cue['out'], radius, FPS, encoder), cue['rect'], blur,
                        files=(picture,))


def privacy_lanes(manifest):
    return 1 + max((cue['lane'] for cue in manifest.get('privacy', [])), default=-1)


def mask_clip(cue):
    return {'at': cue['in'], 'in': 0, 'out': cue['out'] - cue['in']}


def active_privacy(manifest, frame):
    return [cue for cue in manifest.get('privacy', []) if cue['in'] <= frame < cue['out']]


def cover_graph(masks):
    last, graph = 'base', [f'[0:v]settb=1/{FPS},setpts=N[base]']
    for index, cue in enumerate(masks, 1):
        x, y, _, _ = cue['rect']
        graph.append(f'[{index}:v]settb=1/{FPS},setpts=N+{cue["in"]}[patch{index}]')
        target = 'output' if index == len(masks) else f'covered{index}'
        graph.append(f"[{last}][patch{index}]overlay={x}:{y}:eof_action=repeat:"
                     f"enable='gte(n,{cue['in']})*lt(n,{cue['out']})'[{target}]")
        last = target
    return ';'.join(graph)


def privacy_frames(manifest):
    frames = {frame for cue in manifest.get('privacy', [])
              for frame in (cue['in'], (cue['in'] + cue['out']) // 2, cue['out'] - 1)}
    return sorted(frames)


def verify_privacy_picture(manifest, folder, movie, read_at, *, only_frame=None):
    for frame in privacy_frames(manifest) if only_frame is None else [only_frame]:
        intended = Image.new('RGB', (WIDTH, HEIGHT))
        cues = active_privacy(manifest, frame)
        for cue in cues:
            x, y, w, h = cue['rect']
            if cue['mode'] == 'black':
                with Image.open(folder / cue['path']) as file:
                    patch = file.convert('RGB')
                if patch.getextrema() != ((0, 0), (0, 0), (0, 0)):
                    raise ValueError('The opaque cover is not black.')
            else:
                patch = read_at(folder / cue['path'], frame - cue['in']).convert('RGB')
            if patch.size != (w, h):
                raise ValueError('Privacy patch differs from the planned rectangle.')
            intended.paste(patch, (x, y))
        actual = read_at(movie, frame).convert('RGB')
        difference = ImageChops.difference(intended, actual)
        for cue in cues:
            x, y, w, h = cue['rect']
            if max(ImageStat.Stat(difference.crop((x, y, x + w, y + h))).mean) > 18:
                raise ValueError(f'Exported privacy mask differs from its media at frame {frame}.')
