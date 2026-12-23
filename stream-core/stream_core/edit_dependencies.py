"""Compare only inputs read by an operation. Intervals use the source grid."""
from fractions import Fraction
from pathlib import Path
from .material_select import dependency,item_in
from .materials import digest

TEXT={'title','titles','title_variants','tags','hashtags','description','chapters','description_footer',
      'prepend_title','source_videos','music_credits','tags_exact','youtube_title_hashtag_count'}
AUDIO={'audio_transitions','censors','censor_exemptions','music','sfx','source_gain','source_gain_db','mix_gain_db','overlays','mutes','gain_db','source_levels'}
GROUPS={'privacy':'masks','masks':'masks','captions':'captions',
        'markers':'pointers','arrows':'pointers','highlights':'pointers','zoom':'zoom','zooms':'zoom',
        'webcam':'webcam','webcams':'webcam','chapters':'chapters','sequence_name':'project',
        'name':'project','censors':'censorship','mutes':'censorship','audio_transitions':'transitions'}
VISUAL={'picture','captions','masks','pointers','zoom','webcam'}
SOUND={'sound','transitions','censorship'}


def parts(plan,item,base):
    scene=item_in(plan,item)
    result={}
    for scope,obj in [('shared',plan if scene is not plan else {}),('item',scene)]:
        for k,v in obj.items():
            if k in ('episodes','clips','id','version','run_id'):
                continue
            if k in ('cuts','keep'):
                for i,row in enumerate(v):
                    result.setdefault('cuts',{})[str(i)]=[row['in'],row['out']]
                    for sub,x in row.items():
                        if sub not in ('in','out','id'):
                            group=GROUPS.get(sub,'sound' if sub in AUDIO else 'picture')
                            result.setdefault(group,{})[f'cut.{i}.{sub}']=dependency(x,base)
                continue
            name=GROUPS.get(k,'sound' if k in AUDIO else 'publication' if k in TEXT else 'picture')
            result.setdefault(name,{})[scope+'.'+k]=dependency(v,base)
    return result


def projection(plan,item,purpose,base):
    fields=parts(plan,item,base)
    keys=VISUAL if purpose=='picture' else SOUND
    if purpose=='draft':
        keys={'transitions'}
    return {k:v for k,v in fields.items() if k in keys|{'cuts'}}


def components(plan,item,meta,*,base):
    fps=Fraction(meta.get('fps',60))
    groups=parts(plan,item,base)
    values={}; details={}
    for k,obj in groups.items():
        if k=='cuts':
            obj=[[round(a*fps),round(b*fps)] for a,b in obj.values()]
        elif isinstance(obj,dict):
            for field,rows in obj.items():
                for i,r in enumerate(rows if isinstance(rows,list) else [rows]):
                    if isinstance(r,dict):
                        details[f'{field}.{r.get("id",i)}']=[k,str(r.get('id',i)),r.get('in'),r.get('out'),digest(r)]
        values[k]=digest(obj)
    return dict(id=item,clock=str(fps),values=values,details=details,
                cuts=[[round(a*fps),round(b*fps)] for a,b in groups.get('cuts',{}).values()])


def impact(before,after):
    a=before.get('values',{}); b=after['values']
    changed={k for k in a.keys()|b.keys() if a.get(k)!=b.get(k)}
    old,new=before.get('cuts',[]),after['cuts']
    full=before.get('id')!=after['id'] or before.get('clock')!=after['clock']
    if len(old)!=len(new):
        full |= not any(a<y and b>x for a,b in old for x,y in new)
    edges=set(); windows=[]; ids=set()
    rate=float(Fraction(after['clock']))
    for i,(l,r) in enumerate(zip(old,new)):
        if l!=r:
            if len(old)==len(new):
                full|=l[1]<=r[0] or r[1]<=l[0]
            for j in (0,1):
                if l[j]!=r[j]:
                    edges.add(i+j)
                    for x in (l[j],r[j]):
                        windows.append([max(0,x/rate-2),x/rate+2])
    if len(old)!=len(new):
        # A split shifts all subsequent indices. Compare actual cut boundaries.
        edges.clear()
        windows.clear()
        for rows,other in ((old,new),(new,old)):
            other_points={v for pair in other for v in pair}
            for number,pair in enumerate(rows):
                for side,point in enumerate(pair):
                    if point not in other_points:
                        if rows is new:
                            edges.add(number+side)
                        windows.append([max(0,point/rate-2),point/rate+2])
    for current,other in ((before,after),(after,before)):
        for key,row in current.get('details',{}).items():
            if other.get('details',{}).get(key)==row:
                continue
            group,id_,start,end,_=row
            ids.add(id_)
            if all(isinstance(x,(int,float)) for x in (start,end)):
                windows.append([max(0,start-1),end+1])
                for name,_,x,y,_ in after['details'].values():
                    if group in VISUAL and name in VISUAL and x is not None and y is not None and x<end and start<y:
                        changed.add(name)
    picture=bool(changed & (VISUAL|{'cuts'}))
    sound=bool(changed & (SOUND|{'cuts'}))
    return dict(changed=sorted(changed),ids=sorted(ids),edges=sorted(edges),windows=windows,
                full_review=full,retained=sorted(set(b)-changed),reasons=sorted(changed),
                render_picture=picture,picture_same=not picture,sound_same=not sound)
