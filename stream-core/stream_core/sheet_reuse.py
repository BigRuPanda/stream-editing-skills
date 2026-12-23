"""Exact timing comparisons for original sheets, never rounded labels."""
from fractions import Fraction
from . import materials as m
from .run import open_run
from .sheet_layout import defaults, LAYOUT_VERSION
from .source_review import read_pages, intact, page_no


def merge_requests(rows: list[dict]) -> list[dict]:
    """Only merge whole sets of panels for the same requested instant."""
    if not rows:
        return []
    width = max(r["panel"] for r in rows) + 1
    result, known = [], {}
    for start in range(0, len(rows), width):
        group = rows[start:start+width]
        if [r["panel"] for r in group] != list(range(width)):
            raise ValueError("Incomplete panel group")
        key = tuple((r["requested_q"], tuple(r.get("crop") or ()), r["mode"],
                     r["hz"], r["required"], r.get("crop_space")) for r in group)
        if key not in known or any(r["mode"] == "last" for r in group):
            known[key] = [dict(r, origins=list(r.get("origins",[]))) for r in group]
            result.extend(known[key])
            continue
        for prev,r in zip(known[key],group):
            prev["origins"].extend(x for x in r.get("origins",[]) if x not in prev["origins"])
            prev["span"] = [max(prev["span"][0],r["span"][0]),min(prev["span"][1],r["span"][1])]
            prev["cover"] = [min(prev["cover"][0],r["cover"][0]),max(prev["cover"][1],r["cover"][1])]
    return result


def geometry(plan):
    return [LAYOUT_VERSION, list(defaults(plan)), plan.get("panels") or [{}],
            any(k in plan for k in ("targets","preset","panels")),
            plan.get("columns"), plan.get("rows"), plan.get("preset"),
            plan.get("adaptive",True), plan.get("upscale",False)]


def family(plan, rows):
    ranges = sorted({tuple(r["span"]) for r in rows if "span" in r})
    return m.digest([geometry(plan),ranges])


def key(row):
    return (row["requested_q"], tuple(row["span"]), row["panel"], tuple(row.get("crop") or ()),
            row.get("crop_space"), row["mode"], row["required"])


def resolve_pages(run, request: dict, *, mode: str) -> dict:
    if mode not in ("exact","supplement","off"):
        raise ValueError("Choose exact, supplement or off for reuse")
    rows,plan = request["rows"],request["plan"]
    result = dict(matched_pages={}, prior={}, missing_requests=rows, reason="fresh")
    if mode=="off" or not rows:
        return result
    meta = open_run(run)
    journal = m.inputs(run,meta).get("materials",{})
    wanted = {key(r):r for r in rows}
    if len(wanted)!=len(rows):
        return result
    config = family(plan,rows)
    for ref,entry in reversed(list(journal.get("entries",{}).items())):
        if entry.get("kind")!="source_pages" or entry.get("family")!=config:
            continue
        try:
            path,doc=read_pages(run,journal,ref,meta)
            old=doc["frames"]
            if not old or len(old)>len(rows) or len(old)<=len(result["prior"]):
                continue
            if geometry(doc["plan"])!=geometry(plan):
                continue
            if any(r["status"]!="ok" or r.get("actual_q")!=r["requested_q"]
                   or float(Fraction(r["actual_q"]))!=r["actual"] for r in old):
                continue
            previous={key(r):r for r in old}
            if len(previous)!=len(old) or not previous.keys()<=wanted.keys():
                continue
            subset=[k for k in wanted if k in previous]
            if list(previous)!=subset or any(previous[k]["hz"]>wanted[k]["hz"] for k in subset):
                continue
            if mode=="exact" and (len(old)!=len(rows) or any(
                    previous[k]["hz"]!=wanted[k]["hz"] for k in subset)):
                continue
            panels = len(plan.get("panels") or [{}])
            if panels > 1 and any(len({key(r) in previous for r in rows[i:i+panels]}) > 1
                                  for i in range(0,len(rows),panels)):
                continue
            pages=doc["pages"]
            if not all(intact(path.parent,p) for p in pages.values()):
                continue
            links={i:dict(p,path=str(path.parent/p["path"])) for i,p in pages.items()}
            result=dict(matched_pages=links,prior=previous,
                        missing_requests=[r for r in rows if key(r) not in previous],
                        reason="exact" if len(rows)==len(old) else "supplement")
            if not result["missing_requests"]:
                break
        except (ValueError,TypeError,KeyError,OSError,ZeroDivisionError):
            continue
    return result


def compose(rows, new, reuse, plain):
    """Keep page numbers stable within this manifest. Interleave cells in time order."""
    frames=iter(new)
    for i,r in enumerate(rows):
        cached=reuse["prior"].get(key(r))
        if cached is None:
            hit=next(frames)
            page=page_no(hit["page"])
        else:
            hit=cached
            page=page_no(hit["page"])
        if plain:
            page=f"page-{page:04d}.jpg"
        yield dict(hit,**r,id=str(i),page=page,source_time=hit["actual"])
