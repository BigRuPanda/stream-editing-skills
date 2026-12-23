"""Inspect a stream, build an editable vertical short, and verify a package."""

import argparse
from contextlib import contextmanager, nullcontext
from copy import deepcopy
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from runtime import Runtime, RATE, read_json, write_json
from stream_core.original import describe
from dialogue import caption_graphics, display_phrases, hook_cues, spoken_captions
from zoom_effect import normalize_zooms


FPS, WIDTH, HEIGHT = 60, 1080, 1920
CAM_WIDTH = WIDTH * 60 // 100
CHANNEL_HEIGHT = 104
SAMPLES_PER_FRAME = RATE // FPS
BG = '#121419'


def seconds(frame):
    return f'{frame / FPS:.9f}'


def frame_at(value):
    if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
        raise ValueError(f'Invalid source time: {value!r}')
    return round(value * FPS)


def source_details(runtime, path, track):
    p = runtime.tools.probe(path)
    info = describe(p, track, fps=FPS)
    audio = [v for v in p['streams'] if v['codec_type'] == 'audio']
    video = next(v for v in p['streams'] if v['index'] == info['video_index'])
    return {**info, 'path': str(path.resolve(strict=True)), 'source_fps': video.get('avg_frame_rate'),
            'audio_track': track, 'audio_tracks': [dict(index=i, channels=a.get('channels'), codec=a.get('codec_name'),
                                                       title=a.get('tags', {}).get('title')) for i, a in enumerate(audio)]}


def source_rect(value, source, label):
    if not isinstance(value, list) or len(value) != 4 or any(type(n) is not int for n in value):
        raise ValueError(f'{label} must be [left, top, width, height] in source pixels.')
    x, y, w, h = value
    if not (0 <= x < x + w <= source['width'] and 0 <= y < y + h <= source['height']):
        raise ValueError(f'{label} extends outside the source: {value}')
    return value


def intersects(a, b):
    return all(x < y2 and y < x2 for x, x2, y, y2 in (
        (a[0], a[0] + a[2], b[0], b[0] + b[2]), (a[1], a[1] + a[3], b[1], b[1] + b[3])))


def inside_camera(rect, camera):
    x,y,w,h = rect
    left,top,width,height = camera
    return left <= x and top <= y and x+w <= left+width and y+h <= top+height


