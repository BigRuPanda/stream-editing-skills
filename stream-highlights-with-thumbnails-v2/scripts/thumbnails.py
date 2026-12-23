import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path


HERE = Path(__file__).resolve().parent
BASE = Path(os.environ.get("STREAM_HIGHLIGHTS_ROOT", HERE.parents[1] / "stream-highlights-v2")).resolve()
if not (BASE / "scripts" / "stream_edit.py").is_file():
    sys.exit(f"Install stream-highlights-v2 next to this skill or set STREAM_HIGHLIGHTS_ROOT: {BASE}")

sys.path.insert(0, str(BASE / "scripts"))
from finish_run import delivery
from stream_core.package import attach_cover, require_package, verification_batch
from stream_edit import check_episode_assets, episode_files, package_files
from media_export import MediaTools
from stream_edit import clock, frame, load_json, normalize_clips, require, signature, validate_episode_id, write_json
from stream_core.media_identity import file_identity
from stream_core.batch import raise_blocked, run_items, add_jobs, progress


def canvas(*args):
    runtime = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node"
    bundled_node = runtime / "bin" / ("node.exe" if os.name == "nt" else "node")
    node = str(bundled_node) if bundled_node.is_file() else shutil.which("node")
    require(node, "Locate Node.js with @napi-rs/canvas")
    env = os.environ.copy()
    env["NODE_PATH"] = os.pathsep.join(filter(None, (str(runtime / "node_modules"), env.get("NODE_PATH"))))
    subprocess.run([node, str(HERE / "canvas.mjs"), *map(str, args)], check=True, env=env)


def media_tools():
    config = load_json(BASE / "scripts" / "asr-local.json")
    return MediaTools(config["ffmpeg"], config["ffprobe"])


def media_frame(value, info):
    index = frame(value, Fraction(info["fps"]))
    require(0 <= index < info["frames"], f"Frame is outside the source at {value} seconds")
    return index


def frame_span(index, info, clips=()):
    """Keep the nearest-picture search within the same cut, including portraits outside the edit."""
    fps = Fraction(info["fps"])
    start, end = 0, info["frames"]
    for clip in clips:
        for edge in (clip["in"], clip["out"]):
            if edge <= index:
                start = max(start, edge)
            else:
                end = min(end, edge)
    return float(start / fps), float(end / fps)


def inside(actual, span):
    return type(actual) in (float, int) and span[0] <= actual < span[1]


def extract_many(source, info, items, *, spans):
    from stream_core.frames import FrameRequest, read_many
    fps = Fraction(info["fps"])
    requests = [FrameRequest(str(index), float(index / fps), spans[index], "near", crop=crop, required=True)
                for index, _, crop in items]
    outputs = {index: image for index, image, _ in items}
    actual = {}
    for hit in read_many(BASE / "scripts" / "asr-local.json", source, info["video_index"], requests):
        index = int(hit.id)
        require(hit.image is not None and inside(hit.actual, spans[index]),
                f"No usable frame at {hit.requested:.6f} s within {spans[index]}. Choose another time.")
        hit.image.save(outputs[index])
        actual[index] = hit.actual
    require(actual.keys() == outputs.keys(), "Missing required thumbnail frame")
    return actual


def grab(args):
    source, output = args.source.resolve(strict=True), args.output.resolve()
    require(output.suffix.lower() == ".png", "Use a .png file for the extracted frame")
    tools = media_tools()
    info = tools.source_info(source, args.audio_track)
    index = media_frame(args.time, info)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="thumbnail-frame-", dir=output.parent) as directory:
        staged = Path(directory) / "frame.png"
        actual = extract_many(source, info, [(index, staged, args.crop)], spans={index: frame_span(index, info)})
        if args.grid:
            grid = Path(directory) / "grid.png"
            canvas("grid", staged, grid)
            staged = grid
        staged.replace(output)
    print(f"{actual[index]:.6f} s · запрос {args.time:.6f} s · {output}")


