"""Show both sides of a draft cut without rendering another sample movie."""
from bisect import bisect_right
import csv
from fractions import Fraction
from pathlib import Path

from . import read_json, write_json
from .frames import FrameRequest, read_many
from .media_identity import file_identity
from .sheet_layout import capacity, page_slices, paint


def sample_groups(table: Path, changes: dict, *, interval=2) -> list:
    fps = Fraction(str(changes['fps']))
    cuts = [(round(Fraction(str(a))*fps), round(Fraction(str(b))*fps))
            for a,b in changes['cuts']]
    offsets = [0]
    for a,b in cuts:
        if b <= a:
            raise ValueError('Empty cut in sample map')
        offsets.append(offsets[-1]+b-a)
    windows = {}
    cursor = 0
    with table.open(encoding='utf-8-sig',newline='') as stream:
        for row in csv.DictReader(stream,delimiter='\t'):
            if int(row['version']) != changes['version']:
                raise ValueError('Stale sample version')
            edge = int(row['edge'])
            first,last = int(row['sample_in']),int(row['sample_out'])
            if first != cursor or last <= first or not 0 <= edge < len(offsets):
                raise ValueError('Invalid sample interval')
            cursor = last
            if row['kind'] == 'separator':
                continue
            start,end = int(row['draft_in']),int(row['draft_out'])
            i = bisect_right(offsets,start)-1
            if (row['kind'] != 'clip' or not 0 <= i < len(cuts) or end > offsets[i+1]
                    or end-start != last-first or int(row['source_out'])-int(row['source_in']) != end-start
                    or int(row['source_in']) != cuts[i][0]+start-offsets[i]):
                raise ValueError('Sample table and cut list disagree')
            windows.setdefault(edge,[]).append((start,end,first))
    if not windows:
        raise ValueError('No sample clips')
    groups = []
    for edge,clips in windows.items():
        group = []
        for t in (offsets[edge]-1, offsets[edge]):
            if 0 <= t < offsets[-1]:
                positions = [pos+t-a for a,b,pos in clips if a <= t < b]
                if len(positions) != 1:
                    raise ValueError(f'Edge {edge}: expected one side at frame {t}')
                group.append(dict(edge=edge, draft_frame=t, sample_frame=positions[0]))
        groups.append(group)
    # Include newly exposed draft material between joins, without splitting
    # a boundary pair or duplicating a frame that is already in one.
    if interval is not None:
        step = round(fps*Fraction(str(interval)))
        if step <= 0:
            raise ValueError('Sample interval must be positive')
        taken = {p['sample_frame'] for group in groups for p in group}
        for start,end in changes.get('coverage',{}).get('unseen',[]):
            for edge,clips in windows.items():
                for a,b,pos in clips:
                    first = start + max(0,(a-start+step-1)//step)*step
                    for t in range(first,min(b,end),step):
                        n = pos+t-a
                        if n not in taken:
                            groups.append([dict(edge=edge,draft_frame=t,sample_frame=n,new=True)])
                            taken.add(n)
    return sorted(groups,key=lambda g:g[0]['sample_frame'])


def verified_changes(run, media, table, path):
    from .draft_changes import stamp, version_dir
    from .review import evidence_digest
    from .run import open_run
    changes = read_json(path)
    attempt = changes.get('attempt')
    if not isinstance(attempt,str) or not attempt.isalnum():
        raise ValueError('Missing sample attempt')
    report = dict(scene_id=changes['id'], scene_version=changes['version'],
                  attempt=attempt, attempt_scoped=True)
    expected = version_dir(run,report)/'changes.json'
    if changes['run_id'] != open_run(run)['run_id'] or expected.resolve()!=path.resolve():
        raise ValueError('Different sample run or attempt')
    proof = read_json(path.with_name('proof.json'))
    if proof['changes'] != evidence_digest(changes):
        raise ValueError('Changed sample proof')
    for record in proof['proofs']:
        if record.get('covered') is None:
            continue
        pair = record['files']
        if len(pair)!=2 or [Path(f['path']) for f in pair] != [media.resolve(),table.resolve()]:
            continue
        if all(stamp(f['path'])==f['sha256'] for f in pair):
            return changes
    raise ValueError('No matching sample pair in proof.json')


def render_samples(run,media,stream,plan,out,*,jobs):
    if set(plan) & {'targets','cuts','panels','compare','windows'}:
        raise ValueError('Sample mode uses only the supplied sample table')
    table = Path(plan['samples']['table'])
    change_path = Path(plan['samples']['changes'])
    paths = (media,table,change_path)
    identity = [file_identity(p) for p in paths]
    changes = verified_changes(run,media,table,change_path)
    groups = sample_groups(table,changes,interval=plan['samples'].get('interval',2))
    fps = Fraction(str(changes['fps']))
    plan = dict({'preset':'cuts'}, **plan)
    out.mkdir(parents=True,exist_ok=False)
    result = []
    for number,part in enumerate(page_slices(len(groups),capacity(plan,max(map(len,groups)))),1):
        page = f'page-{number:04d}.jpg'
        points = [p for group in groups[part] for p in group]
        requests = []
        for p in points:
            n = p['sample_frame']
            t = float(n/fps)
            requests.append(FrameRequest(str(n),t,(max(0,t-0.5/float(fps)),float((n+0.5)/fps)),
                                         'exact',required=True))
        hits = {int(v.id):v for v in read_many(run,media,stream,requests,jobs=jobs)}
        labels = []
        for p in points:
            hit = hits[p['sample_frame']]
            if hit.image is None or hit.actual is None or abs(hit.actual-hit.requested)>2e-6:
                raise ValueError(f"Missing sample at frame {p['sample_frame']}")
            draft_time = float(p['draft_frame']/fps)
            tag = 'new' if p.get('new') else p['edge']
            labels.append(f"{tag} · {draft_time:.3f}s")
            result.append(dict(p, page=page, draft_time=draft_time, status='ok', requested=hit.requested,
                               actual=hit.actual, actual_q=hit.actual_q))
        pictures = [[hits[p['sample_frame']].image for p in group] for group in groups[part]]
        paint(pictures,labels,plan).save(out/page,quality=92)
        del hits, pictures
    if identity != [file_identity(p) for p in paths]:
        raise ValueError('Sample inputs changed while making sheets')
    write_json(out/'pages.json',dict(media=str(media),plan=plan,frames=result))
    return result
