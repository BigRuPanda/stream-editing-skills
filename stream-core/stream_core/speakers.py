"""Build a sparse review index. Never identify a person from diarization alone."""
from collections import Counter
import math


def index_words(asr):
    n=0
    for i,seg in enumerate(asr['segments']):
        for j,w in enumerate(seg.get('words') or [seg]):
            n+=1
            yield {**w,'id':f'w{n}','segment':i,'position':j}


def summarize(asr: dict, spans: list[tuple], *, events: list[dict], pad: float=5.0) -> dict:
    if not math.isfinite(pad) or pad<0:
        raise ValueError("Invalid context length")
    origin=asr.get("offset",0)
    end=origin+asr["duration"]
    words=list(index_words(asr))
    utterances=asr.get('speaker_utterances')
    warnings=[]
    if utterances is None:
        utterances=words
        warnings.append("Нет диаризации. Роли не определены, проверьте исходные реплики.")
    counts=Counter(x.get('speaker') for x in utterances if x.get('speaker'))
    seconds=Counter()
    for x in utterances:
        if x.get('speaker'):
            seconds[x['speaker']]+=x['end']-x['start']
    frequent=counts.most_common(1)[0][0] if counts else None
    markers=[]
    def include(a,b,reason,padding=pad):
        left,right=max(origin,a-padding),min(end,b+padding)
        if left<right:
            markers.append((left,right,reason))

    previous=None
    for i,x in enumerate(utterances):
        label=x.get('speaker')
        a,b=x['start'],x['end']
        if not label:
            include(a,b,'unknown')
        elif label!=frequent or counts[label]<=2:
            include(a,b,'other_voice')
        if x.get('speaker_overlap'):
            include(a,b,'overlap')
        if previous and label!=previous:
            include(a,a,'change')
        previous=label
    for w in words:
        if w.get('speaker_overlap'):
            include(w['start'],w['end'],'overlap')
    for e in events:
        if e['kind'] in {'source_change','context_change','voice_change','quote','reply','reaction'}:
            include(e['start'],e.get('end',e['start']),e['kind'])
    for a,b in spans:
        if not origin<=a<b<=end:
            raise ValueError("Review extension outside recording")
        include(a,b,'extended',0)
    windows=[]
    for a,b,k in sorted(markers):
        if windows and a<=windows[-1]['out']:
            w=windows[-1]
            w['out']=max(w['out'],b)
            if k not in w['reasons']:
                w['reasons'].append(k)
        else:
            windows.append({'in':a,'out':b,'reasons':[k],'role':'unknown','utterance_ids':[],'word_ids':[]})
    for rows,key,prefix in ((utterances,'utterance_ids','u'),(words,'word_ids','w')):
        cursor=0
        for n,x in sorted(enumerate(rows,1),key=lambda p:p[1]['start']):
            while cursor<len(windows) and x['start']>=windows[cursor]['out']:
                cursor+=1
            j=cursor
            while j<len(windows) and windows[j]['in']<x['end']:
                windows[j][key].append(prefix+str(n))
                j+=1
    return dict(counts=dict(counts),seconds=dict(seconds),frequent_label=frequent,windows=windows,
                warnings=warnings,word_count=len(words),utterance_count=len(utterances),
                overlap_ids=[x['id'] for x in words if x.get('speaker_overlap')])
