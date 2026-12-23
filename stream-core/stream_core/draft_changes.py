"""Versioned evidence for changes to a long-form episode. Call writers under roles.locked."""
from collections import Counter
from fractions import Fraction
import hashlib
from pathlib import Path

from . import read_json, write_json
from .review import evidence_digest, input_digest, _file
from .recheck import current_review


def diff(previous: dict, current: dict) -> dict:
    same = all(previous.get(k)==current.get(k) for k in ('run_id','id'))
    old = previous.get('edges',[]) if same else []
    new = current['edges']
    counts = Counter(old)
    unique = {key:i for i,key in enumerate(old) if counts[key]==1}
    now = Counter(new)
    reuse = {str(i):unique[key] for i,key in enumerate(new) if key in unique and now[key]==1}
    return dict(reuse=reuse, pending=[i for i in range(len(new)) if str(i) not in reuse],
                removed=sorted(set(range(len(old)))-set(reuse.values())))


def folder(run,key):
    return _file(run,key).with_suffix('')


def version_dir(run, report):
    v=report['scene_version']
    if type(v) is not int or v<1:
        raise ValueError('Register this episode version before checking it')
    path=folder(run,report['scene_id'])/str(v)
    if report.get('attempt') and report.get('attempt_scoped'):
        return path/report['attempt']
    return path


def _last(run,key,stamp=None):
    root=folder(run,key)
    path=root/'last.json'
    if stamp is None:
        if not path.is_file():
            return {}
        stamp=read_json(path)['hash']
    if not isinstance(stamp,str) or len(stamp)!=64 or set(stamp)-set('0123456789abcdef'):
        return {}
    snap=root/'accepted'/(stamp+'.json')
    if not snap.is_file():
        return {}
    data=read_json(snap)
    return data if evidence_digest(data)==stamp else {}


def transition_key(item):
    # Absolute draft positions change on an unrelated insertion. Preserve the actual envelope.
    cut=item.get('cut',0)
    return {k:(v-cut if k in ('at','cut','end','fade_end') else v) for k,v in item.items()}


def _edge_keys(m,report,docs,events,card,episode,plan):
    edges=[]
    cuts=report['cuts']
    for i,check in enumerate(report['checks']):
        adjacent=cuts[max(i-1,0):i+1]
        left,right=adjacent[0][0],adjacent[-1][1]
        moves=[r for r in episode.get('audio_transitions',[]) if left<=r['source']<=right]
        handles=[(x['in'],x['out']) for r in moves for x in r.get('handles',[])]
        lo=min(a for a,b in [*adjacent,*handles])-.5
        hi=max(b for a,b in [*adjacent,*handles])+.5
        masks=[row for row in plan.get('censors',[]) if row['word']['in']<hi and row['word']['out']>lo]
        ids={row['id'] for row in masks}
        local=[r for r in episode.get('censors',[]) if r['id'] in ids or
               (r.get('word',{}).get('in',hi)<hi and r['word']['out']>lo)]
        kinds=[clip['kind'] for clip in episode['keep'][max(i-1,0):i+1]]
        joins={round(Fraction(str(r['source']))*Fraction(m['fps'])) for r in moves}
        results=[transition_key(item) for item in report.get('transition_result',[]) if item['source'] in joins]
        # Pass numbers enumerate the whole batch. Local ASR content still binds each observation.
        if check.get('words'):
            words=[]
            for word in check['words']:
                local_word={k:v for k,v in word.items() if k!='word_id'}
                if 'pass_index' in local_word:
                    local_word['pass_index']=bool(local_word['pass_index'])
                words.append(local_word)
            check=dict(check,words=words)
        edges.append(evidence_digest(dict(algorithm=report.get("algorithm"),kinds=kinds,result=results,
            source=m['source_id'],fps=m['fps'],neighbors=adjacent,checks=check,
            speech=input_digest(m,adjacent,handles,docs,events,card,local=True),
            transitions=moves,censors=[masks,local])))
    return edges


