"""Batch individual zooms or scenes on the same normalized edit timeline."""
import argparse
from fractions import Fraction
from pathlib import Path
import tempfile

from stream_core import write_json
from stream_core.batch import progress, raise_blocked, run_items
from stream_core.materials import inputs, lookup, register
from stream_core.media_identity import file_identity
from stream_core.package import digest
from stream_core.review import evidence_digest
from stream_core.run import open_run
import zoom_comparison as compare
from zoom_preview import matching_zoom, preview_window, scene_window, select_zooms


class _Interval(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        ranges = list(getattr(namespace, self.dest, None) or [])
        ranges.append((option_string[2:].split("-")[0], values))
        setattr(namespace, self.dest, ranges)


def add_options(parser):
    group = parser.add_argument_group("continuous scenes")
    group.add_argument("--continuous", action="store_true", help="Render one continuous window per range or zoom group")
    for clock in ("source", "edit"):
        group.add_argument("--"+clock+"-range", nargs=2, type=float, action=_Interval, dest="ranges",
                           metavar=("IN", "OUT"), help="Repeatable interval in seconds for --continuous")
    group.add_argument("--before", type=float, help="Override leading --context in seconds")
    group.add_argument("--after", type=float, help="Override trailing --context in seconds")
    group.add_argument("--only-selected", action="store_true", help="Diagnostic scene showing only requested effects")
    group.add_argument("--original", action="store_true", help="Include an unzoomed version of a scene")
    group.add_argument("--separate", action="store_true", help="Request individual pairs for every target in --all")
    group.add_argument("--no-sheets", action="store_true", help="Skip preview sheets")
    group.add_argument("--cell", type=int, nargs=2, metavar=("WIDTH", "HEIGHT"), help="Sheet cell size in pixels")


def _list(value):
    return value if isinstance(value, (tuple, list)) else ([] if value is None else [value])


def _map_source(clips, source):
    return next((c["at"] + source - c["in"] for c in clips if c["in"] <= source < c["out"]), None)


def _records(args, paths):
    """Discover registered previews of this episode only. Explicit folders win."""
    roots = []
    if getattr(args, "run", None):
        entries = inputs(args.run).get("materials", {}).get("entries", {})
        for row in entries.values():
            if row["item"] != args.episode or row["kind"] not in ("zoom_scene", "zooms"):
                continue
            path = Path(args.run) / row["path"]
            if path.name == "zooms.json" and path.is_file() and digest(path) == row["sha256"]:
                roots.append(path.parent.resolve())
    for root in dict.fromkeys(roots + [Path(p).resolve(strict=True) for p in paths]):
        yield from compare.prior_records(root)


def _contains(w, row, duration, before, after):
    return (w["first"] <= max(0, row["at"] - before) and
            w["last"] >= min(duration, row["at"] + row["end"] - row["start"] + after))


def _covered(rows, clips, duration, records, before, after, stamp):
    """Return one job per reusable recording, with a separate result for each covered zoom."""
    assigned = set()
    for folder, report in reversed(records):
        info = report.get("scene")
        if not isinstance(info, dict) or info.get("diagnostic") is not False:
            continue
        try:
            first = _map_source(clips, info["source_start"])
            if first is None:
                continue
            last = first + info["frames"]
            w = scene_window(clips, duration, rows, {"edit": (first, last)}, 0, 0)
            if stamp(w) != report["pair_key"]:
                continue
            members = [z for z in w["targets"] if z["number"] not in assigned
                       and _contains(w, z, duration, before, after)]
            if not members or digest(folder / "zoom.mp4") != report["hashes"]["zoom.mp4"]:
                continue
        except (OSError, KeyError, ValueError, TypeError):
            continue
        assigned.update(x["number"] for x in members)
        yield dict(anchor=info, members=members)
    for row in rows:
        if row["number"] not in assigned:
            yield dict(single=row, members=[row])


def _requests(args, clips, duration, rows, fps, records, before, after, stamp):
    scene = getattr(args, "continuous", False)
    only = getattr(args, "only_selected", False)
    separate = getattr(args, "separate", False)
    ranges = getattr(args, "ranges", None) or []
    numbers = _list(getattr(args, "zoom", None))
    times = _list(getattr(args, "source_time", None))
    if not scene and (ranges or only or getattr(args, "original", False)):
        raise ValueError("Use --continuous for ranges, --original or --only-selected")
    if separate and not getattr(args, "all", False):
        raise ValueError("--separate requires --all")
    if getattr(args, "all", False):
        if scene or numbers or times:
            raise ValueError("Choose --all or explicit zooms/scenes")
        return list(_covered(rows, clips, duration, [] if separate else records, before, after, stamp))
    if not scene or numbers or times:
        selected = select_zooms(clips, [r["target"] for r in rows if "box" in r["target"]], fps,
                                numbers=numbers, times=times)
    else:
        selected = []
    if not scene:
        return [dict(single=row, members=[row]) for row in selected]
    if (ranges and selected and not only) or (only and not selected):
        raise ValueError("Use --only-selected with explicit targets to filter a range")
    if not ranges and not selected:
        raise ValueError("--continuous needs --zoom, --source-time, --edit-range or --source-range")
    return [dict(span=span, group=selected, only=only) for span in ranges or [None]]


def _window(job, layout, before, after, frames):
    clips, duration, rows = layout
    if "single" in job:
        z = matching_zoom(job["single"], rows)
        return preview_window(z["target"], clips, duration, before, after=after, number=z["number"])
    if "anchor" in job:
        info = job["anchor"]
        first = _map_source(clips, info["source_start"])
        if first is None:
            raise ValueError("Reusable scene removed from the edit")
        w = scene_window(clips, duration, rows, {"edit": (first, first+info["frames"])}, 0, 0)
        if not all(_contains(w, matching_zoom(row, w["targets"]), duration, before, after)
                   for row in job["members"]):
            raise ValueError("Scene context changed, repeat --all")
        return w
    request = dict(numbers=[matching_zoom(v, rows)["number"] for v in job["group"]], only=job["only"])
    if job["span"]:
        key, bounds = job["span"]
        request[key] = tuple(frames(v) for v in bounds)
    return scene_window(clips, duration, rows, request, before, after)


def run_previews(args, tools, source, info, episode, read_layout, frame, render):
    fps = Fraction(info["fps"])
    def frames(seconds):
        return frame(seconds, fps)
    def context(name):
        seconds = getattr(args, name, None)
        return frames(args.context if seconds is None else seconds)
    before, after = context("before"), context("after")
    cell = getattr(args, "cell", None)
    if cell and min(cell) <= 0:
        raise ValueError("Expected positive --cell dimensions")
    if getattr(args, "hz", None) is not None and Fraction(str(args.hz)) <= 0:
        raise ValueError("Expected positive --hz")
    run = getattr(args, "run", None)
    run_id = open_run(run)["run_id"] if run else None
    paths = _list(getattr(args, "reuse_from", None))
    if paths and not run_id:
        raise ValueError("--reuse-from needs --run for zoom previews")
    records = list(_records(args, paths))
    pairs, originals = {}, {}
    for path, data in reversed(records):
        pairs.setdefault(data["pair_key"], []).append((path, data))
        if "original.mp4" in data["hashes"] and data.get("original_key"):
            originals.setdefault(data["original_key"], []).append((path, data))
    identity = file_identity(source)
    timeline = dict(fps=info["fps"], width=info["width"], height=info["height"],
                    source={"video_index": info["video_index"]})
    settings = dict(run=run_id, episode=args.episode, track=args.audio_track, timeline=timeline,
                    ffmpeg=str(tools.ffmpeg))
    def stamp(w):
        return compare.pair_key(w, identity, settings)
    initial = read_layout(episode)
    work = _requests(args, *initial, fps, records, before, after, stamp)
    root = args.folder.resolve()
    if root.exists():
        raise ValueError(f"Choose a new preview folder: {root}")
    split = getattr(args, "all", False) or len(work) != 1
    (root if split else root.parent).mkdir(parents=True, exist_ok=not split)
    jobs = getattr(args, "jobs", 3)
    by_id = {}
    for index, job in enumerate(work, 1):
        single = job.get("single")
        key = str(single["number"]) if single else f"scene-{index:03d}"
        job["folder"] = (f"zoom-{single['number']:03d}" if single else key) if split else "."
        by_id[key] = job
    errors = {}

    def produce(key):
        job = by_id[key]
        dest = root/job["folder"]
        w = _window(job, initial, before, after, frames)
        token = stamp(w)
        original = compare.original_key(w, identity, settings)
        side = getattr(args, "side_by_side", False)
        include = "single" in job or (bool(w["targets"]) and (getattr(args, "original", False) or side))
        w.update(pair_key=token, original_key=original, previous=pairs.get(token, []),
                 previous_original=originals.get(original), fps=str(fps), width=info["width"],
                 height=info["height"], include_original=include, cell=cell,
                 sheets=not getattr(args, "no_sheets", False))
        if "single" not in job:
            w["scene"] = dict(source_start=w["original"][0]["in"], frames=w["last"]-w["first"],
                              diagnostic=w["diagnostic"])
        with tempfile.TemporaryDirectory(prefix="stream-preview-", dir=dest.parent) as tmp:
            stage = Path(tmp)/"preview"
            stage.mkdir()
            compare.render_pair(stage, w, source, timeline, tools, args.audio_track, jobs, render)
            for attempt in range(2):
                result = compare.compare_pair(stage, w, tools, hz=getattr(args, "hz", None),
                                              side_by_side=side, jobs=jobs, labels_only=bool(attempt))
                current = _window(job, read_layout(), before, after, frames)
                if file_identity(source) != identity or stamp(current) != token:
                    raise ValueError(f"Source or motion changed during preview {key}")
                if not result["complete"]:
                    raise ValueError(f"Missing required frame for {key}")
                if current["first"] == w["first"]:
                    break
                w.update(current, previous=None)
            else:
                raise ValueError("Edit time changed again")
            stage.rename(dest)
            job["current"] = current
        return dest

    states = run_items(list(by_id), produce, errors=errors, jobs=jobs,
                       on_done=progress(len(work), verbose=getattr(args,"verbose",False)))
    if getattr(args, "all", False) and len(read_layout()[2]) != len(initial[2]):
        errors["map"] = "Zoom selection changed during preview, repeat --all"
    items = []
    for index, (key, job) in enumerate(by_id.items(), 1):
        result = job.get("current", {})
        data = dict(folder=job["folder"], status=states[key], reason=errors.get(key),
                    scene="single" not in job)
        if "members" in job:
            for z in job["members"]:
                now = matching_zoom(z, result["targets"]) if result else None
                items.append(dict(data, number=z["number"], current_number=now["number"] if now else None,
                                  source_frame=z["start"]))
        else:
            items.append(dict(data, number=index, range=job["span"],
                              edit_frames=[result["first"], result["last"]] if result else None,
                              numbers=[z["number"] for z in result.get("targets", [])],
                              diagnostic=job["only"]))
    items.sort(key=lambda i: i["number"])
    if root.is_dir():
        manifest = root/"zooms.json"
        write_json(manifest, dict(episode=args.episode, plan=evidence_digest(episode), items=items,
                                  complete=not errors, errors=errors))
        if run and (not errors or any(x["status"] == "ready" for x in items)):
            kind = "zoom_scene" if getattr(args,"continuous",False) or errors else "zooms"
            entry = dict(item=args.episode, kind=kind,
                         path=manifest)
            active = lookup(run,args.episode,"work")
            if active and Path(active["path"]) == args.plan.resolve():
                entry.update(work_ref=active["ref"], version=active.get("version"))
            register(run, entry)
        if not split:
            for name in ("original.mp4","zoom.mp4"):
                if (root/name).is_file():
                    print(root/name)
    raise_blocked(errors)
