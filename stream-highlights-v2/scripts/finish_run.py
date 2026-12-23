import argparse
import hashlib
import json
import re
import stat
import sys
from collections import Counter
from fractions import Fraction
from pathlib import Path

from stream_edit import check_episode, check_episode_assets, clock, load_json, package_files, require, validate_episode_id
from stream_core.batch import ITEM_ERRORS, raise_blocked, run_items
from stream_core.package import receipt_path, verification_batch


VIDEO_EXTENSIONS = {".avi", ".m4v", ".mkv", ".mov", ".mp4", ".webm"}


def delivery_fps(value):
    try:
        fps = Fraction(value)
    except (TypeError, ValueError, ZeroDivisionError, OverflowError) as error:
        raise ValueError(f"Invalid FPS: {value!r}") from error
    require(fps > 0, f"Invalid FPS: {value!r}")
    return fps


@verification_batch()
def delivery(bundles, source_override, *, errors=None, selected=None):
    rows, keep = [], set()
    seen, groups = set(), {}
    failures = {} if errors is None else errors
    for bundle in bundles:
        try:
            timeline = load_json(bundle / "timeline.json")
            require(timeline["episodes"], f"В пакете нет выпусков — {bundle}")
            group = {}
            for episode in timeline["episodes"]:
                stem = episode["id"]
                validate_episode_id(stem)
                if selected is not None and selected.get(stem)!=bundle:
                    continue
                require(stem not in group, f"Duplicate episode in the delivery: {stem}")
                group[stem] = episode
        except ITEM_ERRORS as error:
            failures[str(bundle)] = str(error)
            continue
        duplicates = seen.intersection(group)
        require(not duplicates, f"Duplicate episode in the delivery: {', '.join(sorted(duplicates))}")
        seen.update(group)
        groups[bundle] = group
    for bundle, group in groups.items():
        try:
            timeline, source, audio = package_files(bundle, source_override, check_assets=False)
            require([e for e in timeline["episodes"] if e["id"] in group] == list(group.values()), "Timeline changed during delivery")
            keep.update((source, audio, (bundle / "timeline.json").resolve(),
                         (bundle / timeline["source"]["path"]).resolve()))
            if original := timeline["source"].get("original"):
                keep.add((bundle / original).resolve())
            fps = delivery_fps(timeline.get("fps"))
        except ITEM_ERRORS as error:
            failures.update(dict.fromkeys(group, str(error)))
            continue

        def process(stem):
            episode = group[stem]
            keep.update(check_episode_assets(bundle, timeline, episode))
            paths = [bundle / f"{stem}{suffix}" for suffix in (".mp4", ".prproj", ".youtube.txt")]
            for path in paths:
                require(path.is_file() and path.stat().st_size > 0, f"Выпуск ещё не готов — {path}")
                keep.add(path.resolve())
            check_episode(bundle, timeline, source, audio, episode)
            from stream_core.package import require_selected
            if episode.get('draft_binding'):
                require_selected(bundle,stem)
            keep.add(receipt_path(bundle, stem))
            keep.add(bundle / f"{stem}.thumbnail.jpg")
            start = Fraction(episode["clips"][0]["in"]) / fps
            duration = clock(round(Fraction(episode["frames"]) / fps))
            title = " ".join(episode["title"].split()).replace("|", r"\|")
            links = [f"[{label}](<{path.as_posix()}>)"
                     for label, path in zip(("MP4", ".prproj", "YouTube"), paths, strict=True)]
            rows.append((start, stem, f"| {title} | {duration} | {' | '.join(links)} |"))

        run_items(list(group), process, errors=failures)
    if errors is None:
        raise_blocked(failures)
    return sorted(rows), keep


def regular_files(root, keep):
    if root in keep or any(parent in keep for parent in root.parents):
        return
    if not root.is_dir() or root.resolve() != root:
        return
    device = root.parent.stat().st_dev
    pending = [root]
    while pending:
        path = pending.pop()
        if path in keep:
            continue
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        if reparse or info.st_dev != device:
            continue
        if stat.S_ISDIR(info.st_mode):
            pending.extend(path.iterdir())
        elif stat.S_ISREG(info.st_mode):
            yield path, info


