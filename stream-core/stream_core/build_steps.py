"""Build from selected inputs without granting editorial approval."""
from pathlib import Path
import subprocess
from . import read_json,write_json


class FullRenderRequired(ValueError):
    pass


def plan_build(*,previous,required,available,force_full=False):
    same={k for k,v in required.items() if k in available and previous and previous.get(k)==v}
    if force_full:
        same.discard('picture')
    create=set(required)-same
    reasons=[]
    if previous is not None and 'picture' in create:
        reasons.append('picture changed' if previous.get('picture')!=required['picture'] else 'picture unavailable')
    return dict(status='needs_full_render' if reasons and not force_full else 'ready',
                reuse=same,create=create,reasons=reasons)


def require_picture(item,previous,reuse):
    if previous is not None and 'picture' not in reuse:
        raise FullRenderRequired(f'{item}: needs_full_render. Picture changed or unavailable. '
                                 f'Reusable: {sorted(reuse)}. Use --force-render for this ID.')


def check_copy(ffmpeg,old,new,stream='v'):
    """Compare encoded packets before promoting a remux. Timing is checked by the adapter."""
    def hash_stream(path):
        result=subprocess.run([ffmpeg,'-nostdin','-v','error','-i',path,'-map',f'0:{stream}:0',
                               '-c','copy','-f','streamhash','-hash','sha256','-'],capture_output=True,check=True)
        if b'SHA256=' not in result.stdout:
            raise ValueError('Missing packet checksum')
        return result.stdout.strip()
    value=hash_stream(old)
    if value!=hash_stream(new):
        raise ValueError(f'Copied {stream} stream differs')
    checksum=value.split(b'SHA256=')[-1].decode('ascii').lower()
    if stream=='v':
        from .visual_checks import remember_copy
        remember_copy(old,new,checksum)
    return checksum


def build_series(run,ids,*,adapter,force_full=False,jobs=2,wait=True):
    from .batch import map_jobs
    from .write_guard import policy
    if not ids or len(ids)!=len(set(ids)):
        raise ValueError('Choose distinct IDs')
    def one(item):
        try:
            with policy(wait=wait):
                info=adapter(item,force_full=force_full,wait=wait)
            return dict(status='ready',technical_verified=True,final=False,**info)
        except Exception as exc:
            status=('needs_full_render' if isinstance(exc,FullRenderRequired) or 'needs_full_render' in str(exc)
                    else 'conflict' if 'conflict' in str(exc) else 'blocked')
            return dict(status=status,reason=str(exc),technical_verified=False,final=False)
    rows=dict(zip(ids,map_jobs(ids,one,jobs=jobs)))
    return dict(items=rows,ready=[i for i in ids if rows[i]['status']=='ready'])


def paths(run,key):
    from .materials import inputs
    from .agent_context import _paths,primary_sources
    from .run import open_run
    data=inputs(run)
    if key=='asr':
        files=primary_sources(run,open_run(run),data)
        if data.get('paths',{}).get('asr_primary') or (run/'speaker-summary.json').exists():
            return files[:1]
        return files
    return _paths(run,data.get('paths',{}).get(key))


def one_path(run,key):
    values=paths(run,key)
    if len(values)!=1:
        raise ValueError(f'Provide one path for {key} in agent-inputs.json')
    return values[0]


def selected_plan(run,item,stage='work',explicit=None):
    from .material_select import resolve
    row=resolve(run,item,stage,'plan',explicit=explicit)
    if row['status']!='ready':
        raise ValueError(f"{item}: {row['status']} {stage} plan. {row.get('changes',[])}")
    return row


def verify_files(folder,item):
    from .package import receipt_path,require_package
    marker=receipt_path(folder,item)
    records=read_json(marker)['files']
    files={k:folder/v['path'] for k,v in records.items()}
    require_package(folder,item,files)
    movie=folder/(item+'.mp4')
    if movie.resolve() not in {v.resolve() for v in files.values()}:
        raise ValueError('MP4 is outside the verified files')
    return movie


def technical(run,item):
    from .materials import inputs,entry_for
    j=inputs(run)['materials']
    ref=j.get('technical',{}).get(item)
    if ref:
        return entry_for(run,ref,journal=j)


