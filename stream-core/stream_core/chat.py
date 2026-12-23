"""User-provided chat on the original timeline. Image checks are editorial."""
from bisect import bisect_left,bisect_right
from pathlib import Path
import math
from . import read_json
from .layout import validate
from .run import open_run,check_input
from .speakers import index_words
from .time_bounds import preview_span

def _read_chat(path):
    if path is None:
        return [], {'status': 'not_supplied'}
    value = read_json(path)
    if isinstance(value, dict):
        value = value.get('messages')
    if not isinstance(value, list):
        raise ValueError('Chat JSON must contain a messages array with a numeric source time on every entry')
    times = []
    for entry in value:
        time = entry.get('time') if isinstance(entry, dict) else None
        if isinstance(time, bool) or not isinstance(time, (int, float)) or not math.isfinite(time) or time < 0:
            raise ValueError('Every chat message must have a finite nonnegative time in source seconds')
        times.append(float(time))
    return sorted(times), {'status': 'available', 'file': str(path), 'messages': len(times)}



def viewer_bursts(path: Path | None, spans: list[tuple]) -> list[dict]:
    times,_=_read_chat(path)
    groups=[]
    for a,b in sorted(spans):
        for t in times[bisect_left(times,a):bisect_left(times,b)]:
            first=bisect_left(times,max(a,t-.5))
            last=min(bisect_right(times,t+4),bisect_left(times,b))
            baseline=(bisect_left(times,t-.5)-bisect_left(times,t-30.5))*.15
            if last-first < max(2,1.6*baseline):
                continue
            if groups and first<groups[-1][1]:
                groups[-1][1]=max(last,groups[-1][1])
            else:
                groups.append([first,last])
    return [dict(kind='chat_burst',start=times[i],end=times[j-1],
                 evidence=dict(message_count=j-i,times=times[i:j])) for i,j in groups]


def match_chat(run: Path, span: tuple, layout: list[dict], asr: dict, game_log: dict | None) -> list[dict]:
    m=open_run(run)
    check_input(m,asr["source"],asr["audio_track"])
    lo,hi=preview_span(*span,m['duration'])
    messages=[]
    if game_log and game_log.get("source_id")==m["source_id"] and 'offset' in game_log:
        messages=sorted((x['time']+game_log['offset'],x['text']) for x in game_log['messages'])
    output=[]
    for region in validate(layout):
        if not (region.get("confirmed") is True and region.get("screen")=="game"
                and region.get("chat") and region["mode"] not in ("unknown","full")):
            continue
        a,b=max(lo,region['in']),min(hi,region['out'])
        if b<=a:
            continue
        nearby=[text for t,text in messages if a<=t<b]
        spoken=" ".join(t['text'] for t in index_words(asr) if t['start']<b+4 and t['end']>a)
        output.append(dict(span={'in':a,'out':b},text_spoken=spoken,log=nearby,
                           source=m['analysis_source'],region=region['chat'],
                           status='proposed' if nearby else 'unclear'))
    return output
