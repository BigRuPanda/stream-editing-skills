import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from threading import Lock
from contextlib import ExitStack
from fractions import Fraction
from pathlib import Path

from censor_audio import SAMPLE_RATE, audio_tracks, compile_mutes, retained_words, sample_at, slice_audio, source_audio_spans
from decode_receipt import promote_verified_video
from media_export import MediaTools, audio_peak, clip_frames, render, render_audio_preview, verify_video
from verify_mute_audio import verify_episode_audio
from stream_core import metadata as publication
from stream_core.package import digest, check_schema, receipt_path, require_package, seal, shared_files, verification_batch
from zoom_motion import apply_webcam_ramps, minimum_ramp, motion_keys, usable_ramp, zoom_source_bounds
from stream_core.material_select import check_editorial_fields
from stream_core.batch import ITEM_ERRORS, raise_blocked, run_items, map_jobs, progress


WATCH_CLIP_TYPES = ("watch", "watch-excerpt")
BASE_CLIP_TYPES = ("talk", "game", *WATCH_CLIP_TYPES)
EPISODE_TYPES = ("story", "game", "watch")
OVERLAY_TYPES = ("sfx", "music")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


from stream_core.cover_checks import signature


def revision_inputs(timeline, source, episode):
    from censor_audio import audio_tracks
    from media_identity import file_identity

    def key(data):
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()

    source_key = (timeline["source"]["signature"], file_identity(source))
    clock = (timeline["fps"], episode["frames"])
    picture = key(("original-pts-v1", source_key, timeline["source"]["video_index"], clock, timeline["width"],
                   timeline["height"], episode["clips"], episode.get("webcams", [])))
    audio_keys = {"in", "out", "at", "path", "gain_db", "gain_keys", "fade_in", "fade_out"}
    tracks = [([{field: value for field, value in item.items() if field in audio_keys} for item in clips], unit)
              for clips, unit in audio_tracks(episode)]
    media = {item["path"]: (timeline["assets"][item["path"]]["signature"],
                            timeline["assets"][item["path"]].get("content_sha256"))
             for clips, _ in tracks for item in clips if "path" in item}
    audio = {name: value for name, value in timeline["audio"].items() if name != "stamp"}
    sound = key((source_key, clock, audio, tracks, media))
    return picture, sound


def revision_digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def reusable_streams(folder, stem, inputs):
    if folder is not None:
        movie = folder / f"{stem}.mp4"
        try:
            saved = load_json(movie.with_suffix(".revision.json"))
            if saved["version"] == 1 and saved["sha256"] == revision_digest(movie):
                return (movie if saved["picture"] == inputs[0] else None,
                        movie if saved["sound"] == inputs[1] else None)
        except (OSError, KeyError, TypeError, ValueError):
            pass
    return None, None


def record_revision(movie, inputs):
    with tempfile.TemporaryDirectory(prefix="revision-", dir=movie.parent) as temp:
        ready = Path(temp) / "revision.json"
        write_json(ready, {"version": 1, "sha256": revision_digest(movie),
                           "picture": inputs[0], "sound": inputs[1]})
        ready.replace(movie.with_suffix(".revision.json"))


def seconds(value):
    require(type(value) in (int, float) and math.isfinite(value) and value >= 0,
            f"Expected nonnegative seconds, got {value!r}")
    return Fraction(str(value))


def frame(value, fps):
    return round(seconds(value) * fps)


def interval(value, fps, limit):
    start, end = (frame(value[key], fps) for key in ("in", "out"))
    require(0 <= start < end <= limit, f"Invalid source interval {value!r}")
    return start, end


def sample(value):
    return frame(value, SAMPLE_RATE)


def sorted_disjoint(ranges, label):
    ordered = sorted(ranges, key=lambda span: span[:2])
    for left, right in zip(ordered, ordered[1:]):
        require(left[1] <= right[0], f"Overlapping {label}: {left[:2]}, {right[:2]}")
    return ordered


def text_field(value, label):
    require(isinstance(value, str) and value.strip(), f"Missing {label}")
    return value.strip()


def clock(value):
    h, remainder = divmod(int(value), 3600)
    m, s = divmod(remainder, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m:02}:{s:02}"


def precise_clock(frame_number, fps):
    whole, ms = divmod(round(frame_number * 1000 / fps), 1000)
    return f"{clock(whole)}.{ms:03}"


def normalize_zoom(zoom, width, height):
    scale = float(zoom["scale"])
    x, y = float(zoom["x"]), float(zoom["y"])
    require(1 < scale <= 2 and 0 <= x <= 1 and 0 <= y <= 1, "Invalid zoom scale or center")
    # Use one integer crop for both export paths. Round the aspect-ratio error to a pixel.
    crop_w = max(2, round(width / scale / 2) * 2)
    crop_h = max(2, round(height / scale / 2) * 2)
    left = min(width - crop_w, max(0, round(x * width - crop_w / 2)))
    top = min(height - crop_h, max(0, round(y * height - crop_h / 2)))
    return {"width": crop_w, "height": crop_h, "left": left, "top": top}


def source_clip(clips, start, end):
    return next((clip for clip in clips if clip["in"] <= start < end <= clip["out"]), None)


def source_to_timeline(clips, point):
    clip = source_clip(clips, point, point + 1)
    require(clip is not None, f"Source frame {point} is outside retained footage")
    return clip["at"] + point - clip["in"]


def pixel_rect(rect, width, height, label):
    normalized = {key: rect[key] for key in ("left", "top", "width", "height")}
    left, top, w, h = normalized.values()
    require(all(type(v) is int for v in normalized.values()) and
            0 <= left < left + w <= width and 0 <= top < top + h <= height,
            f"{label} must fit within the frame: {rect!r}")
    return normalized


def normalize_webcams(raw, clips, fps, info):
    approved = []
    minimum = minimum_ramp(fps)
    for item in raw:
        start, end = interval(item, fps, info["frames"])
        host = source_clip(clips, start, end)
        require(host is not None and "crop" not in host, "Webcam must align with one retained clip without a full-frame zoom")
        crop = pixel_rect(item["crop"], info["width"], info["height"], "Webcam crop")
        box = pixel_rect(item["box"], info["width"], info["height"], "Webcam placement")
        for start_key, size_key in (("left", "width"), ("top", "height")):
            require(box[start_key] <= crop[start_key] and
                    crop[start_key] + crop[size_key] <= box[start_key] + box[size_key],
                    "Webcam placement must fully cover the original webcam crop")
        require('emotion' not in item, 'Unsupported webcam field: emotion. Set enter and exit in seconds.')
        require('enter' in item and 'exit' in item,
                'Each webcam zoom needs explicit enter and exit in seconds. Use 0 for an instant change.')
        visual_in = frame(item["visual_in"], fps) if "visual_in" in item else host["in"]
        visual_out = frame(item["visual_out"], fps) if "visual_out" in item else host["out"]
        require(0 <= visual_in <= start < end <= visual_out <= info["frames"],
                "Webcam visual bounds must cover the approved zoom interval")
        enter = usable_ramp(frame(item["enter"], fps), start - max(host["in"], visual_in), minimum)
        exit = usable_ramp(frame(item["exit"], fps), min(host["out"], visual_out) - end, minimum)
        approved.append({"host": host, "core": {"in": start, "out": end, "crop": crop, "box": box},
                         "enter": enter, "exit": exit})
    sorted_disjoint([(item["core"]["in"], item["core"]["out"]) for item in approved], "webcam overlays")
    approved.sort(key=lambda item: (item["host"]["at"], item["core"]["in"]))
    return apply_webcam_ramps(approved, minimum)


def episode_kind(item: dict) -> str:
    kind = item.get("type", "game")
    require(kind in EPISODE_TYPES, f"Unknown episode type {kind!r} in {item.get('id')}. Use story, game, or watch")
    return kind


def normalize_clips(raw, fps, info, *, include_zoom=True):
    check_editorial_fields(raw)
    require(not raw.get("replays"), "Remove replays from the new plan and recalculate any audio placed by edited time")
    clips = []
    source_end = 0
    cursor = 0
    for item in raw["keep"]:
        start, end = interval(item, fps, info["frames"])
        require(start >= source_end, f"Source order in {raw['id']}")
        kind = item["kind"]
        require(kind in BASE_CLIP_TYPES, f"Unknown clip kind {kind}")
        clip = {"in": start, "out": end, "at": cursor, "kind": kind}
        if include_zoom and "zoom" in item:
            require(kind not in WATCH_CLIP_TYPES, "Use a webcam overlay to keep the player visible during a watch")
            zoom = item["zoom"]
            clip["crop"] = normalize_zoom(zoom, info["width"], info["height"])
            first = frame(zoom["start"], fps) if "start" in zoom else start
            last = frame(zoom["end"], fps) if "end" in zoom else end
            require(start <= first < last <= end, "Gameplay zoom hold must fit in the retained clip")
            minimum = minimum_ramp(fps)
            enter = usable_ramp(frame(zoom.get("enter", 0), fps), first - start, minimum)
            exit = usable_ramp(frame(zoom.get("exit", 0), fps), end - last, minimum)
            if keys := motion_keys(first, last, enter, exit, start, end):
                clip["motion"] = keys
        clips.append(clip)
        source_end = end
        cursor += end - start
    require(clips, f"Empty episode {raw['id']}")
    return clips, cursor


def original_input(args):
    source = args.source.resolve(strict=True)
    run = None
    fps = getattr(args, "fps", None)
    if getattr(args, "run", None):
        from stream_core.run import open_run, check_input

        run = open_run(args.run)
        check_input(run, source, args.audio_track)
        require(source == Path(run["source"]).resolve(strict=True), "Run must use the original recording")
        require(fps is None or fps == Fraction(run["fps"]), "Sequence FPS differs from the analysis run")
        fps = Fraction(run["fps"])
    return source, run, fps


def load_episode_plan(path):
    plan = load_json(path)
    check_editorial_fields(plan, *plan["episodes"])
    return plan


def preview_inputs(args, tools):
    source, _, fps = original_input(args)
    info = tools.source_info(source, args.audio_track, fps)
    plan = load_episode_plan(args.plan)
    episodes = [item for item in plan["episodes"] if item["id"] == args.episode]
    require(len(episodes) == 1, f"Expected one episode named {args.episode}")
    return source, info, plan, episodes[0]


