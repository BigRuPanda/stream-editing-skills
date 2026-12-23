"""Source-clock coverage. A draft review and a source search are separate decisions."""
from math import isfinite
from pathlib import Path
import json

from . import materials as m, read_json, write_json
from .run import open_run


def merge(rows):
    out = []
    for a, b in sorted(rows):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def normalize_spans(rows: list, duration: float) -> list[list[float]]:
    if not rows:
        raise ValueError("Supply at least one source interval")
    for a, b in rows:
        if not (all(type(v) in (float, int) and isfinite(v) for v in (a, b))
                and 0 <= a < b <= duration):
            raise ValueError(f"Invalid source range [{a},{b}) for {duration} s")
    return merge(rows)


def subtract(spans: list, covered: list) -> list[list[float]]:
    masked = merge(covered)
    pos = 0
    out = []
    for a, b in merge(spans):
        while pos < len(masked) and masked[pos][1] <= a:
            pos += 1
        while pos < len(masked) and masked[pos][0] < b:
            left, right = masked[pos]
            if left > a:
                out.append([a, left])
            a = max(a, right)
            if a >= b:
                break
            pos += 1
        if a < b:
            out.append([a, b])
    return out


PURPOSES = ("overview", "search", "independent", "shorts-1", "shorts-2", "detail", "other-visible")
AREAS = ("main", "webcam", "detail")


def page_no(value):
    return int(Path(value).stem.removeprefix("page-")) if isinstance(value, str) else value


def finish_pages(run, folder, meta, stream, plan, frames, **extra):
    """Only original sheets enter the shared register. No implicit viewing."""
    from .sheet_reuse import family
    from .sheet_layout import defaults
    pages = extra.pop("links",{}).copy()
    for number in sorted({page_no(r["page"]) for r in frames}):
        if str(number) in pages:
            continue
        file = folder / f"page-{number:04d}.jpg"
        pages[str(number)] = dict(path=file.name, sha256=m.file_hash(file))
    doc = dict(run_id=meta["run_id"], source_id=meta["source_id"], media=meta["analysis_source"],
               identity=meta["source_id"], stream=stream, plan=plan, frames=frames, pages=pages,
               cell=list(defaults(plan)), **extra)
    path = folder / "pages.json"
    write_json(path,doc)
    return m.register(run, dict(kind="source_pages", path=path.resolve(), family=family(plan,frames)))


def read_pages(run, journal, ref, meta):
    entry = m.entry_for(run, ref, journal=journal)
    if entry["kind"] != "source_pages":
        raise ValueError("Expected registered source sheets")
    path = Path(entry["path"])
    doc = read_json(path)
    if (doc.get("run_id") != meta["run_id"] or doc.get("source_id") != meta["source_id"]
            or doc.get("stream") != meta["analysis_video_index"]):
        raise ValueError("Foreign sheets")
    return path, doc


def intact(folder, page):
    path = folder / page["path"]
    return path.is_file() and m.file_hash(path) == page["sha256"]


def select_pages(spec, available):
    if not spec:
        raise ValueError("Specify viewed pages, e.g. --pages 1-15,18")
    ids = set()
    for part in spec.split(","):
        a, sep, b = part.partition("-")
        lo, hi = int(a), int(b if sep else a)
        if not 1 <= lo <= hi <= len(available):
            raise ValueError("Page outside sheet")
        ids.update(range(lo,hi+1))
    return sorted(ids)


