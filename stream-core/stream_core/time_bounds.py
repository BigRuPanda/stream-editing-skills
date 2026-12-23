"""Half-open windows for previews. Editorial decisions retain their original bounds."""
from math import isfinite, ulp

def preview_span(a: float, b: float, duration: float) -> tuple[float,float]:
    if not all(map(isfinite,(a,b,duration))) or max(a,0) >= min(b,duration):
        raise ValueError(f'No valid preview range [{a},{b}) within [0,{duration})')
    return max(0,a), min(b,duration)

def covered_end(end: float, duration: float, tick: float | None) -> float:
    if tick and 0 <= duration-end <= tick+ulp(duration):
        return duration
    return end

def preview_windows(windows,duration):
    applied=[]
    for window in windows:
        a,b=window['in'],window['out']
        left,right=preview_span(a,b,duration)
        if (a,b)!=(left,right) and (window.get('required') or window.get('mode')=='exact'):
            raise ValueError(f'Exact or required preview beyond recording: {a}..{b}')
        applied.append({**window,'in':left,'out':right})
    return applied