def draft_inputs(args, tools, mode):
    report=None
    if getattr(args, "run", None):
        from stream_core.recheck import review_files, episode_edges
    source, info, plan, episode = preview_inputs(args, tools)
    fps = Fraction(info["fps"])
    clips, duration = normalize_clips(episode, fps, info, include_zoom=False)
    if getattr(args,"run",None):
        cuts,handles=episode_edges(episode,clips,fps)

        def compile_transitions(extra):
            if not episode.get("audio_transitions"):
                return {}
            paths=[*(getattr(args,'candidates',None) or []),*extra]
            blocked=list(load_censor_candidates(paths,source))
            blocked.extend((w["word_in"],w["word_out"]) for w in censor_index(plan).values())
            blocked.extend((sample(w["in"]),sample(w["out"])) for w in plan.get("watch",[]))
            for item in plan["episodes"]:
                for entry in item.get('censors',[]):
                    word=censor_word(entry)
                    blocked.append((word['word_in'],word['word_out']))
            return episode_audio_transitions(episode,dict(clips=clips),fps,sample_at(info['frames'],fps),blocked)

        if episode.get("audio_transitions"):
            compile_transitions([])
        report=review_files(args,cuts,handles,episode["id"],draft_mode=mode,
                            compile_transitions=compile_transitions)
    return source,info,episode,clips,duration,report


def audit_draft(args,tools):
    from stream_core.draft_changes import version_dir
    *_,report=draft_inputs(args,tools,'audit')
    print(version_dir(args.run,report)/'changes.json')


def review_samples(args,tools):
    from review_samples import build
    source,info,plan,episode=preview_inputs(args,tools)
    fps=Fraction(info['fps'])
    clips,duration=normalize_clips(episode,fps,info,include_zoom=False)
    print(build(args,tools,source,info,plan,episode,clips,duration))


def draft_profile(width,height,fps):
    scale=min(1280/width,720/height,1)
    return dict(width=max(2,round(width*scale/2)*2),height=max(2,round(height*scale/2)*2),fps=str(fps))


def draft_media_key(meta,ranges,audio,profile):
    from stream_core.materials import digest
    return digest(['virtual-v1',meta['source_id'],meta['analysis_track'],meta['analysis_video_index'],meta.get('pts_digest'),
                   [[r['in'],r['out'],r.get('replay')] for r in ranges],audio,profile])


def assemble_plan(base,parts,censors,out):
    """Compose explicit working copies. Selection and acceptance stay separate."""
    from stream_core.material_select import item_in
    from stream_core.write_guard import exclusive
    plan=load_json(base)
    episodes=plan['episodes']
    positions={e['id']:n for n,e in enumerate(episodes)}
    require(len(positions)==len(episodes),'Duplicate episode in series')
    seen=set()
    for key,path in parts:
        validate_episode_id(key)
        require(key in positions and key not in seen,f'Unknown or repeated episode: {key}')
        seen.add(key)
        part=load_json(Path(path))
        require('episodes' not in part,'Supply a single episode object, keep shared fields in the base map')
        replacement=item_in(part,key)
        require(replacement.get('keep'),f'Empty episode: {key}')
        # Overlay file names resolve against --audio-library, not the editor directory.
        episodes[positions[key]]=replacement
    index=censor_index(plan)
    for path in censors:
        rows=load_json(path)
        require(isinstance(rows,list),'Expected an array of censor events')
        for row in rows:
            word=censor_word(row)
            key=word['id']
            if key in index:
                require(index[key]==word,f'Conflicting censor event: {key}')
            else:
                plan.setdefault('censors',[]).append(row)
                index[key]=word
    check_editorial_fields(plan,*episodes)
    out.parent.mkdir(parents=True,exist_ok=True)
    with exclusive(out.with_suffix(out.suffix+'.lock')):
        if out.exists() or out.is_symlink():
            raise FileExistsError(out)
        with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
            file=Path(tmp)/'map.json'
            write_json(file,plan)
            file.rename(out)
    return out


def submitted_review(args):
    from contextlib import redirect_stdout
    from stream_core.workflow import prepare_review
    from stream_core.build_steps import paths
    from stream_core.run import open_run
    require(args.run and args.owner and not (args.source or args.plan or args.folder),
            'Use --run, --owner and --submit without source, plan or folder')
    args.run=args.run.resolve()
    meta=open_run(args.run)
    require(meta['format']=='highlights','Wrong run format')
    cfg=load_json(Path(meta['config']))
    args.source=Path(meta['analysis_source'])
    if '--audio-track' not in sys.argv:
        args.audio_track=meta['analysis_track']
    args.asr=args.asr or paths(args.run,'asr')
    args.candidates=args.candidates or paths(args.run,'candidates')
    args.auto_folder=args.quiet=True
    def validate(doc):
        fps=Fraction(meta['fps'])
        info={'frames':meta['source_frames']}
        retained=[]
        ids=set()
        for e in doc['episodes']:
            validate_episode_id(e['id'])
            require(e['id'] not in ids,'Duplicate episode')
            ids.add(e['id'])
            episode_kind(e)
            clips,_=normalize_clips(e,fps,info,include_zoom=False)
            retained.extend((c['in'],c['out'],e['id'],c['kind']) for c in clips)
        validate_shared_scenes(doc.get('shared',[]),retained,ids,fps,meta['source_frames'])
        protect_watches(doc.get('watch',[]),retained,fps,meta['source_frames'])
    def adapter(row):
        args.plan=Path(row['path'])
        args.folder=args.run/'scratch'/'review-draft'/(args.episode+'-'+row['ref'][:18])
        return review_draft(args,MediaTools(cfg['ffmpeg'],cfg['ffprobe']))
    with redirect_stdout(sys.stderr):
        result=prepare_review(args.run,args.episode,args.submit,owner=args.owner,expected=args.expected,
                              roles=load_json(args.roles) if args.roles else None,adapter=adapter,validate=validate)
    if args.json:
        print(json.dumps(result,ensure_ascii=False))
    else:
        print(f"{args.episode} v{result['version']} {result['action']} · {result['work_ref']}")
        print(result.get('next_command') or result.get('changes') or 'Historical result')
        if (result.get('cover') or {}).get('issues'):
            print(result['cover']['issues'])
    return result


def review_draft(args,tools):
    folder = args.folder.resolve()
    if not getattr(args,"run",None):
        raise ValueError("A virtual draft folder requires --run R")
    folder.parent.mkdir(parents=True, exist_ok=True)
    from stream_core.materials import inputs,entry_for
    journal=inputs(args.run).get('materials',{})
    chosen=journal.get('selected',{}).get(args.episode,{})
    work_ref,expected_review=chosen.get('work'),chosen.get('review')
    if work_ref and Path(entry_for(args.run,work_ref)['path'])!=args.plan.resolve():
        raise ValueError('Use the selected work snapshot for review-draft')
    source,info,episode,clips,duration,report=draft_inputs(args,tools,'audit')
    fps=Fraction(info['fps'])
    ranges = []
    for clip in clips:
        # Adjacent pieces can be one shot in the original, split only to apply an effect.
        if ranges and ranges[-1]["out"] == clip["in"]:
            ranges[-1]["out"] = clip["out"]
        else:
            ranges.append(clip)

    rows = ["draft_in\tdraft_out\tsource_in\tsource_out\tfps\tdraft_in_frame\tdraft_out_frame\tsource_in_frame\tsource_out_frame"]
    for clip in ranges:
        points = (clip["at"], clip["at"] + clip_frames(clip), clip["in"], clip["out"])
        rows.append("\t".join([*(precise_clock(p, fps) for p in points), str(fps), *map(str, points)]))
    profile=draft_profile(info['width'],info['height'],fps)
    descriptor=dict(kind='virtual',frames=duration,**profile)
    def produce(stage):
        write_json(stage/'draft.json',descriptor)
    def tables(stage):
        (stage/'cuts.tsv').write_text('\n'.join(rows)+'\n',encoding='utf8')
        from stream_core.agent_context import draft_speech
        from stream_core.draft_frames import neutral_tables
        draft_speech(args.run, [Path(p) for p in report['transcripts']], stage/'cuts.tsv', stage/'speech.tsv')
        if mapping.exists():
            require(file_hash(mapping)==file_hash(stage/'cuts.tsv'),'Draft mapping differs')
        else:
            shutil.copyfile(stage/'cuts.tsv',mapping)
        neutral_tables(mapping,stage)
    from stream_core.run import open_run
    from stream_core.materials import file_hash
    from stream_core.result_claims import run_once
    from stream_core.draft_changes import bind_draft,version_dir
    mapping=version_dir(args.run,report)/'source-cuts.tsv'
    automatic=getattr(args,'auto_folder',False)
    if automatic:
        folder=args.run.resolve()/'scratch'/'review-draft'/(episode['id']+'-'+report['attempt'])
        folder.parent.mkdir(parents=True,exist_ok=True)
        require(folder.resolve()==folder,'Linked automatic draft directory')
    from stream_core.draft_frames import neutral_payload
    from stream_core.write_guard import exclusive
    m=open_run(args.run)
    key=draft_media_key(m,ranges,report.get('preview_audio',{}),profile)
    def answer(outcome):
        from stream_core.draft_changes import version_dir
        changes=load_json(version_dir(args.run,report)/'changes.json')
        outcome.update(attempt=report['attempt'],pending=changes['pending'],
                       review_scope=changes['review_scope'])
        if outcome['selected']:
            ref=outcome['draft_ref']
            outcome.update(neutral_payload(args.run,entry_for(args.run,ref)))
            outcome['next_command']=(f'analysis.py materials --run "{args.run}" --id {episode["id"]} '
                f'--stage review --version {report["scene_version"]} --ref {ref} --view blind')
        if not getattr(args,'quiet',False):
            print(json.dumps(outcome,ensure_ascii=False))
        return outcome
    choice=getattr(args,'review_scope',None)
    if work_ref and getattr(args,'auto_folder',False) and choice!='full':
        from stream_core.draft_changes import rebind_unchanged,load_changes
        prior=load_changes(args.run,report).get('prior_ref')
        if prior:
            rebound=rebind_unchanged(args.run,report,prior,work_ref=work_ref,media_key=key,
                    owner=getattr(args,'owner',None),expected_review=expected_review)
            if rebound['action']=='reused':
                return answer(rebound)
    if getattr(args,'submit',None):
        from stream_core.draft_changes import load_changes
        changes=load_changes(args.run,report)
        if (changes['coverage']['first_pass_done'] and choice!='full'
                and (choice=='local' or changes['review_scope']['suggested']=='local')):
            if changes['pending'] or (changes.get('local_base') and not changes['coverage']['unseen']):
                return dict(status='ready',action='needs_sample' if changes['pending'] else 'local_ready',
                            attempt=report['attempt'],changes=str(version_dir(args.run,report)/'changes.json'),
                            pending=changes['pending'],selected=False)
    def verify(stage):
        manifest=stage/'draft.json'
        if load_json(manifest)!=descriptor:
            raise ValueError('Invalid virtual draft')
        return manifest
    job=dict(item=episode['id'],kind='neutral',inputs=key,version=report['scene_version'],
             force=False)
    result=run_once(args.run,job,produce,verify,wait=not getattr(args,'no_wait',False))
    if result['status']!='ready':
        raise ValueError('Draft in progress')
    with exclusive(folder.parent/('.'+folder.name+'.lock')), tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        stage=Path(tmp)/'review'
        stage.mkdir()
        tables(stage)
        if folder.exists():
            known=[e for e in inputs(args.run)['materials']['entries'].values()
                   if e['kind']=='draft' and e.get('attempt')==report['attempt']
                   and e.get('tables',{}).get('cuts.tsv')==str(folder/'cuts.tsv')]
            recover=automatic and not known and all(f.name in ('cuts.tsv','speech.tsv') and
                        f.is_file() and not f.is_symlink() and file_hash(f)==file_hash(stage/f.name)
                        for f in folder.iterdir())
            require(recover or any(e['key']==key for e in known),'Choose a new folder for this draft')
            for name in ('cuts.tsv','speech.tsv'):
                dst=folder/name
                require(not dst.is_symlink(),'Unsafe draft table')
                if not dst.exists() or file_hash(dst)!=file_hash(stage/name):
                    require(recover or any(e['files'][name]==file_hash(stage/name) for e in known),'Table inputs changed')
                    (stage/name).replace(dst)
        else:
            stage.rename(folder)
        outcome=bind_draft(args.run,report,work_ref,result['ref'],folder,
                owner=getattr(args,'owner',None) or m['owner'],expected_review=expected_review,
                profile=profile,media_key=key)
    outcome['action']=result['action']
    return answer(outcome)


