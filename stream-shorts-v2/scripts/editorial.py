"""Keep the episode selection separate from the editable timeline."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
from stat import S_ISREG
from tempfile import NamedTemporaryFile
from uuid import uuid4

from runtime import read_json, write_json
from stream_core.package import verification_batch
from publication import check_publication
from shorts import FPS, clip_id, frame_at
from stream_core.material_select import check_editorial_fields

SELECTION_VERSION = 2


def nonempty(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{label}: нужен конкретный текст.')
    return value.strip()


def bounds(start, end, frames, label):
    a, b = frame_at(start), frame_at(end)
    if not 0 <= a < b <= frames:
        raise ValueError(f'{label}: неверный диапазон {start}–{end} с.')
    return a, b


def entry(raw):
    if not isinstance(raw,dict) or set(raw) != {'id','purpose'}:
        raise ValueError('Each selection entry needs only id and purpose')
    slug = clip_id(raw['id'])
    return {'id': slug, 'purpose': nonempty(raw['purpose'], f'{slug}, зачем смотреть')}


def selection_hash(data):
    origin = {k: v for k, v in data.items() if k not in ('revisions', 'original_sha256')}
    return sha256(json.dumps(origin, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()


def selection_status(run: Path, selection: dict, key: str) -> str:
    from stream_core.review import check_review, spans_of
    from stream_core.roles import load_card
    from stream_core.run import open_run, check_input
    if key not in active(selection):
        raise ValueError(f'Unknown clip: {key}')
    bound=selection.get('analysis_run_id')
    if not bound:
        return 'ready'
    if not run:
        raise ValueError('Provide --run for this selection')
    meta=open_run(run)
    if bound!=meta['run_id']:
        raise ValueError('Selection belongs to another analysis run')
    check_input(meta,selection['source'],selection['audio_track'])
    if not (run/'roles.json').is_file():
        return 'pending'
    scene=load_card(run,meta)['scenes'].get(key)
    if scene:
        state=check_review(run,key,spans_of(scene['spans']),'selection')
        if state['status']=='ok':
            return 'ready'
    return 'pending'


def freeze(draft, path, source, channel, description_footer, *, run=None, settings=None):
    check_editorial_fields(draft)
    clips = [entry(raw) for raw in draft['clips']]
    if not clips or len({clip['id'] for clip in clips}) != len(clips):
        raise ValueError('Для плана отбора нужны сцены с уникальными ID.')
    data = {'version': SELECTION_VERSION, 'run_id': uuid4().hex, 'source': source['path'], 'frames': source['frames'],
            'audio_track': source['audio_track'], 'channel': channel, 'description_footer': description_footer,
            'clips': clips, 'revisions': []}
    if settings is not None:
        data['publication_settings'] = settings
    if run:
        from stream_core.run import open_run, check_input
        meta=open_run(run)
        check_input(meta,data['source'],data['audio_track'])
        data['analysis_run_id']=meta['run_id']
    data['original_sha256'] = selection_hash(data)
    if run:
        for clip in clips:
            if selection_status(run,data,clip['id'])=='pending':
                print(f"{clip['id']}: pending selection",flush=True)
    try:
        with path.open('x', encoding='utf-8') as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write('\n')
    except FileExistsError:
        raise ValueError(f'План отбора уже существует: {path}. Для пересмотра используй revise.') from None
    if run:
        from stream_core.materials import register
        register(run,dict(path=path.resolve(),kind='selection'))
    print(f'Зафиксирован отбор: {len(clips)} сцен, {path}', flush=True)


def active(data):
    check_editorial_fields(data)
    if data.get('version') != SELECTION_VERSION or not re.fullmatch(r'[0-9a-f]{32}', data.get('run_id', '')):
        raise ValueError('Сначала зафиксируй план отбора командой freeze.')
    if data.get('original_sha256') != selection_hash(data):
        raise ValueError('Первоначальный отбор изменён. Восстанови его и запиши пересмотр через revise.')
    frames = data['frames']
    current = {}
    for raw in data['clips']:
        clip = entry(raw)
        if clip['id'] in current:
            raise ValueError(f'{clip["id"]}: повторный ID сцены в плане отбора.')
        current[clip['id']] = {'number': 1, **clip}
    if not current:
        raise ValueError('План отбора пуст.')
    for change in data['revisions']:
        clip = entry(change['clip'])
        slug = clip['id']
        before = current[slug]
        nonempty(change['reason'], f'{slug}, причина пересмотра')
        bounds(*change['evidence'], frames, f'{slug}, подтверждение в исходнике')
        current[slug] = {'number': before['number'] + 1, **clip}
    return current


def revise(path, draft, reason, start, end):
    lock = path.with_name(path.name + '.lock')
    from stream_core.write_guard import exclusive
    before = read_json(path)
    expected = active(before).get(draft['id'])
    with exclusive(lock):
        data = read_json(path)
        current = active(data)
        if before['run_id'] != data['run_id'] or expected != current.get(draft['id']):
            raise ValueError(f"{draft['id']}: selection changed. Read the current revision.")
        clip = entry(draft)
        if clip['id'] not in current:
            raise ValueError(f'{clip["id"]}: пересмотр возможен для сцены из исходного плана.')
        data['revisions'].append({'clip': clip, 'reason': reason, 'evidence': [start, end]})
        updated = active(data)
        with NamedTemporaryFile(delete=False, dir=path.parent) as handle:
            temp = Path(handle.name)
        try:
            write_json(temp, data)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
        print(f'{clip["id"]}: отбор версии {updated[clip["id"]]["number"]}.', flush=True)


def receipt(data, manifest):
    source = manifest['source']
    if (Path(data['source']) != Path(source['path']) or data['frames'] != source['frames']
            or data['audio_track'] != source['audio_track']):
        raise ValueError('Исходник или звуковая дорожка отличаются от плана отбора.')
    if data.get('channel') != manifest.get('channel'):
        raise ValueError('Название канала отличается от плана отбора.')
    if data.get('description_footer') != manifest.get('description_footer'):
        raise ValueError('Подпись для описания отличается от плана отбора.')
    slug = manifest['id']
    selected = active(data)
    if slug not in selected:
        raise ValueError(f'{slug}: сцена отсутствует в плане отбора.')
    return {'run_id': data['run_id'], 'clip': selected[slug]}


def check_final(run,folder):
    from stream_core.review import require_review,spans_of
    manifest=read_json(folder/'timeline.json')
    key=manifest['id']
    require_review(run,key,spans_of(manifest['cuts'],FPS),'final',movie=folder/(key+'.mp4'),
                           source=manifest['source']['path'],track=manifest['source']['audio_track'],output=manifest)


@verification_batch()
def handoff_files(folder, slug):
    return {
        'mp4': folder / f'{slug}.mp4',
        'premiere': folder / f'{slug}.prproj',
        'metadata': folder / 'publication.txt',
        'edit': folder / 'edit.json',
        'timeline': folder / 'timeline.json',
    }


def handoff_stamps(files):
    stamps = {}
    for path in files.values():
        info = path.stat()
        if not S_ISREG(info.st_mode) or info.st_size <= 0:
            raise ValueError(f'Нет готового файла или файл пуст — {path}')
        stamps[path.name] = [info.st_size, info.st_mtime_ns]
    return stamps


def handoff_rows(catalog, requested):
    rows = catalog.get('rows')
    if (catalog.get('version') != 1 or not isinstance(rows, list) or not rows
            or any(not isinstance(row, dict) or type(row.get('number')) is not int
                   or row['number'] != index for index, row in enumerate(rows, 1))):
        raise ValueError('Укажи файл нумерованной выдачи шортсов из release --handoff.')
    if requested.strip().casefold() == 'all':
        return rows
    numbers = []
    for token in re.split(r'\s*,\s*|\s+', requested.strip()):
        match = re.fullmatch(r'(\d+)(?:[-–](\d+))?', token)
        if not match:
            raise ValueError(f'Некорректный номер или диапазон: {token!r}.')
        first, last = int(match[1]), int(match[2] or match[1])
        if not 1 <= first <= last <= len(rows):
            raise ValueError(f'Нет такого номера в таблице: {token}.')
        numbers.extend(range(first, last + 1))
    if len(set(numbers)) != len(numbers):
        raise ValueError('Каждый номер клипа укажи один раз.')
    return [rows[number - 1] for number in numbers]


def pick_handoff(path, requested, *, cards=False):
    from stream_core.metadata import for_package
    packages = []
    for row in handoff_rows(read_json(path), requested):
        slug = clip_id(row['id'])
        number = row['number']
        path_from_handoff = Path(row['package'])
        folder = path_from_handoff.resolve(strict=True)
        if not path_from_handoff.is_absolute() or folder.parent.name != slug or not re.fullmatch(r'v\d+', folder.name):
            raise ValueError(f'№{number}: укажи точную версию из таблицы.')
        files = handoff_files(folder, slug)
        if any(row['stamps'].get(name) != stamp for name, stamp in handoff_stamps(files).items()):
            raise ValueError(f'№{number}: файл изменился после выдачи. Выпусти проверенную таблицу заново.')
        recipe = read_json(files['edit'])
        timeline = read_json(files['timeline'])
        if recipe['id'] != slug or timeline['id'] != slug:
            raise ValueError(f'№{number}: комплект содержит другой клип.')
        paths = {kind: file.as_posix() for kind, file in files.items()}
        package = dict(number=number, id=slug, files=paths)
        if cards:
            paths["video"] = paths.pop("mp4")
            paths["project"] = paths.pop("premiere")
            captions = folder / "subtitles.srt"
            if captions.is_file():
                paths["captions"] = captions.as_posix()
        else:
            package.update(recipe=recipe, description_footer=timeline.get("description_footer"))
        proposal = for_package(timeline)
        if cards:
            package.update(proposal)
        else:
            package["publication"] = proposal
        packages.append(package)
    return packages


def release(data, report, output_root, handoff=None, *, run=None, runtime_config=None,jobs=2,verbose=False):
    from rendering import check_short

    selected = active(data)
    results = {}
    for row in report['clips']:
        slug = row['id']
        if slug in results or slug not in selected:
            raise ValueError(f'{slug}: в списке выдачи нужен уникальный ID из плана.')
        results[slug] = row
    from stream_core.batch import raise_blocked, run_items, progress

    outcomes, rows, errors = {}, {}, {}

    def process(slug):
        clip = selected[slug]
        if slug not in results:
            raise ValueError('Нет результата проверки этого клипа')
        row = results[slug]
        if 'review' in row:
            raise ValueError(f'{slug}: unsupported per-moment review in release report')
        if run and 'package' not in row and row.get('status') not in ('skipped','blocked'):
            from stream_core.workflow import release_rows
            selected_package=release_rows(run,[slug],require_cover=False)
            if selected_package['blocked']:
                raise ValueError(selected_package['blocked'][slug])
            row=dict(row,package=selected_package['items'][slug]['bundle'])
        if 'package' not in row or row.get('status') in ('skipped', 'blocked'):
            reason = nonempty(row.get('reason'), f'{slug}, причина отсутствия')
            state = row.get('status', 'skipped')
            if state == 'skipped':
                bounds(*row['evidence'], data['frames'], f'{slug}, причина снятия в исходнике')
            elif state != 'blocked':
                raise ValueError(f'{slug}: укажи skipped или blocked.')
            if state == 'blocked':
                raise ValueError(reason)
            outcomes[slug] = state, reason
            return
        folder = Path(row['package']).resolve(strict=True)
        if folder.parent != output_root / slug or not re.fullmatch(r'v\d+', folder.name):
            raise ValueError(f'{slug}: укажи точный путь к версии из строки «Готово».')
        manifest = read_json(folder / 'timeline.json')
        if data.get('analysis_run_id') or handoff:
            from stream_core.package import require_selected
            acceptance=require_selected(folder,slug)
            if data.get('analysis_run_id',acceptance['run_id'])!=acceptance['run_id']:
                raise ValueError('Wrong release run')
            if run:
                from stream_core.material_select import resolve
                choice=resolve(run,slug,'release','package')
                if choice.get('decision')!=acceptance['decision']:
                    raise ValueError('Choose the explicitly accepted version')
        elif run:
            check_final(run,folder)
        revision=data
        if data.get('analysis_run_id') or handoff:
            number=manifest['editorial']['clip']['number']
            if not 1<=number<=clip['number']:
                raise ValueError('Unknown selection revision')
            revisions=[r for r in data['revisions'] if r['clip']['id']==slug]
            revision=dict(data,revisions=revisions[:number-1])
            clip=active(revision)[slug]
        expected = {'run_id': data['run_id'], 'clip': clip}
        if receipt(revision, manifest) != expected or manifest.get('editorial') != expected:
            raise ValueError(f'{slug}: пакет из другого прогона или старой редакции плана.')
        check_short(folder, slug, manifest, runtime_config)
        check_publication(folder, manifest)
        if handoff:
            stamps = handoff_stamps(handoff_files(folder, slug))
            rows[slug]={'id': slug, 'package': folder.as_posix(), 'stamps': stamps}
        outcomes[slug] = 'ready', folder

        return folder

    run_items(list(selected), process, errors=errors, jobs=jobs, on_done=progress(len(selected),verbose=verbose))
    rows=[dict(rows[k],number=i) for i,k in enumerate((key for key in selected if key in rows),1)]
    errors={key:errors[key] for key in selected if key in errors}
    outcomes.update({slug: ('blocked', reason) for slug, reason in errors.items()})
    if handoff and rows:
        snapshot = {'version': 1, 'run_id': data['run_id'], 'rows': rows}
        try:
            with handoff.open('x', encoding='utf-8') as handle:
                json.dump(snapshot, handle, ensure_ascii=False, indent=2)
                handle.write('\n')
        except FileExistsError:
            if read_json(handoff) != snapshot:
                raise ValueError('Нумерованная выдача изменилась. Сохрани новый файл --handoff.') from None
        print(f'Передача в публикацию: {handoff}', flush=True)
    for slug in selected:
        state, detail = outcomes[slug]
        print(f'{state} {slug}: {detail}', flush=True)
    totals = Counter(state for state, _ in outcomes.values())
    print(f'Готово {totals["ready"]}, снято {totals["skipped"]}, заблокировано {totals["blocked"]}.', flush=True)
    raise_blocked(errors)