def clip_id(slug):
    if not isinstance(slug, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', slug) or slug.endswith('-'):
        raise ValueError('Clip ID must be lowercase letters, digits and hyphens.')
    if re.fullmatch(r'(con|prn|aux|nul|com[0-9]|lpt[0-9])', slug):
        raise ValueError(f'Clip ID is a reserved filename: {slug}')
    return slug


def channel_name(value):
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError('Укажи название Twitch-канала одной строкой через --channel.')
    return value


def normalize(recipe, source, channel=None):
    from stream_core.material_select import check_editorial_fields
    check_editorial_fields(recipe)
    slug = clip_id(recipe['id'])
    layout = recipe.get('layout')
    if layout not in (None, 'centered'):
        raise ValueError('Choose layout "centered" or omit the layout field.')
    centered = layout == 'centered'
    for key in ('title', 'description'):
        if not isinstance(recipe.get(key), str) or not recipe[key].strip():
            raise ValueError(f'Missing {key}.')
    if 'mutes' in recipe:
        raise ValueError('Use censors with the source word boundaries to review each mute.')
    cuts, groups, captions = [], [], []
    past = position = 0
    last_camera = None
    for item in recipe['cuts']:
        if item.get('zooms'):
            raise ValueError('Set zooms on the recipe, with layer=game, not inside cuts.')
        a, b = frame_at(item['in']), frame_at(item['out'])
        if not past <= a < b <= source['frames']:
            raise ValueError(f'Cuts must be ordered, disjoint and within the source: {item["in"]}–{item["out"]}')
        game = source_rect(item['game'], source, 'Gameplay crop')
        if game[2] != game[3]:
            raise ValueError('Gameplay crop must be square.')
        camera = item['webcam']
        game_top = (HEIGHT - WIDTH) // 2 if centered else 0
        webcam = None
        if camera is not None:
            if centered:
                raise ValueError('The centered layout requires webcam: null for every cut.')
            camera = source_rect(camera, source, 'Webcam crop')
            if last_camera and camera != last_camera and (
                    inside_camera(camera,last_camera) or inside_camera(last_camera,camera)):
                raise ValueError('Keep the entire webcam at the same crop within a layout.')
            last_camera = camera
            if intersects(game, camera):
                raise ValueError('Gameplay contains the original webcam. Move the square or choose another source shot.')
            game_top = round(camera[3] * CAM_WIDTH / camera[2])
            available = HEIGHT - WIDTH - (CHANNEL_HEIGHT if channel is not None else 0)
            if game_top < 1 or game_top > available:
                raise ValueError('The webcam aspect ratio cannot fit at 60% width above the gameplay layout.')
            webcam = [camera, [(WIDTH - CAM_WIDTH) // 2, 0, CAM_WIDTH, game_top]]
        if channel is not None and not centered:
            game_top += CHANNEL_HEIGHT
        if not groups or a != past:
            groups.append({'in': a, 'out': b, 'at': position, 'media_in': max(0, a - FPS)})
        group = groups[-1]
        group['out'] = b
        group['media_out'] = min(source['frames'], b + FPS)
        cut = {'in': a, 'out': b, 'at': position, 'group': len(groups) - 1,
               'game': [game, [0, game_top, WIDTH, WIDTH]], 'webcam': webcam, 'insets': []}
        if 'hold' in item:
            hold = frame_at(item['hold'])
            if not a <= hold < b - 1:
                raise ValueError('The held frame must leave at least one frame to hold in its own cut.')
            cut['hold'] = hold
        for inset in recipe.get('insets', []):
            start, end = frame_at(inset['in']), frame_at(inset['out'])
            if start >= end:
                raise ValueError('Empty inset interval.')
            if max(a, start) >= min(b, end):
                continue
            rect = source_rect(inset['crop'], source, 'Inset crop')
            if camera is not None and intersects(rect,camera):
                raise ValueError('Inset must not contain the webcam.')
            w = min(530, max(rect[2], round(rect[2] * 1.55)))
            h = max(1, round(rect[3] * w / rect[2]))
            if h > 450:
                raise ValueError('Inset is too tall for the gameplay corner.')
            cut['insets'].append({'in': max(a, start), 'out': min(b, end),
                                  'geometry': [rect, [WIDTH - w - 104, game_top + 66, w, h]]})
        cut['insets'].sort(key=lambda v: v['in'])
        if any(v['out'] > n['in'] for v, n in zip(cut['insets'], cut['insets'][1:])):
            raise ValueError('Overlapping insets are unsupported.')
        if 'hold' in cut and any(v['out'] > cut['hold'] + 1 for v in cut['insets']):
            raise ValueError('An inset cannot continue past a held frame.')
        cuts.append(cut)
        position += b - a
        past = b
    if not cuts:
        raise ValueError('Provide at least one cut.')
    for start, end, row, kept in display_phrases(recipe, cuts, frame_at):
        first, last = kept[0], kept[-1]
        a = first['at'] + max(start, first['in']) - first['in']
        b = last['at'] + min(end, last['out']) - last['in']
        if captions and captions[-1]['out'] > a:
            raise ValueError(f'Overlapping subtitles at {seconds(a)} seconds of the short.')
        captions.append({'in': a, 'out': b, 'text': row[2], 'top': first['game'][1][1]})
    for i, group in enumerate(groups, 1):
        group.update(video=f'media/source-{i:02d}.mp4', audio=f'media/source-{i:02d}.wav')
    manifest = {'version': 1, 'id': slug, 'title': recipe['title'], 'fps': FPS, 'frames': position,
                'source': source, 'cuts': cuts, 'groups': groups, 'captions': captions}
    if centered:
        manifest['layout'] = layout
    if channel is not None:
        manifest['channel'] = channel
    normalize_zooms(recipe, cuts, frame_at)
    if 'markers' in recipe:
        from markers import normalize_markers

        manifest['markers'] = normalize_markers(recipe, cuts, frame_at)
    if 'privacy' in recipe:
        from privacy import normalize_privacy

        manifest['privacy'] = normalize_privacy(recipe['privacy'], position)
    manifest['hooks'] = hook_cues(recipe.get('hook'), cuts, position, frame_at)
    return manifest


def map_audio(spans, groups):
    mapped = []
    for span in spans:
        for group in groups:
            a, b = max(group['in'] * SAMPLES_PER_FRAME, span['in']), min(group['out'] * SAMPLES_PER_FRAME, span['out'])
            if a < b:
                origin = group['media_in'] * SAMPLES_PER_FRAME
                mapped.append({'path': group['audio'], 'in': a - origin, 'out': b - origin,
                               'at': span['at'] + a - span['in']})
    return mapped


def inspect(args, runtime):
    from rendering import contact_sheet

    source = args.source.resolve(strict=True)
    if getattr(args, 'run', None):
        from stream_core.run import open_run, check_input
        check_input(open_run(args.run), source, args.audio_track)
    info = source_details(runtime, source, args.audio_track)
    if args.frames is not None:
        if not args.sheet or any(frame_at(t) >= info['frames'] for t in args.frames):
            raise ValueError('Supply --sheet and frame times strictly inside the source.')
        info['frame_checks'] = contact_sheet(runtime, source, info['video_index'], args.frames, args.sheet.resolve())
    elif args.sheet:
        raise ValueError('Supply --frames when requesting a contact sheet.')
    if args.transcript:
        if args.duration is not None and args.duration <= 0:
            raise ValueError('The transcription window must be positive.')
        args.transcript.parent.mkdir(parents=True, exist_ok=True)
        runtime.transcribe(source, args.transcript.resolve(), args.device, track=args.audio_track,
                           start=args.start, duration=args.duration)
    print(json.dumps(info, ensure_ascii=False, indent=2))


def check_speech(runtime, key, device, *inputs, run=None):
    from stream_core.device_fallback import run_speech_step
    return run_speech_step(run,'mute',key,device,lambda mode:runtime.censor(*inputs,mode))[0]


@contextmanager
def verified_package(runtime, source, manifest, recipe, publication, versions, scratch, preferred, *,
                     run=None, previous=None, saved, music=None, source_stamp=None, speech_hit=False, force_render=False):
    """Keep failed direct attempts out of both the published version and its reuse keys."""
    from rendering import build_package, direct_clock, direct_eligible, revision_inputs, verify
    from rendering import prepare_project_source
    from stream_core.assets import series_output

    def keys(candidate):
        return revision_inputs(source, candidate, recipe, music, preferred, source_stamp=source_stamp,
                               ffmpeg=runtime.tools.ffmpeg)

    # Both attempts must import the same master. Never inherit a previous
    # render's permission to trim by frame rank instead of presentation time.
    manifest.pop('direct_clock', None)
    prepare_project_source(runtime, source, manifest, versions.parent, scratch, run)
    trial = dict(manifest, direct_clock=direct_clock(manifest, run))
    direct = direct_eligible(trial)
    reusable = None
    if direct and previous is not None and saved:
        # A previous direct attempt may have failed. A title edit should keep
        # the verified fallback movie instead of trying the failed encoder again.
        grouped = keys(manifest)
        if all(saved.get(part) == value for part, value in grouped.items()):
            reusable = grouped
    attempts = [deepcopy(trial), manifest] if direct and not reusable else [manifest]
    for candidate in attempts:
        work = scratch / 'direct' if candidate is not manifest else scratch
        inputs = reusable or keys(candidate)
        reuse = {part for part, key in inputs.items() if saved.get(part) == key}
        if force_render:
            reuse.discard('picture')
        elif previous is not None and 'picture' not in reuse:
            if candidate is not manifest:
                continue
            from stream_core.build_steps import require_picture
            require_picture(manifest['id'],previous,reuse)
        if reuse:
            print(f'{manifest["id"]}: использую в новой версии компоненты: {", ".join(sorted(reuse))}.', flush=True)
        with tempfile.TemporaryDirectory(prefix='.building-', dir=versions) as name:
            stage = Path(name).resolve()
            if stage.parent != versions or not stage.name.startswith('.building-'):
                raise ValueError('Unexpected staging directory.')
            try:
                work.mkdir(exist_ok=True)
                with series_output(versions.parent, run, 'shorts'):
                    build_package(runtime, source, candidate, recipe, publication, stage, work, preferred,
                                  music=music, previous=previous, reuse=reuse)
                verify(runtime, stage, decode=True, scratch=work)
                if len(reuse)==1:
                    from stream_core.build_steps import check_copy
                    filename=manifest['id']+'.mp4'
                    check_copy(runtime.tools.ffmpeg,previous/filename,stage/filename,'v' if 'picture' in reuse else 'a')
            except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
                if candidate is manifest:
                    raise
                print(f'Прямой рендер не прошёл проверку ({error}). Повторяю через группы.', flush=True)
                continue
            yield stage, inputs
            return


def check_current_plan(path, recipe):
    if read_json(path.resolve(strict=True)) != recipe:
        raise ValueError(f'Clip plan changed during batch render: {path}')


def reuse_map(plans:dict, previous:list[Path], output:Path) -> dict:
    by_id={}
    for folder in previous:
        slug=folder.parent.name
        if slug not in plans:
            raise ValueError(f'Unknown revision owner: {folder}')
        if slug in by_id:
            raise ValueError(f'{slug}: multiple previous versions')
        if not re.fullmatch(r'v\d+',folder.name) or folder.parent.resolve()!=output.resolve()/slug:
            raise ValueError(f'{slug}: expected an explicit version under the output directory')
        by_id[slug]=folder
    return by_id


def render_many(args,runtime):
    from stream_core.batch import run_items, progress, raise_blocked
    from stream_core.batch_inputs import identify_plan, from_args, named, file_version
    from stream_core.batch_cache import batch_scope
    from stream_core.package import verification_batch

    def identify(path):
        if args.folder:
            return identify_plan(path)
        return clip_id(read_json(path)['id']),file_version(path)
    rows,errors=from_args(args,args.plan,identify)
    paths=named(rows)
    ids={key for key,_,_ in rows}
    previous={}
    for path in args.reuse_from or []:
        key=path.parent.name
        if key not in ids:
            raise ValueError(f'Unknown revision owner: {path}')
        previous.setdefault(key,[]).append(path)

    def process(label):
        key=label.split('@')[0]
        plan=paths[label]
        recipe=read_json(plan)
        if clip_id(recipe['id'])!=key:
            raise ValueError('Plan ID changed')
        base=reuse_map(ids,previous.get(key,[]),args.out).get(key)
        opts=argparse.Namespace(**vars(args))
        opts.plan,opts.recipe,opts.reuse_from=plan,recipe,base
        return render(opts,runtime)

    with batch_scope(str(args.run or args.selection)),verification_batch(),runtime.asr_batch():
        # Different revisions of one clip share a destination. Process in version order.
        groups={}
        for label in paths:
            groups.setdefault(label.split('@')[0],[]).append(label)
        notify=progress(len(paths),verbose=getattr(args,'verbose',False))
        for index in range(max(map(len,groups.values()),default=0)):
            keys=[group[index] for group in groups.values() if len(group)>index]
            run_items(keys,process,errors=errors,jobs=args.jobs,on_done=notify)
    raise_blocked(errors)


def render(args, runtime):
    from editorial import receipt
    from media_identity import file_identity
    from music import music_request
    from publication import prepare_publication
    from rendering import TWITCH_LOGO, channel_font, relocate
    from rendering import previous_revision, record_revision, revision_digest, speech_revision_inputs

    source = args.source.resolve(strict=True)
    from stream_core.batch_cache import once
    source_stamp = file_identity(source)
    source_info = once(('source',source,tuple(source_stamp),args.audio_track),
                       lambda:source_details(runtime,source,args.audio_track))
    recipe = read_json(args.plan.resolve(strict=True))
    if hasattr(args, 'recipe') and recipe != args.recipe:
        raise ValueError(f'Clip plan changed during batch render: {args.plan}')
    music = music_request(recipe.get('music'))
    selection = read_json(args.selection)
    from editorial import selection_status
    if selection_status(getattr(args,'run',None),selection,recipe['id'])!='ready':
        raise ValueError(f"{recipe['id']}: pending selection")
    channel = channel_name(selection.get('channel'))
    manifest = normalize(recipe, source_info, channel)
    from stream_core.gain import FIELDS
    manifest.update({k:recipe[k] for k in FIELDS if k in recipe})
    manifest['description_footer'] = selection.get('description_footer')
    manifest['editorial'] = receipt(selection, manifest)
    if getattr(args,'run',None):
        from stream_core.review import draft_binding, require_review, spans_of
        state = require_review(args.run, manifest['id'], spans_of(manifest['cuts'], FPS), 'draft',
                               plan=recipe, source=source, track=args.audio_track)
        manifest['draft_binding'] = draft_binding(state)
    if 'publication_settings' in selection:
        manifest['publication_settings'] = selection['publication_settings']
    publication = prepare_publication(recipe, manifest)
    channel_font(channel)
    if not TWITCH_LOGO.is_file():
        raise ValueError(f'Значок канала отсутствует: {TWITCH_LOGO}')
    output = args.out.resolve()
    versions = output / manifest['id']
    versions.mkdir(parents=True, exist_ok=True)
    if versions.resolve() != versions:
        raise ValueError('The clip directory must stay within the selected output directory.')
    previous = args.reuse_from.resolve(strict=True) if args.reuse_from else None
    if previous is not None and (previous.parent != versions or not re.fullmatch(r'v\d+', previous.name)):
        raise ValueError('--reuse-from must be a version of this clip in the current output directory.')
    saved = previous_revision(previous, manifest['id'], strict=True) if previous is not None else {}
    if saved and read_json(previous / 'timeline.json').get('editorial', {}).get('run_id') != manifest['editorial']['run_id']:
        raise ValueError(f"{manifest['id']}: previous version belongs to a different selection")
    if previous:
        from rendering import short_files
        from stream_core.package import require_package
        require_package(previous,manifest['id'],short_files(previous,read_json(previous/'timeline.json')))
    with tempfile.TemporaryDirectory(prefix='.scratch-', dir=versions) as scratch_dir:
        scratch = Path(scratch_dir)
        speech_key = speech_revision_inputs(source, manifest, recipe, runtime.config, args.device, source_stamp)
        cache = args.selection.resolve(strict=True).parent / '.revision-asr' / f'{manifest["id"]}-{speech_key}.json'
        try:
            speech_hit = saved.get('speech') == speech_key and saved.get('transcript') == revision_digest(cache)
        except OSError:
            speech_hit = False
        if speech_hit:
            old = read_json(previous / 'timeline.json')
            manifest.update(audio=old['audio'], censors=old['censors'])
            gigaam = read_json(cache)
        else:
            print(f'{manifest["id"]}: проверяю речь по GigaAM.', flush=True)
            spans, manifest['censors'] = check_speech(runtime, manifest['id'], args.device, source, args.audio_track,
                                                     source_info['frames'], manifest['cuts'], FPS, recipe, scratch, run=getattr(args,'run',None))
            manifest['audio'] = map_audio(spans, manifest['groups'])
            gigaam = read_json(scratch / 'gigaam.json')
        caption_review = []
        manifest['caption_graphics'] = caption_graphics(recipe, manifest['cuts'], [gigaam], frame_at, review=caption_review)
        if caption_review:
            manifest['caption_review'] = caption_review
        manifest['caption_asr'] = {'engine': 'gigaam', 'model': gigaam.get('model')}
        from stream_core.run import open_run
        run = open_run(args.run) if getattr(args, 'run', None) else None
        with verified_package(runtime, source, manifest, recipe, publication, versions, scratch, args.encoder,
                              run=run, previous=previous, saved=saved, music=music, source_stamp=source_stamp, speech_hit=speech_hit, force_render=getattr(args,"force_render",False)) as (stage, inputs):
            inputs['speech'] = speech_key
            try:
                if not speech_hit:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    with tempfile.TemporaryDirectory(prefix='.speech-', dir=cache.parent) as temp:
                        transcript = Path(temp) / 'transcript.json'
                        write_json(transcript, gigaam)
                        transcript.replace(cache)
                inputs['transcript'] = revision_digest(cache)
            except PermissionError:
                pass  # The fully verified export can still be published without a speech cache.
            check_current_plan(args.plan, recipe)
            fresh=read_json(args.selection)
            if (file_identity(source)!=source_stamp or receipt(fresh,manifest)!=manifest['editorial']
                    or selection_status(getattr(args,'run',None),fresh,recipe['id'])!='ready'):
                raise ValueError('Selection or media changed before publication')
            if run:
                require_review(args.run,manifest['id'],spans_of(manifest['cuts'],FPS),'draft',
                               plan=recipe,source=source,track=args.audio_track,output=manifest)
            record_revision(stage / f'{manifest["id"]}.mp4', inputs)
            while True:
                version = max((int(item.name[1:]) for item in versions.iterdir()
                               if re.fullmatch(r'v\d+', item.name)), default=0) + 1
                dest = versions / f'v{version:03d}'
                if relocate(stage, dest, manifest['id']):
                    break
            print(f'Готово: {dest}', flush=True)
            return dest


def selected_build(args):
    from stream_core.build_steps import build_one,run_build,one_path
    from stream_core.run import open_run,check_input
    from stream_core.materials import file_hash
    meta=open_run(args.run)
    args.selection=args.selection or one_path(args.run,'selection')
    args.source=args.source or Path(meta['source'])
    if '--audio-track' not in sys.argv:
        args.audio_track=meta['analysis_track']
    check_input(meta,args.source,args.audio_track)
    args.out=(args.out or args.run/'outputs').resolve()
    args.runtime_config=args.runtime_config or Path(meta['config'])
    plans={read_json(p)['id']:p for p in args.plan or []}
    if len(plans)!=len(args.plan or []):
        raise ValueError('conflict: multiple explicit maps for an ID')
    if plans and not args.ids and not args.all:
        args.ids=list(plans)
    previous=reuse_map(dict.fromkeys(args.ids or []),args.reuse_from or [],args.out)
    runtime=Runtime(args.runtime_config)
    def adapter(item,**options):
        def create(plan,old,force):
            opts=argparse.Namespace(**dict(vars(args),plan=plan,reuse_from=old,force_render=force))
            return render(opts,runtime)
        return build_one(args.run,item,create,explicit=plans.get(item),previous=previous.get(item),
                         options=[args.out,args.encoder,file_hash(args.selection)],**options)
    with runtime.asr_batch():
        run_build(args,adapter)


def main():
    from shorts_audit import configure_audit, run_audit
    from editorial import freeze, pick_handoff, release, revise
    from stream_core.metadata import load_profile, short_settings
    from review_context import context_command
    from rendering import verify

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-config', type=Path)
    sub = parser.add_subparsers(dest='command', required=True)
    info = sub.add_parser('inspect', help='Probe the source and optionally save frames or a GigaAM transcript')
    info.add_argument('source', type=Path)
    info.add_argument('--run', type=Path)
    info.add_argument('--frames', type=float, nargs='+')
    info.add_argument('--sheet', type=Path)
    info.add_argument('--transcript', type=Path)
    info.add_argument('--start', type=float, default=0)
    info.add_argument('--duration', type=float)
    context = sub.add_parser('review-context', help='Collect continuous footage and transcripts around a proposed cut')
    from stream_core.batch import add_jobs
    from stream_core.batch_inputs import add_selection
    add_jobs(context,3)
    add_selection(context)
    context.add_argument('--windows',type=Path,action='append')
    context.add_argument('--run',type=Path)
    context.add_argument('--source', required=True, type=Path)
    context.add_argument('--start', type=float)
    context.add_argument('--end', type=float)
    context.add_argument('--cut', type=float, nargs=2, action='append', metavar=('IN', 'OUT'))
    context.add_argument('--asr', type=Path, action='append')
    context.add_argument('--audio-track', type=int)
    context.add_argument('--out', required=True, type=Path)
    context.add_argument('--trial', action='store_true', help='Also render the single proposed cut for comparison')
    configure_audit(sub)
    lock = sub.add_parser('freeze', help='Record the selected clips and mandatory source intervals before editing')
    lock.add_argument('--source', required=True, type=Path)
    lock.add_argument('--draft', required=True, type=Path)
    lock.add_argument('--selection', required=True, type=Path)
    lock.add_argument('--profile', type=Path, help='Optional channel profile JSON')
    lock.add_argument('--channel', help='Exact channel name displayed on every clip in the run')
    footer = lock.add_mutually_exclusive_group()
    footer.add_argument('--footer-file', type=Path, help='UTF-8 text file with the exact publication signature')
    footer.add_argument('--no-footer', action='store_true', help='The user chose to omit the publication signature')
    lock.add_argument('--audio-track', type=int, default=0)
    change = sub.add_parser('revise', help='Record a reasoned change to one selected clip')
    change.add_argument('--selection', required=True, type=Path)
    change.add_argument('--clip', required=True, type=Path)
    change.add_argument('--reason', required=True)
    change.add_argument('--no-wait',action='store_true',help='Return immediately if a shared write is busy')
    change.add_argument('--evidence', required=True, nargs=2, type=float, metavar=('IN', 'OUT'))
    build = sub.add_parser('render', aliases=['build'], help='Build and verify a new package version')
    build.add_argument('--decision',type=Path)
    build.add_argument('--owner')
    build.add_argument('--source', type=Path)
    build.add_argument('--all',action='store_true')
    add_jobs(build,2)
    add_selection(build)
    build.add_argument('--force-render',action='store_true')
    build.add_argument('--no-wait',action='store_true')
    build.add_argument('--plan', type=Path, action='append',
                       help='Clip plan. Repeat for clips from the same source and selection.')
    build.add_argument('--selection', type=Path)
    build.add_argument('--out', type=Path)
    build.add_argument('--reuse-from', type=Path, action='append', help='Previous verified version of the same clip in this run')
    build.add_argument('--encoder', choices=['auto', 'nvenc', 'cpu'], default='cpu',
                       help='Video encoder (default: cpu). Auto tries NVENC first.')
    for command in (info, build):
        command.add_argument('--device', choices=['auto', 'cuda', 'cpu'], default='auto')
        command.add_argument('--audio-track', type=int, default=0)
    check = sub.add_parser('verify', help='Check a package timeline, media, and audio mutes')
    check.add_argument('package', type=Path, nargs='*')
    add_selection(check)
    add_jobs(check,2)
    check.add_argument('--no-wait',action='store_true')
    check.add_argument('--force',action='store_true',help='Repeat all checks including full decode')
    check.add_argument('--force-decode', action='store_true',
                       help='Decode every audio and video frame again despite a matching receipt')
    deliver = sub.add_parser('release', help='Check that every selected clip is accounted for')
    add_jobs(deliver,2)
    deliver.add_argument('--selection', required=True, type=Path)
    deliver.add_argument('--report', required=True, type=Path)
    deliver.add_argument('--out', required=True, type=Path)
    deliver.add_argument('--handoff', type=Path, help='Save the exact numbered ready rows for a publication skill')
    pick = sub.add_parser('pick', help='Resolve and check numbered packages from a release handoff')
    pick.add_argument('--handoff', required=True, type=Path)
    pick.add_argument('--cards', action='store_true', help='Compact YouTube proposal rows')
    pick.add_argument('--numbers', required=True, help='all, episode numbers, or ranges such as 2,5-8')
    for action in (lock,build,check,deliver):
        action.add_argument('--run',type=Path)
    from stream_core.diagnostics import configure_help
    configure_help(parser)
    from stream_core.build_steps import shorten
    args = parser.parse_args(shorten(sys.argv[1:],'shorts'))
    if args.command == 'pick':
        items=pick_handoff(args.handoff, args.numbers, cards=args.cards)
        print(json.dumps(items, ensure_ascii=False, indent=2))
        return
    if args.command in ('render','build'):
        if args.decision and (not args.run or args.folder or not (args.ids or args.all)):
            raise ValueError('Use --decision with --run and --id or --all')
        if args.run and not args.folder and (args.ids or args.all or args.command=='build'):
            return selected_build(args)
        if not (args.out and args.selection and args.source):
            raise ValueError('Supply --run with --id/--all or --source, --selection, --out')
        args.command='render'
    from stream_core.write_guard import policy
    with policy(wait=not getattr(args,'no_wait',False)):
        if args.command == 'audit':
            if args.submit:
                from shorts_audit import submitted_audit
                return submitted_audit(args,Runtime)
            return run_audit(args,Runtime)
        if args.command == 'revise':
            revise(args.selection.resolve(strict=True), read_json(args.clip), args.reason, *args.evidence)
            return
        if args.command == 'release':
            release(read_json(args.selection), read_json(args.report), args.out.resolve(), args.handoff, run=args.run, runtime_config=args.runtime_config,jobs=args.jobs,verbose=args.verbose)
            return
        if args.command == 'review-context':
            from stream_core.run import open_run
            run = open_run(args.run) if args.run else None
            if args.audio_track is None:
                args.audio_track = run['analysis_track'] if run else 0
            if run and not args.runtime_config:
                args.runtime_config = Path(run['config'])
        runtime = Runtime(args.runtime_config)
        if args.command == 'inspect':
            inspect(args, runtime)
        elif args.command == 'review-context':
            context_command(args, runtime)
        elif args.command == 'freeze':
            details = source_details(runtime, args.source.resolve(strict=True), args.audio_track)
            profile = load_profile(args.profile)
            name = args.channel if args.channel is not None else profile.get('twitch')
            if not name or not (args.no_footer or args.footer_file or 'footer' in profile):
                raise ValueError('Specify --channel and --footer-file/--no-footer or provide --profile')
            signature = '' if args.no_footer else profile.get('footer', '')
            if args.footer_file:
                signature = args.footer_file.read_bytes().decode('utf-8-sig')
                if not signature.strip():
                    raise ValueError('Файл подписи пуст. Для согласованного варианта «без подписи» используй --no-footer.')
            freeze(read_json(args.draft), args.selection.resolve(), details, channel_name(name), signature,
                   run=args.run, settings=short_settings(profile) if profile else None)
        elif args.command == 'render':
            render_many(args,runtime)
        else:
            from stream_core.batch_inputs import from_args, identify_package, named
            from stream_core.batch import progress, run_items, raise_blocked
            from stream_core.package import verification_batch
            rows,errors=from_args(args,args.package,identify_package)
            packages=named(rows)
            def process(label):
                with tempfile.TemporaryDirectory(prefix='stream-shorts-v2-verify-') as temp:
                    verify(runtime,packages[label],decode=True,scratch=Path(temp),force=args.force,
                           force_decode=args.force_decode,run=args.run)
                return packages[label]
            with verification_batch():
                run_items(list(packages),process,errors=errors,jobs=args.jobs,on_done=progress(len(packages),verbose=getattr(args,'verbose',False)))
            raise_blocked(errors)


if __name__ == '__main__':
    from stream_core.cli_text import configure_text_streams
    configure_text_streams()
    # Rendering imports the timeline constants from this module.
    sys.modules.setdefault('shorts', sys.modules[__name__])
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError) as error:
        from stream_core.diagnostics import failure
        raise SystemExit(failure(error,'stream-shorts-v2'))