def normalized_preview(episode, fps, info):
    clips, duration = normalize_clips(episode, fps, info)
    webcams = normalize_webcams(episode.get("webcams", []), clips, fps, info)
    return clips,duration,webcams


def preview_zoom(args, tools):
    from zoom_preview import select_zooms
    from zoom_scenes import run_previews
    source, info, _, episode = preview_inputs(args, tools)
    fps = Fraction(info["fps"])

    def read_layout(item=None):
        if item is None:
            item = preview_inputs_for_check(args)
        clips, duration, cameras = normalized_preview(item, fps, info)
        return clips, duration, select_zooms(clips, cameras, fps, all_zooms=True)

    return run_previews(args, tools, source, info, episode, read_layout, frame, render)


def preview_inputs_for_check(args):
    [episode]=[item for item in load_episode_plan(args.plan)['episodes'] if item['id']==args.episode]
    return episode


def normalize_tags(values, *, exact=False):
    result = publication.tags(values, exact=exact)
    require(result or exact, "Provide YouTube tags")
    return result


def covers_interval(spans, start, end):
    for left, right in spans:
        if left > start:
            break
        start = max(start, right)
        if start >= end:
            return True
    return False


def validate_shared_scenes(scenes, clips, episode_ids, fps, source_frames):
    approved = {}
    for scene in scenes:
        members = scene["episodes"]
        require(isinstance(members, list) and len(members) == 2
                and all(isinstance(member, str) and member in episode_ids for member in members)
                and members[0] != members[1], "A shared scene requires two distinct episode IDs from the plan")
        pair = tuple(sorted(members))
        start, end = interval(scene, fps, source_frames)
        approved.setdefault(pair, []).append((start, end))
    for spans in approved.values():
        spans.sort()

    active = []
    overlaps = {}
    for start, end, episode_id, _ in sorted(clips):
        active = [(other_end, other_id) for other_end, other_id in active if other_end > start]
        for other_end, other_id in active:
            pair = tuple(sorted((episode_id, other_id)))
            overlap_end = min(end, other_end)
            require(covers_interval(approved.get(pair, ()), start, overlap_end),
                    f"Overlapping retained source intervals in {other_id} and {episode_id}: "
                    f"{precise_clock(start, fps)}–{precise_clock(overlap_end, fps)} requires a shared scene")
            spans = overlaps.setdefault(pair, [])
            if spans and spans[-1]["out"] == start:
                spans[-1]["out"] = overlap_end
            else:
                spans.append({"in": start, "out": overlap_end, "episodes": list(pair)})
        active.append((end, episode_id))
    shared = [scene for spans in overlaps.values() for scene in spans]
    return sorted(shared, key=lambda scene: (scene["in"], scene["out"], scene["episodes"]))


def protect_watches(watches, clips, fps, source_frames):
    declared = []
    for watch in watches:
        start, end = interval(watch, fps, source_frames)
        dead = [(*interval(part, fps, source_frames), text_field(part["reason"], "dead-air reason"))
                for part in watch.get("dead", [])]
        sorted_disjoint(dead, "dead-air spans")
        require(all(start <= a < b <= end for a, b, _ in dead), "Dead air must be inside the watch")
        parts = [(a, b, episode_id, kind) for a, b, episode_id, kind in clips if a < end and b > start]
        require(all(kind in WATCH_CLIP_TYPES and start <= a < b <= end for a, b, _, kind in parts),
                "A protected watch intersects a clip with the wrong type or boundaries")
        full_watch = [(a, b, episode_id) for a, b, episode_id, kind in parts if kind == "watch"]
        owners = {episode_id for _, _, episode_id in full_watch}
        require(len(owners) == 1, "A protected watch must be preserved in exactly one episode")
        coverage = sorted_disjoint([(a, b) for a, b, _ in full_watch] + [(a, b) for a, b, _ in dead],
                                   "protected watch clips and dead air")
        cursor = start
        for a, b in coverage:
            require(a == cursor, "Missing content inside a protected watch")
            cursor = b
        require(cursor == end, "Missing end of a protected watch")
        (owner,) = owners
        excerpt_frames = {}
        for a, b, episode_id, kind in parts:
            if kind == "watch-excerpt":
                require(episode_id != owner and all(b <= left or right <= a for left, right, _ in dead),
                        "A watch excerpt must be in another episode and outside dead air")
                excerpt_frames[episode_id] = excerpt_frames.get(episode_id, 0) + b - a
        retained_frames = sum(b - a for a, b, _ in full_watch)
        require(all(length < retained_frames for length in excerpt_frames.values()),
                "A complete protected watch cannot be duplicated through excerpts")
        declared.append({"in": start, "out": end, "episode": owner,
                         "dead": [{"in": a, "out": b, "reason": reason} for a, b, reason in sorted(dead)]})
    sorted_disjoint([(w["in"], w["out"]) for w in declared], "protected watches")
    for a, b, _, kind in clips:
        require(kind not in WATCH_CLIP_TYPES or any(w["in"] <= a < b <= w["out"] for w in declared),
                "A watch clip or excerpt requires a declared protected interval")
    return sorted(declared, key=lambda w: w["in"])


