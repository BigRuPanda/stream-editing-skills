"""Collect continuous source footage, frames and speech for a boundary review."""

from pathlib import Path
from argparse import Namespace
import re
from tempfile import TemporaryDirectory
from stream_core.batch import progress, run_items, raise_blocked, ITEM_ERRORS
from stream_core.batch_cache import batch_scope, once, cached_json
from stream_core.media_identity import file_identity

from caption_audit import covered_segments
from runtime import RATE, write_json
from rendering import contact_sheet, srt_time
from shorts import FPS, SAMPLES_PER_FRAME, frame_at, seconds, source_details


PREVIEW_CODEC = ('-c:v', 'libx264', '-threads', 4, '-preset', 'veryfast', '-crf', '25',
                 '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '112k', '-movflags', '+faststart')


def excerpt(segments, start, end):
    lines = set()
    for segment in segments:
        a, b = frame_at(segment['start']), frame_at(segment['end'])
        if a >= end or b <= start:
            continue
        left, right = max(a, start), min(b, end)
        text = segment['text']
        words = segment.get('words', [])
        if words and (a < start or b > end):
            text = ' '.join(word.get('text', word.get('word', '')) for word in words
                            if start <= (word['start'] + word['end']) * FPS / 2 < end)
        if text.strip():
            lines.add((left, right, ' '.join(text.split())))
    return ''.join(f'{srt_time(a)}–{srt_time(b)}  {text}\n' for a, b, text in sorted(lines))


def excluded(start, end, cuts):
    spans = []
    cursor = start
    for a, b in cuts:
        if a > cursor:
            spans.append((cursor, a))
        cursor = max(cursor, b)
    if cursor < end:
        spans.append((cursor, end))
    return spans


def trial_preview(runtime, source, info, cuts, target):
    inputs, filters, labels, timeline = [], [], [], []
    position = 0
    for index, (start, end) in enumerate(cuts):
        frames = end - start
        samples = frames * SAMPLES_PER_FRAME
        inputs.extend(('-threads', 2, '-ss', seconds(start), '-t', seconds(frames + 2), '-i', source))
        filters.append(f'[{index}:{info["video_index"]}]fps={FPS}:start_time=0,'
                       f'tpad=stop_mode=clone:stop=1,trim=end_frame={frames},setpts=PTS-STARTPTS,'
                       f'scale=-2:480,setsar=1[v{index}]')
        filters.append(f'[{index}:a:{info["audio_track"]}]aresample={RATE}:async=1:first_pts=0,'
                       f'apad=whole_len={samples},atrim=end_sample={samples},asetpts=PTS-STARTPTS[a{index}]')
        labels.append(f'[v{index}][a{index}]')
        timeline.append({'in': start / FPS, 'out': end / FPS, 'at': position / FPS})
        position += frames
    filters.append(''.join(labels) + f'concat=n={len(cuts)}:v=1:a=1[video][audio]')
    runtime.tools.encode(*inputs, '-filter_complex', ';'.join(filters), '-filter_complex_threads', 2,
                         '-map', '[video]', '-map', '[audio]', '-r', FPS, *PREVIEW_CODEC, target)
    video, audio = runtime.tools.probe(target)['streams']
    audio_duration = runtime.media.stream_duration(audio)
    if int(video['nb_frames']) != position or audio_duration is None or abs(audio_duration * FPS - position) >= 1:
        raise ValueError('Пробная склейка отличается от заданной длины. Сверь границы по исходнику.')
    return {'file': target.name, 'cuts': timeline}


def speaker_excerpt(run: Path | None, start: float, end: float, asr: list[Path]) -> dict:
    """Keep the original time of every reply, including pauses removed by trial_preview."""
    from stream_core import read_json
    from stream_core.agent_context import extract, speech_rows
    if run is not None:
        return extract(run,[(start,end)],['speakers'],{'asr':[p.resolve() for p in asr]})
    # Legacy calls have no authoritative cross-file speaker identity.
    rows=[]
    for path in asr:
        doc=read_json(path)
        rows.extend(speech_rows([doc],[(start,end)],({},doc.get('speaker_turns',[]),None)))
    return dict(complete=False,missing=['speakers'],speakers=sorted(rows,key=lambda x:x['in']))


def collect(args, runtime):
    source = args.source.resolve(strict=True)
    info = once(('source',source,tuple(file_identity(source)),args.audio_track),
                lambda:source_details(runtime,source,args.audio_track))
    if args.start is None or args.end is None or not args.asr:
        raise ValueError('Provide start, end and ASR for each window')
    if args.trial and not args.cut:
        raise ValueError('A trial needs proposed cuts')
    from stream_core.time_bounds import preview_span
    left,right=preview_span(args.start,args.end,info['frames']/FPS)
    start, end = frame_at(left), frame_at(right)
    if not start < end <= info['frames']:
        raise ValueError('Укажи непрерывный диапазон просмотра внутри исходника.')
    cuts = sorted((frame_at(a), frame_at(b)) for a, b in (args.cut or []))
    if any(not start <= a < b <= end for a, b in cuts):
        raise ValueError('Предложенные отрезки должны целиком входить в диапазон просмотра.')
    if args.trial and any(a[1] > b[0] for a, b in zip(cuts, cuts[1:])):
        raise ValueError('Для пробной склейки укажи непересекающиеся отрезки одного варианта.')
    run = getattr(args, 'run', None)
    if run:
        from stream_core.run import open_run,check_input
        check_input(open_run(run),source,args.audio_track)
    transcripts = covered_segments(source, args.audio_track, args.asr, [(start, end)])
    voices = speaker_excerpt(run, start/FPS, end/FPS, args.asr)

    times = set(range(start, end, 4 * FPS))
    times.add(end - 1)
    for cut in cuts:
        for edge in cut:
            times.update(max(start, min(edge + shift, end - 1)) for shift in (-FPS // 2, 0, FPS // 2))
    times = sorted(times)
    folder = args.out.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    preview = folder / 'source-context.mp4'
    runtime.tools.encode('-threads', 3, '-ss', seconds(start), '-i', source, '-t', seconds(end - start),
                         '-map', f'0:{info["video_index"]}', '-map', f'0:a:{args.audio_track}', '-sn', '-dn',
                         '-vf', 'scale=-2:480,fps=30,setsar=1', *PREVIEW_CODEC, preview)
    sheets, frame_checks = [], []
    for index in range(0, len(times), 24):
        name = f'frames-{index // 24 + 1:02d}.jpg'
        frame_checks.extend(contact_sheet(runtime, source, info['video_index'],
                                          [t/FPS for t in times[index:index+24]],folder/name,
                                          window=(start/FPS,end/FPS)))
        sheets.append(name)
    text_files = {}
    for engine, segments in transcripts.items():
        name = f'{engine}.txt'
        (folder / name).write_text(excerpt(segments, start, end), encoding='utf-8')
        text_files[engine] = name

    def span(a, b):
        return {'in': a / FPS, 'out': b / FPS}

    context = {'source': str(source), 'audio_track': args.audio_track, 'window': span(start, end),
               'proposed_cuts': [span(a, b) for a, b in cuts],
               'outside_proposed_cuts': [span(a, b) for a, b in excluded(start, end, cuts)],
               'preview': preview.name, 'sheets': sheets, 'frame_checks': frame_checks, 'transcripts': text_files}
    if (left,right)!=(args.start,args.end):
        context['requested_window']={'in':args.start,'out':args.end}
    context['source_offset']=start/FPS
    context['speakers_file']='speakers.json'
    write_json(folder/context['speakers_file'],voices)
    if args.trial:
        context['trial'] = trial_preview(runtime, source, info, cuts, folder / 'trial-cut.mp4')
    path = folder / 'context.json'
    write_json(path, context)
    if not getattr(args, 'batch', False):
        print(path)
    return path


def collect_windows(args, runtime, windows:list[dict]) -> dict:
    by_id={}
    tasks,errors={},{}
    for index,row in enumerate(windows,1):
        key=row.get('id') if isinstance(row,dict) else None
        if not isinstance(key,str) or not re.fullmatch(r'[\w-]+',key) or Path(key).is_reserved():
            errors[f'row:{index}']=f'Invalid window ID: {key}'
            continue
        by_id.setdefault(key,[]).append(row)
    for key in dict.fromkeys(args.ids or by_id):
        rows=by_id.get(key,[])
        versions=[r.get('version') for r in rows]
        if not rows:
            errors[key]='Missing window'
        elif len(rows)==1:
            tasks[key]=rows[0]
        elif args.versions=='ask' or not all(type(v) is int for v in versions) or len(set(versions))!=len(rows):
            errors[key]=f'Choose an explicit window version: {versions}'
        else:
            for row in sorted(rows,key=lambda x:x['version']):
                if args.versions=='all' or row['version']==max(versions):
                    tasks[f"{key}@v{row['version']}"]=row
    if not tasks and not errors:
        raise ValueError('No windows')
    from collections import Counter
    counts=Counter(key.casefold() for key in tasks)
    for key in list(tasks):
        if counts[key.casefold()]!=1:
            errors[key]='Conflicting window folders'
            del tasks[key]
    out=args.out.resolve()
    out.mkdir(parents=True,exist_ok=False)
    def process(key):
        row=tasks[key]
        options=Namespace(**vars(args))
        options.batch=True
        options.start,options.end=row['start'],row['end']
        options.cut=row.get('cut',[])
        options.trial=row.get('trial',False)
        if 'asr' in row:
            if not isinstance(row['asr'],list):
                raise ValueError('Expected ASR paths')
            options.asr=[Path(row.get('_parent','.'))/p for p in row['asr']]
        if args.run and 'clip' in row and 'version' in row and (args.run/'roles.json').is_file():
            scene=cached_json(args.run/'roles.json')['scenes'].get(row['clip'])
            if scene and scene['version']!=row['version']:
                raise ValueError('Stale window')
        with TemporaryDirectory(dir=out) as tmp:
            options.out=Path(tmp)/'window'
            path=collect(options,runtime)
            data=cached_json(path)
            data.update({k:row[k] for k in ('id','clip','version') if k in row})
            write_json(path,data)
            options.out.rename(out/key)
        return out/key/'context.json'

    with batch_scope(str(args.run or args.source)):
        states=run_items(list(tasks),process,errors=errors,jobs=args.jobs,on_done=progress(len(tasks),verbose=getattr(args,'verbose',False)))
    result=dict(ready={k:str(out/k/'context.json') for k in states if states[k]=='ready'},blocked=errors)
    write_json(out/'index.json',result)
    return result


def context_command(args,runtime):
    if not args.windows and not args.folder:
        return collect(args,runtime)
    if args.start is not None or args.end is not None or args.cut or args.trial or (args.windows and args.folder):
        raise ValueError('Use one input form. Set cuts and trial on individual windows.')
    windows=[]
    failures={}
    for f in args.windows or sorted(args.folder.glob('*.json')):
        try:
            doc=cached_json(f)
            if args.folder and (not isinstance(doc,dict) or 'windows' not in doc):
                continue
            if not isinstance(doc['windows'],list):
                raise ValueError('Expected a list of windows')
            for row in doc['windows']:
                windows.append(dict(row,_parent=str(f.resolve().parent)) if isinstance(row,dict) else row)
        except ITEM_ERRORS as exc:
            failures[str(f)]=str(exc)
    if not windows and failures:
        raise_blocked(failures)
    result=collect_windows(args,runtime,windows)
    if failures:
        result['blocked'].update(failures)
        write_json(args.out/'index.json',result)
    print(args.out/'index.json')
    if args.verbose:
        print(result)
    raise_blocked({**failures,**result['blocked']})
