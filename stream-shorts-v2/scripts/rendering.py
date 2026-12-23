"""Render the portable package from the normalized timeline."""

from array import array
from fractions import Fraction
import gzip
import hashlib
import html
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import wave
from xml.etree import ElementTree as ET

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFont, ImageStat

import caption_motion
from graphic_assets import Artwork, executable_identity, renderer_versions
from decode_receipt import verify_full_decode
from media_identity import file_identity
from runtime import RATE, read_json, write_json
from stream_core.package import check_schema, receipt_path, require_package, seal, shared_files
from music import LOUDNESS_TOLERANCE, TARGET_LUFS, audio_levels, headroom_gain, mix_audio, prepare_music
from sound_effects import mix_effects, prepare_sfx
from zoom_effect import apply_zoom_motion, verify_zoom_motion, zoom_filter
from hook_effect import apply_hook_animation, hook_preview_cues, verify_hook_animation
from marker_layers import apply_marker_position, marker_lanes, marker_preview_cues, prepare_marker_media, verify_marker_position
from privacy import active_privacy, cover_graph, make_privacy_media, mask_clip, privacy_lanes, verify_privacy_picture
from publication import check_publication
from shorts import BG, CHANNEL_HEIGHT, FPS, HEIGHT, SAMPLES_PER_FRAME, WIDTH, seconds, spoken_captions


HEADLINE_FONT = 'C:/Windows/Fonts/bahnschrift.ttf'
FONT = 'C:/Windows/Fonts/seguisb.ttf'
CHANNEL_FONT = 'C:/Windows/Fonts/segoeuib.ttf'
TWITCH_LOGO = Path(__file__).resolve().parents[1] / 'assets' / 'channel-badge.png'
CHANNEL_LOGO_SIZE = (46, 54)
CHANNEL_LOGO_GAP = 17
CHANNEL_RULE_WIDTH = round(WIDTH * .14)
CHANNEL_RULE_GAP = 30
CHANNEL_GAME_GAP = 24


def read_frame(runtime, source, time, *, index=0, filters=None):
    command = [runtime.tools.ffmpeg, '-v', 'error', '-ss', str(time), '-i', str(source), '-map', f'0:{index}']
    if filters:
        command += ['-vf', filters]
    raw = subprocess.check_output(command + ['-frames:v', '1', '-c:v', 'png', '-f', 'image2pipe', 'pipe:1'])
    with Image.open(io.BytesIO(raw)) as frame:
        return frame.convert('RGB')


def contact_sheet(runtime, source, index, times, target, *, window=None):
    from stream_core.frames import FrameRequest
    from stream_core.sheets import make_sheet
    items=[]
    for i,t in enumerate(times):
        span=window or (max(0,t-.5),t+.5)
        last=window and abs(t+1/FPS-window[1])<1e-6
        items.append(FrameRequest(f"{target.stem}-{i}",t,span,"last" if last else "at"))
    return make_sheet(runtime.config_path,source,index,items,target)


def encoder(runtime, requested):
    if requested != 'auto':
        return requested
    check = subprocess.run([runtime.tools.ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-f', 'lavfi',
                            '-i', 'color=size=160x160:rate=60', '-frames:v', '1', '-c:v', 'h264_nvenc', '-f', 'null', '-'],
                           capture_output=True)
    return 'nvenc' if check.returncode == 0 else 'cpu'


def encode_options(mode, intermediate=False):
    if mode == 'nvenc':
        options = ['-c:v', 'h264_nvenc', '-preset', 'p4' if intermediate else 'p5', '-tune', 'hq',
                   '-rc', 'vbr', '-cq', '16' if intermediate else '18', '-b:v', '0']
    else:
        options = ['-c:v', 'libx264', '-threads', '4', '-preset', 'veryfast', '-crf', '16' if intermediate else '18']
    return options + ['-g', '120', '-pix_fmt', 'yuv420p', '-movflags', '+faststart']


def write_wave(path, data):
    with wave.open(str(path), 'wb') as handle:
        handle.setparams((2, 2, RATE, 0, 'NONE', 'not compressed'))
        handle.writeframes(data)


def prepare_groups(runtime, source, manifest, folder, mode, *, video=True, audio=True):
    for region in manifest['groups']:
        length = region['media_out'] - region['media_in']
        if video:
            from stream_core.video_window import video_window
            info = manifest['source']
            path = folder / region['video']
            seek, filters = video_window(region['media_in'], FPS)
            filters.extend([f'scale={info["width"]}:{info["height"]}:flags=bicubic', 'setsar=1',
                            f'tpad=stop_mode=clone:stop={length}'])
            runtime.tools.encode('-threads', 4, *seek, '-i', source,
                                 '-map', f'0:{info["video_index"]}', '-an',
                                 '-vf', ','.join(filters), '-frames:v', length,
                                 *encode_options(mode, intermediate=True), path)
            stream = runtime.tools.probe(path)['streams'][0]
            if int(stream['nb_frames']) != length or stream['avg_frame_rate'] != '60/1':
                raise ValueError(f'{path.name}: the prepared segment is missing frames.')
    if audio:
        from stream_core.audio import sample_at
        from stream_core.pcm import write_pcm_waves
        groups = manifest['groups']
        ranges = [(sample_at(g['media_in'], FPS), sample_at(g['media_out'], FPS)) for g in groups]
        write_pcm_waves(runtime.tools, source, manifest['source']['audio_track'], ranges,
                        [folder / g['audio'] for g in groups])


def full_audio_spans(manifest):
    for region in manifest['groups']:
        offset = region['media_in']
        yield {'path': region['audio'], 'in': (region['in'] - offset) * SAMPLES_PER_FRAME,
               'out': (region['out'] - offset) * SAMPLES_PER_FRAME, 'at': region['at'] * SAMPLES_PER_FRAME}


def source_pcm(runtime, folder, manifest, spans):
    """Rebuild the dry edit without relying on temporary group files, even after relocation."""
    from stream_core.pcm import pcm_ranges

    video, wav = project_source(manifest)
    source, track = ((audio_asset(folder, manifest, wav.as_posix()), 0) if wav
                     else (video, manifest['source']['audio_track']))
    offsets = {g['audio']: g['media_in'] * SAMPLES_PER_FRAME for g in manifest['groups']}
    ranges = [(offsets[s['path']] + s['in'], offsets[s['path']] + s['out']) for s in spans]
    from stream_core.gain import compile_gain,filters
    absolute=[dict(s,**{'in':a,'out':b}) for s,(a,b) in zip(spans,ranges)]
    levels=[filters(s) for s in compile_gain(manifest,absolute,FPS)['tracks']]
    for i, samples in pcm_ranges(runtime.tools, source, track, ranges,levels=levels):
        yield spans[i], samples


def group_pcm(folder, spans):
    for span in spans:
        with wave.open(str(folder / span['path']), 'rb') as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (2, 2, RATE):
                raise ValueError(f'Unexpected PCM format: {span["path"]}')
            source.setpos(span['in'])
            yield span, source.readframes(span['out'] - span['in'])


def montage_audio(folder, frames, spans, destination, *, runtime=None, manifest=None):
    # Older grouped versions were mixed from their packaged WAVs.
    master = manifest and manifest.get('project_source')
    blocks = (source_pcm(runtime, folder, manifest, list(spans))
              if master and ('native_fps' in master or direct_eligible(manifest))
              else group_pcm(folder, spans))
    data = bytearray(frames * SAMPLES_PER_FRAME * 4)
    for span, samples in blocks:
        length = span['out'] - span['in']
        start, end = span['at'] * 4, (span['at'] + length) * 4
        if len(samples) != length * 4 or not 0 <= start < end <= len(data):
            raise ValueError(f'Audio span outside the prepared media: {span}')
        data[start:end] = samples
    write_wave(destination, data)


def master_audio(runtime, folder, scratch, manifest, *, prepare=False):
    dry = scratch / 'source-montage.wav'
    montage_audio(folder, manifest['frames'], manifest['audio'], dry, runtime=runtime, manifest=manifest)
    music = manifest.get('music')
    base = dry
    if music:
        stem = audio_asset(folder, manifest, music['path'])
        if prepare:
            music['source_gain_db'] = 0
            music['mix_db'] = headroom_gain(runtime.tools, dry, stem, music['true_peak_db'], scratch,
                                            gain_db=manifest.get('mix_gain_db',0))
        base = scratch / 'source-with-music.wav'
        mix_audio(runtime.tools, dry, stem, music.get('mix_db',manifest.get('mix_gain_db',0)), base)
    effects = manifest.get('sfx', [])
    if not effects:
        return base
    for cue in effects:
        audio_asset(folder, manifest, cue['path'])
    if prepare:
        provisional = scratch / 'effect-mix-peak.wav'
        from stream_core.gain import mix_adjustments
        def measure(path,cues):
            if not cues:
                return audio_levels(runtime.tools,path)[1]
            mix_effects(runtime.tools,path,cues,folder,provisional,codec='pcm_f32le',gain_db=manifest.get('mix_gain_db',0))
            return audio_levels(runtime.tools,provisional)[1]
        effects=manifest['sfx']=mix_adjustments(base,effects,target_db=-1.1,measure=measure)['additions']
    master = scratch / 'master.wav'
    mix_effects(runtime.tools, base, effects, folder, master, gain_db=manifest.get('mix_gain_db', 0.0))
    return master