def validate_episode_id(episode_id):
    require(isinstance(episode_id, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", episode_id),
            f"Invalid episode id {episode_id!r}")
    require(not re.fullmatch(r"con|prn|aux|nul|(?:com|lpt)[1-9]", episode_id), f"Reserved episode id {episode_id}")


def packaged_audio(file, library, assets):
    require(library is not None, "Audio files require --audio-library")
    relative = Path(file)
    path = (library / relative).resolve()
    require(not relative.is_absolute() and path.is_relative_to(library) and path.is_file(),
            f"Missing audio file or file outside --audio-library: {relative}")
    if path not in assets:
        assets[path] = f"media/audio-{len(assets) + 1:03}.wav"
    return assets[path], path.stem


def censor_word(event):
    word_id = text_field(event["id"], "censor ID")
    require(word_id == event["id"] and "\n" not in word_id and "\r" not in word_id,
            f"Use a single-line censor ID: {word_id!r}")
    require(set(event) == {"id", "word"}, f"Set only the word boundaries for {word_id}")
    word = event["word"]
    start, end = sample(word["in"]), sample(word["out"])
    require(start < end, f"Empty word range in {word_id}")
    result = {"id": word_id, "word_in": start, "word_out": end}
    if "text" in word:
        result["text"] = text_field(word["text"], f"word text for {word_id}")
    return result


def censor_index(plan):
    events = {}
    for event in plan.get("censors", []):
        word = censor_word(event)
        word_id = word["id"]
        require(word_id not in events, f"Duplicate censor ID: {word_id}")
        events[word_id] = word
    return events


def censor_for_episode(raw, spans, index):
    overrides = {}
    for entry in raw.get("censors", []):
        word_id = entry["id"]
        require(word_id in index and word_id not in overrides, f"Unknown or duplicate censor ID in {raw['id']}: {word_id}")
        word = censor_word(entry)
        if "text" not in word and "text" in index[word_id]:
            word["text"] = index[word_id]["text"]
        overrides[word_id] = word
    return retained_words(spans, (index | overrides).values())


def load_censor_candidates(paths, source):
    candidates = set()
    for path in paths:
        data = load_json(path)
        require(data.get("source") and Path(data["source"]).resolve() == source,
                f"Censorship candidates are from a different source: {path}")
        for candidate in data["candidates"]:
            start, end = (sample(candidate[key]) for key in ("in", "out"))
            require(start < end, f"Empty candidate range in {path}")
            candidates.add((start, end))
    return sorted(candidates)


def episode_audio_transitions(item, episode, fps, limit, blocked):
    raw = item.get("audio_transitions", [])
    require(isinstance(raw, list), "audio_transitions must be an array")
    if not raw:
        return {}
    from audio_transitions import compile_audio_transitions

    transitions = []
    for request in raw:
        require(isinstance(request, dict) and request.keys() <= {"kind", "source", "duration", "handles"}
                and {"kind", "source", "duration"} <= request.keys(), "Invalid audio transition fields")
        require(request["kind"] in ("crossfade", "j_cut"), "Unknown audio transition kind")
        handles = []
        reviewed = request.get("handles", [])
        require(isinstance(reviewed, list), "Reviewed transition handles must be an array")
        for handle in reviewed:
            require(isinstance(handle, dict) and handle.keys() == {"in", "out"}, "Invalid transition handle")
            start, end = sample(handle["in"]), sample(handle["out"])
            require(0 <= start < end <= limit, "Reviewed transition handle is outside the source")
            handles.append((start, end))
        duration = sample(request["duration"])
        require(duration > 0, "An audio transition needs a positive duration")
        transitions.append({"kind": request["kind"], "source": frame(request["source"], fps),
                            "duration": duration, "handles": handles})
    return compile_audio_transitions(episode["clips"], fps, transitions, source_audio=episode.get("source_audio"),
                                     censors=episode.get("censors", []), blocked_source=blocked)


def check_retained_candidates(raw, words, spans, candidates):
    handled = [(word["word_in"], word["word_out"]) for word in words]
    for item in raw.get("censor_exemptions", []):
        start, end = (sample(item[key]) for key in ("in", "out"))
        require(start < end and item["kind"] in ("player", "ordinary"),
                "Exemptions apply to definite player dialogue or ordinary words")
        text_field(item.get("reason"), "exemption reason")
        handled.append((start, end))
    retained = [(span["in"], span["out"]) for span in spans]
    missing = []
    for start, end in candidates:
        audible = [(max(start, left), min(end, right)) for left, right in retained if start < right and end > left]
        for a, b in audible:
            if not any(2 * (min(b, y) - max(a, x)) >= min(b - a, y - x) for x, y in handled):
                missing.append(precise_clock(a, SAMPLE_RATE))
                break
    require(not missing, f"{raw['id']}: retained profanity candidates need a word range or a definite explanation at "
                        + ", ".join(missing))


def normalize_episode(raw, clips, duration, fps, info, library, assets):
    episode_id = raw["id"]
    title = text_field(raw["title"], "episode title")
    webcams = normalize_webcams(raw.get("webcams", []), clips, fps, info)
    check_editorial_fields(raw)

    overlays = []
    for item in raw.get("overlays", []):
        kind = item["kind"]
        require(kind in OVERLAY_TYPES, f"Unknown overlay kind {kind}")
        path, label = packaged_audio(item["file"], library, assets)
        require(("at" in item) != ("source" in item), "Provide exactly one overlay start: at or source")
        at = source_to_timeline(clips, frame(item["source"], fps)) if "source" in item else frame(item["at"], fps)
        start, length = (frame(item[key], fps) for key in ("in", "duration"))
        gain = float(item["gain_db"])
        require(0 < length and at + length <= duration and math.isfinite(gain) and -80 <= gain <= 0,
                "Overlay must fit within the episode and have gain_db in [-80, 0]")
        if kind == "music":
            require(all(c["kind"] not in WATCH_CLIP_TYPES or at + length <= c["at"] or at >= c["at"] + clip_frames(c)
                        for c in clips), "Background music cannot play during a protected watch")
        fades = {key: frame(item[key], fps) for key in ("fade_in", "fade_out") if key in item}
        require(sum(fades.values()) <= length, "Fade durations must fit within the audio clip")
        overlays.append({"kind": kind, "path": path, "label": label, "at": at, "in": start,
                         "out": start + length, "gain_db": gain, **fades})
    for kind in OVERLAY_TYPES:
        sorted_disjoint([(o["at"], o["at"] + o["out"] - o["in"]) for o in overlays if o["kind"] == kind], kind)

    chapters = []
    for item in raw["chapters"]:
        at = source_to_timeline(clips, frame(item["source"], fps))
        require(at > chapters[-1]["at"] if chapters else at == 0, "Chapter order or start is invalid")
        chapters.append({"at": at, "title": text_field(item["title"], "chapter title")})
    require(chapters, "Provide at least one supported viewer timestamp")
    titles = publication.title_options(raw["titles"])
    hashtags = publication.hashtags(raw.get("hashtags", []))
    body = publication.long_body(raw)
    require(body or raw.get("prepend_title") is True, "Missing description")
    return {"id": episode_id, "title": title, "frames": duration, "clips": clips,
            "overlays": sorted(overlays, key=lambda o: o["at"]), "chapters": chapters,
            "webcams": webcams, "titles": titles, "tags": normalize_tags(raw["tags"], exact=raw.get("tags_exact",False)),
            "description": body,
            **({"prepend_title": raw["prepend_title"]} if "prepend_title" in raw else {}),
            **({"hashtags": hashtags} if hashtags else {})}


def copy_prepared_audio(previous, info, input_key, output, *, verified=None):
    if previous is None or info.get("input_key") != input_key or not info.get("content_sha256"):
        return None
    try:
        if verified and info["path"] in verified.get("series_media", {}):
            from stream_core.assets import shared_asset
            path = shared_asset(previous, verified, info["path"])
            if path.stem != info["content_sha256"]:
                return None
        else:
            path = (previous / info["path"]).resolve(strict=True)
            if not path.is_relative_to(previous / "media") or not prepared_content_matches(path, info):
                return None
        shutil.copy2(path, output)
        return info["content_sha256"]
    except (OSError, KeyError, TypeError, ValueError):
        return None


def prepared_content_matches(path, info):
    from media_identity import file_identity

    if "content_sha256" in info:
        return file_identity(path) == info.get("stamp") or revision_digest(path) == info["content_sha256"]
    return signature(path) == info["signature"]


def verified_shared_timeline(previous, stage, field, expected):
    from stream_core.assets import protected_paths

    if previous and previous.parent == stage.parent.parent:
        try:
            prior = load_json(previous / "timeline.json")
            if prior.get("package_schema") == 2 and prior[field] == expected:
                protected_paths([previous])
                return prior
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            pass  # Rebuild from the supplied inputs if the old package cannot be verified.


def copy_audio_assets(tools, stage, assets, fps, previous=None, previous_assets=None):
    from media_identity import file_identity

    copied = {}
    verified = None
    by_input = {}
    if any(ref.startswith("../") for ref in (previous_assets or {})):
        verified = verified_shared_timeline(previous, stage, "assets", previous_assets)
        if verified:
            by_input = {item["input_key"]: item for ref, item in previous_assets.items()
                        if ref in verified.get("series_media", {}) and isinstance(item.get("input_key"), str)}
    for path, relative in assets.items():
        output = stage / relative
        input_key = revision_digest(path)
        old = by_input.get(input_key, (previous_assets or {}).get(relative, {}))
        content = copy_prepared_audio(previous, old, input_key, output, verified=verified)
        if content is None:
            tools.prepare_audio(path, output, 0)
            content = revision_digest(output)
        samples = tools.audio_samples(output)
        copied[relative] = {"path": relative, "label": path.name, "samples": samples,
                            "frames": int(samples * fps / SAMPLE_RATE), "signature": signature(output),
                            "input_key": input_key, "stamp": file_identity(output), "content_sha256": content}
    return copied


def preview_censor(args, tools):
    source, info, plan, raw = preview_inputs(args, tools)
    fps = Fraction(info["fps"])
    clips, duration = normalize_clips(raw, fps, info, include_zoom=False)
    original = source_audio_spans(clips, fps)
    words = censor_for_episode(raw, original, censor_index(plan))
    edits = compile_mutes(original, words, {word["id"]: {"decision": "standard", "reason": "Предпросмотр"} for word in words})
    events = edits.get("censors", [])
    available = {event["id"] for event in events}
    require(available, f"No censorship in {args.episode}")
    requested = set(args.word) if args.word else available
    require(requested <= available, f"Unknown censor IDs in {args.episode}: {requested - available}")
    targets = [event for event in events if event["id"] in requested]
    total = sample_at(duration, fps)
    context = sample(args.context)
    folder = args.folder.resolve()
    require(not folder.exists(), f"Choose a new preview folder: {folder}")
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="censor-preview-", dir=folder.parent) as scratch:
        work = Path(scratch)
        stage = work / "result"
        stage.mkdir()
        batch = len(targets) > 1
        comparisons = []
        for number, target in enumerate(targets, 1):
            a, b = max(0, target["at"] - context), min(total, target["end"] + context)
            name = f"{number:04d}" if batch else "."
            output = stage / name
            output.mkdir(exist_ok=True)
            before = {"overlays": [], "source_audio": slice_audio(original, a, b)}
            after = {"overlays": [], "source_audio": slice_audio(edits["source_audio"], a, b)}
            render_audio_preview(tools, work, fps, source, before, output / "original.wav", args.audio_track, samples=b - a)
            render_audio_preview(tools, work, fps, source, after, output / "censored.wav", args.audio_track, samples=b - a)
            comparisons.append({"id": target["id"], "folder": name, "source": target["in"] / SAMPLE_RATE,
                                "at": (target["at"] - a) / SAMPLE_RATE, "end": (target["end"] - a) / SAMPLE_RATE})
        write_json(stage / "comparisons.json", comparisons)
        stage.rename(folder)
    print(folder)


def share_audio(stage, folder, timeline, *, portable):
    from stream_core.assets import series_root, share_wave

    if portable or not series_root():
        return
    audio = timeline["audio"]
    if "path" in audio:
        audio["path"] = share_wave(stage, folder, timeline, audio["path"], "audio")
    assets = timeline["assets"]
    moved = {}
    for episode in timeline["episodes"]:
        for cue in episode["overlays"]:
            previous = cue["path"]
            if previous not in moved:
                group = "music" if cue["kind"] == "music" else "effects"
                ref = share_wave(stage, folder, timeline, previous, group)
                item = assets.pop(previous)
                item["path"] = moved[previous] = ref
                assets[ref] = item
            cue["path"] = moved[previous]


def package_files(folder, source_override, *, check_assets=True):
    timeline = load_json(folder / "timeline.json")
    check_schema(timeline)
    require(timeline["version"] == 3, "Unsupported timeline version")
    source = (source_override or folder / timeline["source"]["path"]).resolve(strict=True)
    if not source_override and not Path(timeline["source"]["path"]).is_absolute():
        require(source.is_relative_to(folder), "Portable source must stay inside the package")
    require(signature(source) == timeline["source"]["signature"], "Source does not match the saved timeline")

    audio_info = timeline["audio"]
    audio = source
    if "path" in audio_info:
        audio = prepared_path(folder, timeline, audio_info["path"])
        require(prepared_content_matches(audio, audio_info), f"Source audio changed: {audio}")
    if check_assets:
        check_audio_assets(folder, timeline, timeline["assets"])
        for episode in timeline["episodes"]:
            for cue in episode.get("overlays", []):
                require(cue["path"] in timeline["assets"], "Undeclared overlay media")
    return timeline, source, audio


