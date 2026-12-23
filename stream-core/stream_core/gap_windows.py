"""Selection on assigned source spans, independent of the draft review clock."""
from math import isfinite
from pathlib import Path
from . import materials as m, read_json
from .material_select import item_in
from .source_review import normalize_spans, merge, subtract, coverage


def find_gaps(spans: list, kept: list) -> list[dict]:
    return [{"in":a, "out":b} for a,b in subtract(spans,kept)]


def scene_for(run,journal,item,ref=None):
    ref = ref or journal.get("selected",{}).get(item,{}).get("work")
    if not ref:
        raise ValueError(f"{item}: select a working map")
    entry=m.entry_for(run,ref,journal=journal)
    if entry["item"]!=item or entry["kind"]!="plan":
        raise ValueError("Wrong baseline for gaps")
    return entry, item_in(read_json(Path(entry["path"])),item)


def kept(scene,meta):
    rows = scene.get("keep",scene.get("cuts"))
    if rows is None:
        raise ValueError("Expected keep or cuts in source seconds")
    return normalize_spans([[r["in"],r["out"]] for r in rows],meta["duration"]) if rows else []


def work_gaps(run,journal,meta,item):
    spans=journal.get("visual",{}).get("assignments",{}).get(item)
    if not spans:
        raise ValueError(f"{item}: unassigned, supply materials assign --span")
    entry,scene=scene_for(run,journal,item)
    return entry,scene,subtract(spans,kept(scene,meta))


def visible_elsewhere(run,journal,meta,item,other,spans):
    if not other or other==item:
        raise ValueError("Need a different --other-id")
    entry,_,gaps=work_gaps(run,journal,meta,item)
    second,scene=scene_for(run,journal,other)
    if subtract(spans,gaps) or subtract(spans,kept(scene,meta)):
        raise ValueError("Expected an excluded interval visible in the other edit")
    return {item:entry["ref"],other:second["ref"]}


def intersect(a,b):
    return subtract(a,subtract(a,b))


def visible_ranges(run,journal,meta,row):
    """Keep the other episode's proof only on unchanged, still visible spans."""
    item=row["item"]
    other=next(k for k in row["work_refs"] if k!=item)
    old_ref=row["work_refs"][other]
    _,old=scene_for(run,journal,other,old_ref)
    entry,now=scene_for(run,journal,other)
    selected=journal["selected"][other]
    for stage in ("build","release"):
        bound=journal["entries"].get(selected.get(stage),{})
        if bound.get("decision"):
            from .acceptance import _path
            if _path(run,other,bound["decision"]).with_suffix(".revoked").exists():
                return []
    if any(v and v in journal.get("withdrawn",{}) for v in
           (row.get("technical"),journal.get("technical",{}).get(other))):
        return []
    if entry["ref"]==old_ref:
        return row["spans"]
    valid=intersect(row["spans"],kept(now,meta))
    if old.get("layout")!=now.get("layout"):
        return []
    # Keep unaffected pieces across trims and metadata-only revisions.
    def effects(scene):
        for field in ("keep","cuts","webcams","zooms","insets","masks","privacy","markers","captions","hooks"):
            for effect in scene.get(field,[]) or []:
                if not isinstance(effect,dict) or not {"in","out"}<=effect.keys():
                    yield field,m.digest(effect),0,meta["duration"]
                    continue
                if field in ("keep","cuts"):
                    if not any(k in effect for k in ("crop","zoom","game","webcam","hold","motion")):
                        continue
                lo,hi=effect["in"],effect["out"]
                if field=="webcams":
                    lo=effect.get("visual_in",lo-effect.get("enter",0))
                    hi=effect.get("visual_out",hi+effect.get("exit",0))
                yield field,m.digest(effect),lo,hi
    changes=set(effects(old))^set(effects(now))
    return subtract(valid,[[a,b] for _,_,a,b in changes])


def select_gaps(run: Path, target: dict, meta: dict, *, details=None) -> list[dict]:
    journal=m.inputs(run,meta).get("materials",{})
    item=target["item"]
    entry,scene,gaps=work_gaps(run,journal,meta,item)
    pad=float(target.get("context",5))
    if not isfinite(pad) or pad<0:
        raise ValueError("Invalid gap context")
    mode=target.get("filter","all")
    if mode not in ("all","unreviewed","changed"):
        raise ValueError("Choose all, unreviewed or changed gaps")
    ids=target.get("ids",target.get("id","all"))
    wanted=None if ids=="all" else set(map(str,ids if isinstance(ids,list) else [ids]))
    old,previous,remaining=None,None,None
    if mode=="changed":
        base=target.get("base_ref") or entry.get("parent_ref")
        if base:
            _,previous=scene_for(run,journal,item,base)
            old=subtract(journal["visual"]["assignments"][item],kept(previous,meta))
    if mode=="unreviewed":
        status=coverage(run,ids=[item])["items"][item]
        if status.get("work_ref")!=entry["ref"] or status["pending"] is None:
            raise ValueError("Map unavailable or changed during selection")
        remaining=status["pending"]
    if previous is not None and details is not None:
        # When a gap disappears entirely its new join is still an edge check.
        details["changed_edges"]=sorted({x for pair in old for x in pair}^{x for pair in gaps for x in pair})
    result=[]
    found=set()
    for a,b in gaps:
        gid=m.digest([meta["source_id"],item,float(a),float(b)])[:16]
        if wanted is not None and gid not in wanted:
            continue
        found.add(gid)
        pieces=[[a,b]]
        reason="excluded"
        new=[]
        if remaining is not None:
            pieces=[[max(a,x),min(b,y)] for x,y in remaining if x<b and y>a]
            reason="unreviewed"
        if mode=="changed":
            reason="no_baseline" if old is None else "changed"
            if old is not None:
                new=subtract(pieces,old)
                # A moved cut can shorten a gap without adding any excluded frames.
                edges=[x for x in (a,b) if not any(x in interval for interval in old)]
                pieces=new+[[x,x] for x in edges if not any(u<=x<=v for u,v in new)]
        windows=[]
        for x,y in merge(pieces):
            lo,hi=max(0,x-pad),min(meta["duration"],y+pad)
            if lo<hi:
                # Context alone must never count as a sample of a short omission.
                bounds=sorted(set([lo,x,y,hi]))
                for start,stop in zip(bounds,bounds[1:]):
                    windows.append({"in":start,"out":stop,"gap_id":gid,"hz":target["hz"],
                                    "offset":target.get("offset",0)})
        if windows:
            result.append({"id":gid,"in":a,"out":b,"windows":windows,"new":new,
                           "work_ref":entry["ref"],"reason":reason})
    if wanted is not None and wanted-found:
        raise ValueError("Unknown gap IDs: "+", ".join(sorted(wanted-found)))
    return result
