"""Shared linear amplitude keys, positioned in samples relative to a retained clip."""
from bisect import bisect_right
import math

FIELDS=('source_gain','source_gain_db','mix_gain_db')


def number(v,lo=-120,hi=15):
    if type(v) not in (float,int) or not math.isfinite(v) or not lo<=v<=hi:
        raise ValueError(f'Unsupported audio value {v!r} ({lo}..{hi})')
    return v


def gain_at(curve,sample):
    points=curve.get('gain_keys')
    if not points:
        return 10**(curve.get('gain_db',0)/20)
    i=bisect_right(points,sample,key=lambda p:p[0])
    if not i or i==len(points):
        return points[max(i-1,0)][1]
    a,x=points[i-1]; b,y=points[i]
    return x+(y-x)*(sample-a)/(b-a)


def compile_gain(item,tracks,fps,*,sample_rate=48000):
    mix=number(item.get('mix_gain_db',0))
    db=number(mix+number(item.get('source_gain_db',0)))
    local=[]
    for r in item.get('source_gain',[]):
        a,b=[round(number(r[k],0,1e9)*sample_rate) for k in ('in','out')]
        clock=r.get('clock','source')
        if a>=b or clock not in ('source','edit'):
            raise ValueError('Invalid source_gain interval or clock')
        l,h=[round(number(r.get(k,10),0,1e9)*sample_rate/1000) for k in ('ramp_in_ms','ramp_out_ms')]
        if l+h>b-a:
            l=round(l*(b-a)/(l+h)); h=b-a-l
        local.append((a,b,l,h,clock,number(r['gain_db'])))
    out=[]
    for track in tracks:
        n=track['out']-track['in']
        base=number(db+track.get('gain_db',0))
        v=dict(track,gain_db=base)
        fi=track.get('fade_in',0); fo=track.get('fade_out',0)
        xs={0,fi,n-fo,n}
        levels=[]
        for a,b,l,h,clock,d in local:
            offset=track['in' if clock=='source' else 'at']
            a-=offset; b-=offset
            if a>=n or b<=0:
                continue
            xs.update((a-1,a,a+l,b-h,b-1,b))
            levels.append((a,b,l,h,d))
        if levels:
            def value(t):
                factor=10**(base/20)
                for a,b,l,h,d in levels:
                    if a<=t<b:
                        fraction=min(1,(t-a)/l if l else 1,(b-t)/h if h else 1)
                        factor*=1+(10**(d/20)-1)*fraction
                if factor>10**(.75)+1e-8:
                    raise ValueError('Combined gain exceeds Premiere +15 dB')
                return factor*min(1,t/fi if fi else 1,(n-t)/fo if fo else 1)
            points=sorted(x for x in xs if 0<=x<=n)
            def refine(a,b):
                mid=(a+b)//2
                if mid>a and abs(value(mid)-(value(a)+(value(b)-value(a))*(mid-a)/(b-a)))>1e-5:
                    refine(a,mid); extra.add(mid); refine(mid,b)
            extra=set()
            for a,b in zip(points,points[1:]):
                refine(a,b)
            v['gain_keys']=[[x,value(x)] for x in sorted(set(points)|extra)]
        out.append(v)
    return dict(tracks=out,mix_gain_db=mix,sample_rate=sample_rate)


def apply_long(item,episode,fps):
    from .audio import source_audio_spans
    if not any(k in item for k in FIELDS):
        return
    episode.update({k:item[k] for k in FIELDS if k in item})
    episode.setdefault('source_audio',source_audio_spans(episode['clips'],fps))
    for k in ('source_audio','source_audio_alt'):
        if k in episode:
            episode[k]=compile_gain(item,episode[k],fps)['tracks']
    for cue in [*episode.get('overlays',[]),*episode.get('censor_audio',[])]:
        cue['gain_db']=number(cue.get('gain_db',0)+item.get('mix_gain_db',0))


def filters(clip):
    points=clip.get('gain_keys')
    if not points:
        return [f"volume={clip['gain_db']}dB"] if clip.get('gain_db') else []
    # Sum slopes over clamped disjoint intervals. No frame-rate quantization.
    expr=str(points[0][1])
    for (a,x),(b,y) in zip(points,points[1:]):
        if y!=x:
            expr+=f'+({(y-x)/(b-a)})*clip(n-{a},0,{b-a})'
    return [f"aeval=exprs='val(ch)*({expr})':c=same"]


def mix_adjustments(source, additions, *, target_db, measure):
    """Test the mix. Reduce only cues whose removal actually lowers the peak."""
    cues=[dict(x) for x in additions]
    if cues:
        peak=measure(source,cues)
        if peak>target_db:
            ceiling=max(target_db,measure(source,[]))
            for _ in range(8):
                if peak<=ceiling+.001:
                    break
                affected=[i for i in range(len(cues)) if measure(source,cues[:i]+cues[i+1:])<peak]
                if not affected:
                    raise ValueError('Ambiguous added peak. Review overlapping cues.')
                for i in affected:
                    cue=cues[i]
                    delta=max(.5,3*(peak-ceiling))
                    cue['gain_db']=number(cue.get('gain_db',0)-delta)
                    cue['safety_db']=cue.get('safety_db',0)-delta
                peak=measure(source,cues)
            if peak>ceiling+.001:
                raise ValueError('Added peak still exceeds headroom. Review this interval.')
    return dict(source_delta_db=0,additions=cues)


def cue_groups(cues):
    """Measure simultaneous overlays together and keep unrelated peaks independent."""
    groups=[]
    for cue in sorted(cues,key=lambda x:x['at']):
        a=cue['at']; b=a+cue['out']-cue['in']
        if groups and groups[-1][1]>a:
            groups[-1][1]=max(b,groups[-1][1])
            groups[-1][2].append(cue)
        else:
            groups.append([a,b,[cue]])
    return groups