def prepared_path(folder, timeline, ref):
    from stream_core.assets import shared_asset

    if ref in timeline.get("series_media", {}):
        return shared_asset(folder, timeline, ref)
    path = (folder / ref).resolve(strict=True)
    require(path.is_file() and path.is_relative_to(folder / "media"), f"Invalid prepared media: {ref}")
    return path


def check_audio_assets(folder, timeline, keys):
    paths = set()
    for key in keys:
        asset = timeline["assets"][key]
        require(isinstance(asset["path"], str) and asset["path"], f"Invalid overlay path: {key}")
        require(key == asset["path"], f"Unexpected overlay path: {key}")
        asset_path = prepared_path(folder, timeline, key)
        require(prepared_content_matches(asset_path, asset), f"Overlay file changed: {asset_path}")
        paths.add(asset_path)
    return paths


def check_episode_assets(folder, timeline, episode):
    return check_audio_assets(folder, timeline, {item["path"] for item in episode.get("overlays", [])})


def episode_files(folder, timeline, source, audio, episode):
    stem = episode["id"]
    validate_episode_id(stem)
    files = {name: folder / name for name in ("timeline.json", f"{stem}.mp4", f"{stem}.prproj", f"{stem}.youtube.txt")}
    files["source"] = source
    if source != audio:
        files["audio"] = audio
    if (folder / "montage.md").exists():
        files["montage.md"] = folder / "montage.md"
    files.update(shared_files(folder, timeline, {item["path"] for item in episode.get("overlays", [])}))
    for overlay in episode.get("overlays", []):
        ref = overlay["path"]
        if ref not in timeline.get("series_media", {}):
            path = (folder / timeline["assets"][ref]["path"]).resolve(strict=True)
            require(path.is_relative_to(folder), f"Undeclared external overlay: {path}")
            files["asset:" + ref] = path
    cover = folder / f"{stem}.thumbnail.jpg"
    if cover.exists():
        files["cover"] = cover
    return files


def verified_episode(folder, timeline, source, audio, episode):
    stem = episode["id"]
    files = episode_files(folder, timeline, source, audio, episode)
    require(files[f"{stem}.youtube.txt"].stat().st_size, f"Empty metadata for {stem}")
    if "cover" in files:
        # A full project check can preserve a previously approved cover for this timeline only.
        marker = receipt_path(folder, stem)
        require(marker.is_file(), f"{stem}: сохрани JPG отдельно и заново проверь обложку через finish")
        saved = load_json(marker)
        require(saved.get("id") == stem and saved.get("schema") == 2 and
                all(saved["files"].get(name, {}).get("sha256") == digest(files[name])
                    for name in ("timeline.json", "cover")), f"{stem}: заново проверь обложку через finish")
    seal(folder, stem, files)


def check_episode(folder, timeline, source, audio, episode, runtime_config=None):
    stem = episode["id"]
    validate_episode_id(stem)
    check_schema(timeline)
    require_package(folder, stem, episode_files(folder, timeline, source, audio, episode))