def record_seen(run: Path, *, item: str, owner: str, purpose: str, area: str, evidence: dict) -> dict:
    meta = open_run(run)
    journal = m.inputs(run,meta).get("materials",{})
    if purpose not in PURPOSES or area not in AREAS or not owner:
        raise ValueError("Supply --purpose, --area and --owner")
    if item != "@run":
        m.safe_id(item)
    row = dict(owner=m.safe_id(owner), item=item, purpose=purpose, area=area)
    if area == "webcam":
        row["camera"] = m.safe_id(evidence.get("camera") or "main")
    elif evidence.get("camera") is not None:
        raise ValueError("Use --camera with --area webcam")
    if purpose=="other-visible":
        from .gap_windows import visible_elsewhere
        if area!="main" or owner!=meta["owner"]:
            raise ValueError("Lead confirms main picture visibility")
        spans=normalize_spans(evidence.get("span"),meta["duration"])
        row["technical"]=journal.get("technical",{}).get(evidence.get("other_id"))
        row.update(spans=spans, work_refs=visible_elsewhere(run,journal,meta,item,evidence.get("other_id"),spans))
    elif evidence.get("manual"):
        hz, cell = evidence.get("hz"), evidence.get("cell")
        if (not hz or not isfinite(hz) or hz<=0 or not cell or len(cell)!=2 or min(cell)<=0
                or evidence.get("path") or evidence.get("pages")):
            raise ValueError("Manual review needs --span IN OUT --hz H --cell W H")
        row.update(manual=True, hz=hz, cell=cell,
                   spans=normalize_spans(evidence.get("span"),meta["duration"]))
    else:
        if not evidence.get("path") or evidence.get("span"):
            raise ValueError("Supply --path pages.json --pages 1-3 or --manual")
        path = Path(evidence["path"]).resolve(strict=True)
        ref = next((k for k,e in journal.get("entries",{}).items() if e["kind"]=="source_pages"
                    and (run/e["path"]).resolve() == path and e["sha256"]==m.file_hash(path)), None)
        _,doc = read_pages(run,journal,ref,meta)
        pages = select_pages(evidence.get("pages"),doc["pages"])
        panel = evidence.get("panel")
        if panel is None and len(doc["plan"].get("panels") or [])>1:
            raise ValueError("Select the viewed panel with --panel (zero-based)")
        panel = panel or 0
        selected=set(pages)
        if not any(r["panel"]==panel and page_no(r["page"]) in selected for r in doc["frames"]):
            raise ValueError("Panel absent")
        if not all(intact(path.parent,doc["pages"][str(i)]) for i in pages):
            raise ValueError("Missing or changed page")
        row.update(ref=ref, pages=pages, panel=panel)
        if purpose=="independent" and doc.get("gaps"):
            if doc["plan"]["targets"]["item"]!=item:
                raise ValueError("Confirm the assigned episode's own gap sheets")
            row["sheet_work"]=doc["gaps"][0]["work_ref"]

    def save(data,j):
        if purpose=="other-visible" and any(
                j.get("selected",{}).get(k,{}).get("work")!=ref for k,ref in row["work_refs"].items()):
            raise ValueError("A linked map changed during confirmation")
        if purpose=="independent":
            editor=j.get("editors",{}).get(item)
            if not editor or owner==editor:
                raise ValueError("Independent review needs an assigned item and a different reviewer")
            from .gap_windows import work_gaps
            entry,_,gaps=work_gaps(run,j,meta,item)
            if row.get("sheet_work",entry["ref"])!=entry["ref"]:
                raise ValueError("Working map changed during gap review")
            row.update(editor=editor, work_ref=entry["ref"], assigned=j["visual"]["assignments"][item])
        j.setdefault("visual",{}).setdefault("seen",{})[m.digest(row)] = row
        return dict(item=item, purpose=purpose, pages=len(row.get("pages",[])))
    return m.update(run,save)


