"""Find subtitle omissions, speech pauses, and cuts that need an audio review."""

from collections import defaultdict
import json
from pathlib import Path

from stream_core.batch_cache import cached_json as read_json, once
from shorts import FPS, frame_at, source_details, spoken_captions


WORD_MARGIN = 5 / FPS
FULL_GAP_COVERAGE = 2 * FPS


def first_gap(start, end, intervals):
    position = start
    for left, right in intervals:
        if right <= position:
            continue
        if left > position:
            return position, min(left, end)
        position = right
        if position >= end:
            return None
    return position, end


def ranges(items):
    return sorted((frame_at(item['in']), frame_at(item['out'])) for item in items)


def gaps(segments, cuts, captions):
    uncovered = []
    for cut_index, (a, b) in enumerate(cuts):
        words = []
        for segment in segments:
            if segment['end'] * FPS <= a or segment['start'] * FPS >= b:
                continue
            for word in segment.get('words', []):
                start, end = frame_at(word['start']), frame_at(word['end'])
                center = (start + end) / 2
                if a <= center < b and not any(left <= center < right for left, right in captions):
                    words.append((max(a, start), min(b, end), word.get('text', word.get('word', ''))))
        last = None
        for start, end, text in sorted(set(words)):
            if not text.strip() or start >= end:
                continue
            if last is None or start > last['end'] + round(FPS * .6):
                last = {'cut': cut_index + 1, 'start': start, 'end': end, 'words': []}
                uncovered.append(last)
            last['end'] = max(end, last['end'])
            last['words'].append(text)
    return [{'cut': item['cut'], 'in': item['start'] / FPS, 'out': item['end'] / FPS,
             'text': ' '.join(item['words'])} for item in uncovered]


def covered_segments(source, audio_track, paths, intervals):
    by_engine = defaultdict(list)
    for path in paths:
        transcript = read_json(path)
        if transcript.get('engine') != 'gigaam':
            raise ValueError(f'Для проверки монтажа передай расшифровку GigaAM: {path}')
        if Path(transcript['source']).resolve() != source or transcript.get('audio_track', 0) != audio_track:
            raise ValueError(f'Расшифровка относится к другому исходнику или дорожке: {path}')
        by_engine[transcript['engine']].append(transcript)
    result = {}
    for engine, documents in by_engine.items():
        coverage = ranges([r for doc in documents for r in doc['ranges']])
        for start, end in intervals:
            missing = first_gap(start, end, coverage)
            if missing:
                raise ValueError(f'{engine}: добавь расшифровку отрезка {missing[0]/FPS:.3f}–{missing[1]/FPS:.3f} с.')
        result[engine] = [segment for doc in documents for segment in doc['segments']]
    return result


def audit(args, *, emit=True):
    source = args.source.resolve(strict=True)
    recipe = read_json(args.plan)
    cuts = ranges(recipe['cuts'])
    captions = [(frame_at(a), frame_at(b)) for a, b, *_ in spoken_captions(recipe)]
    transcripts = covered_segments(source, args.audio_track, args.asr, cuts)
    result = {engine: gaps(segments, cuts, captions) for engine, segments in transcripts.items()}
    if emit:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def merge(intervals):
    result = []
    for start, end in sorted(intervals):
        if start >= end:
            continue
        if result and result[-1][1] >= start:
            result[-1] = (result[-1][0], max(end, result[-1][1]))
        else:
            result.append((start, end))
    return result


def timed_words(segments):
    for segment in segments:
        for word in segment.get('words') or [segment]:
            text = word.get('text', word.get('word', '')).strip()
            if text and word['start'] < word['end']:
                yield word['start'], word['end'], text


def pause_candidates(transcripts, cuts):
    speech = merge((frame_at(start), frame_at(end))
                   for segments in transcripts.values() for start, end, _ in timed_words(segments))
    result = []
    for a, b in merge(cuts):
        present = [(max(a, start), min(b, end)) for start, end in speech if start < b and end > a]
        # Shorter gaps can still be edited. This threshold only limits the review list.
        for (_, end), (start, _) in zip(present, present[1:]):
            if start - end >= round(.3 * FPS):
                result.append({'in': end / FPS, 'out': start / FPS, 'seconds': (start - end) / FPS})
    return result


def audit_pauses(args, *, emit=True):
    source = args.source.resolve(strict=True)
    cuts = ranges(read_json(args.plan)['cuts'])
    transcripts = covered_segments(source, args.audio_track, args.asr, cuts)
    result = pause_candidates(transcripts, cuts)
    if emit:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def cut_edges(cuts):
    yield None, cuts[0][0], 0
    at = 0
    for i, (start, end) in enumerate(cuts, 1):
        at += end - start
        yield end, cuts[i][0] if i < len(cuts) else None, at


def words_at_cut(words, left, right, total):
    edges = [point / FPS for point in (left, right) if point is not None and 0 < point < total]
    removed = (left / FPS, right / FPS) if left is not None and right is not None else None
    evidence = []
    for a, b, text in words:
        if any(a < point < b for point in edges):
            reason = 'crosses-edge'
        elif removed and max(a, removed[0]) < min(b, removed[1]):
            reason = 'inside-gap'
        elif any(min(abs(a - point), abs(b - point)) <= WORD_MARGIN for point in edges):
            reason = 'near-edge'
        else:
            continue
        evidence.append({'in': a, 'out': b, 'text': text, 'reason': reason})
    return evidence


def audit_cuts(args, runtime, *, emit=True, session=None):
    recipe = read_json(args.plan)
    key = recipe.get('id', 'draft')
    if getattr(args, 'run', None):
        from stream_core.recheck import review_files
    source = args.source.resolve(strict=True)
    from stream_core.media_identity import file_identity
    total = once(('source',source,tuple(file_identity(source)),args.audio_track),
                 lambda:source_details(runtime,source,args.audio_track))['frames']
    cuts = [(frame_at(item['in']), frame_at(item['out'])) for item in recipe['cuts']]
    if not cuts or any(not 0 <= a < b <= total for a, b in cuts) or any(
            left[1] > right[0] for left, right in zip(cuts, cuts[1:])):
        raise ValueError('Укажи непересекающиеся отрезки в порядке исходника.')

    edges = list(cut_edges(cuts))
    context = FPS // 2
    windows = []
    for left, right, _ in edges:
        for point in (left, right):
            if point is not None:
                windows.append((max(0, point - context), min(total, point + context)))
        if left is not None and right is not None and 0 < right - left <= FULL_GAP_COVERAGE:
            windows.append((left, right))
    transcripts = covered_segments(source, args.audio_track, args.asr, merge(windows))
    words = {engine: sorted(set(timed_words(segments))) for engine, segments in transcripts.items()}

    checks = []
    for left, right, at in edges:
        evidence = {} if left == right else {
            engine: words_at_cut(items, left, right, total) for engine, items in words.items()}
        status = 'continuous' if left == right else 'review' if any(evidence.values()) else 'clear'
        checks.append({'source_out': left / FPS if left is not None else None,
                       'source_in': right / FPS if right is not None else None,
                       'at': at / FPS, 'status': status, 'evidence': evidence})
    if getattr(args,'run',None):
        report=review_files(args,[(a/FPS,b/FPS) for a,b in cuts],[],key,session=session)
        for check,reviewed in zip(checks,report['checks'],strict=True):
            if reviewed['status']=='review':
                check['status']='review'
                check['review']=reviewed
    result = {'clip': recipe.get('id'), 'checks': checks}
    if getattr(args,'run',None):
        result['attempt']=report['attempt']
    if emit:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return result