def write_public_text(folder, timeline):
    footer = timeline.get("description_footer", "")
    require(isinstance(footer, str), "description_footer must be the exact supplied text or an empty string")
    fps = Fraction(timeline["fps"])
    lines = ["# Карта монтажа", "", f"Исходник — {timeline['source']['path']}",
             f"Таймбаза — {fps} кадров/с", ""]
    if timeline["source"].get("original"):
        lines.extend([f"Оригинальная запись — {timeline['source']['original']}", ""])
    labels = {"talk": "Разговор", "game": "Игра", "watch": "Просмотр", "watch-excerpt": "Реакция при просмотре"}
    for episode in timeline["episodes"]:
        lines.extend([f"## {episode['id']} · {episode['title']}", "",
                      f"Длительность — {precise_clock(episode['frames'], fps)}", "",
                      "| Исходный интервал | Начало в ролике | Тип |", "| --- | --- | --- |"])
        for clip in episode["clips"]:
            start, end, at = (precise_clock(clip[k], fps) for k in ("in", "out", "at"))
            kind = labels[clip["kind"]] + (" · зум" if "crop" in clip else "")
            lines.append(f"| {start}–{end} | {at} | {kind} |")
        lines.append("")
        if events := [event for event in episode.get("censors", []) if event["mode"] == "mute"]:
            labels_for_mute = {"standard": "15 / 60 / 25", "expanded": "10 / 75 / 15",
                               "full": "Целое слово", "cut": "Весь остаток на склейке"}
            lines.extend(["### Глушение мата", "", "| ID слова | Пауза в исходнике | Пауза в ролике | Режим | Проверка |",
                          "| --- | --- | --- | --- | --- |"])
            for event in events:
                source_in, source_out, at, end = (precise_clock(event[key], SAMPLE_RATE)
                                                  for key in ("in", "out", "at", "end"))
                word_id = event["id"].replace("|", "\\|")
                label = labels_for_mute[event["decision"]]
                lines.append(f"| {word_id} | {source_in}–{source_out} | {at}–{end} | {label} | {event['review']} |")
            lines.append("")
        if transitions := episode.get("audio_transition_report"):
            lines.extend(["### Звуковые переходы", ""])
            for entry in transitions:
                position = precise_clock(entry["source"], fps)
                if entry["status"] == "applied":
                    first, last = (precise_clock(entry[key], SAMPLE_RATE) for key in ("at", "end"))
                    lines.append(f"- {position} · {entry['kind']} · {first}–{last} в выпуске")
                else:
                    lines.append(f"- {position} · {entry['kind']} · пропущен · {entry['reason']}")
            lines.append("")
        timestamps, eligible = publication.chapter_text(episode, fps)
        if not eligible:
            lines.extend(["Зрительские таймкоды. Для ручных глав YouTube этих отметок недостаточно.", ""])
        card = publication.long_card(episode, footer, timestamps)
        episode["publication"] = card
        (folder / f"{episode['id']}.youtube.txt").write_text(
            publication.to_text(card, "highlights"), encoding="utf-8", newline="")
    if timeline.get("shared"):
        lines.extend(["## Общие сцены", "", "| Исходный интервал | Выпуски |", "| --- | --- |"])
        for scene in timeline["shared"]:
            start, end = (precise_clock(scene[key], fps) for key in ("in", "out"))
            lines.append(f"| {start}–{end} | {', '.join(scene['episodes'])} |")
        lines.append("")
    if any(w["dead"] for w in timeline["watch"]):
        lines.extend(["## Вырезанные полные паузы при просмотре", ""])
        for watch in timeline["watch"]:
            for cut in watch["dead"]:
                lines.append(f"- {precise_clock(cut['in'], fps)}–{precise_clock(cut['out'], fps)} · {cut['reason']}")
    (folder / "montage.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def inspect_source(tools, source, audio_track, fps=None):
    from premiere_project import check_source

    info = tools.source_info(source, audio_track, fps)
    audio = {"channels": info["audio_channels"], "sample_rate": info["audio_sample_rate"], "track": audio_track}
    if info["needs_audio_extract"]:
        audio["path"] = "media/source-mix.wav"
    check_source(source, {"fps": info["fps"], "width": info["width"], "height": info["height"],
                          "source_frames": info["frames"], "audio": audio})
    return info


def mute_checker(stack, args, tools, source, source_samples):
    from onnx_speech import GigaAMSession
    from review_mutes import review_mutes

    from stream_core.device_fallback import run_speech_step
    device = args.asr_device
    sessions = {}

    def check(key, words, transcripts):
        nonlocal device
        def invoke(mode):
            if mode not in sessions:
                sessions[mode] = stack.enter_context(GigaAMSession(args.runtime_config, mode))
            return review_mutes(tools, source, args.audio_track, source_samples, words, transcripts,
                                args.runtime_config, mode, key, session=sessions[mode])
        value, device = run_speech_step(getattr(args,'run',None),'mute',key,device,invoke)
        return value

    return check


def prepare(args, tools):
    from media_identity import file_identity

    folder = args.bundle.resolve()
    require(not folder.exists(), f"Choose a new package folder: {folder}")
    jobs=getattr(args,'jobs',8)
    source, run_meta, requested_fps = original_input(args)
    previous = args.reuse_from.resolve(strict=True) if args.reuse_from else None
    prior = {}
    if previous is not None:
        try:
            candidate = load_json(previous / "timeline.json")
            if isinstance(candidate, dict) and isinstance(candidate.get("audio"), dict) and isinstance(candidate.get("assets"), dict):
                prior = candidate
        except (OSError, ValueError):
            pass
    info = inspect_source(tools, source, args.audio_track, requested_fps)
    fps = Fraction(info["fps"])
    plan = load_episode_plan(args.plan)
    footer = plan.get("description_footer", "")
    require(isinstance(footer, str), "description_footer must be the exact supplied text or an empty string")
    censor_events = censor_index(plan)
    library = args.audio_library.resolve() if args.audio_library else None
    assets = {}
    items = plan["episodes"]
    for item in items:
        validate_episode_id(item["id"])
    identifiers = {item["id"] for item in items}
    require(items and len(identifiers) == len(items), "Use distinct episode IDs")
    requested = set(args.episode or identifiers)
    errors = dict.fromkeys(sorted(requested - identifiers), "Unknown episode ID")

    # Resolve shared conflicts against the entire map, even for --episode.
    by_id = {item["id"]: item for item in items if item["id"] in requested}
    all_retained, source_clips = [], {}
    for item in items:
        spans = [{field: clip[field] for field in ("in", "out", "kind")} for clip in item["keep"]]
        clips, _ = normalize_clips({"id": item["id"], "keep": spans}, fps, info, include_zoom=False)
        source_clips[item["id"]] = clips
        all_retained.extend((c["in"], c["out"], item["id"], c["kind"]) for c in clips)
    shared = validate_shared_scenes(plan.get("shared", []), all_retained, identifiers, fps, info["frames"])
    all_watches = protect_watches(plan["watch"], all_retained, fps, info["frames"])
    candidates = load_censor_candidates(args.candidates, source)
    transcripts = list(args.transcript)
    candidate_files = list(args.candidates)
    if getattr(args, "run", None):
        from stream_core.recheck import edge_directory, episode_edges
        from stream_core.review import draft_binding, require_review
        bindings = {}
        checked_transitions = {}

        reviewed={}
        def review_draft_for(key):
            from stream_core.remarks import require_ready
            require_ready(args.run,key,plan=plan)
            item = by_id[key]
            cuts, handles = episode_edges(item, source_clips[key], fps)
            root = edge_directory(args.run, key, cuts, handles)
            state = require_review(args.run, key, cuts, "draft", plan=plan)
            bindings[key] = draft_binding(state)
            review = load_json(root / "cuts-review.json")
            require(review.get("scene_version") == state["version"], "Stale review-draft version")
            require(review["run_id"] == run_meta["run_id"] and not review["incomplete_handles"],
                    "Missing review of transition audio")
            paths = [Path(path) for path in review["transcripts"] + review["shifted"]]
            if 'transition_result' in review:
                checked_transitions[key]=review['transition_result']
            extra=root / "candidates.json" if review['shifted'] else None
            reviewed[key]=(paths,extra,load_censor_candidates([extra],source) if extra else [])

        run_items(list(by_id), review_draft_for, errors=errors,jobs=jobs)
        for key in by_id:
            if key in reviewed:
                paths,extra,additional=reviewed[key]
                if extra:
                    candidates.extend(additional)
                    candidate_files.append(extra)
                transcripts.extend(path for path in paths if path not in transcripts)

    episodes = []
    source_samples = sample_at(info["frames"], fps)
    blocked = [*candidates, *((word["word_in"], word["word_out"]) for word in censor_events.values()),
               *((sample_at(w["in"], fps), sample_at(w["out"], fps)) for w in all_watches)]
    if any("audio_transitions" in item for item in by_id.values()):
        for item in items:
            for entry in item.get("censors", []):
                word = censor_word(entry)
                blocked.append((word["word_in"], word["word_out"]))

    mute_lock=Lock()
    results={}
    def prepare_one(key):
        item = by_id[key]
        episode_type = episode_kind(item)
        clips, duration = normalize_clips(item, fps, info)
        local_assets={}
        episode = normalize_episode(item, clips, duration, fps, info, library, local_assets)
        if run_meta:
            episode["draft_binding"] = bindings[key]
        spans = source_audio_spans(clips, fps)
        words = censor_for_episode(item, spans, censor_events)
        if candidate_files:
            check_retained_candidates(item, words, spans, candidates)
        if words:
            with mute_lock:
                decisions = check_mutes(key, words, transcripts)
            episode.update(compile_mutes(spans, words, decisions))
        if "type" in item:
            episode["type"] = episode_type
        episode.update(episode_audio_transitions(item, episode, fps, source_samples, blocked))
        from stream_core.gain import apply_long
        apply_long(item,episode,fps)
        if run_meta and key in checked_transitions:
            from stream_core.draft_changes import transition_key
            def applied(rows):
                return [transition_key(row) for row in rows if row['status']=='applied']
            require(applied(checked_transitions[key])==applied(episode.get('audio_transition_report',[])),
                    "Transition changed after review. Repeat audit-draft with the current --candidates.")
        results[key]=episode,local_assets
        return dict(frames=duration,clips=len(clips))

    with ExitStack() as stack:
        check_mutes = mute_checker(stack, args, tools, source, source_samples)
        ids=[key for key in by_id if key not in errors]
        run_items(ids,prepare_one,errors=errors,jobs=jobs,on_done=progress(len(ids),verbose=getattr(args,'verbose',False)))
    for key in ids:
        if key in errors:
            continue
        episode,local=results[key]
        remap={}
        for path,ref in local.items():
            remap[ref]=assets.setdefault(path,f"media/audio-{len(assets)+1:03}.wav")
        for item in episode['overlays']:
            item['path']=remap[item['path']]
        episodes.append(episode)
    if not episodes:
        raise_blocked(errors)
    episodes.sort(key=lambda episode: episode["clips"][0]["in"])
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="stream-prepare-", dir=folder.parent) as scratch:
        stage = Path(scratch) / "package"
        media = stage / "media"
        media.mkdir(parents=True)
        source_ref = {"path": str(source), "signature": signature(source), "video_index": info["video_index"]}
        from stream_core.time_map import project_clock
        if clock_proof := project_clock(info, run_meta):
            source_ref["clock"] = clock_proof
        # --portable keeps prepared audio local. Video always references the original.
        audio_ref = {"channels": info["audio_channels"], "sample_rate": info["audio_sample_rate"], "track": args.audio_track}
        from stream_core.original import audio_route, fit_audio, episode_spans
        ranges=[]
        for episode in episodes:
            primary=fit_audio(info,episode_spans(episode,fps))
            ranges.extend((s['in'],s['out']) for s in [*primary,*episode.get("source_audio_alt",[])])
        route=audio_route(info,ranges)
        audio_ref["route"]=route
        if route["mode"]=="wav":
            audio_ref = {"path": "media/source-mix.wav", "channels": 2, "sample_rate": 48000,
                         "track": args.audio_track, "route":route}
            input_key = [source_ref["signature"], file_identity(source), args.audio_track, info["frames"], str(fps)]
            mix_path = stage / audio_ref["path"]
            old = prior.get("audio", {})
            verified = None
            if old.get("input_key") == input_key and str(old.get("path")).startswith("../"):
                verified = verified_shared_timeline(previous, stage, "audio", old)
            content = copy_prepared_audio(previous, old, input_key, mix_path, verified=verified)
            if content is None:
                tools.prepare_audio(source, mix_path, args.audio_track, info["frames"] / fps)
                content = revision_digest(mix_path)
            audio_ref.update(signature=signature(mix_path), input_key=input_key, stamp=file_identity(mix_path),
                             content_sha256=content)
        sources = {relative: path for path, relative in assets.items()}
        copied, failed_assets = {}, {}
        prepared = {episode["id"]: episode for episode in episodes}

        def copy_one(ref):
            copied[ref]=copy_audio_assets(tools,stage,{sources[ref]:ref},fps,previous,prior.get('assets'))[ref]

        run_items(list(sources),copy_one,errors=failed_assets,jobs=jobs)

        def copy_overlays(key):
            for overlay in prepared[key]['overlays']:
                ref=overlay['path']
                if ref in failed_assets:
                    raise ValueError(failed_assets[ref])
                require(overlay['out']<=copied[ref]['frames'],f"Overlay too short: {overlay['label']}")

            if prepared[key]['overlays']:
                from media_export import protect_additions
                protect_additions(tools,stage,fps,source,args.audio_track,prepared[key])
        run_items(list(prepared),copy_overlays,errors=errors)
        episodes = [episode for key, episode in prepared.items() if key not in errors]
        if not episodes:
            raise_blocked(errors)
        used = {overlay["path"] for episode in episodes for overlay in episode["overlays"]}
        for relative in sources.keys() - used:
            (stage / relative).unlink(missing_ok=True)
            copied.pop(relative, None)
        ready = {episode["id"] for episode in episodes}
        watch = [w for w in all_watches if w["episode"] in ready]
        timeline = {"version": 3, "package_schema": 2, "fps": str(fps), "width": info["width"], "height": info["height"],
                    "source_frames": info["frames"], "source": source_ref, "audio": audio_ref,
                    "assets": copied, "episodes": episodes, "watch": watch, "description_footer": footer}
        timeline["inputs"] = [str(source), *(str(path) for path in assets)]
        from stream_core.assets import series_output
        with series_output(folder.parent, run_meta, 'highlights'):
            share_audio(stage, folder, timeline, portable=args.portable)
        if relevant_scenes := [scene for scene in shared if ready.intersection(scene["episodes"])]:
            timeline["shared"] = relevant_scenes
        write_public_text(stage, timeline)
        write_json(stage / "timeline.json", timeline)
        if not any(media.iterdir()):
            media.rmdir()
        stage.rename(folder)
    print(folder)
    raise_blocked(errors)


def premiere_files(folder, timeline, source, audio, episodes):
    from premiere_xml import write_xml

    require(timeline["version"] == 1, "XML export applies to version 1 packages. Use projects for an editable .prproj.")
    premiere = folder / "premiere"
    premiere.mkdir(exist_ok=True)
    for episode in episodes:
        write_xml(premiere / f"{episode['id']}.xml", timeline, source, audio, folder, episode)
    (premiere / "Возобновление.txt").write_text(
        "В Adobe Premiere Pro создайте отдельный проект на выпуск, импортируйте соответствующий XML через File > Import, "
        "проверьте клипы, зумы, уровни и ссылки на медиа, сохраните .prproj и экспортируйте всю секвенцию в MP4.\n"
        "Для пакетного экспорта используйте модуль UXP и команду queue из скилла stream-highlights.\n"
        "Если пакет или исходник перемещён, сначала запустите premiere-files. При необходимости передайте --source.\n",
        encoding="utf-8")


def worker_ready(inbox, *, sample_audio=False):
    ready = inbox / "stream-highlights-ready.json"
    try:
        if time.time() - ready.stat().st_mtime >= 20:
            return False
        status = load_json(ready)
        return status.get("version") == 2 and (not sample_audio or status.get("sampleAudio") is True)
    except (OSError, ValueError, AttributeError):
        return False


def enqueue(inbox, folder, timeline, episodes):
    require(worker_ready(inbox), "Premiere export panel v2 is not ready in this inbox")
    require(not any("source_audio" in episode for episode in episodes) or worker_ready(inbox, sample_audio=True),
            "Reload the updated Premiere export panel for sample-accurate censorship")
    job_id = "job-" + uuid.uuid4().hex
    output = folder / ".premiere-jobs" / job_id
    output.mkdir(parents=True)
    jobs = []
    for episode in episodes:
        stem = episode["id"]
        tracks = audio_tracks(episode)
        job = {"id": stem, "name": episode["title"],
               "project": str(folder / f"{stem}.prproj"), "mp4": str(output / f"{stem}.mp4"),
               "clips": [job_span(c) for c in episode["clips"]],
               "webcams": [job_span(c) for c in episode.get("webcams", [])],
               "frames": episode["frames"], "width": timeline["width"], "height": timeline["height"],
               "audioTracks": [[job_span(c) for c in clips] for clips, _ in tracks]}
        if sample_tracks := [index for index, (_, unit) in enumerate(tracks) if unit == "samples"]:
            job["sampleTracks"] = sample_tracks
        jobs.append(job)
    temporary = inbox / (job_id + ".tmp")
    write_json(temporary, {"version": 2, "id": job_id, "fps": timeline["fps"], "episodes": jobs})
    temporary.rename(inbox / (job_id + ".json"))
    return job_id