def build_inputs(run,plan,item,library=None,*,base=None):
    from .materials import file_hash
    from .material_select import view_of,item_in
    scene=item_in(read_json(plan),item)
    files=list(paths(run,'candidates'))
    if library:
        root=Path(library).resolve()
        for overlay in scene.get('overlays',[]):
            p=(root/overlay['file']).resolve()
            if not p.is_relative_to(root):
                raise ValueError('Invalid overlay path')
            files.append(p)
    return [view_of(plan,item,'build',base=base),[(str(p),file_hash(p)) for p in files]]


def build_one(run,item,create,*,force_full=False,wait=True,explicit=None,previous=None,options=None,library=None):
    from .materials import inputs,entry_for,register,update,digest
    from .result_claims import run_once
    from .run import open_run
    run=run.resolve()
    row=selected_plan(run,item,'build',explicit)
    token=row['ref']
    from .remarks import require_ready
    require_ready(run,item,work_ref=row.get('work_ref') or token)
    plan=Path(row['path'])
    signature=digest([token,build_inputs(run,plan,item,library,base=row.get('base_dir')),options])
    old=inputs(run)['materials'].get('technical',{}).get(item)
    if old and not previous and not force_full:
        try:
            previous=Path(entry_for(run,old)['path']).parent
        except (OSError,ValueError) as error:
            raise FullRenderRequired(f'{item}: previous export unavailable. Use --force-render') from error
    def validate():
        open_run(run)
        from .material_select import checked
        bound=checked(run,entry_for(run,token),'build')
        if (bound['ref']!=token
                or digest([token,build_inputs(run,plan,item,library,base=row.get('base_dir')),options])!=signature):
            raise ValueError('Changed plan during build')
    def produce(stage):
        from .visual_checks import capture_copy,verified_pair
        with capture_copy() as copy:
            target=create(plan,previous,force_full)
        verify_files(target,item)
        pair=verified_pair(run,item,old,token,target,copy)
        write_json(stage/'export.json',dict(folder=str(target.resolve()),item=item,plan=token,pair=pair))
    def verify(stage):
        proof=stage/'export.json'
        record=read_json(proof)
        if record['item']!=item or record['plan']!=token:
            raise ValueError('Wrong export binding')
        verify_files(Path(record['folder']),item)
        return proof
    result=run_once(run,dict(item=item,kind='build',inputs=signature,version=row['version'],force=force_full,
                             before_publish=validate),produce,verify,wait=wait)
    if result['status']!='ready':
        raise ValueError('Already building this ID')
    validate()
    target=Path(read_json(Path(result['path'])/'export.json')['folder'])
    movie=verify_files(target,item)
    ref=register(run,dict(kind='technical',item=item,path=movie,plan=token,version=row['version']))
    from .visual_checks import link_copy
    moved=link_copy(run,item,ref,read_json(Path(result['path'])/'export.json').get('pair'))
    from .acceptance import record_check
    for method in ('project_structure','sync_measurement'):
        record_check(run,item,ref,owner='build',method=method,scope='all',result='done',
                     evidence=item+'.verified.json',required=True)
    def bind(data,j):
        if j.get('selected',{}).get(item,{}).get('build')==token:
            j.setdefault('technical',{})[item]=ref
            data.setdefault('paths',{})['output']=str(target.parent.parent if open_run(run)['format']=='shorts' else target.parent)
    update(run,bind)
    return dict(path=str(movie),ref=ref,carried=[x['method'] for x in moved],version=row['version'],action='built' if result['action']=='created' else 'reused')


def run_build(args,adapter):
    from .materials import inputs,safe_id
    import json
    ids=args.ids
    if args.all:
        if ids:
            raise ValueError('Choose IDs or --all')
        j=inputs(args.run).get('materials',{})
        ids=list(dict.fromkeys(e['item'] for e in j.get('entries',{}).values()
                               if e['kind']=='plan' and e['item']!='@run'))
    if not ids:
        raise ValueError('Choose IDs or --all')
    for item in ids:
        safe_id(item)
    from .package import verification_batch
    if getattr(args,'decision',None):
        from .workflow import approve_build
        doc=read_json(args.decision)
        choices=doc if isinstance(doc,list) else [doc]
        by_id={v['id']:v for v in choices}
        if len(choices)!=len(by_id) or set(by_id)-set(ids):
            raise ValueError('Choose unique matching decision IDs')
        build=adapter
        def adapter(item,**options):
            if item not in by_id:
                raise ValueError('Missing decision')
            return approve_build(args.run,item,by_id[item],owner=args.owner,
                                 adapter=lambda:build(item,**options))
    with verification_batch():
        table=build_series(args.run,ids,adapter=adapter,jobs=args.jobs,force_full=args.force_render,wait=not args.no_wait)
    print(json.dumps(table,ensure_ascii=False),flush=True)
    if len(table['ready'])!=len(ids):
        raise SystemExit(1)


