"""Map reviewed captions and active words onto the final video clock."""

from bisect import bisect_left
from difflib import SequenceMatcher
from itertools import pairwise
import re


SHORT_WORD_GAP = .24
MAX_PHRASE_GAP_FRAMES = 2
WORD_FORMS = {
    'але': ('алло',),
    'бэйби': ('baby',),
    'элдер': ('elder',),
    'f5': ('пять',),
    'нифига': ('ни', 'фига'),
    'нихрена': ('ни', 'хрена'),
    'редбул': ('red', 'bull'),
    'робоголос': ('робо', 'голос'),
    'че': ('что',),
    'э': ('эй',),
    'фу': ('фух',),
}


def spoken_captions(recipe):
    for row in recipe.get('captions', []):
        if len(row) not in (3, 4):
            raise ValueError('A caption needs start, end, text and optional reviewed word timings.')
        start, end, text = row[:3]
        clean = re.sub(r'\[[^\]]*\]', '', text)
        if clean != text:
            clean = '\n'.join(re.sub(r' +([,.!?…:;])', r'\1', ' '.join(line.split()))
                              for line in clean.splitlines() if line.strip())
            if not any(char.isalnum() for char in clean):
                continue
        if clean.strip():
            spoken = [start, end, clean.strip(), *row[3:]]
            if len(spoken) == 4 and isinstance(spoken[3], dict):
                patch_spans(spoken, word_indices(spoken[2]))
            yield spoken


def match_text(text):
    return ''.join(char for char in text.casefold().replace('ё', 'е') if char.isalnum())


def display_phrases(recipe, cuts, frame_at):
    """Keep the original word-clock rows, with shared display bounds for SRT and picture."""
    phrases = sorted(((frame_at(row[0]), frame_at(row[1]), row) for row in spoken_captions(recipe)),
                     key=lambda item: item[:2])
    visible = []
    for start, end, row in phrases:
        kept = [c for c in cuts if max(c['in'], start) < min(c['out'], end)]
        if kept:
            visible.append((start, end, row, kept))
    for i, (start, end, row, kept) in enumerate(visible):
        if i + 1 < len(visible):
            following = visible[i + 1][0]
            if 0 < following - end <= MAX_PHRASE_GAP_FRAMES and following < kept[-1]['out']:
                end = following
        yield start, end, row, kept


def word_units(text):
    for token in re.findall(r'[^\W_]+', text):
        key = match_text(token)
        yield from WORD_FORMS.get(key, (key,))


def model_words(transcript):
    spans = set()
    for segment in transcript.get('segments', []):
        for word in segment.get('words', []):
            units = list(word_units(word['text']))
            start, end = word['start'], word['end']
            if not units or end <= start:
                continue
            step = (end - start) / len(units)
            for index, key in enumerate(units):
                a = start + step * index
                b = end if index == len(units) - 1 else a + step
                spans.add(((a + b) / 2, a, b, key))
    return sorted(spans)


def aligned_words(tokens, words, times, start, end):
    left = bisect_left(times, start - .075)
    right = bisect_left(times, end)
    matches = SequenceMatcher(None, [key for _, key in tokens],
                              [row[3] for row in words[left:right]], autojunk=False)
    aligned = {}
    for a, b, length in matches.get_matching_blocks():
        for shift in range(length):
            index = tokens[a + shift][0]
            position = left + b + shift
            first = aligned.get(index, (position, position))[0]
            aligned[index] = (first, position)
    return aligned


def word_indices(text):
    return [i for i, token in enumerate(text.split()) if match_text(token)]


def check_span_order(spans, text):
    if any(a[1] > b[0] or a[2] >= b[2] for a, b in pairwise(spans)):
        raise ValueError(f'Reviewed caption words overlap or are out of order: {text}')


def reviewed_spans(row, entries, indices):
    start, end, text = row[:3]
    spans = []
    for index, a, b in entries:
        if type(index) is not int or index not in indices or not start <= a < b <= end:
            raise ValueError(f'Caption word {index!r} is outside its phrase: {text}')
        spans.append((a, b, index))
    spans.sort()
    check_span_order(spans, text)
    return spans


def patch_spans(row, indices):
    patch = row[3]
    if patch.keys() != {'patch'} or not isinstance(patch['patch'], list):
        raise ValueError('A caption word patch needs a list of [index, start, end] entries.')
    for entry in patch['patch']:
        if (not isinstance(entry, (list, tuple)) or len(entry) != 3
                or any(type(time) not in (int, float) for time in entry[1:])):
            raise ValueError('A caption word patch needs numeric start and end times for each index.')
    return reviewed_spans(row, patch['patch'], indices)


def word_spans(row, words, times):
    start, end, text = row[:3]
    tokens = [(i, unit) for i, token in enumerate(text.split()) for unit in word_units(token)]
    indices = list(dict.fromkeys(index for index, _ in tokens))
    if len(row) == 4 and not isinstance(row[3], dict):
        return reviewed_spans(row, row[3], indices), []
    aligned = aligned_words(tokens, words, times, start, end)
    timing = {index: (max(start, words[first][1]), min(end, words[last][2]))
              for index, (first, last) in aligned.items()}
    timing = {index: span for index, span in timing.items() if span[0] < span[1]}
    anchors = [pos for pos, index in enumerate(indices) if index in timing]
    review = []
    for left, right in pairwise([-1, *anchors, len(indices)]):
        missing = indices[left + 1:right]
        if not missing:
            continue
        a = timing[indices[left]][1] if left >= 0 else start
        b = timing[indices[right]][0] if right < len(indices) else end
        if left >= 0 and right < len(indices) and 0 < b - a <= SHORT_WORD_GAP:
            step = (b - a) / len(missing)
            for pos, index in enumerate(missing):
                first = a + pos * step
                last = b if pos == len(missing) - 1 else a + (pos + 1) * step
                timing[index] = (first, last)
                review.append((first, last, index, 'estimated'))
        else:
            if a >= b:
                a, b = start, end
            review.extend((a, b, index, 'unmatched') for index in missing)

    patches = patch_spans(row, indices) if len(row) == 4 else []
    corrected = {index: (a, b) for a, b, index in patches}
    timing.update(corrected)
    spans = [(*timing[index], index) for index in indices if index in timing]
    if corrected:
        check_span_order(spans, text)
        review = [issue for issue in review if issue[2] not in corrected]
    return spans, review


