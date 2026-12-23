"""One mutable editorial handoff per long-form episode, separate from technical checks."""
from contextlib import contextmanager
from fractions import Fraction
import math
from pathlib import Path
import re

from . import materials as m, read_json, write_json
from .edit_dependencies import parts
from .run import open_run
from .write_guard import exclusive


def path_for(run, item):
    return Path(run) / "review" / m.safe_id(item) / "remarks.json"


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _seconds(value):
    if isinstance(value, str):
        fields = value.strip().split(":")
        if len(fields) > 3 or not all(f.isdigit() for f in fields[:-1]):
            raise ValueError("Invalid time")
        value = sum(int(f) * 60**i for i, f in enumerate(reversed(fields[:-1]), 1)) + float(fields[-1])
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("Expected nonnegative seconds")
    return value


def _span(value):
    if isinstance(value, str):
        value = re.split(r"\s*[-–—]\s*", value)
    if not isinstance(value, (tuple, list)):
        value = [value]
    span = [_seconds(t) for t in value]
    if len(span) not in (1, 2) or (len(span) == 2 and span[1] <= span[0]):
        raise ValueError("Expected one time or an increasing range")
    return span


def _map_draft(run,item,row,proofs):
    from .draft_frames import verified_clock
    ref = row["draft_ref"]
    if not _text(ref) or "time" not in row:
        raise ValueError("Supply the draft reference and interval")
    if ref not in proofs:
        source = m.entry_for(run,ref,verify=False)
        if source["item"] != item:
            raise ValueError("Draft belongs to another episode")
        proofs[ref] = dict(source,intervals=verified_clock(run,source))
    proof = proofs[ref]
    fps = Fraction(proof["profile"]["fps"])
    times = [round(Fraction(str(t))*fps) for t in _span(row["time"])]
    start, stop = times[0], times[1] if len(times) == 2 else times[0]+1
    if not proof["intervals"] or stop > proof["intervals"][-1][1] or stop <= start:
        raise ValueError("Remark outside the referenced draft")
    result = []
    for a,b,x,_ in proof["intervals"]:
        left,right = max(start,a),min(stop,b)
        if left < right:
            result.append([float((x+left-a)/fps), float((x+right-a)/fps)])
    return result


def _target(run, item):
    work = m.lookup(run,item,"work") or m.lookup(run,item,"build")
    if not work or work["kind"] != "plan" or work["item"] != item:
        raise ValueError(f"{item}: select a work map first")
    return work


def _content(work, item, data=None):
    plan = Path(work["path"])
    groups = parts(read_json(plan) if data is None else data,item,Path(work.get("base_dir") or plan.parent))
    # Titles, chapters, tags and description are not part of the edit.
    groups.pop("publication", None)
    groups.pop("chapters", None)
    return m.digest(groups)


def _closed(row):
    return row["status"] in ("verified", "rejected") and bool(row.get("confirmed_by"))


def _validate(doc, meta, item, editor):
    if (not isinstance(doc,dict) or doc.get("run_id") != meta["run_id"] or doc.get("id") != item
            or not _text(doc.get("work_ref")) or type(doc.get("revision")) is not int
            or type(doc.get("complete")) is not bool or not isinstance(doc.get("items"),list)):
        raise ValueError(f"{item}: invalid or foreign remarks.json")
    reviewer = doc.get("reviewer")
    if reviewer is not None and (not _text(reviewer) or reviewer in (editor,meta["owner"])):
        raise ValueError("Independent reviewer required")
    if doc["complete"] and not reviewer:
        raise ValueError("Missing reviewer")
    for number,row in enumerate(doc["items"],1):
        if (not isinstance(row,dict) or type(row.get("id")) is not int or row["id"] != number
                or type(row.get("rev")) is not int or row["rev"] < 1 or not _text(row.get("remark"))
                or row.get("status") not in ("open","fixed","rejected","verified")):
            raise ValueError(f"Invalid remark #{number}")
        if row["status"] != "open" and not _text(row.get("decision")):
            raise ValueError(f"Missing decision for #{number}")
        if "confirmed_by" in row and (not _closed(row) or row["confirmed_by"] not in (reviewer,meta["owner"])):
            raise ValueError(f"Invalid confirmation for #{number}")
        if row["status"] == "verified" and not _closed(row):
            raise ValueError(f"Missing confirmation for #{number}")
        if "time" in row:
            _span(row["time"])
        if "draft_ref" in row and (not _text(row["draft_ref"]) or "time" not in row):
            raise ValueError(f"Invalid draft reference for #{number}")