def identity(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def scratch_group(relative):
    first = relative.parts[0]
    if first == "asr":
        return "Расшифровки"
    if first == "previews":
        return "Превью и листы кадров"
    if relative.suffix.lower() in VIDEO_EXTENSIONS:
        return "Черновые видео"
    return "Прочие временные файлы"


def removable_files(root,keep,is_scratch):
    from collections import defaultdict
    groups=defaultdict(list)
    for path,info in regular_files(root,keep):
        if info.st_nlink!=1 and (not is_scratch or path.name!='draft.mp4' or not info.st_ino):
            continue
        key=(info.st_dev,info.st_ino) if info.st_ino else str(path)
        groups[key].append((path,info))
    files={}
    for items in groups.values():
        # A protected name or a link outside the run excludes the whole group.
        if any(info.st_nlink!=len(items) for _,info in items):
            continue
        for i,(path,info) in enumerate(items):
            group=scratch_group(path.relative_to(root)) if is_scratch else "Временные экспорты Premiere"
            files[str(path)]={"stat":identity(info),"group":group,
                              "size":info.st_size if i==len(items)-1 else 0}
    return files


@verification_batch()
def scan(scope, *, errors=None):
    run = Path(scope["run"]).resolve(strict=True)
    require(run.is_dir() and run != Path(run.anchor), f"Укажи папку текущего прогона — {run}")
    bundles = {Path(path).resolve() for path in scope["bundles"]}
    override = Path(scope["source"]) if scope["source"] else None
    chosen={k:Path(v) for k,v in scope.get('selected',{}).items()} or None
    rows, keep = delivery(bundles, override, errors=errors,selected=chosen)
    if chosen:
        from stream_core.materials import inputs
        current=inputs(run)['materials']['selected']
        for key,ref in scope['release_refs'].items():
            require(current[key].get('release')==ref,'Release changed since report')
    if errors:
        return rows, {}
    # Cleanup protects the full inventory, including unused assets in older maps.
    # An unreadable inventory must stop the scan before any file is considered.
    for bundle in bundles:
        timeline = load_json(bundle / "timeline.json")
        keep.update((bundle / asset["path"]).resolve() for asset in timeline["assets"].values())
    keep.update(Path(path).resolve() for path in scope["keep"])
    if scope.get('keep_refs'):
        from stream_core.draft_changes import retained_paths
        keep.update(retained_paths(run,set(scope['keep_refs'])))
    if (run/'run.json').exists():
        from stream_core import read_json
        keep.add(Path(read_json(run/'run.json')['source']).resolve())
    scratch = run / "scratch"
    # Versions omitted from delivery can still depend on this run's temporary files.
    # Read them again during clean, even if they appeared after the report.
    from stream_core.assets import protected_paths

    saved = set(bundles)
    if override:
        keep.add(override.resolve())
    for name in scope["keep"]:
        path = Path(name).resolve(strict=True)
        if (path / "timeline.json").is_file():
            saved.add(path)
        elif path.name == "timeline.json" or path.suffix.lower() == ".prproj":
            saved.add(path.parent)
    for path, _ in regular_files(run, set()):
        if (path.name == "timeline.json" and not path.is_relative_to(scratch)
                or path.name.endswith(".verified.json") or path.suffix.lower() == ".prproj"):
            saved.add(path.parent)
    # A missing card must not turn a previously recognised --keep package
    # into an ordinary directory when the approved snapshot is re-read.
    for name, markers in scope.get("retained", {}).items():
        folder = Path(name)
        saved.add(folder)
        require(all((folder / marker).is_file() for marker in markers),
                f"Пропало подтверждение сохранённого пакета — {folder}")
    keep.update(protected_paths(list(saved), source_overrides={folder: override for folder in bundles}))
    scope["retained"] = {str(folder): sorted(path.name for path in folder.glob("*.verified.json"))
                         for folder in saved}
    keep.update(folder for folder in saved if folder.is_relative_to(scratch))
    jobs = [job for job in scope["jobs"] if re.fullmatch(r"job-[0-9a-f]{32}", job)]
    roots = [scratch, *(bundle / ".premiere-jobs" / job for bundle in bundles for job in jobs)]

    files = {}
    for root in roots:
        protected = keep | {bundle for bundle in bundles if bundle.is_relative_to(root)}
        files.update(removable_files(root,protected,root==scratch))
    return rows, files


def size_text(size):
    amount = size
    for suffix in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if amount < 1000 or suffix == "ТБ":
            value = f"{amount:.2f}".rstrip("0").rstrip(".").replace(".", ",")
            return f"{value} {suffix}"
        amount /= 1000


def snapshot_name(contents):
    digest = hashlib.sha256(contents).hexdigest()[:24]
    return f".stream-highlights-cleanup-{digest}.json"


def selected_bundles(run,ids,*,require_cover):
    from stream_core.workflow import release_rows
    status=release_rows(run,ids,require_cover=require_cover)
    chosen={key:Path(status['items'][key]['bundle']) for key in status['ready']}
    return status,chosen


def export_map(run,status):
    from stream_core.workflow import series_map
    from stream_core import write_json
    from stream_core.materials import digest
    data=series_map(status)
    if data:
        file=run/'delivery'/('montage-plan-'+digest(data)[:16]+'.json')
        write_json(file,data)
        print(f'Монтажная карта — {file}')
        for key in status['ready']:
            for kind,path in status['items'][key].get('links',{}).items():
                print(f'{key} · {kind} · {path}')
    return data


def report(args,*,show_table=True,expected_refs=None):
    chosen=status=None
    if not args.bundle:
        status,chosen=selected_bundles(args.run,getattr(args,'ids',None),require_cover=False)
        if expected_refs and {k:status['items'][k]['ref'] for k in chosen}!=expected_refs:
            raise ValueError('Selected series changed during cover delivery')
        args.bundle=list(set(chosen.values()))
        if not args.bundle:
            raise_blocked(status['blocked'])
    elif getattr(args,'ids',None):
        raise ValueError('Choose --id or --bundle')
    scope = {"run": str(args.run.resolve(strict=True)),
             "bundles": sorted({str(path.resolve()) for path in args.bundle}),
             "source": str(args.source.resolve(strict=True)) if args.source else None,
             "keep": sorted({str(path.resolve(strict=True)) for path in args.keep}),
             "keep_refs":sorted(set(getattr(args,'keep_ref',None) or [])),
             "jobs": sorted(set(args.premiere_job))}
    if chosen:
        scope['selected']={k:str(v) for k,v in chosen.items()}
        scope['release_refs']={k:status['items'][k]['ref'] for k in chosen}
    errors = {}
    rows, files = scan(scope, errors=errors)
    if status:
        errors.update(status['blocked'])
    if show_table:
        print("| Выпуск | Длительность | MP4 | Проект Premiere | Метаданные YouTube |")
        print("| --- | --- | --- | --- | --- |")
        for _, _, row in rows:
            print(row)
    raise_blocked(errors)
    if status:
        status['ready']=[i for _,i,_ in rows]
        export_map(args.run,status)
        if getattr(args,'ids',None):
            return
    if not files:
        print("\nФайлов для очистки нет.")
        return

    groups = Counter()
    for file in files.values():
        groups[file["group"]] += file["size"]
    total = sum(groups.values())
    print(f"\nВременные файлы — {size_text(total)} ({total} байт, файлов {len(files)}).")
    for group, size in groups.most_common():
        print(f"- {group} — {size_text(size)}")
    contents = json.dumps({"scope": scope, "files": files}, sort_keys=True, ensure_ascii=False).encode("utf-8")
    snapshot = Path(scope["run"]) / snapshot_name(contents)
    if not snapshot.exists():
        with snapshot.open("xb") as output:
            output.write(contents)
    require(snapshot.read_bytes() == contents, f"Расчёт изменился — {snapshot}")
    print(f"\nФайл расчёта — {snapshot}")


def clean(snapshot):
    snapshot = snapshot.resolve(strict=True)
    contents = snapshot.read_bytes()
    require(snapshot.name == snapshot_name(contents), "Файл расчёта изменился")
    plan = json.loads(contents)
    scope, approved = plan["scope"], plan["files"]
    require(isinstance(scope.get("retained"), dict), "Обнови расчёт с перечнем сохраняемых пакетов")
    require(snapshot.parent == Path(scope["run"]).resolve(), "Расчёт относится к другой папке прогона")
    _, current = scan(scope)
    for name,entry in approved.items():
        if Path(name).exists():
            require(current.get(name)==entry,"Расчёт устарел, повтори report перед очисткой")
    deleted = removed_bytes = missing = 0
    errors = []
    for name, entry in approved.items():
        path = Path(name)
        try:
            info = path.lstat()
            require(name in current, "файл теперь защищён или находится вне области очистки")
            require(path.resolve(strict=True) == path and identity(info) == entry["stat"],
                    "файл изменился после расчёта")
            path.unlink()
        except FileNotFoundError:
            missing += 1
        except (OSError, ValueError) as error:
            errors.append((path, error))
        else:
            deleted += 1
            removed_bytes += entry["size"]

    print(f"Удалено файлов — {deleted}, суммарный размер — {size_text(removed_bytes)} ({removed_bytes} байт).")
    if missing:
        print(f"Уже отсутствовали — {missing}.")
    if new := current.keys() - approved.keys():
        print(f"Новых файлов оставлено — {len(new)}.")
    for path, error in errors:
        print(f"Оставлен файл {path} — {error}")
    return int(bool(errors))


def main():
    parser = argparse.ArgumentParser(description="Summarize delivered stream episodes and clean approved run files")
    commands = parser.add_subparsers(dest="command", required=True)
    preview = commands.add_parser("report", help="Print the episode table and save a cleanup list")
    preview.add_argument("run", type=Path)
    preview.add_argument("--bundle",action="append",type=Path)
    preview.add_argument("--id",dest="ids",action="append")
    preview.add_argument("--source", type=Path, help="The same relocated source used to verify the packages")
    preview.add_argument("--keep-ref",action="append",default=[])
    preview.add_argument("--keep", action="append", type=Path, default=[])
    preview.add_argument("--premiere-job", action="append", default=[], metavar="JOB_ID")
    apply = commands.add_parser("clean", help="Permanently delete unchanged files from the approved list")
    apply.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    if args.command == "clean":
        return clean(args.snapshot)
    require(all(re.fullmatch(r"job-[0-9a-f]{32}", job) for job in args.premiere_job), "Некорректный ID задания Premiere")
    report(args)
    return 0


if __name__ == "__main__":
    from stream_core.cli_text import configure_text_streams
    configure_text_streams()
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"finish_run: {error}")