def job_span(clip):
    span = {key: clip[key] for key in ("in", "out", "at")}
    if clip.get("replay"):
        span["replay"] = True
    return span


def ensure_project(folder, timeline, source, audio, episode, *, regenerate=False):
    from premiere_project import build_project, verify_project
    from stream_core import write_json as write_atomic

    stem = episode["id"]
    path = folder / f"{stem}.prproj"
    generated = folder / f".{stem}.generated.json"
    require(not path.is_symlink() and not generated.is_symlink(), f"Linked project or record: {path}")
    if path.exists():
        if not regenerate:
            verify_project(path, folder, timeline, source, audio, episode)
            return path
        # A successful verification of a manual project is never evidence we generated it.
        marker = receipt_path(folder, stem)
        require(generated.is_file() and marker.is_file() and not marker.is_symlink()
                and load_json(generated) == {"id": stem, "project_sha256": digest(path)},
                f"Keep the existing project: {path}")
        saved = load_json(marker)["files"]
        for name, file in ((path.name, path), ("timeline.json", folder / "timeline.json"), ("source", source)):
            require(saved[name]["sha256"] == digest(file), f"Keep the existing project: {path}")
    build_project(path, folder, timeline, source, audio, episode)
    write_atomic(generated, {"id": stem, "project_sha256": digest(path)})
    return path


def wait_premiere(inbox, job_id, episode, fps):
    result_path = inbox / (job_id + ".result.json")
    started = time.monotonic()
    timeout = max(600, float(episode["frames"] / fps) * 5)
    last_state = None
    while True:
        try:
            result = load_json(result_path)
        except (OSError, ValueError):
            result = {}
        status = next((row for row in result.get("episodes", []) if row.get("id") == episode["id"]), {})
        state = status.get("state")
        if state == "exported":
            return
        if state == "failed" or result.get("state") in ("failed", "finished"):
            raise ValueError(status.get("error") or result.get("error") or "Premiere did not complete export")
        if state and state != last_state:
            print(f"{episode['id']}: Premiere {state}", flush=True)
            last_state = state
        elapsed = time.monotonic() - started
        if elapsed > timeout or (elapsed > 30 and not worker_ready(inbox)):
            raise ValueError("Premiere export did not report completion")
        time.sleep(2)


def render_and_project(project, movie, *, jobs):
    map_jobs((project,movie),lambda make: make(),jobs=jobs)


def deliver_episode(tools, folder, timeline, source, audio, episode, inbox=None, reuse_from=None, *, encoder="auto", jobs=2, force_render=False):
    from premiere_project import verify_project

    stem = episode["id"]
    final = folder / f"{stem}.mp4"
    inputs = revision_inputs(timeline, source, episode)
    reuse_video, reuse_audio = reusable_streams(reuse_from, stem, inputs)
    from stream_core.build_steps import require_picture,check_copy
    if force_render:
        reuse_video=None
    else:
        require_picture(stem,reuse_from,{k for k,p in [('picture',reuse_video),('sound',reuse_audio)] if p})
    if reuse_video is None and reuse_audio is None and inbox is not None and worker_ready(inbox):
        project = ensure_project(folder, timeline, source, audio, episode)
        try:
            job_id = enqueue(inbox, folder, timeline, [episode])
            print(f"{stem}: Premiere job {job_id}", flush=True)
            wait_premiere(inbox, job_id, episode, Fraction(timeline["fps"]))
            output = folder / ".premiere-jobs" / job_id / f"{stem}.mp4"
            verify_project(project, folder, timeline, source, audio, episode)
            verify_video(tools, output, timeline, episode, decode=True)
            verify_episode_audio(tools, folder, output, timeline, audio, episode)
            promote_verified_video(output, folder / f"{stem}.mp4")
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            print(f"{stem}: Premiere export unavailable ({error}); using FFmpeg", flush=True)
        else:
            record_revision(final, inputs)
            verified_episode(folder, timeline, source, audio, episode)
            print(f"{stem}: delivered .prproj + MP4 (Premiere)", flush=True)
            return
    with tempfile.TemporaryDirectory(prefix=f"deliver-{stem}-", dir=folder) as temp:
        output = Path(temp) / f"{stem}.mp4"
        def movie():
            if reuse_video is not None and reuse_video == reuse_audio:
                from decode_receipt import carry_decode_receipt

                shutil.copy2(reuse_video, output)
                carry_decode_receipt(reuse_video, output)
            else:
                render(tools, folder, timeline, source, audio, episode, destination=output,
                       reuse_video=reuse_video, reuse_audio=reuse_audio, encoder=encoder,
                       audio_track=0 if timeline['audio'].get('path') else timeline['audio'].get('track',0))
        render_and_project(lambda:ensure_project(folder,timeline,source,audio,episode),movie,jobs=jobs)
        verify_video(tools, output, timeline, episode, decode=True)
        verify_episode_audio(tools, folder, output, timeline, audio, episode)
        if reuse_video!=reuse_audio:
            if reuse_video:
                check_copy(tools.ffmpeg,reuse_video,output)
            if reuse_audio:
                check_copy(tools.ffmpeg,reuse_audio,output,'a')
        promote_verified_video(output, folder / f"{stem}.mp4")
    record_revision(final, inputs)
    verified_episode(folder, timeline, source, audio, episode)
    if reuse_video is not None and reuse_video == reuse_audio:
        print(f"{stem}: delivered .prproj + unchanged MP4", flush=True)
    elif reuse_video is not None:
        print(f"{stem}: delivered .prproj + MP4 (updated sound, copied picture)", flush=True)
    elif reuse_audio is not None:
        print(f"{stem}: delivered .prproj + MP4 (updated picture, copied sound)", flush=True)
    else:
        print(f"{stem}: delivered .prproj + MP4 (FFmpeg)", flush=True)


def build(args):
    from stream_core.build_steps import build_one,run_build,paths
    from stream_core.materials import inputs
    from stream_core.run import open_run
    from uuid import uuid4
    meta=open_run(args.run)
    cfg=load_json(Path(meta['config']))
    tools=MediaTools(cfg['ffmpeg'],cfg['ffprobe'])
    library=args.audio_library or inputs(args.run).get('audio_library')
    out=(args.out or args.run/'outputs').resolve()
    out.mkdir(parents=True,exist_ok=True)
    def adapter(item,**options):
        def create(plan,previous,force):
            target=out/(item+'-'+uuid4().hex[:12])
            opts=argparse.Namespace(source=Path(meta['source']),plan=plan,bundle=target,run=args.run,
                audio_track=meta['analysis_track'],episode=[item],audio_library=Path(library) if library else None,
                candidates=paths(args.run,'candidates'),transcript=[],runtime_config=Path(meta['config']),
                asr_device='cuda',portable=args.portable,reuse_from=previous,jobs=args.jobs)
            prepare(opts,tools)
            timeline,source,audio=package_files(target,None,check_assets=False)
            [episode]=timeline['episodes']
            check_episode_assets(target,timeline,episode)
            deliver_episode(tools,target,timeline,source,audio,episode,args.inbox,previous,
                            encoder=args.encoder,jobs=args.jobs,force_render=force)
            return target
        return build_one(args.run,item,create,explicit=args.plan,previous=args.reuse_from,
                         options=[out,args.encoder,args.portable,library],library=library,**options)
    if (args.plan or args.reuse_from) and (args.all or len(args.ids or [])!=1):
        raise ValueError('Specify one ID with explicit inputs')
    run_build(args,adapter)