def _read(run,item,meta,editor):
    path = path_for(run,item)
    if not path.is_file():
        raise ValueError(f"{item}: missing remarks.json")
    doc = read_json(path)
    _validate(doc,meta,item,editor)
    return doc


def _editor(run,item):
    return m.inputs(run).get("materials",{}).get("editors",{}).get(item)


def _same(doc, work, item):
    if doc.get("version") != work.get("version"):
        return False
    return doc["work_ref"] == work["ref"] or doc.get("edit") == _content(work,item)


def _matches_requested(run, item, expected, work):
    if not expected:
        return False
    if expected == work["ref"]:
        return True
    old = m.entry_for(run,expected)
    return (old["kind"] == "plan" and old["item"] == item and
            old.get("version") == work.get("version") and
            _content(old,item) == _content(work,item))


def show(run,item):
    return _read(run,item,open_run(run),_editor(run,item))


@contextmanager
def _change(run,item,owner,*,revision=None,rebind=False,expected=None):
    meta = open_run(run)
    if meta["format"] != "highlights" or not _text(owner):
        raise ValueError("Supply the owner of a highlights review")
    path = path_for(run,item)
    path.parent.mkdir(parents=True,exist_ok=True)
    with exclusive(path.with_suffix(".lock")):
        work = _target(run,item)
        if (expected is not None or not path.exists()) and not _matches_requested(run,item,expected,work):
            raise ValueError(f"{item}: confirm the reviewed map with --work-ref {work['ref']}")
        editor = _editor(run,item)
        role = "lead" if owner == meta["owner"] else "editor" if owner == editor else "reviewer"
        if path.exists():
            doc = _read(run,item,meta,editor)
            if not rebind and not _same(doc,work,item):
                raise ValueError(f"{item}: changed edit, rebase remarks first")
        else:
            if rebind:
                raise ValueError("No remarks to rebase")
            doc = dict(id=item,run_id=meta["run_id"],revision=0,complete=False,items=[])
        if revision is not None and (type(revision) is not int or doc["revision"] != revision):
            raise ValueError(f"Remarks conflict. Current revision {doc['revision']}")
        initial = m.digest(doc)
        if role == "reviewer":
            if doc.setdefault("reviewer",owner) != owner:
                raise ValueError("Only the assigned reviewer can confirm remarks")
        if doc.get("work_ref") != work["ref"]:
            doc.update(work_ref=work["ref"],version=work.get("version"),edit=_content(work,item))
        yield doc,role
        _validate(doc,meta,item,editor)
        if m.digest(doc) == initial:
            return
        if _target(run,item)["ref"] != work["ref"]:
            raise ValueError("Map changed during update")
        doc["revision"] += 1
        write_json(path,doc)


def _apply(doc, role, owner, change):
    if not isinstance(change,dict) or change.keys()-{"id","rev","time","draft_ref","remark","status","decision"}:
        raise ValueError("Invalid remark update")
    rows = doc["items"]
    if "id" in change:
        key = change["id"]
        if type(key) is not int or not 1 <= key <= len(rows):
            raise ValueError("Unknown remark ID")
        old = rows[key-1]
        if type(change.get("rev")) is not int or change["rev"] != old["rev"]:
            return old
        if "remark" in change:
            raise ValueError("Keep the original proposal. Add a new observation")
        row = dict(old,rev=old["rev"]+1)
        if "time" in change or "draft_ref" in change:
            if role == "editor" or change.get("status","open") != "open":
                raise ValueError("Reopen the observation to change its timing")
            row.pop("source",None)
            if "time" in change:
                row["time"] = _span(change["time"])
            if "draft_ref" in change:
                if change["draft_ref"] is None:
                    row.pop("draft_ref",None)
                else:
                    row["draft_ref"] = change["draft_ref"]
    else:
        if "rev" in change or not _text(change.get("remark")):
            raise ValueError("Supply a new remark")
        key = len(rows)+1
        row = dict(id=key,rev=1,remark=change["remark"])
        if "time" in change:
            row["time"] = _span(change["time"])
        if "draft_ref" in change:
            row["draft_ref"] = change["draft_ref"]
        rows.append(row)
        doc["complete"] = False
    status = change.get("status","open")
    if status == "fixed" and role == "reviewer":
        raise ValueError("Only the editor or lead can mark a fix")
    if status == "verified" and role == "editor":
        raise ValueError("The reviewer or lead must confirm the result")
    row.pop("confirmed_by",None)
    if status == "open":
        row.pop("decision",None)
        doc["complete"] = False
    elif status in ("fixed","rejected"):
        row["decision"] = change.get("decision")
    if status == "verified":
        if "decision" in change:
            row["decision"] = change["decision"]
        if row.get("status") == "rejected":
            status = "rejected"
    if status in ("verified","rejected") and role != "editor":
        row["confirmed_by"] = owner
    row["status"] = status
    rows[key-1] = row
    return None


