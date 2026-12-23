"""Select only after all neighbouring ramps have been normalized."""
from fractions import Fraction

from zoom_motion import zoom_source_bounds


def select_zooms(clips, webcams, fps, *, numbers=(), times=(), all_zooms=False):
    if all_zooms and (numbers or times):
        raise ValueError('Choose --all or explicit zooms')
    rows=[]
    for target in [c for c in clips if 'crop' in c]+webcams:
        start,end=zoom_source_bounds(target)
        rows.append(dict(target=target,start=start,end=end,at=target['at']+start-target['in']))
    rows.sort(key=lambda row:row['at'])
    for n,row in enumerate(rows,1):
        row['number']=n
    if all_zooms:
        return rows
    wanted=set(numbers or ())
    for t in times or ():
        frame=round(Fraction(str(t))*fps)
        matches=[row['number'] for row in rows if row['start']<=frame<row['end']]
        if not matches:
            raise ValueError(f"No zoom at source time {t}s")
        if len(matches)!=1:
            raise ValueError(f'Expected exactly one zoom at {t}s')
        wanted.update(matches)
    if not wanted or not wanted.issubset(range(1,len(rows)+1)):
        raise ValueError(f'Select zooms 1 through {len(rows)} or use --all')
    return [row for row in rows if row['number'] in wanted]


def _slice(item, first, last):
    """Intersect on the edit clock. Keep animation keys on the original clock."""
    offset = item["in"] - item["at"]
    start, stop = max(item["in"], first + offset), min(item["out"], last + offset)
    if start < stop:
        return {"in": start, "out": stop, "at": start - offset - first}


def scene_window(clips, duration, rows, request, before, after):
    if min(before, after) < 0:
        raise ValueError("Negative context")
    wanted = set(request.get("numbers", ()))
    selected = [z for z in rows if z["number"] in wanted]
    only = bool(request.get("only"))
    if len(selected) != len(wanted) or (only and not selected):
        raise ValueError("Select existing zooms for the scene")
    if "source" in request:
        a, b = request["source"]
        spans = [(max(a, c["in"]) - c["in"] + c["at"], min(b, c["out"]) - c["in"] + c["at"])
                 for c in clips if max(a, c["in"]) < min(b, c["out"])]
        if not spans:
            raise ValueError("No retained frames in the requested source range")
        first, last = spans[0][0], spans[-1][1]
    elif "edit" in request:
        first, last = request["edit"]
    elif selected:
        first = min(z["at"] for z in selected)
        last = max(z["at"] + z["end"] - z["start"] for z in selected)
    else:
        raise ValueError("Expected an interval or a zoom selection")
    if not 0 <= first < last <= duration:
        raise ValueError("Interval outside the edit")
    first, last = max(0, first - before), min(duration, last + after)
    targets = [z for z in (selected if only else rows)
               if z["at"] < last and z["at"] + z["end"] - z["start"] > first]
    if only and len(targets) != len(selected):
        raise ValueError("Selected zoom outside requested scene")
    active = {id(z["target"]) for z in targets}
    original, zoomed, cameras = [], [], []
    for clip in clips:
        part = _slice(clip, first, last)
        if part is not None:
            original.append(part)
            zoomed.append({**clip, **part} if id(clip) in active else part)
    for z in targets:
        camera = z["target"]
        if "box" in camera:
            cameras.append({**camera, **_slice(camera, first, last)})
    return dict(first=first, last=last, original=original, zoomed=zoomed, webcams=cameras,
                targets=targets, diagnostic=only)


def preview_window(target, clips, duration:int, context:int, *, after=None, number=1) -> dict:
    start, end = zoom_source_bounds(target)
    offset = target["at"] - target["in"]
    row = dict(number=number, target=target, at=start + offset, start=start, end=end)
    window = scene_window(clips, duration, [row], {"numbers": [number]}, context,
                          context if after is None else after)
    return dict(window, target=target, offset=offset - window["first"])


def times_at(window, local, fps):
    for part in window['original']:
        delta=local-part['at']
        if 0<=delta<part['out']-part['in']:
            return (part['in']+delta)/fps,(window['first']+local)/fps
    raise ValueError(f'Preview frame {local} is not retained')


def matching_zoom(row, candidates):
    def identity(item):
        return ('box' in item['target'], item['start'], item['end'])
    matches=[c for c in candidates if identity(c)==identity(row)]
    if len(matches)!=1:
        raise ValueError(f"Zoom {row['number'] if 'number' in row else row['start']}: target removed or ambiguous")
    return matches[0]