@verification_batch()
def main():
    parser = argparse.ArgumentParser(description="Prepare and export a long-form stream edit")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    commands = parser.add_subparsers(dest="command", required=True)
    probe = commands.add_parser("probe")
    probe.add_argument("source", type=Path)
    source_check = commands.add_parser("check-source")
    source_check.add_argument("--run", type=Path)
    source_check.add_argument("source", type=Path)
    source_check.add_argument("--audio-track", type=int, default=0)
    draft = commands.add_parser("review-draft", help="Register a virtual neutral edit without rendering")
    compose=commands.add_parser('assemble-plan',help='Combine explicit episode edits in a new series map')
    compose.add_argument('--base',type=Path,required=True)
    compose.add_argument('--part',metavar=('ID','FILE'),nargs=2,action='append',required=True)
    compose.add_argument('--censors',type=Path,action='append',default=[])
    compose.add_argument('--out',type=Path,required=True)
    window=commands.add_parser('review-window',help='View one or more virtual draft intervals with sound')
    window.add_argument('--run',type=Path,required=True)
    window.add_argument('--draft-ref',required=True)
    window.add_argument('--window',nargs=2,metavar=('IN','OUT'),action='append',required=True)
    window.add_argument('--out',type=Path,required=True)
    preview = commands.add_parser("preview-zoom", help="Preview individual zooms or continuous scenes with source audio")
    censor_preview = commands.add_parser("preview-censor", help="Compare one planned censor event to the original audio")
    audit = commands.add_parser("audit-draft", help="Check all joins and list edits without rendering")
    for action in (draft,audit):
        action.add_argument('--force-cuts',action='store_true')
        action.add_argument('--no-wait',action='store_true',help='Return immediately if a shared write is busy')
        action.add_argument("--candidates",type=Path,action="append",default=[])
    audit.add_argument("source",type=Path)
    audit.add_argument("plan",type=Path)
    audit.add_argument("--episode",required=True)
    audit.add_argument("--audio-track",type=int,default=0)
    audit.add_argument("--run",type=Path,required=True)
    audit.add_argument("--asr",type=Path,action="append",required=True)
    audit.add_argument("--events",type=Path,help="Optional manual observations")
    audit.add_argument("--recheck-device",choices=["cpu","cuda"],default="cuda")
    from stream_core.workflow import submit_options
    submit_options(draft)
    draft.add_argument('--review-scope',choices=('local','full'))
    draft.add_argument('--run',type=Path,required=True)
    draft.add_argument('--events',type=Path)
    draft.add_argument('--asr',type=Path,action='append')
    draft.add_argument('--recheck-device',choices=['cpu','cuda'],default='cuda')
    samples = commands.add_parser("review-samples",help="Render changed joins in a single review reel")
    choice=samples.add_mutually_exclusive_group(required=True)
    choice.add_argument("--windows",type=Path)
    choice.add_argument("--context",type=float,help="Seconds on each available side of every pending join")
    samples.add_argument("--run",type=Path,required=True)
    for command in (draft, preview, censor_preview, samples):
        for field in ("source","plan","folder"):
            command.add_argument(field,type=Path,**({"nargs":"?"} if command is draft else {}))
        command.add_argument("--episode", required=True)
        command.add_argument("--audio-track", type=int, default=0)
    from stream_core.batch import add_jobs
    full=commands.add_parser('build',help='Prepare and verify selected episodes')
    add_jobs(full,2)
    full.add_argument('--decision',type=Path)
    full.add_argument('--owner')
    full.add_argument('--run',type=Path,required=True)
    full.add_argument('--episode','--id',dest='ids',action='append')
    for flag in ('all','force-render','no-wait','portable'):
        full.add_argument('--'+flag,action='store_true')
    for flag in ('out','audio-library','plan','reuse-from'):
        full.add_argument('--'+flag,type=Path)
    full.add_argument('--inbox',type=Path,default=os.environ.get('STREAM_HIGHLIGHTS_PREMIERE_INBOX'))
    full.add_argument('--encoder',choices=('auto','nvenc','cpu'),default='auto')
    add_jobs(preview,3)
    preview.add_argument('--hz',type=float)
    preview.add_argument('--side-by-side',action='store_true')
    preview.add_argument("--source-time", type=float, action='append')
    preview.add_argument("--zoom", type=int, action='append')
    preview.add_argument("--all", action='store_true')
    preview.add_argument("--run", type=Path)
    preview.add_argument("--reuse-from", type=Path, action="append")
    preview.add_argument("--context", type=float, default=2.0)
    from zoom_scenes import add_options
    add_options(preview)
    censor_preview.add_argument("--word", action="append", help="Censor ID from the plan, repeat to select multiple")
    censor_preview.add_argument("--context", type=float, default=1.0)
    prep = commands.add_parser("prepare")
    prep.add_argument("source", type=Path)
    prep.add_argument("plan", type=Path)
    prep.add_argument("bundle", type=Path)
    prep.add_argument('--run',type=Path)
    prep.add_argument("--audio-track", type=int, default=0)
    prep.add_argument("--audio-library", type=Path)
    prep.add_argument("--candidates", type=Path, action="append", default=[],
                      help="Check retained profanity candidates against word ranges and definite exemptions")
    prep.add_argument("--transcript", type=Path, action="append", default=[],
                      help="Original ASR transcript with context windows, repeat for each file")
    prep.add_argument("--asr-device", choices=("cuda", "cpu"), default="cuda",
                      help="Device for checking the muted words with GigaAM")
    prep.add_argument("--runtime-config", type=Path, default=Path(__file__).with_name("asr-local.json"))
    prep.add_argument("--portable", action="store_true", help="Keep prepared WAV files local, link original video")
    for command in (source_check, draft, preview, censor_preview, prep):
        command.add_argument("--fps", type=Fraction, help="Sequence FPS, defaults to the run or recording rate")
    add_jobs(prep,8)
    prep.add_argument("--episode", action="append")
    prep.add_argument("--reuse-from", type=Path, help="Reuse unchanged prepared audio from this run's previous bundle")
    for name in ("premiere-files", "projects", "queue", "render", "deliver", "verify"):
        command = commands.add_parser(name)
        add_jobs(command,2)
        command.add_argument("bundle", type=Path)
        command.add_argument("--source", type=Path)
        command.add_argument("--episode", action="append")
        if name == "queue":
            command.add_argument("inbox", type=Path)
        if name in ("render", "deliver"):
            command.add_argument("--encoder", choices=("auto", "nvenc", "cpu"), default="auto",
                                 help="Offline video encoder (default: auto tries NVENC, then libx264)")
        if name == "deliver":
            command.add_argument("--run",type=Path)
            command.add_argument("--force-render",action="store_true")
            command.add_argument("--inbox", type=Path, default=os.environ.get("STREAM_HIGHLIGHTS_PREMIERE_INBOX"))
            command.add_argument("--reuse-from", type=Path, help="Previous verified bundle from this run")
        if name == "verify":
            command.add_argument('--run',type=Path)
            command.add_argument("--force-decode", "--decode", action="store_true",
                                 help="Decode every audio and video frame again despite a matching receipt")
            command.add_argument("--audio-peak", action="store_true")
            command.add_argument("--project", action="store_true")
            command.add_argument("--engine", choices=("ffmpeg", "premiere"), default="ffmpeg")
            command.add_argument("--job")
    from stream_core.diagnostics import configure_help
    configure_help(parser)
    from stream_core.build_steps import shorten
    args = parser.parse_args(shorten(sys.argv[1:],"highlights"))
    from stream_core.write_guard import policy
    with policy(wait=not getattr(args,'no_wait',False)):
        if args.command=='assemble-plan':
            print(assemble_plan(args.base,args.part,args.censors,args.out))
            return
        if args.command=="build":
            return build(args)
        tools = MediaTools(args.ffmpeg, args.ffprobe)
        if args.command == "probe":
            print(json.dumps(tools.probe(args.source), ensure_ascii=True, indent=2))
            return
        if args.command == "check-source":
            source, _, fps = original_input(args)
            info = inspect_source(tools, source, args.audio_track, fps)
            print(json.dumps(info, ensure_ascii=True, indent=2))
            return
        if args.command=='review-window':
            from review_samples import blind_windows
            from stream_core.run import open_run
            cfg=load_json(Path(open_run(args.run)['config']))
            from contextlib import redirect_stdout
            import io
            try:
                with redirect_stdout(io.StringIO()):
                    result=blind_windows(args.run,args.draft_ref,args.window,args.out,
                                         MediaTools(cfg['ffmpeg'],cfg['ffprobe'],blind=True))
            except Exception:
                raise ValueError('Check selected draft, time interval and output folder') from None
            print(result)
            return
        if args.command == "review-samples":
            return review_samples(args,tools)
        if args.command == "audit-draft":
            return audit_draft(args,tools)
        if args.command == "review-draft":
            if args.submit:
                return submitted_review(args)
            require(args.source and args.plan and args.folder,"Supply source plan folder, or --run and --submit")
            args.auto_folder=bool(args.run and "review-draft" in args.folder.parts)
            review_draft(args, tools)
            return
        if args.command == "preview-zoom":
            preview_zoom(args, tools)
            return
        if args.command == "preview-censor":
            preview_censor(args, tools)
            return
        if args.command == "prepare":
            prepare(args, tools)
            if args.run:
                from stream_core.materials import register
                for item in load_json(args.bundle/'timeline.json')['episodes']:
                    register(args.run,dict(kind='bundle',item=item['id'],path=args.bundle.resolve()))
            return
        folder = args.bundle.resolve(strict=True)
        timeline, source, audio = package_files(folder, args.source, check_assets=False)
        episodes = [e for e in timeline["episodes"] if not args.episode or e["id"] in args.episode]
        require(episodes, "Unknown episode ID")
        for episode in episodes:
            validate_episode_id(episode["id"])
        by_id = {episode["id"]: episode for episode in episodes}
        require(len(by_id) == len(episodes), "Use distinct episode IDs")
        if args.command == "queue":
            inbox = args.inbox.resolve()
            require(worker_ready(inbox), "Premiere export panel v2 is not ready in this inbox")
        elif args.command == "deliver":
            inbox = args.inbox.resolve() if args.inbox else None
            reuse_from = args.reuse_from.resolve(strict=True) if args.reuse_from else None
            require(reuse_from != folder, "Choose a previous version in a different bundle")
        elif args.command == "verify":
            video_folder = folder
            if args.engine == "premiere":
                require(args.job and re.fullmatch(r"job-[0-9a-f]{32}", args.job), "Specify the Premiere job ID")
                video_folder = folder / ".premiere-jobs" / args.job
                if not video_folder.is_dir():
                    video_folder = folder / "premiere" / args.job

        xml_lock=Lock()
        def process(key):
            episode = by_id[key]
            check_episode_assets(folder, timeline, episode)
            if args.command == "premiere-files":
                with xml_lock:
                    premiere_files(folder, timeline, source, audio, [episode])
            elif args.command == "projects":
                project = ensure_project(folder, timeline, source, audio, episode, regenerate=args.source is not None)
                print(project, flush=True)
            elif args.command == "queue":
                ensure_project(folder, timeline, source, audio, episode)
            elif args.command == "render":
                render(tools, folder, timeline, source, audio, episode, encoder=args.encoder)
            elif args.command == "deliver":
                deliver_episode(tools, folder, timeline, source, audio, episode, inbox, reuse_from, encoder=args.encoder,jobs=args.jobs,force_render=args.force_render)
            elif args.command == "verify":
                path = video_folder / f"{episode['id']}.mp4"
                project = folder / f"{episode['id']}.prproj"
                if args.engine == "premiere":
                    if not project.is_file():
                        project = path.with_suffix(".prproj")
                    require(project.is_file() and project.stat().st_size > 0, f"Missing saved project: {project}")
                if args.project:
                    from premiere_project import verify_project

                    verify_project(project, folder, timeline, source, audio, episode)
                check_editorial_fields(episode)
                verify_video(tools, path, timeline, episode, decode=True, force_decode=args.force_decode)
                verify_episode_audio(tools, folder, path, timeline, audio, episode)
                if args.run:
                    from stream_core.review import require_review,spans_of
                    require_review(args.run,episode['id'],spans_of(episode['clips'],Fraction(timeline['fps'])),
                                   'final',movie=path,source=source,track=timeline['audio']['track'],
                                   portable=not Path(timeline['source']['path']).is_absolute(),output=episode)
                if args.audio_peak:
                    peak = audio_peak(tools, path)
                    print(f"Decoded audio peak: {peak:.1f} dBFS")
                if args.project and video_folder == folder:
                    verified_episode(folder, timeline, source, audio, episode)
                print(f"Verified {path}")
            return dict(id=key,bundle=folder,operation=args.command)

        errors = dict.fromkeys(sorted(set(args.episode or []) - by_id.keys()), "Unknown episode ID")
        states = run_items(list(by_id), process, errors=errors,jobs=args.jobs,on_done=progress(len(by_id),verbose=getattr(args,'verbose',False)))
        if args.command == "queue":
            ready = [by_id[key] for key, state in states.items() if state == "ready"]
            if ready:
                print(enqueue(inbox, folder, timeline, ready), flush=True)
        raise_blocked(errors)



if __name__ == "__main__":
    from stream_core.cli_text import configure_text_streams
    configure_text_streams()
    try:
        main()
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        from stream_core.diagnostics import failure
        raise SystemExit(failure(error,'stream_edit'))