def register(run, m, report, docs, events, card, mode):
    plan=read_json(Path(report['plan']))
    key=report['scene_id']
    [episode]=[item for item in plan['episodes'] if item['id']==key]
    from .review_coverage import prior_for,baseline,coverage
    ref=prior_for(run,key)
    previous=baseline(run,key,ref,local=True)

    current=dict(run_id=m['run_id'],id=key,version=report['scene_version'],attempt=report['attempt'],
                 edges=_edge_keys(m,report,docs,events,card,episode,plan),mode=mode,
                 plan=evidence_digest(episode),map_hash=evidence_digest(plan),cuts=report['cuts'],fps=m['fps'])
    if mode=='full':
        previous={}
    from .edit_dependencies import components,impact
    current['components']=components(plan,key,m,base=Path(report['plan']).parent)
    current['impact']=impact(previous.get('components',{}),current['components'])
    current.update(diff(previous,current))
    current['prior_ref']=ref
    current['local_base']=previous.get('local_hash')
    current['coverage']=coverage(previous,current,previous.get('checks',[]))
    from .review_coverage import review_scope
    current['review_scope']=review_scope(current)
    current['requires_full']=not current['coverage']['first_pass_done'] or mode=='full'
    decisions={d['edge']:d for d in previous.get('decisions',[]) if isinstance(d,dict)
               and type(d.get('edge')) is int and d.get('decision') and d.get('evidence')}
    current['carried']=[dict(decisions[old],edge=int(new)) for new,old in current['reuse'].items()
                        if old in decisions]
    report['attempt_scoped']=True
    report['changes']=evidence_digest(current)
    write_json(version_dir(run,report)/'changes.json',current)


def load_changes(run,report,*,historical=False):
    if not historical and read_json(current_review(run,report['scene_id']))!=dict(status='complete',digest=evidence_digest(report)):
        raise ValueError('Superseded draft attempt')
    changes=read_json(version_dir(run,report)/'changes.json')
    if evidence_digest(changes)!=report['changes'] or changes['attempt']!=report['attempt']:
        raise ValueError('Stale changes')
    return changes


def stamp(path):
    from .materials import file_hash
    return file_hash(path)


def attach(run,report,movie,table,covered=None,*,speech=None,ref=None,historical=False):
    """Attach generated media, never an editorial approval."""
    from .roles import locked
    files=[{'path':str(p.resolve(strict=True)),'sha256':stamp(p)} for p in (movie,table,speech) if p is not None]
    with locked(run):
        changes=load_changes(run,report,historical=historical)
        root=version_dir(run,report)
        path=root/'proof.json'
        old=read_json(path) if path.is_file() else {}
        proofs=old['proofs'] if old.get('changes')==report['changes'] else []
        proof=dict(files=files,covered=covered,ref=ref)
        if proof not in proofs:
            proofs.append(proof)
        write_json(path,dict(changes=report['changes'],proofs=proofs))


def review_inputs(run,report,scene):
    changes=load_changes(run,report)
    path=version_dir(run,report)/'proof.json'
    prev=read_json(path) if path.exists() else {}
    proofs=prev['proofs'] if prev.get('changes')==report['changes'] else []
    covered=set()
    full=False
    for proof in proofs:
        for item in proof['files']:
            if stamp(item['path'])!=item['sha256']:
                raise ValueError('Changed draft media')
        if proof['covered'] is None:
            full=True
        else:
            covered.update(proof['covered'])
    from .review_coverage import full_pass,baseline,coverage
    from .materials import inputs
    selected=inputs(run).get('materials',{}).get('selected',{}).get(changes['id'],{})
    ref=selected.get('review')
    current=ref if any(p.get('ref')==ref and p['covered'] is None for p in proofs) else None
    reviewed=full_pass(run,current,changes)
    if not reviewed:
        local=changes.get('local_base')
        prior=baseline(run,changes['id'],changes.get('prior_ref'),local=local)
        if local and prior.get('local_hash')!=local:
            raise ValueError('Local review evidence changed. Repeat audit-draft')
        previous=coverage(prior,changes,prior.get('checks',[]))
        from .review_coverage import review_scope
        scope=review_scope(dict(changes,coverage=previous),requested=scene.get('review_scope'))
        if scope['selected']=='full' or changes['mode']=='full':
            raise ValueError('Independent full draft review required')
    full=full and reviewed
    pending=set(changes['pending'])
    decisions=list(scene['decisions'])
    explicit={d.get('edge') for d in decisions if isinstance(d,dict) and type(d.get('edge')) is int
              and d.get('decision') and d.get('evidence')}
    if not full:
        from .review_coverage import confirmed_samples,length,remaining
        gaps=remaining(length(changes),confirmed_samples(proofs,explicit))
        if any(a<y and x<b for a,b in previous['unseen'] for x,y in gaps):
            raise ValueError('Unseen draft intervals')
    if not full and (pending-covered or pending-explicit):
        raise ValueError('Unreviewed local edits: '+str(sorted((pending-covered)|(pending-explicit))))
    decisions.extend(d for d in changes['carried'] if d['edge'] not in explicit)
    return dict(changes,decisions=decisions,proofs=proofs,selected_scope='full' if full else 'local')