def caption_image(text, game_top, output, *, active=None, progress=None):
    image = Image.new('RGBA', (WIDTH, HEIGHT))
    draw = ImageDraw.Draw(image)
    for size in (57, 48):
        font = ImageFont.truetype(FONT, size)
        lines = []
        for paragraph in text.splitlines():
            lines.append('')
            for word in paragraph.split():
                trial = f'{lines[-1]} {word}'.strip()
                if lines[-1] and font.getlength(trial) > 810:
                    lines.append(word)
                else:
                    lines[-1] = trial
        if len(lines) <= 2 and all(font.getlength(line) <= 850 for line in lines):
            break
    else:
        raise ValueError(f'Subtitle needs a shorter phrase: {text}')
    y = game_top + 939 - 62 * len(lines)
    index = 0
    for i, line in enumerate(lines):
        left = 530 - font.getlength(line) / 2
        prefix = ''
        for word in line.split():
            x, baseline = left + font.getlength(prefix), y + 61 * i
            if index == active and progress is not None:
                caption_motion.draw_spring_word(image, font, word, x, baseline, progress)
            else:
                draw.text((x, baseline), word, font=font,
                          fill=caption_motion.GOLD if index == active else 'white',
                          stroke_width=5, stroke_fill=caption_motion.OUTLINE, anchor='lm')
            prefix += word + ' '
            index += 1
    if output is None:
        return image
    image.save(output)


