"""Check speech and editorial evidence around proposed cuts."""
from bisect import bisect_left, bisect_right
from fractions import Fraction
from itertools import accumulate
from .speakers import index_words
from .roles import resolve
from .events import observations, confirmed


def crossing_edges(events: list[dict], points: list[float]) -> set[float]:
    """Original half-open times. A peak ending at a cut belongs to its left."""
    edges=sorted(set(points))
    result=set()
    for event in events:
        if event['kind']=='audio_spike':
            start=bisect_left(edges,event['start'])
            end=bisect_left(edges,event.get('end',event['start']))
            result.update(edges[start:end])
    return result


REPEAT_REASONS={'truncated','voice_change','uncertain_voice','profanity',
                'exclamation','speech_inside','unrecognized_speech','pause'}


def assess(asr: dict, gaps: list[tuple], events: list[dict], roles: dict) -> list[dict]:
    return assess_on_grid(asr, gaps, events, roles, 60)


def rounded_contact(word, boundary, fps):
    start, end = word['start'], word['end']
    if not start < boundary < end:
        return None
    # Highlights converts decimal source times to exact fractions before rounding.
    if isinstance(fps, Fraction):
        start, end = Fraction(str(start)), Fraction(str(end))
    at_start = float(round(start * fps) / fps) == boundary
    at_end = float(round(end * fps) / fps) == boundary
    # When both endpoints round to the boundary, the word is still evidence.
    if at_start != at_end:
        return 'start' if at_start else 'end'
    return None


def overlaps_gap(word, a, b, fps):
    start, end = word['start'], word['end']
    if start >= b or end <= a:
        return False
    # A boundary rounded to the word's endpoint doesn't omit the word.
    # Preserve a word wholly in the gap, even if it is shorter than one frame.
    if start <= a and end >= b:
        return True
    return rounded_contact(word, a, fps) != 'end' and rounded_contact(word, b, fps) != 'start'


def assess_on_grid(asr, gaps, events, roles, fps):
    words=sorted(index_words(asr),key=lambda w:w['start'])
    starts=[w['start'] for w in words]
    ends=list(accumulate((w['end'] for w in words),max))
    ordered=sorted(observations(events),key=lambda e:e['start'])
    # A window starts its word numbering at 1. Join it to the full transcript
    # only on exact evidence. Ambiguous coincident speech stays unresolved.
    indexed={}
    for wid,w in roles.get('words',{}).items():
        key=(w['in'],w['out'],w.get('text'))
        indexed[key]=wid if key not in indexed else None
    out=[]
    spikes=crossing_edges(events,[t for pair in gaps for t in pair])
    for a,b in gaps:
        if not 0<=a<b:
            raise ValueError("Invalid pause")
        i=bisect_left(starts,a)
        j=bisect_left(starts,b)
        first_overlap=bisect_right(ends,a,hi=i)
        near=words[min(first_overlap,max(0,i-1)):j+1]
        reasons=set()
        after=None
        for e in ordered:
            if e['start']>=b:
                after=e
                break
            if e.get('end',e['start'])<=a and e['start']<a:
                continue
            for kind in {e['kind'], *e.get('kinds', [])}:
                if kind in {'music','laughter','exclamation','waiting','idle'} and not confirmed(e):
                    continue
                if kind not in ('speech','audio_spike','chat_burst'):
                    reasons.add(kind)
        for w in near:
            if overlaps_gap(w,a,b,fps):
                reasons.add('speech_inside')
            if w['end']-w['start']<=.080001 and min(abs(w['end']-a),abs(w['start']-b))<=5/60:
                reasons.add('short_word')
            if w.get('speaker_overlap') or ('speaker' in w and w['speaker'] is None):
                reasons.add('uncertain_voice')
            global_id=indexed.get((w['start'],w['end'],w['text']))
            if global_id:
                for entry in resolve(roles,global_id):
                    if entry['status']=='proposed':
                        reasons.add('uncertain_voice')
        following=j
        while following>i and rounded_contact(words[following-1],b,fps)=='start':
            following-=1
        if i and following<len(words) and words[i-1].get("speaker")!=words[following].get("speaker"):
            reasons.add('voice_change')
        if (a in spikes or b in spikes) and 'speech_inside' not in reasons:
            reasons.add('sound_without_words')
        repeat=bool(reasons & REPEAT_REASONS or 'sound_without_words' in reasons)
        if not reasons:
            reasons.add('no_evidence')
        out.append({'in':a,'out':b,'reasons':sorted(reasons),'repeat':repeat,'auto_cut':False,
                    'context':near[:2]+(near[-2:] if len(near)>3 else near[2:]),
                    'next_event':after})
    return out