def update(run,item,owner,changes,*,work_ref=None):
    if not changes:
        raise ValueError("Empty remark batch")
    conflicts,updated,proofs = [],[],{}
    with _change(run,item,owner,expected=work_ref) as (doc,role):
        for change in changes:
            conflict = _apply(doc,role,owner,change)
            if conflict:
                conflicts.append(conflict)
            else:
                key = change.get("id",len(doc["items"]))
                row = doc["items"][key-1]
                if "draft_ref" in row and "source" not in row:
                    row["source"] = _map_draft(run,item,row,proofs)
                updated.append(dict(id=key,rev=row["rev"]))
    return dict(id=item,revision=doc["revision"],updated=updated,conflicts=conflicts)


def finish(run,item,owner,revision,*,work_ref=None):
    proofs = {}
    with _change(run,item,owner,revision=revision,expected=work_ref) as (doc,role):
        if role != "reviewer":
            raise ValueError("Only the independent reviewer can finish the list")
        for row in doc["items"]:
            ref = row.get("draft_ref")
            if ref:
                mapped=_map_draft(run,item,row,proofs)
                if row.setdefault("source",mapped) != mapped:
                    raise ValueError("Draft clock changed during review")
        doc["complete"] = True
    return dict(id=item,revision=doc["revision"],complete=True)


def rebase(run,item,owner,revision,work_ref,reopen):
    with _change(run,item,owner,revision=revision,rebind=True) as (doc,role):
        if role != "reviewer" or doc["work_ref"] != work_ref:
            raise ValueError("Reviewer and exact new work reference required")
        keys = set(reopen)
        if not keys.issubset({row["id"] for row in doc["items"]}):
            raise ValueError("Unknown remark ID")
        for row in doc["items"]:
            row["rev"] += 1
            if row["id"] in keys:
                row["status"] = "open"
                row.pop("confirmed_by",None)
                row.pop("decision",None)
        if keys:
            doc["complete"] = False
    return dict(id=item,revision=doc["revision"],reopened=sorted(keys))


def status(run,item,*,work_ref=None,plan=None):
    doc = show(run,item)
    work = _target(run,item)
    reasons = []
    if not _same(doc,work,item):
        reasons.append(f"rebase required for {work['ref']}")
    if work_ref and work_ref != work["ref"]:
        reasons.append("different build map")
    if plan is not None and _content(work,item,plan) != _content(work,item):
        reasons.append("different edit in supplied map")
    if not doc["complete"]:
        reasons.append("reviewer has not finished the list")
    pending = [row for row in doc["items"] if not _closed(row)]
    return dict(id=item,revision=doc["revision"],work_ref=work["ref"],ready=not (pending or reasons),
                total=len(doc["items"]),pending=pending,reasons=reasons)


def summary(state):
    head = f"{state['id']} — рассмотрено {state['total']-len(state['pending'])}/{state['total']}"
    details = [*state["reasons"], *(f"#{x['id']} {x['status']}: {x['remark']}" for x in state["pending"])]
    return "\n".join([head,*details])


def require_ready(run,item,*,work_ref=None,plan=None):
    if open_run(run)["format"] == "highlights":
        result = status(run,item,work_ref=work_ref,plan=plan)
        if not result["ready"]:
            raise ValueError("remarks: "+summary(result))


@contextmanager
def selection_guard(run,item,stage,row):
    """Keep the last check and new selection atomic for cooperating writers."""
    path = path_for(run,item)
    path.parent.mkdir(parents=True,exist_ok=True)
    with exclusive(path.with_suffix(".lock")):
        build = row if stage == "build" else m.lookup(run,item,"build")
        require_ready(run,item,work_ref=(build or {}).get("work_ref"),
                      plan=read_json(Path(build["path"])) if build else None)
        yield