def accept(run,snapshot):
    root=folder(run,snapshot['id'])
    digest=evidence_digest(snapshot)
    path=root/'accepted'/(digest+'.json')
    if not path.exists():
        write_json(path,snapshot)
    write_json(root/'last.json',dict(hash=digest))


def bind_draft(run: Path,report: dict,work_ref: str,media_ref: str,tables: Path,*,
               owner: str,expected_review: str | None,profile=None,media_key=None) -> dict:
    from .materials import entry_for,register,select_review_if_current,digest
    from .recheck import edge_directory
    item=report['scene_id']
    media=entry_for(run,media_ref)
    if media['kind']!='neutral' or media['item']!=item:
        raise ValueError('Wrong neutral descriptor')
    manifest=Path(media['path'])
    proof=edge_directory(run,item,report['cuts'],report['handles'])/'attempts'/(report['attempt']+'.json')
    if evidence_digest(read_json(proof))!=evidence_digest(report):
        raise ValueError('Invalid draft attempt')
    mapping=version_dir(run,report)/'source-cuts.tsv'
    parts={name:tables/name for name in ('cuts.tsv','speech.tsv')}
    hashes={name:stamp(path) for name,path in parts.items()}
    files={'draft.json':media['sha256'],**hashes}
    ref=register(run,dict(item=item,kind='draft',path=manifest,sha256=media['sha256'],
            version=report['scene_version'],attempt=report['attempt'],report_digest=evidence_digest(report),
            attempt_report=proof.relative_to(Path(run)).as_posix(),
            tables={k:str(p.resolve()) for k,p in parts.items()},files=files,
            profile=profile,work_ref=work_ref,media_ref=media_ref,key=media_key,mapping_hash=stamp(mapping),
            speech_key=digest([stamp(Path(p)) for p in report['transcripts']])))
    attach(run,report,manifest,parts['cuts.tsv'],speech=parts['speech.tsv'],ref=ref,historical=True)
    selected=select_review_if_current(run,item,ref,work_ref=work_ref,expected_review=expected_review,owner=owner)
    return dict(status='ready',action='bound',draft_ref=ref,selected=selected)