from stream_core.cover_checks import in_episode,assess_cover


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def layer_digest(name: str, inputs: dict) -> str:
    data = json.dumps([1, name, inputs], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def saved_object(path):
    try:
        data = load_json(path)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def matching_file(path, digest):
    try:
        return isinstance(digest, str) and sha256(path) == digest
    except OSError:
        return False


def verified_frames(source, info, spans, frame_inputs, folder, stage):
    paths = {}
    pending = {}
    fps = Fraction(info["fps"])
    for index, span in spans.items():
        key = layer_digest("source-frame", {**frame_inputs, "frame": index, "mode": "near"})
        path = folder / f"{key}.png"
        receipt = saved_object(path.with_suffix(".json"))
        digest = receipt.get("sha256") if receipt.get("key") == key else None
        actual = receipt.get("actual")
        # A wider scene may expose a closer picture. Exact hits remain reusable after recuts.
        eligible = actual == float(index / fps) or receipt.get("span") == list(span)
        if not eligible or not inside(actual, span) or not matching_file(path, digest):
            pending[index] = (stage / path.name, path)
        paths[index] = (path, digest, actual)
    if pending:
        items = [(index, image, None) for index, (image, _) in pending.items()]
        times = extract_many(source, info, items, spans=spans)
        require(file_identity(source) == frame_inputs["source"], "The source changed during frame extraction")
        folder.mkdir(exist_ok=True)
        for index, (image, path) in pending.items():
            digest = sha256(image)
            receipt = image.with_suffix(".json")
            write_json(receipt, {"key": path.stem, "sha256": digest, "actual": times[index], "span": spans[index]})
            image.replace(path)
            receipt.replace(path.with_suffix(".json"))
            paths[index] = (path, digest, times[index])
    return paths


def render_cover(layout, stage, draft, portrait_receipt):
    write_json(stage / "layout.json", layout)
    portrait_path = draft / "portrait.png"
    digest = portrait_receipt.get("sha256")
    cache = {"image": str(portrait_path), "sha256": digest} if digest else {}
    write_json(stage / "portrait-cache.json", cache)
    try:
        canvas("build", stage / "layout.json", stage, stage / "portrait-cache.json")
    except subprocess.CalledProcessError:
        for name in ("subject-check.jpg", "caption-check.jpg"):
            if (stage / name).is_file():
                publish_file(stage / name, draft / name)
        raise
    return load_json(stage / "layout-check.json")


def build(args):
    run = args.run.resolve(strict=True)
    spec = args.spec.resolve(strict=True)
    settings = load_json(spec)
    episode_id = settings["episode"]
    validate_episode_id(episode_id)
    source = (spec.parent / settings["source"]).resolve(strict=True)
    plan = load_json((spec.parent / settings["plan"]).resolve(strict=True))
    episodes = [episode for episode in plan["episodes"] if episode["id"] == episode_id]
    require(len(episodes) == 1, f"Expected one episode named {episode_id} in the approved plan")
    tools = media_tools()
    source_identity = file_identity(source)
    source_signature = signature(source)
    info = tools.source_info(source, args.audio_track)
    require(file_identity(source) == source_identity, "The source changed during inspection")
    fps = Fraction(info["fps"])
    clips, duration = normalize_clips(episodes[0], fps, info, include_zoom=False)
    evidence = [media_frame(value, info) for value in settings.get("evidence", [])]
    for index in evidence:
        in_episode(index, clips, "Caption evidence")
    folder = run / "scratch" / "previews" / episode_id
    analysis=getattr(args,'analysis_run',None) or run
    work_ref=None
    if (analysis/'run.json').is_file():
        from stream_core.cover_checks import work_for_path
        from stream_core.run import open_run,check_input
        check_input(open_run(analysis),source,args.audio_track)
        work_ref=work_for_path(analysis,episode_id,(spec.parent/settings["plan"]).resolve())
        if work_ref:
            folder=folder/work_ref[:16]/sha256(spec)[:16]
    folder.mkdir(parents=True, exist_ok=True)
    frame_inputs = {"source": source_identity, "signature": source_signature, "fps": str(fps),
                    "stream": info["video_index"], "size": [info["width"], info["height"]],
                    "config": sha256(BASE / "scripts" / "asr-local.json")}
    with tempfile.TemporaryDirectory(prefix="thumbnail-build-", dir=folder.parent) as directory:
        stage = Path(directory)
        layout = {**settings}
        assets = {}
        selected = {"scene": None, "detail": None, "face": None}
        for name in ("scene", "detail", "face"):
            if name not in settings:
                continue
            layer = dict(settings[name])
            photo = layer.get("photo")
            if name == "face":
                require(bool(photo) != ("time" in layer), "Choose a face at source time or a supplied photo")
            require(not photo or name == "face", "Only the streamer's portrait can use a supplied photo")
            if photo:
                layer["image"] = str((spec.parent / photo).resolve(strict=True))
                assets[layer["image"]] = sha256(Path(layer["image"]))
            else:
                selected[name] = index = media_frame(layer["time"], info)
                if name != "face":
                    in_episode(index, clips, name.capitalize())
            if name == "face" and layer.get("mask", {}).get("file"):
                mask = layer["mask"]
                mask_path = (spec.parent / mask["file"]).resolve(strict=True)
                layer["mask"] = {**mask, "file": str(mask_path)}
                assets[str(mask_path)] = sha256(mask_path)
            layout[name] = layer
        require("face" in layout, "Choose a frame or a supplied photo of the streamer")
        indices = dict.fromkeys(index for index in (*selected.values(), *evidence) if index is not None)
        spans = {index: frame_span(index, info, clips) for index in indices}
        frames = verified_frames(source, info, spans, frame_inputs, folder / "frames", stage)
        actual = {"evidence": [frames[index][2] for index in evidence]}
        for index, (path, digest, stamp) in frames.items():
            assets[str(path)] = digest
            requested = float(index / fps)
            if abs(stamp - requested) > 2e-6:
                print(f"Проверьте выбранный кадр · запрос {requested:.6f} s · получен {stamp:.6f} s · {path}")
        for name, index in selected.items():
            if index is not None:
                path, _, actual[name] = frames[index]
                layout[name]["image"] = str(path)
        if settings.get("font"):
            layout["font"] = str((spec.parent / settings["font"]).resolve(strict=True))
            assets[layout["font"]] = sha256(Path(layout["font"]))
        look = settings.get("look", {})
        if look.get("overlay"):
            overlay = (spec.parent / look["overlay"]).resolve(strict=True)
            require(overlay.suffix.lower() == ".png", "Use a transparent PNG for a decorative overlay")
            layout["look"] = {**look, "overlay": str(overlay)}
            assets[str(overlay)] = sha256(overlay)
        face = layout["face"]
        mask_inputs = dict(face.get("mask") or {})
        if mask_inputs.get("file"):
            mask_inputs["file"] = assets[mask_inputs["file"]]
        portrait_key = layer_digest("portrait", {
            "image": assets[face["image"]], "crop": face.get("crop"),
            "source_frame": Path(face["image"]).stem if selected["face"] is not None else None,
            "mask": mask_inputs, "filter": face.get("filter"),
        })
        previous = saved_object(folder / "proof.json").get("recheck")
        portrait_receipt = previous.get("portrait") if isinstance(previous, dict) else None
        if not isinstance(portrait_receipt, dict) or portrait_receipt.get("key") != portrait_key:
            portrait_receipt = {}
        geometry = render_cover(layout, stage, folder, portrait_receipt)
        write_json(stage / "duration.json", [{
            "image": str(stage / "cover.jpg"), "mobile": str(stage / "mobile.jpg"), "episode": episode_id,
            "duration": clock(round(duration / fps)), "layout": geometry,
        }])
        try:
            canvas("duration-check", stage / "duration.json", stage / "duration-preview.jpg")
        except subprocess.CalledProcessError:
            if (stage / "duration-preview.jpg").is_file():
                publish_file(stage / "duration-preview.jpg", folder / "duration-preview.jpg")
            raise
        require(file_identity(source) == source_identity and
                all(matching_file(Path(path), value) for path, value in assets.items()),
                "A thumbnail input changed during assembly. Rebuild the cover.")
        proof = {"episode": episode_id, "fps": str(fps), "source_signature": source_signature, "frames": selected,
                 "evidence": evidence, "actual": actual, "caption": settings["caption"]["text"],
                 "sha256": sha256(stage / "cover.jpg"),
                 "layout": geometry, "recheck": {
                     "layout": layout, "assets": assets, "mobile_sha256": sha256(stage / "mobile.jpg"),
                     "portrait": {"key": portrait_key, "sha256": sha256(stage / "portrait.png")},
                 }}
        write_json(stage / "proof.json", proof)
        for name in ("cover.jpg", "mobile.jpg", "portrait.png", "proof.json", "duration-preview.jpg", "subject-check.jpg"):
            if (stage / name).is_file():
                (stage / name).replace(folder / name)
        if not geometry["subjects"]:
            (folder / "subject-check.jpg").unlink(missing_ok=True)
        (folder / "caption-check.jpg").unlink(missing_ok=True)
    if work_ref:
        from stream_core.cover_checks import register_cover
        register_cover(analysis,episode_id,work_ref,folder/'proof.json')
    print(f"{episode_id} · {folder / 'cover.jpg'}")
    print(f"320×180 · {folder / 'mobile.jpg'}")
    print(f"Контур · {folder / 'portrait.png'}")
    if geometry["head"] and getattr(args,"verbose",False):
        print(f"Высота головы — {geometry['head'][3] / 720:.0%}")
    print(f"Проверка с длительностью · {folder / 'duration-preview.jpg'}")
    if geometry["subjects"]:
        print(f"Видимость предметов · {folder / 'subject-check.jpg'}")
    if geometry["caption_review"]["reason"]:
        print(f"Сокращение · {geometry['caption_review']['reason']}")


def checked_covers(run, bundles, *, errors=None, selected=None,jobs=1,analysis=None):
    covers, entries = {}, {}
    for bundle in bundles:
        timeline = load_json(bundle / "timeline.json")
        for episode in timeline["episodes"]:
            stem = episode["id"]
            validate_episode_id(stem)
            require(stem not in entries, f"Duplicate episode in the delivery: {stem}")
            entries[stem] = (bundle, timeline, episode)

    def check(stem):
        bundle, timeline, episode = entries[stem]
        draft = run / "scratch" / "previews" / stem
        base=analysis or run
        if (base/'agent-inputs.json').exists():
            from stream_core.cover_checks import selected_cover
            art=selected_cover(base,stem)
            if art:
                draft=Path(art['path']).parent
        image = draft / 'cover.jpg'
        proof = load_json(draft / "proof.json")
        require(proof["episode"] == stem and proof["sha256"] == sha256(image),
                f"Rebuild the selected thumbnail for {stem}")
        fps = Fraction(timeline["fps"])
        require(Fraction(proof["fps"]) == fps and
                proof["source_signature"] == timeline["source"]["signature"],
                f"Thumbnail and final episode use different source media: {stem}")
        status=assess_cover(proof,episode['clips'],fps=fps,source_signature=timeline['source']['signature'],facts_changed=False)
        require(status['status']=='ready',f"{stem}: {status['issues']}")
        covers[stem] = {
            "image": image, "target": bundle / f"{stem}.thumbnail.jpg", "layout": proof.get("layout"),
            "episode": stem, "duration": clock(round(episode["frames"] / Fraction(timeline["fps"]))),
            "sha256": proof["sha256"], "recheck": proof.get("recheck"),
        }

    failures = {} if errors is None else errors
    run_items(list(entries if selected is None else selected), check, errors=failures,jobs=jobs)
    if errors is None:
        raise_blocked(failures)
    return covers


def publish_file(source, target):
    with tempfile.TemporaryDirectory(prefix="thumbnail-output-", dir=target.parent) as directory:
        staged = Path(directory) / target.name
        shutil.copyfile(source, staged)
        staged.replace(target)


def recheck_cover(cover, stage):
    recipe = cover.pop("recheck")
    full_digest = cover["sha256"]
    if recipe is None:
        return
    draft = cover["image"].parent
    mobile_digest = recipe["mobile_sha256"]
    reason = f"Rebuild the selected thumbnail for {cover['episode']}"
    require(matching_file(draft / "mobile.jpg", mobile_digest) and
            all(matching_file(Path(path), value) for path, value in recipe["assets"].items()), reason)
    stage.mkdir()
    geometry = render_cover(recipe["layout"], stage, draft, recipe["portrait"])
    image = stage / "cover.jpg"
    mobile = stage / "mobile.jpg"
    require(matching_file(image, full_digest) and matching_file(mobile, mobile_digest), reason)
    cover.update(image=image, mobile=str(mobile), layout=geometry)


def publish_cover(bundle, stem, cover, source_override):
    """Replace one JPG only while its approved package is current."""
    target = bundle / f"{stem}.thumbnail.jpg"
    require(target == cover["target"] and not target.is_symlink(), f"Unexpected thumbnail path for {stem}")
    with tempfile.TemporaryDirectory(prefix="thumbnail-output-", dir=bundle) as directory:
        staged = Path(directory) / target.name
        prior = Path(directory) / "prior.jpg"
        shutil.copyfile(cover["image"], staged)
        require(sha256(staged) == cover["sha256"], f"Thumbnail changed during copy: {stem}")
        timeline, source, audio = package_files(bundle, source_override, check_assets=False)
        episode, = (item for item in timeline["episodes"] if item["id"] == stem)
        check_episode_assets(bundle, timeline, episode)
        files = episode_files(bundle, timeline, source, audio, episode)
        require_package(bundle, stem, files)
        base = {name: path for name, path in files.items() if name != "cover"}
        if "cover" in files:
            shutil.copy2(target, prior)
        staged.replace(target)
        try:
            # The receipt is written atomically, only after the final JPG and base pass again.
            attach_cover(bundle, stem, base, target, cover["sha256"])
        except BaseException:
            if prior.exists():
                prior.replace(target)
            else:
                target.unlink(missing_ok=True)
            raise


def cover_overview(paths, output):
    from PIL import Image
    from stream_core.sheet_layout import paint
    # The mobile preview and badge checks run separately at their fixed size.
    plan = dict(cell=[320,180], columns=min(4,len(paths)), rows=max(2,(len(paths)+3)//4))
    groups = []
    for path in paths:
        with Image.open(path) as image:
            require(image.size == (1280,720), f"Invalid full cover: {path}")
            groups.append([image.convert('RGB')])
    paint(groups, ['']*len(groups), plan, caption=0).save(output, quality=92)


@verification_batch()
def finish(args):
    run = args.run.resolve(strict=True)
    status=chosen=None
    errors={}
    base=getattr(args,'analysis_run',None) or run
    if not args.bundle:
        from finish_run import selected_bundles
        status,chosen=selected_bundles(base,getattr(args,'ids',None),require_cover=True)
        args.bundle=list(chosen.values())
        errors.update(status['blocked'])
    elif getattr(args,'ids',None):
        raise ValueError('Choose --id or --bundle')
    bundles=sorted({path.resolve(strict=True) for path in args.bundle})
    rows,_=delivery(bundles,args.source,errors=errors,selected=chosen)
    if not rows:
        raise_blocked(errors)
        raise ValueError("Pass at least one finished episode")
    jobs=getattr(args,'jobs',4)
    covers = checked_covers(run, bundles, errors=errors,jobs=jobs, selected=[stem for _, stem, _ in rows],analysis=getattr(args,'analysis_run',None))
    sheet = run / "thumbnails-overview.jpg"
    duration_sheet = run / "scratch" / "previews" / "duration-check.jpg"
    duration_sheet.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="thumbnail-series-", dir=run) as directory:
        stage = Path(directory)

        def duration_check(keys, output):
            write_json(output.parent / "duration.json", [{**covers[key], "image": str(covers[key]["image"]),
                                                 "target": str(covers[key]["target"])} for key in keys])
            canvas("duration-check", output.parent / "duration.json", output)

        def place(stem):
            cover = covers[stem]
            recheck_cover(cover, stage / f"cover-{stem}")
            sample=stage / f'duration-{stem}'
            sample.mkdir()
            duration_check([stem], sample / duration_sheet.name)
            publish_cover(cover["target"].parent, stem, cover, args.source)
            if status:
                from stream_core.package import require_selected
                chosen_package=require_selected(cover['target'].parent,stem)
                require(chosen_package['decision']==status['items'][stem]['decision'],'Changed release')
            return cover["target"]

        run_items(list(covers), place, errors=errors,jobs=jobs,on_done=progress(len(covers),verbose=getattr(args,'verbose',False)))
        rows = [row for row in rows if row[1] not in errors]
        if not rows:
            raise_blocked(errors)
        if len(rows) == 1:
            # place() already checked this exact badge on the final mobile image.
            (stage / f'duration-{rows[0][1]}' / duration_sheet.name).replace(stage / duration_sheet.name)
        else:
            duration_check([stem for _, stem, _ in rows], stage / duration_sheet.name)
        cover_overview([covers[stem]["image"] for _, stem, _ in rows], stage / sheet.name)
        (stage / duration_sheet.name).replace(duration_sheet)
        (stage / sheet.name).replace(sheet)
    print("| Выпуск | Длительность | MP4 | Проект Premiere | Метаданные YouTube | Превью |")
    print("| --- | --- | --- | --- | --- | --- |")
    for _, stem, row in rows:
        thumbnail = covers[stem]["target"].as_posix()
        print(f"{row.rstrip()} [JPG](<{thumbnail}>) |")
    print(f"\n[Все обложки](<{sheet.as_posix()}>)")
    print(f"[Проверка с длительностями](<{duration_sheet.as_posix()}>)")
    raise_blocked(errors)
    if status:
        from finish_run import report
        summary=argparse.Namespace(run=base,bundle=None,source=args.source,keep=[],premiere_job=[],
                                   ids=getattr(args,'ids',None))
        report(summary,show_table=False,expected_refs={k:status['items'][k]['ref'] for k in chosen})


def main():
    parser = argparse.ArgumentParser(description="Build YouTube covers for the current stream-highlights-v2 run")
    commands = parser.add_subparsers(dest="command", required=True)

    frame_cmd = commands.add_parser("frame", help="Extract the nearest source frame for scouting or drawing the mask")
    frame_cmd.add_argument("source", type=Path)
    frame_cmd.add_argument("time", type=float)
    frame_cmd.add_argument("output", type=Path)
    frame_cmd.add_argument("--audio-track", type=int, default=0)
    frame_cmd.add_argument("--crop", type=int, nargs=4, metavar=("X", "Y", "W", "H"))
    frame_cmd.add_argument("--grid", action="store_true")
    frame_cmd.set_defaults(run_command=grab)

    build_cmd = commands.add_parser("build", help="Build an episode thumbnail and a 320×180 proof")
    build_cmd.add_argument("run", type=Path)
    build_cmd.add_argument("spec", type=Path)
    build_cmd.add_argument("--analysis-run",type=Path)
    build_cmd.add_argument("--audio-track", type=int, default=0)
    build_cmd.set_defaults(run_command=build)

    finish_cmd = commands.add_parser("finish", help="Check the final timelines, place the covers and print the delivery table")
    add_jobs(finish_cmd,4)
    finish_cmd.add_argument("run", type=Path)
    finish_cmd.add_argument("--bundle", type=Path, action="append")
    finish_cmd.add_argument("--analysis-run",type=Path)
    finish_cmd.add_argument("--id",dest="ids",action="append")
    finish_cmd.add_argument("--source", type=Path, help="Source override for a relocated prepared package")
    finish_cmd.set_defaults(run_command=finish)
    from stream_core.diagnostics import configure_help
    configure_help(parser)
    args = parser.parse_args()
    args.run_command(args)


if __name__ == "__main__":
    from stream_core.cli_text import configure_text_streams
    configure_text_streams()
    try:
        main()
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        from stream_core.diagnostics import failure
        raise SystemExit(failure(error,'thumbnails'))