def args_version(run,item):
    file=run/'roles.json'
    return read_json(file)['scenes'][item]['version'] if file.is_file() else None


def shorten(argv,fmt):
    """Supply omitted positional inputs only for explicitly run-scoped commands."""
    from .run import open_run
    from uuid import uuid4
    if '--run' not in argv or '--help' in argv:
        return argv
    def get(flag):
        return argv[argv.index(flag)+1] if flag in argv else None
    run=Path(get('--run')).resolve()
    meta=open_run(run)
    def opt(flag,val):
        if flag not in argv and val is not None:
            argv.extend([flag,str(val)])
    def asr():
        if '--asr' not in argv:
            for file in paths(run,'asr'):
                argv.extend(['--asr',str(file)])
    if '--submit' in argv and fmt=='highlights':
        return argv
    if fmt=='shorts':
        if 'review-context' in argv or 'audit' in argv:
            opt('--source',meta['analysis_source'])
            asr()
            if 'audit' in argv and '--submit' not in argv and '--plan' not in argv and '--folder' not in argv:
                for i,flag in enumerate(list(argv)):
                    if flag=='--id':
                        argv.extend(['--plan',selected_plan(run,argv[i+1])['path']])
        if 'verify' in argv and '--id' in argv and '--folder' not in argv:
            start=argv.index('verify')+1
            if start==len(argv) or argv[start].startswith('--'):
                ids=[argv[i+1] for i,x in enumerate(argv) if x=='--id']
                argv[start:start]=[str(Path(technical(run,k)['path']).parent) for k in ids]
        if 'release' in argv:
            for flag,key in [('--selection','selection'),('--report','report'),('--out','output')]:
                if flag not in argv:
                    opt(flag,one_path(run,key))
        return argv
    commands=('prepare','audit-draft','review-draft','preview-zoom','review-samples','deliver','verify')
    cmd=next((x for x in commands if x in argv),None)
    item=get('--episode')
    if not cmd or not item:
        return argv
    i=argv.index(cmd)+1
    if cmd in ('review-draft','audit-draft'):
        asr()
    if i<len(argv) and not argv[i].startswith('--'):
        return argv
    if cmd in ('deliver','verify'):
        if cmd=='deliver':
            from .materials import inputs,entry_for
            journal=inputs(run).get('materials',{})
            ref=journal.get('bundles',{}).get(item)
            if not ref:
                raise ValueError(f'{item}: supply the verified preparation folder or run build')
            target=Path(entry_for(run,ref,journal=journal)['path']).parent
        else:
            target=Path(technical(run,item)['path']).parent
        argv.insert(i,str(target))
        return argv
    if argv.count('--episode')>1:
        raise ValueError('Use build for multiple selected maps')
    chosen=selected_plan(run,item,'build' if cmd=='prepare' else 'work')
    pos=[meta['analysis_source'],chosen['path']]
    if cmd!='audit-draft':
        if cmd=='review-draft':
            from .materials import digest
            base=run/'scratch'/cmd
            suffix=digest([chosen.get('ref'),open_run(run)['run_id'],args_version(run,item)])[:16]
        else:
            base=run/'outputs' if cmd=='prepare' else run/'scratch'/cmd
            suffix=uuid4().hex[:10]
        base.mkdir(parents=True,exist_ok=True)
        pos.append(str(base/(item+'-'+suffix)))
    argv[i:i]=pos
    opt('--audio-track',meta['analysis_track'])
    if cmd=='prepare':
        opt('--runtime-config',meta['config'])
    if cmd in ('audit-draft','review-draft','prepare') and '--candidates' not in argv:
        for p in paths(run,'candidates'):
            argv.extend(['--candidates',str(p)])
    return argv
