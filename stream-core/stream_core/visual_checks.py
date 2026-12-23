"""Evidence for the displayed stream, independent of the AAC and MP4 container."""
from contextlib import contextmanager
from contextvars import ContextVar
from fractions import Fraction
from pathlib import Path
import json
import re
import subprocess
from . import materials as m, read_json
from .run import open_run

_copies=ContextVar('verified_stream_copies',default=None)
VISUAL={'frames','detail','video'}


@contextmanager
def capture_copy():
    result={}
    token=_copies.set(result)
    try:
        yield result
    finally:
        _copies.reset(token)


def remember_copy(old,new,checksum):
    result=_copies.get()
    if result is not None:
        result.update(old=str(Path(old).resolve()),sha256=m.file_hash(new),stream_sha256=checksum)


def picture_proof(path: Path,*,probe,rules: dict) -> dict:
    data=probe(path)
    if not data['clock'] or not data['display'] or not re.fullmatch('[a-f0-9]{64}',data['stream_sha256']):
        raise ValueError('Incomplete video proof')
    return dict(stream_sha256=data['stream_sha256'],clock_sha256=m.digest(data['clock']),
                rules_sha256=m.digest([rules,data['display']]))


def presentation(ffprobe,path,checksum):
    fields='width,height,pix_fmt,sample_aspect_ratio,field_order,color_range,color_space,color_transfer,color_primaries,time_base'
    data=json.loads(subprocess.run([ffprobe,'-v','error','-select_streams','v:0','-show_packets',
        '-show_streams','-show_entries','packet=pts,duration:stream='+fields+':stream_side_data=rotation:format=start_time',
        '-of','json',str(path)],check=True,capture_output=True).stdout)
    stream=data['streams'][0]
    unit=Fraction(stream.pop('time_base'))
    origin=Fraction(data['format']['start_time'])
    # Retain packet order. Sorting by PTS loses the packet-to-picture association.
    pairs=[(int(x['pts']),int(x['duration'])) for x in data['packets']]
    if unit<=0 or not pairs or any(d<=0 for _,d in pairs) or len({t for t,_ in pairs})!=len(pairs):
        raise ValueError('Uncertain packet timing')
    # Identical grids compare directly. A time-base change is conservatively reviewed.
    return dict(stream_sha256=checksum,clock=[str(unit),str(origin),pairs],
                display={k:stream[k] for k in (*fields.split(',')[:-1],'side_data_list') if k in stream})


def requirements(run,item,plan_ref,folder):
    from .edit_dependencies import parts,SOUND
    from .material_select import item_in
    row=m.entry_for(run,plan_ref)
    path=Path(row['path'])
    groups=parts(read_json(path),item,Path(row.get('base_dir') or path.parent))
    timeline=read_json(folder/'timeline.json')
    scene=item_in(timeline,item)
    rules={k:v for k,v in groups.items() if k not in SOUND}
    rules['output']={key:scene.get(key) for key in ('privacy','masks','webcams','caption_graphics',
                    'hooks','markers','frames','editorial','layout','clips','cuts')}
    return rules,m.digest({k:v for k,v in groups.items() if k in SOUND})


def verified_pair(run,item,old_ref,plan_ref,folder,copy):
    """Missing proof means ordinary review. Technical verification still runs in full."""
    if not old_ref or not copy:
        return None
    try:
        old=m.entry_for(run,old_ref)
        movie=folder/(item+'.mp4')
        if (old['item']!=item or old['kind']!='technical' or old['path']!=copy['old']
                or m.file_hash(movie)!=copy['sha256']):
            return None
        ffprobe=read_json(Path(open_run(run)['config']))['ffprobe']
        def probe(path):
            return presentation(ffprobe,path,copy['stream_sha256'])
        left=Path(old['path'])
        a,sa=requirements(run,item,old['plan'],left.parent)
        b,sb=requirements(run,item,plan_ref,folder)
        if sa==sb or m.digest(a)!=m.digest(b):
            return None
        first=picture_proof(left,probe=probe,rules=a)
        second=picture_proof(movie,probe=probe,rules=b)
        if first==second:
            return dict(previous=old_ref,picture_proof=first,old_sound=sa,sound_key=sb,sha256=copy['sha256'])
    except (OSError,ValueError,TypeError,KeyError,IndexError,ArithmeticError,subprocess.SubprocessError):
        return None
    return None


def invalidate_dependents(run,journal,item,ref):
    """An inherited result cannot survive a withdrawn source check."""
    from .package import retire
    refs={ref}
    changed=True
    while changed:
        changed=False
        for key,rows in journal.get('checks',{}).items():
            for row in rows.values():
                if row.get('origin',{}).get('ref') in refs and row['result']=='done':
                    row['result']='pending'
                    refs.add(key)
                    changed=True
    release=journal['selected'].get(item,{}).get('release')
    if release:
        package=journal['entries'][release]
        from .acceptance import _path
        state=read_json(_path(run,item,package['decision']))['state']
        if (state.get('draft_ref') in refs or state.get('technical_ref') in refs or
                any(journal['entries'][r]['path']==package['path'] for r in refs)):
            retire((run/package['path']).parent,item,package['decision'],'pending')


def carry_visual(run: Path,item: str,old_ref: str,new_ref: str) -> list[dict]:
    if old_ref==new_ref:
        return []
    old=m.entry_for(run,old_ref)
    new=m.entry_for(run,new_ref)
    if any(v['kind']!='technical' or v['item']!=item for v in (old,new)):
        raise ValueError('Wrong export pair')
    def transfer(data,j):
        prev=j.get('pictures',{}).get(old_ref,old)
        latest=j.get('pictures',{}).get(new_ref,new)
        proof=prev.get('picture_proof')
        if (not proof or proof!=latest.get('picture_proof') or latest.get('previous',old_ref)!=old_ref
                or prev.get('sound_key')==latest.get('sound_key')
                or old_ref in j.get('withdrawn',{}) or new_ref in j.get('withdrawn',{})):
            return []
        rows=j.get('checks',{}).get(old_ref,{})
        if any(v['method'] in VISUAL and v['result']!='done' for v in rows.values()):
            return []
        target=j.setdefault('checks',{}).setdefault(new_ref,{})
        moved=[]
        for key,r in rows.items():
            if key in target or r['method'] not in VISUAL or r['result']!='done' or not r.get('evidence'):
                continue
            origin=dict(ref=old_ref,version=old['version'],owner=r['owner'],method=r['method'],
                        scope=r['scope'],evidence_sha256=m.digest(r['evidence']),picture=proof)
            target[key]=dict(r,ref=new_ref,version=new['version'],origin=origin)
            moved.append(target[key])
        return moved
    return m.update(run,transfer)


def link_copy(run,item,ref,pair):
    if not pair:
        return []
    old=pair['previous']
    def bind(data,j):
        if j['entries'][ref]['sha256']!=pair['sha256']:
            raise ValueError('Video changed during handoff')
        rows=j.setdefault('pictures',{})
        rows.setdefault(old,dict(picture_proof=pair['picture_proof'],sound_key=pair['old_sound']))
        rows[ref]=pair
    m.update(run,bind)
    return carry_visual(run,item,old,ref)