def confirmed(run, journal, meta, *, gap_item=None, camera_scope=None):
    """Resolve each manifest once even when confirmed in multiple batches."""
    docs, checks = {}, {}
    for row in journal.get("visual",{}).get("seen",{}).values():
        if camera_scope is not None:
            if (row.get("area") != "webcam" or row.get("purpose") not in
                    ("search","detail","shorts-1","shorts-2") or
                    (row.get("item"), row.get("owner"), row.get("camera")) != camera_scope):
                continue
        if gap_item is not None and (row.get("item") != gap_item or row.get("area") != "main"
                                     or row.get("purpose") not in ("independent", "other-visible")):
            continue
        if row.get("work_refs"):
            from .gap_windows import visible_ranges
            try:
                yield row, visible_ranges(run,journal,meta,row), []
            except (ValueError,OSError,KeyError,TypeError):
                continue
            continue
        if row.get("manual"):
            yield row, row["spans"], []
            continue
        ref = row["ref"]
        try:
            if ref not in docs:
                docs[ref] = read_pages(run,journal,ref,meta)
            path, doc = docs[ref]
            valid = set()
            for page in row["pages"]:
                if (ref,page) not in checks:
                    checks[ref,page] = intact(path.parent,doc["pages"][str(page)])
                if checks[ref,page]:
                    valid.add(page)
            ok, missing = [], []
            for frame in doc["frames"]:
                if frame["panel"]==row["panel"] and page_no(frame["page"]) in valid:
                    if frame["status"]=="ok":
                        ok.append(frame["cover"])
                    else:
                        missing.append(frame["requested"])
            yield row, merge(ok), missing
        except (ValueError, KeyError, OSError):
            continue  # stale evidence cannot close a gap


def pending(gaps: list, confirmations: list) -> list:
    return subtract(gaps, confirmations)


def require_gap_review(run: Path, item: str, work_ref: str | None) -> None:
    """Check only the excluded source spans of this episode's selected map."""
    if not work_ref:
        raise ValueError(f"{item}: select a working map before gap review")
    row = coverage(run, ids=[item], _gap_item=item)["items"][item]
    pending = row["pending"]
    if pending is None:
        raise ValueError(f"{item}: gap review unavailable: {row.get('reason')}")
    if row["work_ref"] != work_ref:
        raise ValueError(f"{item}: different working map for gap review")
    if pending:
        start, end = pending[0]
        raise ValueError(f"{item}: unconfirmed source gap {start:g}–{end:g} s "
                         f"({len(pending)} pending). Check materials coverage and record independent review.")


def coverage(run: Path, *, spans=None, ids=None, _gap_item=None) -> dict:
    meta = open_run(run)
    journal = m.inputs(run,meta).get("materials",{})
    duration = meta["duration"]
    scope = normalize_spans(spans,duration) if spans is not None else [[0,duration]]
    assignments = journal.get("visual",{}).get("assignments",{})
    assigned = [s for rows in assignments.values() for s in rows]
    seen, missing, independent = [], set(), {}
    passes = {"shorts-1": [], "shorts-2": []}
    for row, windows, lost in confirmed(run,journal,meta,gap_item=_gap_item):
        purpose, item = row["purpose"],row["item"]
        if row["area"]!="main" or purpose in ("detail","overview"):
            continue
        if purpose=="other-visible":
            independent.setdefault(item,[]).extend(windows)
            continue
        if purpose=="independent":
            from .gap_windows import scene_for,kept,intersect
            if (not row.get("editor") or row["editor"]!=journal.get("editors",{}).get(item)
                    or row["owner"]==row["editor"]):
                continue
            try:
                _,prior=scene_for(run,journal,item,row["work_ref"])
                excluded=subtract(row["assigned"],kept(prior,meta))
            except (ValueError,OSError,KeyError):
                continue
            independent.setdefault(item,[]).extend(intersect(windows,excluded))
        if purpose in passes:
            passes[purpose].extend(windows)
        seen.extend(windows)
        missing.update(t for t in lost if any(a<=t<b for a,b in scope))
    result=dict(unassigned=subtract(scope,assigned), unseen=subtract(scope,seen),
                missing=sorted(missing),items={})
    if meta["format"]=="shorts" or any(passes.values()):
        result.update({k:dict(unseen=subtract(scope,v)) for k,v in passes.items()})
    items=set(assignments)|set(journal.get("editors",{}))|set(journal.get("selected",{}))
    for item in ids or sorted(items-{"@run"}):
        from .gap_windows import work_gaps
        status=result["items"][item] = dict(spans=assignments.get(item),pending=None)
        try:
            entry,_,gaps=work_gaps(run,journal,meta,item)
            from .gap_windows import intersect
            left=pending(intersect(gaps,scope),independent.get(item,[]))
            status.update(work_ref=entry["ref"],pending=left,seconds=sum(b-a for a,b in left))
        except (ValueError,OSError,KeyError) as exc:
            status.update(reason=str(exc))
    return result