def retained_runs(cuts):
    runs = []
    for cut in cuts:
        start, end, at = cut['in'], cut['out'], cut['at']
        if runs and runs[-1][1] == start and runs[-1][2] + start - runs[-1][0] == at:
            runs[-1][1] = end
        else:
            runs.append([start, end, at])
    return runs


def frame_spans(spans, start, end, frame_at):
    """Keep spoken words in this cut, then hold each accent to the next onset or phrase end."""
    onsets, overflow = [], []
    next_free = start
    for a, _, index in spans:
        first = max(next_free, min(end - 1, frame_at(a)))
        if first >= end:
            overflow.append((end - 1, end, index, 'frame-limit'))
            continue
        onsets.append((first, index))
        next_free = first + 1
    return [(first, following, index) for (first, index), (following, _) in
            pairwise([*onsets, (end, None)])], overflow


def caption_graphics(recipe, cuts, transcripts, frame_at, *, review=None):
    transcript = next((item for item in transcripts if item.get('engine') == 'gigaam'), {})
    words = model_words(transcript)
    times = [word[0] for word in words]
    cues = []
    runs = retained_runs(cuts)
    fps = frame_at(1)
    for first, last, row, kept in display_phrases(recipe, cuts, frame_at):
        # A phrase can span a webcam layout change. Anchor it to the common
        # visible part of all involved game panels for the whole phrase.
        top = min(c['game'][1][1] for c in kept)
        text = row[2]
        spans, issues = word_spans(row, words, times)
        phrase_cue_start = len(cues)
        for start, end, at in runs:
            a, b = max(first, start), min(last, end)
            if a >= b:
                continue
            offset = at - start
            # Test speech against the edit before rounding it to a display frame.
            audible = (span for span in spans if span[0] < end / fps and span[1] > start / fps)
            fitted, overflow = frame_spans(audible, a, b, frame_at)
            cursor = a
            for left, right, index in [*fitted, (b, b, None)]:
                if cursor < left:
                    cues.append({'in': cursor + offset, 'out': left + offset, 'top': top,
                                 'text': text, 'active': None})
                if left < right:
                    if (len(cues) > phrase_cue_start and cues[-1]['out'] == left + offset
                            and cues[-1]['active'] == index):
                        # The same spoken word can survive on both sides of an edit.
                        cues[-1]['out'] = right + offset
                    else:
                        cues.append({'in': left + offset, 'out': right + offset, 'top': top,
                                     'text': text, 'active': index})
                cursor = right
            if review is not None:
                tokens = text.split()
                intervals = [(frame_at(left), frame_at(right), index, reason) for left, right, index, reason in issues]
                for left, right, index, reason in [*intervals, *overflow]:
                    left, right = max(a, left), min(b, right)
                    if left < right:
                        review.append({'in': left + offset, 'out': right + offset, 'word': tokens[index],
                                       'reason': reason})
    if any(left['out'] > right['in'] for left, right in pairwise(cues)):
        raise ValueError('Caption graphics overlap on the edited timeline.')
    return cues


def hook_cues(hook, cuts, frames, frame_at):
    if hook is None:
        return []
    text = hook.get('text')
    position = hook.get('position', 'top')
    style = hook.get('style', 'badge')
    accent = hook.get('accent_last_word', False)
    typeface = hook.get('typeface')
    animation = hook.get('animation')
    if not isinstance(text, str) or not text.strip() or len(text.splitlines()) != 1:
        raise ValueError('The on-screen hook must contain one line of text.')
    if position not in ('top', 'middle', 'bottom'):
        raise ValueError('Hook position must be top, middle or bottom.')
    if style not in ('badge', 'outline') or type(accent) is not bool or (accent and style != 'outline'):
        raise ValueError('Choose badge or outline. Accent is a boolean option for outline.')
    if typeface not in (None, 'headline') or (typeface and style != 'outline'):
        raise ValueError('The headline typeface is available with the outline style.')
    if animation not in (None, 'rise-fade'):
        raise ValueError('The hook animation must be rise-fade.')
    appearance = {'style': style, 'accent_last_word': accent} if style == 'outline' else {}
    if typeface:
        appearance['typeface'] = typeface
    end = min(frames, frame_at(hook.get('duration', 2)))
    if end <= 0:
        raise ValueError('Hook duration must be positive.')
    if animation:
        appearance.update(animation=animation, animation_frames=end)
    cues = []
    for cut in cuts:
        start = cut['at']
        if start >= end:
            break
        last = min(end, start + cut['out'] - cut['in'])
        top = cut['game'][1][1]
        if cues and top == cues[-1]['top']:
            cues[-1]['out'] = last
        else:
            cues.append({'in': start, 'out': last, 'top': top, 'position': position,
                         'text': text.strip(), **appearance})
    return cues
