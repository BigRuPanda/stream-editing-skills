"""Compact commands for the per-episode review log."""
import json
from pathlib import Path

from . import materials, read_json, remarks
from .run import open_run


def configure(commands):
    root = commands.add_parser("remarks", help="Review long-form editorial decisions")
    actions = root.add_subparsers(dest="action",required=True)
    for action in ("check","show","update","finish","rebase"):
        p = actions.add_parser(action)
        p.add_argument("--run",type=Path,required=True)
        if action == "check":
            which = p.add_mutually_exclusive_group(required=True)
            which.add_argument("--id",action="append")
            which.add_argument("--all",action="store_true",help="Check assigned and selected episodes in this run")
            p.add_argument("--json",action="store_true",help="Show readiness and unresolved rows as JSON")
            continue
        p.add_argument("--id",required=True,help="Single episode ID")
        if action == "show":
            continue
        p.add_argument("--owner",required=True,help="Acting reviewer, assigned editor or lead ID")
        p.add_argument("--work-ref",required=action=="rebase",help="Required on the first write and rebase")
        if action == "update":
            batch = p.add_mutually_exclusive_group(required=True)
            batch.add_argument("--file",type=Path,help="JSON object or array of additions/updates")
            batch.add_argument("--data",help="Inline JSON object or array")
        else:
            p.add_argument("--revision",type=int,required=True,help="Expected log revision (0 before creation)")
        if action == "rebase":
            scope = p.add_mutually_exclusive_group(required=True)
            scope.add_argument("--carry",action="store_true",help="No decisions need reopening")
            scope.add_argument("--reopen",type=int,nargs="+")


def check(run,ids,as_json):
    if not ids:
        journal = materials.inputs(run).get("materials",{})
        ids = list(journal.get("editors",{}))
        ids.extend(k for k,s in journal.get("selected",{}).items() if s.get("work") or s.get("build"))
        if not ids:
            raise ValueError("No selected episode maps")
    results = []
    for key in dict.fromkeys(ids):
        try:
            results.append(remarks.status(run,key))
        except (ValueError,OSError,KeyError,TypeError) as exc:
            results.append(dict(id=key,ready=False,total=0,pending=[],reasons=[str(exc)]))
    output = (json.dumps(results,ensure_ascii=False) if as_json else
              "\n".join(remarks.summary(row) for row in results))
    if not all(row["ready"] for row in results):
        print(output)
        raise SystemExit(1)
    return output


def command(args):
    run = args.run.resolve()
    if open_run(run)["format"] != "highlights":
        raise ValueError("Use the existing shorts review process")
    if args.action == "check":
        return check(run,args.id,args.json)
    if args.action == "show":
        result = remarks.show(run,args.id)
    elif args.action == "update":
        data = read_json(args.file) if args.file else json.loads(args.data)
        if not isinstance(data,(dict,list)):
            raise ValueError("Expected a JSON object or array")
        result = remarks.update(run,args.id,args.owner,data if isinstance(data,list) else [data],work_ref=args.work_ref)
        if result["conflicts"]:
            print(json.dumps(result,ensure_ascii=False))
            raise SystemExit(1)
    elif args.action == "finish":
        result = remarks.finish(run,args.id,args.owner,args.revision,work_ref=args.work_ref)
    else:
        result = remarks.rebase(run,args.id,args.owner,args.revision,args.work_ref,args.reopen or [])
    return json.dumps(result,ensure_ascii=False)