def rebind_unchanged(run: Path,report: dict,prior_ref: str,*,work_ref: str,media_key: str,
                     owner=None,expected_review=None) -> dict:
    from .materials import entry_for,update
    from .draft_frames import table_path
    from .review_coverage import baseline
    from .run import open_run
    from .write_guard import exclusive
    from .materials import digest
    changes=load_changes(run,report)
    missing=dict(action='needs_draft',pending=changes['pending'],reasons=['neutral media changed'])
    if not prior_ref:
        return missing
    row=entry_for(run,prior_ref)
    if row.get('key')!=media_key or not row.get('media_ref'):
        return missing
    old=baseline(run,report['scene_id'],prior_ref)
    if (changes['pending'] or old['cuts']!=changes['cuts']
            or row.get('speech_key')!=digest([stamp(Path(p)) for p in report['transcripts']])):
        return dict(missing,action='needs_sample',reasons=['changed evidence'])
    src=version_dir(run,dict(scene_id=row['item'],scene_version=row['version'],
                              attempt=row['attempt'],attempt_scoped=True))/'source-cuts.tsv'
    target=version_dir(run,report)/'source-cuts.tsv'
    with exclusive(target.with_suffix('.lock')):
        if not target.exists():
            target.write_bytes(src.read_bytes())
        if stamp(target)!=row['mapping_hash']:
            raise ValueError('Draft clock changed')
    # Keep sidecars independent even when an edit reuses a shared virtual descriptor.
    from tempfile import NamedTemporaryFile
    tables=Path(run).resolve()/'scratch'/'review-draft'/(row['item']+'-'+report['attempt'])
    tables.mkdir(parents=True,exist_ok=True)
    with exclusive(tables.parent/('.'+tables.name+'.lock')):
        for name in ('cuts.tsv','speech.tsv'):
            dst=tables/name
            if dst.is_symlink() or tables.is_symlink():
                raise ValueError('Unsafe draft table path')
            if dst.exists() and stamp(dst)==row['files'][name]:
                continue
            with NamedTemporaryFile(dir=tables,delete=False) as f:
                tmp=Path(f.name)
                f.write(table_path(row,name).read_bytes())
            try:
                if stamp(tmp)!=row['files'][name]:
                    raise ValueError('Table changed during rebind')
                tmp.replace(dst)
            finally:
                tmp.unlink(missing_ok=True)
        result=bind_draft(run,report,work_ref,row['media_ref'],tables,
                owner=owner or open_run(run)['owner'],expected_review=expected_review,
                profile=row['profile'],media_key=media_key)
    if result['selected'] and result['draft_ref']!=prior_ref:
        def carry(data,j):
            rows=j.get('checks',{}).get(prior_ref,{})
            if prior_ref in j.get('withdrawn',{}) or any(
                    r['result']=='failed' or r['required'] and r['result']!='done' for r in rows.values()):
                return
            for key,check in rows.items():
                scope=check['scope']
                if (isinstance(scope,dict) and scope.get('pass')=='independent'
                        and check['result']=='done' and check['method'] in ('frames','video')):
                    ref=result['draft_ref']
                    source=dict(ref=prior_ref,version=row['version'],owner=check['owner'],method=check['method'],
                                scope=scope,evidence_sha256=digest(check['evidence']))
                    j['checks'].setdefault(ref,{}).setdefault(key,dict(check,ref=ref,version=report['scene_version'],origin=source))
        update(run,carry)
    return dict(result,action='reused',pending=[],reasons=[])


def retained_paths(run: Path,retained_refs: set[str]) -> set[Path]:
    """Resolve explicit retention roots, without pinning every historical render."""
    from .materials import inputs,entry_for
    run=Path(run).resolve()
    j=inputs(run)['materials']
    pending=set(retained_refs)
    visited=set()
    keep=set()
    while pending:
        ref=pending.pop()
        if ref in visited:
            continue
        visited.add(ref)
        row=entry_for(run,ref,journal=j)
        path=Path(row['path'])
        keep.add(path)
        if row['kind'] in ('technical','package','cover','samples','zooms'):
            keep.add(path.parent)
        if row['kind']=='draft':
            keep.update((run/p).resolve() for p in row.get('tables',{}).values())
            if not row.get('tables'):
                keep.add(path.parent)
            if row.get('attempt'):
                keep.add(folder(run,row['item'])/str(row['version'])/row['attempt'])
        for key in ('media_ref','work_ref','plan'):
            if row.get(key) in j['entries']:
                pending.add(row[key])
        for check in j.get('checks',{}).get(ref,{}).values():
            prior=check.get('origin',{}).get('ref')
            if prior in j['entries']:
                pending.add(prior)
            evidence=check.get('evidence')
            if isinstance(evidence,str) and len(evidence)<240 and (run/evidence).is_file():
                keep.add((run/evidence).resolve())
    return keep
