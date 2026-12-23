"""Versioned editorial decisions. Only the run lead applies proposals."""
from pathlib import Path
from uuid import uuid4
from .write_guard import exclusive

from . import read_json,write_json
from .run import open_run,check_input
from .speakers import index_words
from .media_identity import file_identity


ROLES={'streamer','streamer_character','participant','player','game','donation','unknown'}


def resolve(card: dict, word_id: str) -> list[dict]:
    word=card['words'][word_id]
    choices=card['intervals'].get(word_id,[])
    if not choices and word['speaker'] and not word['overlap']:
        choices=card['defaults'].get(word['speaker'],[])
    if choices:
        return choices
    return [dict(role='unknown',status='unclear',person_id=None,evidence='unassigned')]


def locked(run):
    return exclusive(run/'roles.lock')


def load_card(run,m):
    summary=read_json(run/'speaker-summary.json')
    source=Path(summary['asr'])
    if summary['run_id']!=m['run_id'] or file_identity(source)!=summary['asr_id']:
        raise ValueError("Stale speaker index")
    path=run/'roles.json'
    if path.exists():
        card=read_json(path)
        if any(card[k]!=m[k] for k in ('run_id','source_id','audio_track','owner')) or card['asr_id']!=summary['asr_id']:
            raise ValueError("Rebuild decisions for this transcript")
        return card
    doc=read_json(source)
    check_input(m,doc['source'],doc['audio_track'])
    words={w['id']:{'speaker':w.get('speaker'),'overlap':w.get('speaker_overlap',False),
                    'in':w['start'],'out':w['end'],'segment':w['segment'],'position':w['position'],'text':w['text']}
           for w in index_words(doc)}
    return {**{k:m[k] for k in ('run_id','source_id','audio_track','owner')},
            'version':0,'asr_id':summary['asr_id'],'defaults':{},'intervals':{},'affected':[],
            'scenes':{},'history':[],'words':words}


def apply_changes(run: Path, proposal: dict, *, owner: str) -> dict:
    run=Path(run)
    m=open_run(run)
    if owner!=m['owner'] or any(proposal.get(k)!=m[k] for k in ('run_id','source_id','audio_track')):
        raise ValueError("Wrong run, source, track or owner")
    with locked(run):
        card=load_card(run,m)
        changes=proposal["changes"]
        if proposal['base_version']!=card['version']:
            conflict=dict(status='conflict',version=card['version'],proposal=proposal,
                          current=card['history'][max(0,proposal['base_version']):])
            output=run/'conflicts'/f'{uuid4().hex}.json'
            write_json(output,conflict)
            return dict(conflict,path=str(output))
        version=card['version']+1
        affected=set()
        for scene in proposal.get('scenes',[]):
            if not scene['spans'] or any(not 0<=s['in']<s['out']<=m['duration'] for s in scene['spans']):
                raise ValueError("Invalid scene bounds")
            if card['scenes'].get(scene['id'],{}).get('spans')!=scene['spans']:
                affected.add(scene['id'])
                card['scenes'][scene['id']]={**scene,'version':version}
        if not set(proposal['scene_ids'])<=card['scenes'].keys():
            raise ValueError("Unregistered scene")
        updates={'defaults':{},'intervals':{}}
        for change in changes:
            if change['role'] not in ROLES or change['status'] not in ('confirmed','proposed','unclear'):
                raise ValueError('Invalid role/status')
            if not change['evidence'].strip():
                raise ValueError("Explain each role decision")
            if change['role'] in ('streamer','streamer_character','participant') and not change.get('person_id'):
                raise ValueError("Missing local participant ID")
            entry={**change,'version':version}
            ids=change['word_ids']
            if ids:
                for wid in ids:
                    w=card['words'][wid]
                    decisions=updates['intervals'].setdefault(wid,[])
                    if decisions and not w['overlap']:
                        raise ValueError('Multiple decisions for a single voice')
                    decisions.append({**entry,'in':w['in'],'out':w['out'],'speaker':w['speaker']})
            else:
                label=change['speaker']
                if not label or not any(w['speaker']==label for w in card['words'].values()):
                    raise ValueError("Unknown speaker label")
                if label in updates['defaults']:
                    raise ValueError('Duplicate default rule')
                updates['defaults'][label]=[entry]
        for kind,batch in updates.items():
            for key,rows in batch.items():
                previous=card[kind].get(key,[])
                if previous and not proposal.get('reason','').strip():
                    raise ValueError("Changing an earlier decision requires a reason")
                card[kind][key]=rows
        touched=[w for wid,w in card['words'].items() if wid in updates['intervals']
                 or (w['speaker'] in updates['defaults'] and wid not in card['intervals'])]
        for key,scene in card['scenes'].items():
            if any(w['in']<s['out'] and w['out']>s['in'] for w in touched for s in scene["spans"]):
                affected.add(key)
                scene['version']=version
        card.update(version=version,affected=sorted(affected),status='ok')
        card['history'].append(dict(version=version,proposal=proposal,affected=sorted(affected)))
        write_json(run/'roles.json',card)
        return card