def hook_image(cue, output):
    image = Image.new('RGBA', (WIDTH, HEIGHT))
    draw = ImageDraw.Draw(image)
    text = cue['text']
    if cue.get('style') == 'outline':
        headline = cue.get('typeface') == 'headline'
        if headline:
            text = text.upper()
        for size in range(98 if headline else 77, 29, -1):
            font = ImageFont.truetype(HEADLINE_FONT if headline else CHANNEL_FONT, size)
            if headline:
                font.set_variation_by_axes([700, 75])
            if font.getlength(text) <= 874:
                break
        else:
            raise ValueError(f'The hook needs a shorter line: {text}')
        ink = Image.new('RGBA', (960, 160))
        ink_draw = ImageDraw.Draw(ink)
        ink_draw.text((24, 80), text, font=font, anchor='lm', fill='#fbfcff',
                      stroke_width=7, stroke_fill='#101217')
        if cue.get('accent_last_word'):
            prefix, _, word = text.rpartition(' ')
            offset = font.getlength(prefix + ' ') if prefix else 0
            ink_draw.text((24 + offset, 80), word, font=font, anchor='lm', fill='#ffd84d')
        mark = ink.crop(ink.getchannel('A').getbbox())
        y = cue['top'] + {'top': 179 if headline else 154, 'middle': 512, 'bottom': 725}[cue['position']]
        image.alpha_composite(mark, ((WIDTH - mark.width) // 2, y - mark.height // 2))
        image.save(output)
        return
    for size in range(57, 27, -1):
        font = ImageFont.truetype(FONT, size)
        width = round(font.getlength(text))
        if width <= 808:
            break
    else:
        raise ValueError(f'The hook needs a shorter line: {text}')
    y = cue['top'] + {'top': 53, 'middle': 512, 'bottom': 725}[cue['position']]
    x = WIDTH // 2
    draw.rounded_rectangle((x - width / 2 - 20, y - 41, x + width / 2 + 20, y + 43),
                           radius=18, fill=(16, 18, 23, 228))
    draw.text((x, y), text, font=font, fill='white', anchor='mm')
    image.save(output)


def caption_layer(manifest):
    return manifest.get('caption_graphics', manifest['captions'])


def caption_visuals(manifest):
    """Expand animated artwork into the same frame ranges for both exports."""
    visuals = []
    for cue in caption_layer(manifest):
        first = cue['in']
        for path in cue.get('spring', ()):
            visuals.append({**cue, 'in': first, 'out': first + 1, 'path': path})
            first += 1
        visuals.append({**cue, 'in': first})
    return visuals


def channel_font(name):
    max_width = WIDTH - 2 * (24 + CHANNEL_RULE_WIDTH + CHANNEL_RULE_GAP) - CHANNEL_LOGO_SIZE[0] - CHANNEL_LOGO_GAP
    for size in range(60, 31, -1):
        font = ImageFont.truetype(CHANNEL_FONT, size)
        if font.getlength(name) <= max_width:
            return font
    raise ValueError('Название Twitch-канала слишком длинное для одной строки. Укажи короткое отображаемое имя.')


def channel_tops(manifest, cut):
    game_top = cut['game'][1][1]
    if manifest.get('layout') == 'centered':
        return (game_top - CHANNEL_GAME_GAP - CHANNEL_HEIGHT, game_top + WIDTH + CHANNEL_GAME_GAP)
    return (game_top - CHANNEL_HEIGHT,)


def channel_cues(manifest):
    if 'channel' not in manifest:
        return []
    cues = []
    for cut in manifest['cuts']:
        tops = channel_tops(manifest, cut)
        end = cut['at'] + cut['out'] - cut['in']
        if cues and cues[-1]['tops'] == tops:
            cues[-1]['out'] = end
        else:
            cues.append({'in': cut['at'], 'out': end, 'tops': tops, 'path': f'media/twitch-{tops[0]}.png'})
    return cues


def channel_image(name, tops, output):
    font = channel_font(name)
    with Image.open(TWITCH_LOGO) as asset:
        logo = asset.convert('RGBA')
    logo = logo.crop(logo.getbbox())
    logo.thumbnail(CHANNEL_LOGO_SIZE, Image.Resampling.LANCZOS)
    label_width = round(logo.width + CHANNEL_LOGO_GAP + font.getlength(name))
    left = (WIDTH - label_width) // 2
    image = Image.new('RGBA', (WIDTH, HEIGHT))
    draw = ImageDraw.Draw(image)
    for top in tops:
        middle = top + CHANNEL_HEIGHT // 2
        draw.rectangle((0, top, WIDTH - 1, top + CHANNEL_HEIGHT - 1), fill=BG)
        for x in (left - CHANNEL_RULE_GAP - CHANNEL_RULE_WIDTH, left + label_width + CHANNEL_RULE_GAP):
            draw.rectangle((x, middle - 4, x + CHANNEL_RULE_WIDTH - 1, middle + 3), fill='#7a54b8')
        image.alpha_composite(logo, (left, middle - logo.height // 2))
        draw.text((left + logo.width + CHANNEL_LOGO_GAP, middle), name, font=font, fill='white', anchor='lm')
    image.save(output)


FULL_FRAME = [0, 0, WIDTH, HEIGHT]


def prepare_graphics(runtime, manifest, folder, *, previous=None, compact=None, scratch=None):
    layers = Artwork(manifest, folder, previous)
    if compact is None:
        compact = bool(layers.run_id)
    layers.save('media/background.png', ('background', BG), FULL_FRAME,
                lambda target: Image.new('RGB', (WIDTH, HEIGHT), BG).save(target))
    prepare_marker_media(manifest, folder, layers=layers)
    for path, tops in {cue['path']: cue['tops'] for cue in channel_cues(manifest)}.items():
        layers.save(path, ('channel', manifest['channel'], tops, CHANNEL_HEIGHT, BG), FULL_FRAME,
                    lambda target: channel_image(manifest['channel'], tops, target), files=(CHANNEL_FONT, TWITCH_LOGO))
    reusable = {}

    def caption_asset(cue, progress=None):
        key = cue['text'], cue['top'], cue.get('active'), progress
        if key not in reusable:
            path = f'media/caption-{len(reusable) + 1:02d}.png'
            layers.save(path, ('caption', key, caption_motion.GOLD, caption_motion.OUTLINE), FULL_FRAME,
                        lambda target: caption_image(key[0], key[1], target, active=key[2], progress=progress),
                        files=(FONT,), compact=compact)
            reusable[key] = path
        return reusable[key]

    for cue in caption_layer(manifest):
        cue.pop('spring', None)
        cue['path'] = caption_asset(cue)
        duration = min(cue['out'] - cue['in'], caption_motion.SPRING_FRAMES)
        if cue.get('active') is not None and duration >= 3:
            cue['spring'] = [cue['path'], *(caption_asset(cue, frame / duration) for frame in range(1, duration - 1))]
    for index, cue in enumerate(manifest.get('hooks', []), 1):
        cue['path'] = f'media/hook-{index:02d}.png'
        style = {k: cue.get(k) for k in ('text', 'style', 'typeface', 'accent_last_word', 'top', 'position')}
        font = FONT
        if style['style'] == 'outline':
            font = HEADLINE_FONT if style['typeface'] == 'headline' else CHANNEL_FONT
        layers.save(cue['path'], ('hook', style), FULL_FRAME, lambda target: hook_image(cue, target), files=(font,))
    for index, cut in enumerate(manifest['cuts'], 1):
        if 'hold' not in cut:
            continue
        group = manifest['groups'][cut['group']]
        frame = read_frame(runtime, (scratch or folder) / group['video'], seconds(cut['hold'] - group['media_in']))
        composed = Image.new('RGB', (WIDTH, HEIGHT), BG)
        for geometry in (cut['game'], cut['webcam']):
            if geometry is None:
                continue
            (x, y, w, h), (left, top, dw, dh) = geometry
            layer = frame.crop((x, y, x + w, y + h)).resize((dw, dh), Image.Resampling.LANCZOS)
            composed.paste(layer, (left, top))
        cut['hold_path'] = f'media/held-{index:02d}.png'
        composed.save(folder / cut['hold_path'])
        layers.bounds[cut['hold_path']] = FULL_FRAME.copy()
    return layers


def caption_motion_values(manifest, path):
    bounds = manifest.get('graphic_bounds', {}).get(path, FULL_FRAME)
    if bounds != FULL_FRAME:
        return privacy_motion({'rect': bounds})


def graphics_manifest(name, cues, frames, folder, scratch, graphic_bounds=None):
    # The concat demuxer requires a constant raster. Restore each tile once,
    # before FFmpeg performs chroma subsampling and compositing.
    placed = {}
    bounds = graphic_bounds or {}
    blank = scratch / 'transparent.png'
    if not blank.exists():
        Image.new('RGBA', (WIDTH, HEIGHT)).save(blank)
    lengths = []
    previous = 0
    for cue in cues:
        if previous < cue['in']:
            lengths.append((blank, cue['in'] - previous))
        path = cue['path']
        source = folder / path
        if bounds.get(path, FULL_FRAME) != FULL_FRAME:
            if path not in placed:
                x, y, w, h = bounds[path]
                canvas = Image.new('RGBA', (WIDTH, HEIGHT))
                with Image.open(source) as tile:
                    if tile.size != (w, h):
                        raise ValueError(f'Caption dimensions differ from timeline: {path}')
                    canvas.paste(tile, (x, y))
                placed[path] = scratch / f'{name}-placed-{len(placed)}.png'
                canvas.save(placed[path], compress_level=1)
            source = placed[path]
        lengths.append((source, cue['out'] - cue['in']))
        previous = cue['out']
    if previous < frames:
        lengths.append((blank, frames - previous))
    lines = ['ffconcat version 1.0']

    def entry(path):
        escaped = path.as_posix().replace("'", "'\\''")
        return [f"file '{escaped}'", 'option framerate 60']

    for path, length in lengths:
        lines += [*entry(path), f'duration {seconds(length)}']
    lines += entry(lengths[-1][0])
    concat = scratch / f'{name}.ffconcat'
    concat.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return concat


def crop_filter(geometry):
    (x, y, w, h), (_, _, dw, dh) = geometry
    return f'format=yuv444p,crop={w}:{h}:{x}:{y}:exact=1,scale={dw}:{dh}:flags=lanczos,setsar=1'


def inset_visibility(cut, inset):
    start, end = inset['in'] - cut['in'], inset['out'] - cut['in']
    return f'gte(n,{start})*lt(n,{end})'


def direct_clock(manifest, run):
    """Only proven, aligned 60 Hz originals can be cut by frame rank for the MP4."""
    if (not run or os.getenv('STREAM_V2_PROBE_DIRECT') == '0'
            or os.getenv('STREAM_V2_PROBE_FULL_SOURCE') == '0'):
        return None
    details = manifest['source']
    ref = manifest.get('project_source')
    if (not ref or run.get('format') != 'shorts' or run.get('mode') != 'edit'
            or run.get('editing_route') != 'original' or run.get('fps') != str(FPS)
            or run.get('rate') != str(FPS) or details.get('native_fps') != str(FPS)
            or manifest.get('fps') != FPS or run.get('analysis_pts_kind') != 'cfr'
            or run.get('analysis_trial_import') is not False or not run.get('analysis_pts_digest')
            or not run.get('analysis_video_base') or not run.get('editing_id')
            or details.get('rotation') or details.get('sar') != '1'
            or any(details.get('raw_' + k) != details[k] for k in ('width', 'height'))
            or any(run.get(k) != details['path'] for k in ('source', 'analysis_source', 'editing_source'))
            or ref['video'] != details['path'] or ref['identity'] != run.get('editing_id')
            or run.get('source_id') != ref['identity'] or run.get('analysis_track') != details['audio_track']
            or ref['track'] != details['audio_track'] or ref['frames'] != details['frames']
            or run.get('source_frames') != ref['frames'] or run.get('packet_count') != ref['frames']
            or run.get('analysis_video_index') != details['video_index']
            or run.get('video_base') != run['analysis_video_base']
            or run.get('pts_digest') != run['analysis_pts_digest']
            or any(run.get(f'analysis_{kind}_origin') != '0' for kind in ('container', 'video', 'audio'))):
        return None
    return {k: run[k] for k in ('fps', 'source_frames', 'pts_digest', 'analysis_pts_kind', 'analysis_video_base',
                                'analysis_container_origin', 'analysis_video_origin', 'analysis_audio_origin')}


def direct_eligible(manifest: dict) -> bool:
    ref = manifest.get('project_source')
    clock = manifest.get('direct_clock')
    return bool(clock and ref and not ref.get('clock') and ref.get('audio') is None
                and clock.get('analysis_pts_kind') == 'cfr' and clock.get('pts_digest')
                and all(clock.get(f'analysis_{kind}_origin') == '0' for kind in ('container', 'video', 'audio'))
                and ref.get('sample_rate') == RATE and ref.get('channels') == 2
                and clock.get('source_frames') == ref.get('frames') and clock.get('fps') == str(FPS)
                and manifest.get('fps') == FPS and not manifest.get('privacy')
                and manifest.get('cuts') and all('hold' not in cut and cut['out'] - cut['in'] > 1
                                                 for cut in manifest['cuts']))


def encode_short(runtime, folder, scratch, manifest, mode, *, audio=None, picture=None, copy_audio=False):
    inputs, graph, input_labels = [], [], {}
    cuts = manifest['cuts']
    original = project_source(manifest)[0] if direct_eligible(manifest) else None
    starts = []
    for i, region in enumerate(manifest['groups']):
        inputs += ['-threads', '2']
        if original:
            # Seek on whole seconds, then trim by exact frame rank. A fractional
            # microsecond seek can otherwise drop the first picture of a cut.
            start = region['in'] // FPS * FPS
            inputs += ['-ss', seconds(start), '-t', seconds(region['out'] - start), '-i', original]
            stream = manifest['source']['video_index']
        else:
            start = region['media_in']
            inputs += ['-i', scratch / region['video']]
            stream = 'v'
        starts.append(start)
        selected = [n for n, cut in enumerate(cuts) if cut['group'] == i]
        if len(selected) > 1:
            labels = [f'[source{n}]' for n in selected]
            graph.append(f'[{i}:{stream}]split={len(selected)}' + ''.join(labels))
        else:
            labels = [f'[{i}:{stream}]']
        input_labels.update(zip(selected, labels))
    for i, cut in enumerate(cuts):
        start = starts[cut['group']]
        end = cut.get('hold', cut['out'] - 1) + 1
        parts = [f'game{i}'] + ([f'cam{i}'] if cut['webcam'] else []) + [f'inset{i}_{j}' for j in range(len(cut['insets']))]
        tail = f',tpad=stop_mode=clone:stop={cut["out"] - end}' if end < cut['out'] else ''
        pipeline = f'{input_labels[i]}trim=start_frame={cut["in"] - start}:end_frame={end - start},setpts=PTS-STARTPTS{tail}'
        pipeline += f',split={len(parts)}' if len(parts) > 1 else ''
        graph.append(pipeline + ''.join(f'[{part}]' for part in parts))
        top = cut['game'][1][1]
        game_zoom = zoom_filter(cut['game'], cut, 'game')
        graph.append(f'[game{i}]{crop_filter(cut["game"])}{game_zoom},pad={WIDTH}:{HEIGHT}:0:{top}:color={BG}[base{i}]')
        last = f'[base{i}]'
        if cut['webcam']:
            x, y = cut['webcam'][1][:2]
            face_zoom = zoom_filter(cut['webcam'], cut, 'webcam')
            graph += [f'[cam{i}]{crop_filter(cut["webcam"])}{face_zoom}[face{i}]',
                      f'{last}[face{i}]overlay={x}:{y}:format=yuv444:shortest=1[withcam{i}]']
            last = f'[withcam{i}]'
        for j, item in enumerate(cut['insets']):
            x, y = item['geometry'][1][:2]
            visibility = inset_visibility(cut, item)
            graph += [f'[inset{i}_{j}]{crop_filter(item["geometry"])}[detail{i}_{j}]',
                      f"{last}[detail{i}_{j}]overlay={x}:{y}:format=yuv444:shortest=1:enable='{visibility}'[withdetail{i}_{j}]"]
            last = f'[withdetail{i}_{j}]'
        graph.append(f'{last}null[shot{i}]')
    shots = ''.join(f'[shot{i}]' for i in range(len(cuts)))
    graph.append(f'{shots}concat=n={len(cuts)}:v=1:a=0[base]')
    layers = [('captions', caption_visuals(manifest))]
    if markers := marker_preview_cues(manifest, folder, scratch):
        layers.insert(0, ('markers', markers))
    branding = channel_cues(manifest)
    if branding:
        layers.append(('twitch', branding))
    if hooks := hook_preview_cues(manifest.get('hooks', []), folder, scratch):
        layers.append(('hook', hooks))
    last = 'base'
    for index, (name, cues) in enumerate(layers, len(manifest['groups'])):
        concat = graphics_manifest(name, cues, manifest['frames'], folder, scratch,
                                   manifest.get('graphic_bounds') if name == 'captions' else None)
        inputs += ['-f', 'concat', '-safe', '0', '-i', concat]
        is_last = index == len(manifest['groups']) + len(layers) - 1
        target, pixel_format = ('output', 'yuv420') if is_last else (f'over{index}', 'yuv444')
        graph.append(f'[{index}:v]format=rgba,fps={FPS}[{name}]')
        graph.append(f'[{last}][{name}]overlay=0:0:eof_action=repeat:format={pixel_format},setsar=1[{target}]')
        last = target
    filters = scratch / 'filters.txt'
    filters.write_text(';\n'.join(graph), encoding='ascii')
    if picture is not None:
        runtime.tools.encode(*inputs, '-filter_complex_threads', 3, '-/filter_complex', filters,
                             '-map', '[output]', '-frames:v', manifest['frames'], '-r', FPS,
                             '-c:v', 'libx264', '-threads:v', 3, '-preset', 'ultrafast', '-qp', 0, picture)
        return
    if audio is None:
        audio = master_audio(runtime, folder, scratch, manifest)
    video = folder / f'{manifest["id"]}.mp4'
    audio_encoding = ['-c:a', 'copy'] if copy_audio else ['-c:a', 'aac', '-b:a', '192k']
    runtime.tools.encode(*inputs, '-i', audio,
                         '-filter_complex_threads', 3, '-/filter_complex', filters,
                         '-map', '[output]', '-map', f'{len(manifest["groups"]) + len(layers)}:a:0', '-t', seconds(manifest['frames']),
                         '-r', FPS, *encode_options(mode), *audio_encoding, video)


def encode_covered_short(runtime, folder, manifest, mode, *, audio, picture, copy_audio=False):
    masks = manifest['privacy']
    args = ['-i', picture]
    for cue in masks:
        if cue['mode'] == 'black':
            args.extend(('-framerate', FPS))
        args.extend(('-i', folder / cue['path']))
    audio_encoding = ['-c:a', 'copy'] if copy_audio else ['-c:a', 'aac', '-b:a', '192k']
    runtime.tools.encode(*args, '-i', audio, '-filter_complex_threads', 3, '-filter_complex', cover_graph(masks),
                         '-map', '[output]', '-map', f'{len(masks) + 1}:a:0', '-t', seconds(manifest['frames']),
                         '-r', FPS, *encode_options(mode), *audio_encoding, folder / f'{manifest["id"]}.mp4')


def motion(layout, source):
    (x, y, w, h), (left, top, width, height) = layout
    sw, sh = source['width'], source['height']
    sx, sy = width / w, height / h
    return {'1': [(left + width / 2 + (sw / 2 - x - w / 2) * sx) / WIDTH,
                  (top + height / 2 + (sh / 2 - y - h / 2) * sy) / HEIGHT],
            '2': 100 * sy, '3': 100 * sx, '4': abs(sx - sy) < 0.001,
            '8': 100 * x / sw, '9': 100 * y / sh, '10': 100 * (sw - x - w) / sw, '11': 100 * (sh - y - h) / sh}


def privacy_motion(cue):
    _, _, w, h = cue['rect']
    return motion([[0, 0, w, h], cue['rect']], {'width': w, 'height': h})


def project_source(manifest: dict) -> tuple[Path, Path | None]:
    """Full editing source and optional WAV relative to this version's directory."""
    ref = manifest.get('project_source')
    source = manifest['source']
    if (not isinstance(ref, dict) or not {'audio', 'identity', 'sample_rate', 'channels'} <= ref.keys()
            or ref.get('video') != source['path']
            or ref.get('track') != source['audio_track'] or ref.get('frames') != source['frames']
            or manifest['fps'] != FPS):
        raise ValueError('Invalid full Premiere source or selected audio track.')
    video = Path(ref['video'])
    if not video.is_absolute() or video.resolve(strict=True) != video or file_identity(video) != ref['identity']:
        raise ValueError('Premiere source changed since preparation.')
    wav = ref['audio']
    if wav is not None:
        from stream_core.assets import SHARED
        if wav == 'media/source-mix.wav':
            return video, Path(wav)
        if (not isinstance(wav, str) or wav not in manifest.get('series_media', {})
                or wav != f"../../{SHARED}/audio/{manifest['series_media'][wav]}.wav"):
            raise ValueError('Expected the declared full series audio mix.')
        return video, Path(wav)
    if ref['track'] != 0:
        raise ValueError('A secondary track requires a separate full mix.')
    return video, None


def movie_parameters(manifest, ref):
    details = manifest['source']
    return dict(fps=FPS, width=details['width'], height=details['height'],
                source_frames=ref['frames'], source=details, audio=ref)


def prepare_project_source(runtime, source, manifest, output, scratch, run=None, *, local=False):
    """Keep the original video. A separate synchronized mix may be needed for audio."""
    import premiere_project as pp
    from stream_core.assets import source_wave

    source = source.resolve(strict=True)
    details = manifest['source']
    track = details['audio_track']
    if source != Path(details['path']):
        raise ValueError('The selected video differs from the original in the timeline.')
    if run is not None:
        from stream_core.run import check_input
        check_input(run, source, track)
    identity = file_identity(source)
    if run is not None and (run.get('editing_route') != 'original' or run.get('source') != str(source)
                            or run.get('editing_id') != identity or run.get('source_id') != identity):
        raise ValueError('This edit requires a run based on the unchanged original video.')
    info = runtime.tools.source_info(source, track)
    if (Fraction(info['fps']) != FPS or any(info[k] != details[k] for k in ('frames', 'video_index', 'width', 'height'))
            or run is not None and (run.get('fps') != str(FPS) or run.get('source_frames') != info['frames'])):
        raise ValueError('The original video differs from the Shorts timeline.')
    ref = dict(video=str(source), identity=identity, track=track, audio=None, frames=info['frames'],
               channels=info['audio_channels'], sample_rate=info['audio_sample_rate'],
               native_fps=info['native_fps'])
    from stream_core.original import fit_audio, audio_route
    spans = list(project_audio_edits(dict(manifest, project_source=ref)))
    route = audio_route(info, [(s['in'],s['out']) for s in fit_audio(info,spans)])
    ref['route'] = route
    params = movie_parameters(manifest, ref)
    extract = route['mode']=='wav'
    if not extract:
        try:
            pp.movie_probe(source, params, True)
        except ValueError:
            route.update(mode='wav',reason='importer')
            extract = True
    if extract:
        pp.movie_probe(source, params, False)
        ref.update(channels=2, sample_rate=RATE)

        def make_wave(target):
            runtime.tools.prepare_audio(source, target, track, Fraction(info['frames'], FPS))
            if file_identity(source) != identity:
                raise ValueError('Source changed while preparing the full series mix.')

        if local:
            ref['audio'] = 'media/source-mix.wav'
            make_wave(output / ref['audio'])
        else:
            run_id = run['run_id'] if run is not None else manifest.get('editorial', {}).get('run_id')
            key = [run_id, identity, track, info['frames'], FPS, RATE, executable_identity(runtime.tools.ffmpeg)]
            with TemporaryDirectory(dir=scratch) as work:
                wav = source_wave(output, Path(work), key, make_wave)
            ref['audio'] = '../../' + wav.relative_to(output).as_posix()
            manifest.setdefault('series_media', {})[ref['audio']] = wav.stem
    manifest['project_source'] = ref
    project_source(manifest)


def project_audio_edits(manifest):
    from stream_core.original import check_coverage,trim_empty_edges
    spans=list(_absolute_audio_edits(manifest))
    route=manifest.get('project_source',{}).get('route')
    if route and route['mode']=='embedded':
        spans=trim_empty_edges(spans,route,manifest['source']['frames']*SAMPLES_PER_FRAME)
        check_coverage(route,spans)
    from stream_core.gain import compile_gain
    yield from compile_gain(manifest,spans,FPS)['tracks']


def _absolute_audio_edits(manifest):
    if 'project_source' not in manifest:
        yield from manifest['audio']
        return
    # Censorship is stored in sample units relative to the render groups.
    groups = {g['audio']: g for g in manifest['groups']}
    previous_end = 0
    for span in manifest['audio']:
        group = groups[span['path']]
        offset = group['media_in'] * SAMPLES_PER_FRAME
        start, end = span['in'] + offset, span['out'] + offset
        if (not group['in'] * SAMPLES_PER_FRAME <= start < end <= group['out'] * SAMPLES_PER_FRAME
                or span['at'] != start + (group['at'] - group['in']) * SAMPLES_PER_FRAME
                or span['at'] < previous_end):
            raise ValueError('Misaligned or overlapping source audio in the Premiere timeline.')
        previous_end = span['at'] + end - start
        yield {**span, 'in': start, 'out': end, 'path': None}


def picture_edits(manifest):
    full = 'project_source' in manifest
    for cut in manifest['cuts']:
        item = 0 if full else cut['group']
        origin = 0 if full else manifest['groups'][item]['media_in']
        for lane, layer in ((1, 'game'), (2, 'webcam')):
            geometry = cut[layer]
            if geometry:
                yield lane, item, {'in': cut['in'] - origin, 'out': cut['out'] - origin,
                                   'at': cut['at']}, geometry, cut, layer
        for inset in cut['insets']:
            yield 3, item, {'in': inset['in'] - origin, 'out': inset['out'] - origin,
                            'at': cut['at'] + inset['in'] - cut['in']}, inset['geometry'], cut, 'inset'


def premiere(folder, manifest):
    import premiere_project as pp

    video, wav = project_source(manifest)
    audio = audio_asset(folder, manifest, wav.as_posix()) if wav else None

    source = manifest['source']
    ticks = pp.frame_ticks(FPS)
    display = pp.VIDEO_DISPLAY[Fraction(FPS)]
    music = manifest.get('music')
    effects = manifest.get('sfx', [])
    mix_gain = manifest.get('mix_gain_db', 0)
    dry_gain = (music['source_gain_db'] if music else 0) + mix_gain
    extra_tracks = 1 + max((cue['lane'] for cue in effects), default=-1)
    fmt = pp.FORMATS['1080p2997']._replace(frame_rate=ticks, width=WIDTH, height=HEIGHT, time_display=display,
                                          audio_tracks=1 + bool(music) + extra_tracks)
    project = pp.py_premiere.new(preferences_path=pp.PREFERENCES).project
    pp.restore_settings(project, display)
    original = project.root_item.add_bin('Исходные фрагменты')
    visuals = project.root_item.add_bin('Графика')
    branding = channel_cues(manifest)
    hooks = manifest.get('hooks', [])
    markers = manifest.get('markers', [])
    caption_track = 4 + marker_lanes(manifest)
    privacy_track = caption_track + 1 + bool(branding) + bool(hooks)
    masks = manifest.get('privacy', [])
    parameters = movie_parameters(manifest, manifest['project_source'])
    info = pp.movie_probe(video, parameters, audio is None)
    with pp.custom_movie_probe(video, info, fmt):
        sequence = project.add_sequence(manifest['title'], pp.PRESET,
                                        video_tracks=privacy_track + privacy_lanes(manifest))
        video_item = pp.import_media(project, original, video)
    audio_item = video_item if audio is None else pp.import_media(project, original, audio)
    tracks = sequence.video_tracks
    names = ['Пустое поле', 'Игра 1:1', 'Вебка 60%', 'Детали кадра']
    names.extend('Указатели' if i == 0 else f'Указатели {i + 1}' for i in range(marker_lanes(manifest)))
    names.append('Субтитры')
    if branding:
        names.append('Плашка Twitch')
    if hooks:
        names.append('Экранный хук')
    names.extend('Маски' if i == 0 else f'Маски {i + 1}' for i in range(privacy_lanes(manifest)))
    for track, name in zip(tracks, names, strict=True):
        pp.set_track_name(track, name)
    pp.set_track_name(sequence.audio_tracks[0], 'Звук стрима')

    def still(file, lane, start, end, label):
        item = pp.import_media(project, visuals, folder / file)
        clip = tracks[lane].add_clip(item, pp.Time(start * ticks))
        clip.end = pp.Time(end * ticks)
        clip.out_point = pp.Time((end - start) * ticks)
        clip.name = label
        return clip

    still('media/background.png', 0, 0, manifest['frames'], 'Пустое поле')
    for lane, _, spec, layout, cut, layer in picture_edits(manifest):
        clip = pp.trim_and_place(video_item, spec, ticks, tracks[lane].add_clip)
        apply_zoom_motion(pp, clip, spec, layout, cut, layer, source, ticks, motion)
    for cut in manifest['cuts']:
        if 'hold_path' in cut:
            still(cut['hold_path'], 3, cut['at'] + cut['hold'] + 1 - cut['in'], cut['at'] + cut['out'] - cut['in'], 'Удержанный кадр')
    for cue in markers:
        label = 'Обводка' if cue['shape'] == 'ring' else 'Стрелка'
        clip = still(cue['path'], 4 + cue['lane'], cue['in'], cue['out'], label)
        apply_marker_position(pp, clip, cue, ticks)
    for cue in caption_visuals(manifest):
        clip = still(cue['path'], caption_track, cue['in'], cue['out'], cue['text'])
        if placement := caption_motion_values(manifest, cue['path']):
            pp.set_motion(clip, placement)
    for cue in branding:
        still(cue['path'], caption_track + 1, cue['in'], cue['out'], manifest['channel'])
    for cue in hooks:
        clip = still(cue['path'], caption_track + 1 + bool(branding), cue['in'], cue['out'], cue['text'])
        apply_hook_animation(pp, clip, cue, ticks)
    for cue in masks:
        lane = privacy_track + cue['lane']
        if cue['mode'] == 'black':
            clip = still(cue['path'], lane, cue['in'], cue['out'], 'Чёрная плашка')
        else:
            video = folder / cue['path']
            _, _, width, height = cue['rect']
            spec = mask_clip(cue)
            probe = pp.movie_probe(video, {'fps': FPS, 'width': width, 'height': height,
                                          'source_frames': spec['out']}, False)
            with pp.custom_movie_probe(video, probe, fmt):
                item = pp.import_media(project, visuals, video)
            clip = pp.trim_and_place(item, spec, ticks, tracks[lane].add_clip)
            clip.name = 'Размытие'
        pp.set_motion(clip, privacy_motion(cue))
    sample_ticks = pp.TICKS_PER_SECOND // RATE
    for span in project_audio_edits(manifest):
        placed = pp.trim_and_place(audio_item, span, sample_ticks, sequence.audio_tracks[0].add_clip)
        pp.set_volume(placed, {**span, 'gain_db': span.get('gain_db',dry_gain)}, sample_ticks)
    if music:
        track = sequence.audio_tracks[1]
        pp.set_track_name(track, 'Музыка')
        item = pp.import_media(project, original, audio_asset(folder, manifest, music['path']))
        placed = pp.trim_and_place(item, music, ticks, track.add_clip)
        placed.name = music['label']
        pp.set_volume(placed, {**music, 'gain_db': music.get('mix_db',mix_gain)}, ticks)
    effect_tracks = sequence.audio_tracks[1 + bool(music):]
    for i, track in enumerate(effect_tracks, 1):
        pp.set_track_name(track, 'Звуковые эффекты' if i == 1 else f'Звуковые эффекты {i}')
    for cue in effects:
        item = pp.import_media(project, original, audio_asset(folder, manifest, cue['path']))
        placed = pp.trim_and_place(item, cue, ticks, effect_tracks[cue['lane']].add_clip)
        placed.name = cue['label']
        pp.set_volume(placed, {**cue, 'gain_db': cue['gain_db'] + mix_gain}, ticks)
    sequence.work_area_in = pp.Time(0)
    sequence.work_area_out = pp.Time(manifest['frames'] * ticks)
    doc = project._document
    pp.append_leaf(doc.resolve(doc.root.find('Project')).find('Node/Properties'), 'MZ.PrefixKey.OpenSequenceGuidList.0', sequence.sequence_id)
    # The library otherwise leaves a stale basename when drives differ.
    for media in doc.root.findall('Media'):
        if Path(media.findtext('FilePath', '')).drive != folder.drive and media.find('RelativePath') is not None:
            pp.remove_child(media, media.find('RelativePath'))
    project.save(folder / f'{manifest["id"]}.prproj')


def srt_time(frame):
    ms = round(frame * 1000 / FPS)
    return f'{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}'


def srt_text(manifest):
    cues = manifest['captions']
    subs = '\n\n'.join(f'{i}\n{srt_time(c["in"])} --> {srt_time(c["out"])}\n{c["text"]}' for i, c in enumerate(cues, 1))
    return subs + ('\n' if cues else '')


def revision_digest(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def revision_inputs(source, manifest, recipe, music, preferred, *, source_stamp=None, ffmpeg=None):
    def key(data):
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode('utf-8')).hexdigest()

    strategy = 'direct-v1' if direct_eligible(manifest) else 'groups'
    source_key = (str(source), source_stamp or file_identity(source), manifest['groups'], strategy,
                  manifest.get('project_source'), manifest.get('direct_clock'), manifest.get('fps'))
    project={k:v for k,v in (manifest.get('project_source') or {}).items() if k not in ('route','audio','audio_track','wav')}
    picture_source=(*source_key[:4],project,*source_key[5:])
    groups_video = key((picture_source, manifest['source'].get('video_index'), preferred, WIDTH, HEIGHT,
                        [encode_options(mode) for mode in ('cpu', 'nvenc')]))
    groups_audio = key((source_key, manifest['source']['audio_track'], RATE, SAMPLES_PER_FRAME))
    visual_keys = ('cuts', 'caption_graphics', 'layout', 'channel', 'hooks', 'markers', 'privacy')
    assets = [Path(FONT), Path(CHANNEL_FONT), TWITCH_LOGO]
    if any(hook.get('typeface') == 'headline' for hook in manifest.get('hooks', [])):
        assets.append(Path(HEADLINE_FONT))
    graphics_versions = [revision_digest(path) for path in assets] + renderer_versions()
    if ffmpeg is not None or any(cue['mode'] == 'blur' for cue in manifest.get('privacy', [])):
        graphics_versions.append(executable_identity(ffmpeg))
    picture = key((groups_video, manifest['frames'], [manifest.get(name) for name in visual_keys], graphics_versions))
    if music:
        path, *settings = music
        music = (str(path), revision_digest(path), settings)
    effects = [(cue, revision_digest(Path(cue['file']))) for cue in recipe.get('sfx', [])]
    sound = key((groups_audio, manifest['frames'], manifest['audio'], manifest['censors'], music, effects, [recipe.get(k) for k in ('source_gain','source_gain_db','mix_gain_db')]))
    return {'picture': picture, 'sound': sound}


def revision_files(movie):
    folder = movie.parent
    files = [movie, folder / 'timeline.json', *(folder / 'media').glob('*')]
    return {path.relative_to(folder).as_posix(): revision_digest(path) for path in files if path.is_file()}


def previous_revision(folder, slug, *, strict=False):
    movie = folder / f'{slug}.mp4'
    try:
        saved = read_json(movie.with_suffix('.revision.json'))
        if (saved['version'] == 1 and isinstance(saved['inputs'], dict) and movie.is_file()
                and saved['files'] == revision_files(movie)):
            if not strict or (read_json(folder/'timeline.json')['id']==slug and
                              all(saved['inputs'].get(k) for k in ('picture','sound'))):
                return saved['inputs']
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        pass
    if strict:
        raise ValueError(f'{slug}: unavailable or changed revision {folder}')
    return {}


def speech_revision_inputs(source, manifest, recipe, config, device, source_stamp):
    from onnx_speech import MODEL_ID

    model = Path(config['models']['gigaam']).resolve(strict=True)
    weights = [(str(path), file_identity(path)) for path in sorted(model.glob('*')) if path.is_file()]
    settings = [str(source), source_stamp, manifest['source']['audio_track'], manifest['editorial']['run_id'],
                [(cut['in'], cut['out']) for cut in manifest['cuts']], recipe.get('censors', []),
                recipe.get('censor_exemptions', []), str(model), weights, MODEL_ID, config['ffmpeg'], device]
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode('utf-8')).hexdigest()


def record_revision(movie, inputs):
    write_json(movie.with_suffix('.revision.json'), {'version': 1, 'inputs': inputs, 'files': revision_files(movie)})


def copy_revision_media(folder, previous, manifest, reuse):
    old = read_json(previous / 'timeline.json')
    paths = set()
    if 'picture' in reuse:
        picture_keys = ('cuts', 'caption_graphics', 'graphic_bounds', 'graphic_assets', 'hooks', 'markers', 'privacy')
        manifest.update({key: old[key] for key in picture_keys if key in old})
        paths.add('media/background.png')
        paths.update(cut['hold_path'] for cut in old['cuts'] if 'hold_path' in cut)
        graphics = caption_visuals(old) + channel_cues(old)
        for key in ('hooks', 'markers', 'privacy'):
            graphics = [*graphics, *old.get(key, [])]
        paths.update(cue['path'] for cue in graphics)
    if 'sound' in reuse:
        from stream_core.assets import share_wave

        manifest.update({key: old[key] for key in ('music', 'sfx', 'mix_gain_db') if key in old})
        stems = [(cue, f'media/sfx-{i:02d}.wav', 'effects') for i, cue in enumerate(old.get('sfx', []), 1)]
        if 'music' in old:
            stems.append((old['music'], 'media/background-music.wav', 'music'))
        for cue, local, group in stems:
            source = audio_asset(previous, old, cue['path'])
            shutil.copy2(source, folder / local)
            cue['path'] = share_wave(folder, folder, manifest, local, group)
    for path in sorted(paths):
        source = package_asset(previous, path)
        shutil.copy2(source, folder / source.relative_to(previous))
    return old['encoder']


def prepare_revision_groups(runtime, source, manifest, scratch, mode, preferred):
    (scratch / 'media').mkdir(exist_ok=True)
    try:
        prepare_groups(runtime, source, manifest, scratch, mode, audio=False)
    except subprocess.CalledProcessError:
        if preferred != 'auto' or mode != 'nvenc':
            raise
        mode = 'cpu'
        print('Не удалось подготовить видео через NVENC. Перехожу на программный экспорт.', flush=True)
        prepare_groups(runtime, source, manifest, scratch, mode, audio=False)
    return mode


def build_package(runtime, source, manifest, recipe, publication, folder, scratch, preferred, *, music=None,
                  previous=None, reuse=()):
    (folder / 'media').mkdir(exist_ok=True)
    if 'native_fps' not in manifest.get('project_source', {}):
        prepare_project_source(runtime, source, manifest, folder, scratch, local=True)
    if project_source(manifest)[0] != source.resolve(strict=True):
        raise ValueError('The render input differs from the original Premiere source.')
    old_mode = copy_revision_media(folder, previous, manifest, reuse) if reuse else None
    mode = old_mode if 'picture' in reuse else encoder(runtime, preferred)
    if 'picture' not in reuse:
        if not direct_eligible(manifest):
            mode = prepare_revision_groups(runtime, source, manifest, scratch, mode, preferred)
        layers = prepare_graphics(runtime, manifest, folder, previous=previous, scratch=scratch)
    old_movie = previous / f'{manifest["id"]}.mp4' if reuse else None
    if 'sound' in reuse:
        master = old_movie
    else:
        if music:
            manifest['music'] = prepare_music(runtime.tools, music, manifest['frames'], folder, scratch,
                                              manifest=manifest)
        if effects := recipe.get('sfx'):
            manifest['sfx'] = prepare_sfx(runtime.tools, effects, manifest['frames'], folder, manifest=manifest)
        master = master_audio(runtime, folder, scratch, manifest, prepare=True)
    masks = manifest.get('privacy', [])
    if masks and 'picture' not in reuse:
        picture = scratch / 'picture-for-privacy.mp4'
        encode_short(runtime, folder, scratch, manifest, 'cpu', picture=picture)
        make_privacy_media(runtime, folder, masks, picture, layers=layers)
    premiere(folder, manifest)

    def export(mode):
        movie = folder / f'{manifest["id"]}.mp4'
        if 'picture' in reuse:
            if 'sound' in reuse:
                from decode_receipt import carry_decode_receipt

                shutil.copy2(old_movie, movie)
                carry_decode_receipt(old_movie, movie)
            else:
                runtime.tools.encode('-i', old_movie, '-i', master, '-map', '0:v:0', '-map', '1:a:0',
                                     '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', movie)
            return
        if masks:
            encode_covered_short(runtime, folder, manifest, mode, audio=master, picture=picture, copy_audio='sound' in reuse)
        else:
            encode_short(runtime, folder, scratch, manifest, mode, audio=master, copy_audio='sound' in reuse)

    try:
        export(mode)
    except subprocess.CalledProcessError:
        if 'picture' in reuse or preferred != 'auto' or mode != 'nvenc':
            raise
        mode = 'cpu'
        print('Не удалось экспортировать через NVENC. Повторяю программным кодером.', flush=True)
        export(mode)
    manifest['encoder'] = mode
    manifest['package_schema'] = 2
    write_json(folder / 'edit.json', {**recipe, 'captions': list(spoken_captions(recipe))})
    write_json(folder / 'timeline.json', manifest)
    (folder / 'subtitles.srt').write_text(srt_text(manifest), encoding='utf-8-sig')
    (folder / 'publication.txt').write_text(publication, encoding='utf-8-sig', newline='')


def package_asset(folder, value):
    file = (folder / value.replace('\\', '/')).resolve(strict=True)
    if not file.is_file() or not file.is_relative_to(folder / 'media'):
        raise ValueError(f'Project media is not inside its package: {value}')
    return file


def audio_asset(folder, manifest, value):
    from stream_core.assets import shared_asset

    ref = value.replace('\\', '/')
    if ref in manifest.get('series_media', {}):
        return shared_asset(folder, manifest, ref)
    return package_asset(folder, value)


def check_track_item(clip, start, end, source_in, source_out, unit):
    expected = tuple(v * unit for v in (start, end, source_in, source_out))
    actual = tuple(value.ticks for value in (clip.start, clip.end, clip.in_point, clip.out_point))
    if actual != expected:
        raise ValueError(f'Premiere clip {clip.name!r} differs from the timeline or source trim: {actual} != {expected}')


def verify_master(project, path, manifest, stems):
    """Validate the one imported master and the finite media available outside each cut."""
    import premiere_project as pp

    folder = path.parent
    video, wav = project_source(manifest)
    ref = manifest['project_source']
    if wav is not None:
        stems.add(wav.as_posix())
        audio = audio_asset(folder, manifest, wav.as_posix())
        info = pp.wav_info(audio)
        if (info.channels, info.sample_rate, info.frames, info.sample_width, info.format_tag) != (
                2, RATE, ref['frames'] * SAMPLES_PER_FRAME, 2, 1):
            raise ValueError('The full series mix must be synchronized stereo 48 kHz PCM.')
    else:
        audio = video
    trial = pp.legacy_trial(video, Fraction(FPS), ref.get('clock'))
    probe = pp.movie_probe(video, movie_parameters(manifest, ref), wav is None)
    doc = project._document
    for asset in (video, audio) if wav else (video,):
        imported = [m for m in doc.root.findall('Media') if Path(m.findtext('FilePath', '')) == asset]
        if len(imported) != 1:
            raise ValueError('Expected exactly one Premiere import of the complete source.')
        media = imported[0]
        pp.verify_media(media, asset.name, asset, path, folder)
        if asset == video:
            pp.verify_movie_stream(doc, media, probe)
            continue
        if media.find('AudioStream') is None:
            raise ValueError('Missing audio stream in Premiere.')
        duration = ref['frames'] * pp.frame_ticks(FPS)
        stream = doc.resolve(media.find('AudioStream'))
        masters = [m for m in doc.root.findall('AudioMediaSource')
                   if doc.resolve(m.find('MediaSource/Media')) is media]
        if (len(masters) != 1 or int(masters[0].findtext('OriginalDuration', '0')) != duration
                or int(stream.findtext('Duration', '0')) != duration):
            raise ValueError('Premiere master duration differs from the full source.')
        if pp.audio_stream(doc, media) != (ref['channels'], ref['sample_rate']):
            raise ValueError('Premiere master audio differs from the selected track.')
    return video, audio, trial


def verify_project(folder, manifest):
    import premiere_project as pp

    path = folder / f'{manifest["id"]}.prproj'
    project = pp.py_premiere.parse(path, preferences_path=pp.PREFERENCES).project
    pp.verify_references(project._document)
    document = ET.fromstring(gzip.decompress(path.read_bytes()))
    captions = caption_visuals(manifest)
    full = 'project_source' in manifest
    expected = {'media/background.png'} | {cue['path'] for cue in captions} | {
        cut['hold_path'] for cut in manifest['cuts'] if 'hold_path' in cut}
    if not full:
        expected.update(group[k] for group in manifest['groups'] for k in ('video', 'audio'))
    branding = channel_cues(manifest)
    expected.update(cue['path'] for cue in branding)
    hooks = manifest.get('hooks', [])
    expected.update(cue['path'] for cue in hooks)
    markers = manifest.get('markers', [])
    caption_track = 4 + marker_lanes(manifest)
    expected.update(cue['path'] for cue in markers)
    privacy_track = caption_track + 1 + bool(branding) + bool(hooks)
    masks = manifest.get('privacy', [])
    expected.update(cue['path'] for cue in masks)
    music = manifest.get('music')
    effects = manifest.get('sfx', [])
    mix_gain = manifest.get('mix_gain_db', 0)
    dry_gain = (music['source_gain_db'] if music else 0) + mix_gain
    extra_tracks = 1 + max((cue['lane'] for cue in effects), default=-1)
    local = {package_asset(folder, ref) for ref in expected}
    stems = {cue['path'] for cue in effects}
    if music:
        stems.add(music['path'])
    if full:
        video, audio, trial = verify_master(project, path, manifest, stems)
        local.add(video)
    if set(manifest.get('series_media', {})) - stems:
        raise ValueError('Unexpected shared audio in the timeline.')
    paths = set()
    if full:
        source_media = next(m for m in document.findall('Media') if Path(m.findtext('FilePath', '')) == video)
        relative = source_media.findtext('RelativePath')
        if (video.drive == folder.drive and not relative) or (relative and (
                Path(relative).is_absolute() or (folder / relative).resolve() != video)):
            raise ValueError('Conflicting relative path to the full Premiere source.')
        document.remove(source_media)
        paths.add(video)
        if any(m.findtext('FilePath') and not m.findtext('RelativePath') for m in document.findall('Media')):
            raise ValueError('Missing relative path to package media.')
    paths.update(audio_asset(folder, manifest, n.text) for n in document.iter('RelativePath') if n.text)
    if paths != local | {audio_asset(folder, manifest, p) for p in stems}:
        raise ValueError('Premiere media references differ from the timeline.')
    sequence = project.sequences[0]
    ticks = pp.frame_ticks(FPS)
    if sequence.frame_size != (WIDTH, HEIGHT) or sequence.timebase != ticks or sequence.end.ticks != ticks * manifest['frames']:
        raise ValueError('Unexpected Premiere sequence geometry or duration.')
    for lane in (1, 2, 3):
        edits = [(spec, geometry, cut, layer) for track, _, spec, geometry, cut, layer in picture_edits(manifest)
                 if track == lane]
        holds = [(cut['at'] + cut['hold'] + 1 - cut['in'], cut['at'] + cut['out'] - cut['in'])
                 for cut in manifest['cuts'] if lane == 3 and 'hold' in cut]
        entries = [(spec['at'], spec['at'] + spec['out'] - spec['in'], spec['in'], spec['out'], layout, spec, cut, layer)
                   for spec, layout, cut, layer in edits]
        entries += [(a, b, 0, b - a, None, None, None, None) for a, b in holds]
        for clip, (a, b, source_in, source_out, layout, spec, cut, layer) in zip(
                sequence.video_tracks[lane].clips, sorted(entries, key=lambda edit: edit[0]), strict=True):
            check_track_item(clip, a, b, source_in, source_out, ticks)
            if layout:
                if full:
                    pp.verify_clip(project._document, clip, spec, ticks, video, path, folder, trial=trial)
                verify_zoom_motion(pp, clip, spec, layout, cut, layer, manifest['source'], ticks, motion)
    for lane in range(marker_lanes(manifest)):
        cues = [cue for cue in markers if cue['lane'] == lane]
        for clip, cue in zip(sequence.video_tracks[4 + lane].clips, cues, strict=True):
            check_track_item(clip, cue['in'], cue['out'], 0, cue['out'] - cue['in'], ticks)
            pp.verify_media(pp.clip_media(project._document, clip), clip.name,
                            package_asset(folder, cue['path']), path, folder)
            verify_marker_position(pp, clip, cue, ticks)
    for clip, cue in zip(sequence.video_tracks[caption_track].clips, captions, strict=True):
        check_track_item(clip, cue['in'], cue['out'], 0, cue['out'] - cue['in'], ticks)
        if placement := caption_motion_values(manifest, cue['path']):
            pp.verify_motion(clip, placement)
        asset = package_asset(folder, cue['path'])
        bounds = manifest.get('graphic_bounds', {}).get(cue['path'], FULL_FRAME)
        with Image.open(asset) as tile:
            if list(tile.size) != bounds[2:]:
                raise ValueError('Premiere caption dimensions differ from the timeline.')
        if clip.name != cue['text']:
            raise ValueError(f'Premiere subtitle differs from the timeline at {seconds(cue["in"])} s.')
        pp.verify_media(pp.clip_media(project._document, clip), clip.name, asset, path, folder)
    if branding:
        for clip, cue in zip(sequence.video_tracks[caption_track + 1].clips, branding, strict=True):
            check_track_item(clip, cue['in'], cue['out'], 0, cue['out'] - cue['in'], ticks)
    if hooks:
        for clip, cue in zip(sequence.video_tracks[caption_track + 1 + bool(branding)].clips, hooks, strict=True):
            check_track_item(clip, cue['in'], cue['out'], 0, cue['out'] - cue['in'], ticks)
            if clip.name != cue['text']:
                raise ValueError('Premiere hook text differs from the timeline.')
            verify_hook_animation(pp, clip, cue, ticks)
    for lane in range(privacy_lanes(manifest)):
        cues = [cue for cue in masks if cue['lane'] == lane]
        for clip, cue in zip(sequence.video_tracks[privacy_track + lane].clips, cues, strict=True):
            if clip.is_disabled:
                raise ValueError('A Premiere privacy mask is disabled.')
            asset = package_asset(folder, cue['path'])
            if cue['mode'] == 'black':
                check_track_item(clip, cue['in'], cue['out'], 0, cue['out'] - cue['in'], ticks)
                pp.verify_media(pp.clip_media(project._document, clip), clip.name, asset, path, folder)
            else:
                pp.verify_clip(project._document, clip, mask_clip(cue), ticks, asset, path, folder)
            pp.verify_motion(clip, privacy_motion(cue))
    unit = pp.TICKS_PER_SECOND // RATE
    if len(sequence.audio_tracks) != 1 + bool(music) + extra_tracks:
        raise ValueError('Unexpected number of Premiere audio tracks.')
    for clip, span in zip(sequence.audio_tracks[0].clips, project_audio_edits(manifest), strict=True):
        check_track_item(clip, span['at'], span['at'] + span['out'] - span['in'], span['in'], span['out'], unit)
        if full:
            pp.verify_clip(project._document, clip, span, unit, audio, path, folder)
        if dry_gain or full or span.get('gain_keys') or span.get('gain_db'):
            pp.verify_volume(project._document, clip, {**span, 'gain_db': span.get('gain_db',dry_gain)}, unit)
    if music:
        clip, = sequence.audio_tracks[1].clips
        pp.verify_clip(project._document, clip, music, ticks, audio_asset(folder, manifest, music['path']), path, folder)
        pp.verify_volume(project._document, clip, {**music, 'gain_db': music.get('mix_db',mix_gain)}, ticks)
    for lane, track in enumerate(sequence.audio_tracks[1 + bool(music):]):
        cues = [cue for cue in effects if cue['lane'] == lane]
        for clip, cue in zip(track.clips, cues, strict=True):
            pp.verify_clip(project._document, clip, cue, ticks, audio_asset(folder, manifest, cue['path']), path, folder)
            pp.verify_volume(project._document, clip, {**cue, 'gain_db': cue['gain_db'] + mix_gain}, ticks)


def verify_layout(runtime, folder, path, manifest):
    expected = ImageColor.getrgb(BG)
    badges = {cue['tops']: cue['path'] for cue in channel_cues(manifest)}
    from privacy import privacy_frames
    from stream_core.frames import FrameRequest, read_many
    checks={}
    for cut in manifest['cuts']:
        checks.setdefault(cut['game'][1][1],cut)
    middles={c['at']+(c['out']-c['in'])//2:c for c in checks.values()}
    private=set(privacy_frames(manifest))
    points=sorted(set(middles)|private)
    requests=[FrameRequest(str(n),n/FPS,(n/FPS,(n+1)/FPS),'exact',required=True) for n in points]
    for hit in read_many(runtime.config_path,path,0,requests):
        middle=int(hit.id)
        if hit.image is None:
            raise ValueError(f'Missing verification frame {middle}: {hit.reason}')
        if middle in private:
            def at(file,n):
                if file==path and n==middle:
                    return hit.image
                return read_frame(runtime,file,seconds(n))
            verify_privacy_picture(manifest,folder,path,at,only_frame=middle)
        if middle not in middles:
            continue
        cut=middles[middle]
        game_top=cut['game'][1][1]
        game_bottom=game_top+WIDTH
        frame=hit.image.resize((270,480),Image.Resampling.LANCZOS)

        masks = [(x//4-2, y//4-2, (x+w+3)//4+2, (y+h+3)//4+2)
                 for x, y, w, h in (cue['rect'] for cue in active_privacy(manifest, middle))]
        pixels = []
        if game_bottom < HEIGHT - 12:
            pixels += [(135, (game_bottom + HEIGHT) // 8), (25, 478), (245, 478)]
        if manifest.get('layout') == 'centered':
            half_gap = CHANNEL_GAME_GAP // 2
            pixels += [(135, 2), (135, (game_top - half_gap) // 4), (135, (game_bottom + half_gap) // 4)]
        if cut['webcam']:
            y = cut['webcam'][1][3] // 8
            pixels += [(20, y), (249, y)]
        for pixel in pixels:
            if any(l <= pixel[0] < r and t <= pixel[1] < b for l, t, r, b in masks):
                continue
            if max(abs(a - b) for a, b in zip(frame.getpixel(pixel), expected, strict=True)) > 5:
                raise ValueError('MP4 padding is missing from the expected layout.')
        if badges:
            tops = channel_tops(manifest, cut)
            with Image.open(folder / badges[tops]) as overlay:
                badge = overlay.resize(frame.size, Image.Resampling.LANCZOS).convert('RGB')
            for top in tops:
                area = (0, top // 4 + 2, frame.width, (top + CHANNEL_HEIGHT) // 4 - 2)
                reference = badge.crop(area)
                mask = reference.getchannel('R').point(lambda value: 255 if value > 70 else 0)
                if not mask.getbbox():
                    raise ValueError('The reference for the Twitch logo or channel badge is empty.')
                brush = ImageDraw.Draw(mask)
                for l, t, r, b in masks:
                    brush.rectangle((l, t - area[1], r - 1, b - area[1] - 1), fill=0)
                difference = ImageChops.difference(reference, frame.crop(area))
                if mask.getbbox() and max(ImageStat.Stat(difference, mask).mean) > 50:
                    raise ValueError('MP4 is missing the expected Twitch logo or channel badge.')


def verify_audio_sync(runtime, folder, path, manifest, scratch):
    from stream_core.mix_check import check_delivery
    from verify_mute_audio import squared_error

    total = manifest['frames'] * SAMPLES_PER_FRAME
    mixed = master_audio(runtime, folder, scratch, manifest)
    centers = [cut['at'] * SAMPLES_PER_FRAME for cut in manifest['cuts']]
    centers += [total // 2, total]
    if music := manifest.get('music'):
        centers.append(music['out'] * SAMPLES_PER_FRAME)
    for cue in manifest.get('sfx', []):
        centers.extend((cue['at'] * SAMPLES_PER_FRAME, (cue['at'] + cue['out']) * SAMPLES_PER_FRAME))
    check_delivery(runtime.tools.ffmpeg, path, ['-i', mixed], total, '192k')
    with wave.open(str(mixed), 'rb') as reference:
        for time in sorted(set(centers)):
            start, end = max(0, time - 7200), min(total, time + 7200)
            reference.setpos(start)
            intended = array('h', reference.readframes(end - start))
            actual = array('h', runtime.tools.read_pcm(path, Fraction(start, RATE), end - start))
            energy = sum(sample ** 2 for sample in intended)
            if squared_error(intended, actual) > max(len(intended) * 96 ** 2, energy * .22):
                raise ValueError(f'Exported audio differs from the timeline near {time / RATE:.3f} s.')


def short_files(folder, manifest):
    """verify_project checks the actual Premiere links before the project itself is hashed."""
    slug = manifest['id']
    files = {name: folder / name for name in (f'{slug}.mp4', f'{slug}.prproj', 'timeline.json', 'edit.json',
                                               'subtitles.srt', 'publication.txt')}
    media = folder / 'media'
    if not media.is_dir():
        raise ValueError(f'{slug}: отсутствует папка media.')
    for path in media.rglob('*'):
        if path.is_file():
            if not path.resolve().is_relative_to(media):
                raise ValueError(f'Unexpected package media: {path}')
            files[path.relative_to(folder).as_posix()] = path
    files.update(shared_files(folder, manifest))
    if 'project_source' in manifest:
        source = Path(manifest['project_source']['video'])
        if not source.is_absolute() or source != Path(manifest['source']['path']):
            raise ValueError(f'{slug}: неверная ссылка на источник проекта.')
        files['project_source'] = source
    return files


def check_short(folder, slug, manifest, runtime_config=None):
    if manifest['id'] != slug:
        raise ValueError(f'{slug}: ID пакета отличается от карты.')
    check_schema(manifest)
    require_package(folder, slug, short_files(folder, manifest))


def step_keys(runtime):
    # The receipt binds every package file, including the original project source.
    from stream_core.review import evidence_digest
    tools = {}
    for key in ('ffmpeg','ffprobe'):
        path = Path(runtime.config.get(key,''))
        tools[key] = file_identity(path) if path.is_file() else str(path)
    common = [runtime.config, tools, file_identity(Path(__file__))]
    return {name:evidence_digest([name,common,extra]) for name,extra in (
        ('layout',[file_identity(p) for p in map(Path,(FONT,CHANNEL_FONT,HEADLINE_FONT,TWITCH_LOGO)) if p.is_file()]),
        ('audio', [RATE,SAMPLES_PER_FRAME]), ('mutes', [RATE]), ('music',[TARGET_LUFS,LOUDNESS_TOLERANCE]))}


def verified_steps(folder:Path, manifest:dict, runtime) -> set[str]:
    try:
        slug = manifest['id']
        require_package(folder,slug,short_files(folder,manifest))
        marker = read_json(receipt_path(folder,slug))
        if read_json(folder/'timeline.json') != manifest:
            return set()
        return {k for k,v in step_keys(runtime).items() if marker.get('checks',{}).get(k)==v}
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return set()


def verify(runtime, folder, *, decode, scratch, force_decode=False, run=None, force=False):
    from stream_core.write_guard import exclusive
    with exclusive(folder/'.verify.lock'):
        return _verify(runtime,folder,decode=decode,scratch=scratch,force_decode=force_decode,
                       run=run,force=force)


def _verify(runtime, folder, *, decode, scratch, force_decode=False, run=None, force=False):
    from editorial import check_final

    manifest = read_json(folder / 'timeline.json')
    if manifest.get('version') != 1:
        raise ValueError('Unsupported timeline version.')
    check_schema(manifest)
    proven = set() if force else verified_steps(folder,manifest,runtime)
    files = short_files(folder,manifest)
    before = {name:file_identity(file) for name,file in files.items()}
    if run:
        check_final(run,folder)
    if decode:
        from stream_core.package import mark_checking
        mark_checking(folder,manifest['id'])
    path = folder / f'{manifest["id"]}.mp4'
    video, audio = runtime.tools.probe(path)['streams']
    if (video['codec_name'], video['width'], video['height'], video['avg_frame_rate'], int(video['nb_frames'])) != (
            'h264', WIDTH, HEIGHT, '60/1', manifest['frames']):
        raise ValueError('MP4 format or frame count differs from the timeline.')
    audio_duration = runtime.media.stream_duration(audio)
    if audio['codec_name'] != 'aac' or audio['channels'] != 2 or int(audio['sample_rate']) != RATE or audio_duration is None or abs(
            audio_duration - Fraction(manifest['frames'], FPS)) > Fraction(1, FPS):
        raise ValueError('MP4 audio format or duration differs from the timeline.')
    if any(abs(Fraction(stream.get('start_time', '0'))) >= Fraction(1, 1000) for stream in (video, audio)):
        raise ValueError('MP4 video or audio does not start at zero.')
    for name in ('subtitles.srt', 'publication.txt', 'edit.json'):
        if not (folder / name).is_file():
            raise ValueError(f'Missing package file: {name}')
    if (folder / 'subtitles.srt').read_text(encoding='utf-8-sig') != srt_text(manifest):
        raise ValueError('SRT subtitles differ from the timeline.')
    if (music := manifest.get('music')) and 'music' not in proven:
        asset = audio_asset(folder, manifest, music['path'])
        with wave.open(str(asset), 'rb') as handle:
            if (handle.getnchannels(), handle.getsampwidth(), handle.getframerate(), handle.getnframes()) != (
                    2, 2, RATE, music['out'] * SAMPLES_PER_FRAME):
                raise ValueError('The music stem differs from the planned format or duration.')
        if abs(audio_levels(runtime.tools, asset)[0] - TARGET_LUFS) > LOUDNESS_TOLERANCE + 1e-6:
            raise ValueError(f'The music stem differs from {TARGET_LUFS:g} LUFS.')
    check_publication(folder, manifest)
    verify_project(folder, manifest)
    if decode:
        verify_full_decode(path, lambda: runtime.tools.encode(
            '-xerror', '-threads', 3, '-i', path, '-f', 'null', '-'), force=force_decode or force)
    if 'layout' not in proven:
        verify_layout(runtime, folder, path, manifest)
    if 'audio' not in proven:
        verify_audio_sync(runtime, folder, path, manifest, scratch)
    if manifest['censors'] and 'mutes' not in proven:
        unmuted = scratch / 'uncensored.wav'
        montage_audio(folder, manifest['frames'], full_audio_spans(manifest), unmuted,
                      runtime=runtime, manifest=manifest)
        dry_gain = (music['source_gain_db'] if music else 0) + manifest.get('mix_gain_db', 0)
        if dry_gain and not manifest.get('project_source'):
            adjusted = scratch / 'uncensored-adjusted.wav'
            runtime.tools.encode('-i', unmuted, '-af', f'volume={dry_gain}dB', adjusted)
            unmuted = adjusted
        runtime.verify_censors(folder, path, unmuted, manifest)
    if run:
        check_final(run, folder)
    if decode:
        current = short_files(folder, manifest)
        if before != {name:file_identity(file) for name,file in current.items()}:
            raise ValueError('Package changed during verification')
        seal(folder, manifest['id'], current, steps=step_keys(runtime))
    print(f'{manifest["id"]}: MP4 и проект проверены, {manifest["frames"] / FPS:.2f} с.', flush=True)
    caption_reasons = {'estimated': 'тайминг восстановлен по соседним словам',
                       'unmatched': 'нужен тайминг по звуку', 'frame-limit': 'не хватило кадров подсветки'}
    for issue in manifest.get('caption_review', []):
        reason = caption_reasons[issue['reason']]
        print(f'{manifest["id"]}: {issue["in"]/FPS:.3f}–{issue["out"]/FPS:.3f} с, '
              f'«{issue["word"]}» — {reason}.', flush=True)


def relocate(stage, target, slug):
    if stage.parent != target.parent or not stage.name.startswith('.building-'):
        raise ValueError('Package staging and destination must be distinct siblings, with an unused destination.')
    if target.exists():
        return False
    project = stage / f'{slug}.prproj'
    original_project = project.read_bytes()
    marker = receipt_path(stage, slug)
    checked = read_json(marker)
    record = checked['files'][project.name]
    if record['sha256'] != hashlib.sha256(original_project).hexdigest():
        raise ValueError('Premiere project changed after verification.')
    document = gzip.decompress(original_project).decode('utf-8')
    # Only rewrite paths inside this version. Preserve external sources and sibling names.
    for original, final in ((str(stage), str(target)), (stage.as_posix(), target.as_posix())):
        pattern = re.escape(html.escape(original, quote=False)) + r'(?=[\\/<]|$)'
        document = re.sub(pattern, lambda _: html.escape(final, quote=False), document)
    relocated = gzip.compress(document.encode('utf-8'))
    project.write_bytes(relocated)
    # Only the project paths changed. Keep all other verified hashes as they were.
    record['sha256'] = hashlib.sha256(relocated).hexdigest()
    marker.unlink()
    try:
        stage.rename(target)
    except OSError:
        if not target.is_dir():
            raise
        project.write_bytes(original_project)
        record['sha256'] = hashlib.sha256(original_project).hexdigest()
        write_json(marker, checked)
        return False
    from stream_core.package import _snapshot
    from stream_core import write_json as publish
    manifest=read_json(target/'timeline.json')
    verify_project(target,manifest)
    if _snapshot(target,slug,short_files(target,manifest))['files']!=checked['files']:
        raise ValueError('Files changed during relocation')
    publish(receipt_path(target,slug),checked)
    return True
