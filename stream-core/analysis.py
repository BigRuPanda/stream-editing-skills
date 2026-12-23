"""Local command interface, no implicit network or agent lifecycle."""
import argparse
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from stream_core import read_json, write_json
from stream_core.run import initialize, open_run, check_input


from stream_core.run import event_list as read_events


def check_packages(args):
    from stream_core.package import receipt_path, verification_batch

    from stream_core.batch import ITEM_ERRORS, progress, raise_blocked, run_items
    from stream_core.batch_cache import Reads
    from stream_core.batch_inputs import select_items, identify_package, file_version

    directory = getattr(args, 'folder', None)
    pairs, errors = {}, {}
    if getattr(args,'for_release',False) and (directory or args.versions!='ask'):
        raise ValueError('For release choose accepted packages, not file versions')
    if getattr(args,'run',None) and not directory and not args.bundle:
        from stream_core.materials import inputs
        from stream_core.material_select import resolve
        from stream_core.build_steps import technical
        j=inputs(args.run).get('materials',{})
        for key in args.id or j.get('series') or j.get('selected',{}):
            try:
                row=resolve(args.run,key,'release','package') if args.for_release else technical(args.run,key)
                if not row or not row.get('path'):
                    raise ValueError('Pending package')
                pairs[key]=(Path(row['path']).parent,key)
            except ITEM_ERRORS as exc:
                errors[key]=str(exc)
    if directory and args.bundle:
        raise ValueError('Choose --folder or explicit --bundle/--id pairs')
    if directory:
        if args.format == 'shorts':
            rows, errors = select_items([], directory=directory, identify=identify_package,
                                        ids=args.id, versions=args.versions)
        else:
            listed = {}
            for folder in [directory, *sorted(directory.iterdir())]:
                index = folder/'timeline.json'
                if not index.is_file():
                    continue
                try:
                    for episode in read_json(index)['episodes']:
                        key = episode['id']
                        listed.setdefault(key, []).append(folder)
                except ITEM_ERRORS as exc:
                    errors[str(index)] = str(exc)
            rows = []
            for key in args.id or listed:
                if key not in listed:
                    errors[key] = 'Unknown episode'
                    continue
                part, failed = select_items(listed[key], directory=None, versions=args.versions,
                                            identify=lambda f:(key,file_version(f)))
                rows.extend(part)
                errors.update(failed)
        for key, version, path in rows:
            pairs[key if version is None else f'{key}@v{version}'] = (path,key)
    elif not pairs and not errors:
        if not args.bundle or len(args.bundle) != len(args.id or []):
            raise ValueError("Для каждой папки --bundle укажи один --id в том же порядке.")
        for path,key in zip(args.bundle,args.id):
            if key in pairs:
                raise ValueError(f'Duplicate ID: {key}')
            pairs[key] = path,key
    if not pairs and not errors:
        raise ValueError('No matching packages')
    scripts = Path(__file__).resolve().parent.parent / f"stream-{args.format}-v2" / "scripts"
    sys.path.insert(0,str(scripts))
    try:
        if args.format == 'shorts':
            from rendering import check_short
        else:
            from stream_edit import check_episode, check_episode_assets, package_files
        bundles = Reads()

        def check(label):
            path, key = pairs[label]
            folder = path.resolve(strict=True)
            receipt_path(folder,key)
            if args.format == 'shorts':
                check_short(folder,key,read_json(folder/'timeline.json'),args.runtime_config)
            else:
                timeline,source,audio = bundles.get(folder,lambda:package_files(folder,args.source,check_assets=False))
                [episode] = [item for item in timeline["episodes"] if item["id"] == key]
                check_episode_assets(folder,timeline,episode)
                check_episode(folder,timeline,source,audio,episode,args.runtime_config)
            if getattr(args,'for_release',False):
                from stream_core.package import require_selected
                selected=require_selected(folder,key,request=args.version)
                if args.run and selected['run_id']!=open_run(args.run)['run_id']:
                    raise ValueError('Different release run')
            return folder

        with verification_batch():
            run_items(list(pairs),check,errors=errors,jobs=getattr(args,'jobs',2),on_done=progress(len(pairs),verbose=getattr(args,'verbose',False)))
    finally:
        sys.path.remove(str(scripts))
    raise_blocked(errors)
    return f"Проверено пакетов: {len(pairs)}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command',required=True)

    from stream_core import json_inspect
    json_inspect.configure(commands)
    from stream_core import materials, metadata, remarks_cli
    remarks_cli.configure(commands)
    materials.configure(commands)
    metadata.configure(commands)
    from stream_core import analysis_steps
    analysis_steps.configure(commands)
    from stream_core import levels
    levels.configure(commands)

    def action(name):
        p = commands.add_parser(name)
        p.add_argument('--run',type=Path,required=True)
        return p

    from stream_core.agent_context import SECTIONS
    p=action('context')
    p.add_argument('--span',type=float,nargs=2,action='append',default=[])
    p.add_argument('--only',choices=SECTIONS,nargs='+',help='Sections. Default: speech with speakers')
    p.add_argument('--format',choices=['text','json'],help='Default text, JSON for --only or --out')
    p.add_argument('--detail',choices=['phrases','words','full'],help='Phrases, individual words, or full JSON')
    for opt,help_text in [('find','Literal phrase'),('regex','Regular expression'),('speaker','Speaker or person ID')]:
        p.add_argument('--'+opt,action='append',default=[],help=help_text+', repeatable')
    for opt in ('before','after'):
        p.add_argument('--'+opt,type=float,help='Context in seconds, default 2')
    group=p.add_mutually_exclusive_group()
    group.add_argument('--edge',type=int,action='append',help='Source boundary number 0..N, repeatable')
    group.add_argument('--all-edges',action='store_true',help='All boundaries for the selected scene')
    p.add_argument('--compare-asr',type=Path,action='append',help='Show another ASR pass separately, repeatable')
    p.add_argument('--fields',nargs='+')
    for key in ('asr','events','candidates'):
        p.add_argument('--'+key,type=Path,action='append')
    p.add_argument('--plan',type=Path)
    p.add_argument('--scene')
    p.add_argument('--version',type=int)
    p.add_argument('--out',type=Path)

    p = action('init')
    p.add_argument('--source',type=Path,required=True)
    p.add_argument('--runtime-config',type=Path,required=True)
    p.add_argument('--format',choices=['shorts','highlights'],required=True)
    p.add_argument('--mode',choices=['edit','search'],required=True)
    p.add_argument('--audio-track',type=int,default=0)
    p.add_argument('--fps',type=Fraction)
    p.add_argument('--owner',default='lead')
    from stream_core.batch import add_jobs
    p=action("sheets")
    add_jobs(p,4)
    for key in ("media","plan","out"):
        p.add_argument("--"+key,type=Path,required=key!="media")
    p.add_argument('--draft-ref')
    p.add_argument('--detail-source',choices=('original',))
    p.add_argument("--stream",type=int,help="Video stream index. Auto for original or single video.")
    p=action("frames")
    add_jobs(p,4)
    for key in ("media","requests","out"):
        p.add_argument("--"+key,type=Path,required=key!="media")
    p.add_argument('--draft-ref')
    p.add_argument('--detail-source',choices=('original',))
    p.add_argument("--stream",type=int,help="Video stream index. Auto for original or single video.")
    p=action('events')
    p.add_argument('--viewer-log',type=Path,help='Optional viewer message JSON in source seconds')
    p.add_argument('--spans',type=Path,help='JSON list of local in/out ranges in seconds')
    p.add_argument('--span',type=float,nargs=2,action='append',default=[],help='Local source seconds A B, repeatable')
    p.add_argument('--out',type=Path,help='New local report file')
    p.add_argument('--events',type=Path,help='Optional supplied editorial evidence')
    p=action("speakers")
    p.add_argument('--asr',type=Path,required=True)
    p.add_argument('--events',type=Path)
    p.add_argument('--extend',type=Path)
    p=action('roles')
    p.add_argument('--no-wait',action='store_true',help='Return immediately if a shared write is busy')
    p.add_argument('--proposal',type=Path,required=True)
    p.add_argument('--owner',required=True)
    p=action('review-audio')
    p.add_argument('--events',type=Path,help='Optional editorial observations')
    for key in ('asr','gaps'):
        p.add_argument('--'+key,type=Path,required=key=='gaps')
    p.add_argument('--device',choices=('cuda','cpu'),default='cuda')
    p=action('chat')
    p.add_argument('--game-log',type=Path)
    p.add_argument('--asr',type=Path,required=True)
    p.add_argument('--layout',type=Path,required=True)
    p.add_argument('--start',type=float,required=True)
    p.add_argument('--end',type=float,required=True)
    p=action('review')
    p.add_argument('--no-wait',action='store_true',help='Return immediately if a shared write is busy')
    p.add_argument('--scene',required=True,type=Path)
    p.add_argument('--select',action='store_true')
    p.add_argument('--owner')
    p.add_argument('--expected')
    p.add_argument('--stage',required=True,choices=('selection','draft','final','check'))
    p = commands.add_parser('check-package')
    p.add_argument('--for-release',action='store_true')
    p.add_argument('--version',type=int)
    p.add_argument('--run',type=Path)
    p.add_argument('--format', choices=('shorts', 'highlights'), required=True)
    p.add_argument('--bundle', type=Path, action='append')
    p.add_argument('--id', action='append')
    p.add_argument('--folder',type=Path)
    p.add_argument('--versions',choices=['ask','latest','all'],default='ask')
    add_jobs(p,2)
    p.add_argument('--source', type=Path)
    p.add_argument('--runtime-config', type=Path)
    from stream_core.diagnostics import configure_help
    configure_help(parser)
    args = parser.parse_args()
    from stream_core.write_guard import policy
    from stream_core.batch_cache import batch_scope
    with batch_scope('analysis'), policy(wait=not getattr(args,'no_wait',False)):
        if args.command=='levels':
            import json
            cfg=read_json(args.runtime_config) if args.runtime_config else {}
            return json.dumps(levels.measure_levels(cfg,args.media,args.audio_track,args.span,finished=args.finished))
        if args.command=='metadata':
            return metadata.command(args)
        if args.command=='remarks':
            return remarks_cli.command(args)
        if args.command=='materials':
            return materials.command(args)
        if args.command=='json':
            return json_inspect.command(args)
        if args.command == 'check-package':
            return check_packages(args)
        run = args.run.resolve()
        if args.command=='analyze':
            state=analysis_steps.analyze(run,vars(args),lambda msg:print(msg,flush=True))
            import json
            return json.dumps({k:v for k,v in state.items() if k not in ('windows','key')},ensure_ascii=False)
        if args.command=='init':
            initialize(run,args.source,args.runtime_config,args.format,args.mode,args.audio_track,args.fps,args.owner)
            return run/'run.json'
        if args.command=='context':
            from stream_core.context_text import context_command
            return context_command(args,run)
        m = open_run(run)
        if args.command in ('sheets','frames'):
            if args.draft_ref or args.detail_source:
                from stream_core.draft_frames import command
                return command(args,run)
            if args.command=='frames' and args.media is None:
                args.media=Path(m["analysis_source"])
        if args.command=="sheets":
            from stream_core.sheets import render_pages
            plan=read_json(args.plan)
            if 'samples' in plan:
                if args.media is None or not isinstance(plan['samples'], dict):
                    raise ValueError('Supply sample media, table and changes')
                for name in ('table','changes'):
                    plan['samples'][name] = str((args.plan.parent/plan['samples'][name]).resolve(strict=True))
            if plan.get('cuts'):
                plan['cuts']=str((args.plan.parent/plan['cuts']).resolve(strict=True))
            rows=render_pages(run,args.media or Path(m['analysis_source']),args.stream,plan,args.out,jobs=args.jobs)
            if not rows and (plan.get('targets') or {}).get('kind')=='gaps':
                return f"complete · {args.out/'pages.json'}"
            if args.verbose:
                import json
                print(json.dumps(rows,ensure_ascii=False),file=sys.stderr)
            return args.out/'pages.json'
        if args.command=="frames":
            from stream_core.sheets import check_frames
            rows=check_frames(run,args.media,args.stream,read_json(args.requests),args.out,jobs=args.jobs)
            if args.verbose:
                import json
                print(json.dumps(rows,ensure_ascii=False),file=sys.stderr)
            if any(row['status']=='incomplete' for row in rows):
                raise ValueError(f"Missing mandatory frames. See {args.out/'frames.json'}")
            return args.out/'frames.json'
        if args.command=='events':
            from stream_core.events import local_events
            spans=[(x['in'],x['out']) for x in read_json(args.spans)] if args.spans else []
            doc=local_events(run,spans+args.span,extra=args.events,viewer_log=args.viewer_log)
            out=args.out or run/'events.json'
            if out.exists():
                raise FileExistsError(f'Choose a new --out file: {out}')
            from stream_core.measure import save_report
            save_report(out,doc)
            return out
        if args.command=='speakers':
            from stream_core.speakers import summarize,index_words
            from stream_core.media_identity import file_identity
            doc=read_json(args.asr)
            check_input(m,doc['source'],doc['audio_track'])
            spans=[(x['in'],x['out']) for x in read_json(args.extend)] if args.extend else []
            result=summarize(doc,spans,events=read_events(m,args.events) if args.events else [])
            result.update(run_id=m['run_id'],asr=str(args.asr.resolve()),asr_id=file_identity(args.asr))
            refs={key for w in result['windows'] for key in w['utterance_ids']}
            utterances=doc.get('speaker_utterances',list(index_words(doc)))
            result['excerpts']={f'u{i}':u for i,u in enumerate(utterances,1) if f'u{i}' in refs}
            out=run/'speaker-summary.json'
            write_json(out,result)
            return out
        if args.command=='roles':
            from stream_core.roles import apply_changes
            result=apply_changes(run,read_json(args.proposal),owner=args.owner)
            if result['status']=='conflict':
                raise ValueError('Resolve conflicting changes: '+result['path'])
            print('Recheck scenes:',result['affected'])
            return run/'roles.json'
        if args.command=='review-audio':
            from stream_core.build_steps import one_path
            args.asr=args.asr or one_path(run,'asr')
            from stream_core.recheck import review_audio
            gaps=[(x['in'],x['out']) for x in read_json(args.gaps)]
            from stream_core.events import prepare_events,validated_events
            doc=read_json(args.asr)
            check_input(m,doc['source'],doc['audio_track'])
            if any(not 0<=a<b<=m['duration'] for a,b in gaps):
                raise ValueError('Invalid review gaps')
            path=prepare_events(run,[t for pair in gaps for t in pair],args.events) if gaps else None
            review_audio(run,doc,gaps,validated_events(m,path) if path else [],args.device)
            return run/'pause-review.json'
        if args.command=='chat':
            from stream_core.chat import match_chat
            rows=match_chat(run,(args.start,args.end),read_json(args.layout),read_json(args.asr),
                            read_json(args.game_log) if args.game_log else None)
            out=run/'chat-review.json'
            write_json(out,{'run_id':m['run_id'],'rows':rows})
            return out
        if args.command=='review':
            from stream_core.review import record_review
            if args.stage=='check':
                from stream_core.acceptance import record_check
                data=read_json(args.scene)
                return record_check(run,data.pop('id'),data.pop('ref'),**data)
            data=read_json(args.scene)
            if args.stage=='final' and args.select and data.get('technical_ref'):
                from stream_core.workflow import accept_final
                from stream_core.build_steps import verify_files
                import json
                if args.expected:
                    data['expected']=args.expected
                return json.dumps(accept_final(run,data,owner=args.owner,verify=verify_files),ensure_ascii=False)
            if args.stage=='final' or (args.stage=='draft' and args.select):
                from stream_core.remarks import require_ready
                require_ready(run,data['id'])
            state=record_review(run,data,args.stage)
            if state['pending']:
                raise ValueError(f"Pending: {state['pending']}")
            if args.select and state.get('material_ref'):
                choice=materials.select(run,state['id'],'build' if args.stage=='draft' else 'release',
                       state['material_ref'],owner=args.owner,expected=args.expected)
                if choice['status']!='selected':
                    raise ValueError(f'Selection conflict: {choice}')
            if state.get('material_ref'):
                print(f"{state['id']} v{state['version']} {args.stage} {state['material_ref']}",file=sys.stderr)
            return run/'review'/(state['id']+'.json')
        raise ValueError("Unsupported action")



if __name__ == '__main__':
    from stream_core.cli_text import configure_text_streams
    configure_text_streams()
    try:
        print(main())
    except (OSError,ValueError,KeyError,subprocess.CalledProcessError) as error:
        from stream_core.diagnostics import failure
        raise SystemExit(failure(error,'analysis'))