def webcam_coverage(run: Path, *, item: str, camera: str, spans=None) -> dict:
    """Source clock visibility supplied by the editor. Informational only."""
    meta = open_run(run)
    journal = m.inputs(run,meta).get("materials",{})
    m.safe_id(camera)
    if meta["format"] == "shorts":
        if item != "@run":
            raise ValueError("Use run-wide webcam coverage without --id for Shorts")
        owner = meta["owner"]
        scope = [[0, meta["duration"]]]
    else:
        scope = journal.get("visual",{}).get("assignments",{}).get(item)
        owner = journal.get("editors",{}).get(item)
        if not scope or not owner:
            raise ValueError("Supply the assigned episode --id for webcam coverage")
    if spans is not None:
        from .gap_windows import intersect
        scope = intersect(scope, normalize_spans(spans,meta["duration"]))
    seen, missing = [], set()
    for _, windows, lost in confirmed(run,journal,meta,camera_scope=(item,owner,camera)):
        seen.extend(windows)
        missing.update(t for t in lost if any(a<=t<b for a,b in scope))
    unseen = subtract(scope,seen)
    return dict(item=item, camera=camera, owner=owner, spans=scope, unseen=unseen,
                seconds=sum(b-a for a,b in unseen), missing=sorted(missing))


def command(run,args):
    if args.view != "normal":
        raise ValueError("Unavailable for blind review")
    if args.action=="coverage":
        if args.area == "webcam":
            if len(args.id or [])>1:
                raise ValueError("Select one episode per webcam report")
            result=webcam_coverage(run,item=(args.id or ["@run"])[0],
                                   camera=args.camera or "main",spans=args.span)
            if args.json:
                return json.dumps(result,ensure_ascii=False)
            gaps=result["unseen"]
            head=", ".join(f"{a:g}–{b:g}" for a,b in gaps[:6])
            if len(gaps)>6:
                head+=" … (--json)"
            return f'{result["item"]} webcam={result["camera"]} unseen={len(gaps)} ({result["seconds"]:.3f}s) {head}'.strip()
        if args.camera is not None:
            raise ValueError("Use --camera with --area webcam")
        result=coverage(run, spans=args.span, ids=args.id)
        if args.hz is not None:
            from math import ceil
            if not isfinite(args.hz) or args.hz <= 0:
                raise ValueError("Invalid sample rate")
            for row in result["items"].values():
                if row["pending"] is not None:
                    row["estimated_cells"]=sum(ceil((b-a)*args.hz) for a,b in row["pending"])
        if not args.json:
            return (" ".join(f"{key}={len(val)}" for key,val in result.items() if key!="items" and isinstance(val,list))
                    + " " + " ".join(f"{k}={len(v['unseen'])}" for k,v in result.items() if k.startswith("shorts-"))
                    + " " + " ".join(f"{k}={len(v['pending']) if v['pending'] is not None else '?'}"
                                     for k,v in result["items"].items())).strip()
    else:
        if len(args.id or [])>1:
            raise ValueError("Confirm one assignment at a time")
        result=record_seen(run,item=(args.id or ["@run"])[0], owner=args.owner,
                           purpose=args.purpose, area=args.area, evidence=vars(args))
    return json.dumps(result,ensure_ascii=False)
