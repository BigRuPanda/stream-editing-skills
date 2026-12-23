"""Reserve a single producer and keep waiters attached to that attempt."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from . import read_json,write_json
from .materials import digest,register,safe_id,file_hash
from .run import open_run
from .write_guard import exclusive


def owner_alive(pid):
    if type(pid)!=int or pid<=0:
        return False
    if pid==os.getpid():
        return True
    if os.name=='nt':
        import ctypes
        from ctypes import wintypes
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.OpenProcess.restype=wintypes.HANDLE
        handle=kernel.OpenProcess(0x100000,False,pid)
        if not handle:
            return ctypes.get_last_error()==5
        try:
            return kernel.WaitForSingleObject(wintypes.HANDLE(handle),0)==258
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))
    try:
        os.kill(pid,0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _busy(attempt):
    return {'status':'busy','attempt':attempt}


def _outcome(run,job,record,verify,action):
    if record['status']=='failed':
        raise ValueError(record['reason'])
    path=Path(record['path'])
    proof=verify(path)
    if not proof or file_hash(proof)!=record['sha256']:
        raise ValueError(f'Invalid result: {path}')
    ref=register(run,dict(item=job['item'],kind=job['kind'],path=proof,
                          version=job.get('version'),key=record['key'],sha256=record['sha256']))
    return dict(status='ready',action=action,path=str(path),ref=ref)


def run_once(run: Path,job: dict,produce,verify,*,wait=True) -> dict:
    run=Path(run).resolve()
    meta=open_run(run)
    item=safe_id(job['item'])
    kind=safe_id(job['kind'])
    token=digest([meta['run_id'],meta['source_id'],meta['config_hash'],item,kind,job['inputs']])
    root=run/'claims'
    root.mkdir(exist_ok=True)
    pointer=root/(token+'.json')
    explicit=job.get('destination')
    with exclusive(root/(token+'.lock'),wait=wait):
        old=read_json(pointer) if pointer.is_file() else {}
        receipt=root/(old.get('attempt','none')+'.result')
        if old and not receipt.exists() and owner_alive(old.get('pid')):
            if not wait:
                return _busy(old['attempt'])
            owner=False
        elif (old and receipt.exists() and read_json(receipt)['status']=='ready' and not job.get('force')
              and (kind!='neutral' or Path(read_json(receipt)['path']).is_dir())):
            owner=False
        else:
            owner=True
            attempt=uuid4().hex
            receipt=root/(attempt+'.result')
            write_json(pointer,dict(attempt=attempt,pid=os.getpid()))
    if not owner:
        while not receipt.exists():
            if not owner_alive(old.get('pid')):
                with exclusive(root/(token+'.lock')):
                    if not receipt.exists():
                        write_json(receipt,dict(status='failed',reason='Producer exited without a result'))
                break
            time.sleep(.25)
        result=read_json(receipt)
        if explicit and result.get('path') and Path(explicit).resolve()!=Path(result['path']):
            raise ValueError(f"Result already exists at {result['path']}. Select it explicitly.")
        return _outcome(run,job,result,verify,'reused')
    try:
        version=job.get('version') or 1
        stem=f'{item}-{kind}-v{version}'
        dest=Path(explicit).resolve() if explicit else run/'scratch'/kind/f'{stem}-{attempt[:10]}'
        dest.parent.mkdir(parents=True,exist_ok=True)
        with exclusive(dest.parent/('.'+dest.name+'.claim'),wait=wait):
            if dest.exists():
                raise FileExistsError(f'Choose a new result path: {dest}')
            with TemporaryDirectory(dir=dest.parent,prefix='.working-') as tmp:
                stage=Path(tmp)/'result'
                stage.mkdir()
                produce(stage)
                proof=Path(verify(stage)).resolve(strict=True)
                relative=proof.relative_to(stage.resolve())
                checksum=file_hash(proof)
                if job.get('before_publish'):
                    job['before_publish']()
                stage.rename(dest)
            record=dict(status='ready',key=token,path=str(dest),proof=relative.as_posix(),sha256=checksum)
            write_json(receipt,record)
    except BaseException as exc:
        write_json(receipt,dict(status='failed',reason=str(exc)))
        raise
    return _outcome(run,job,record,verify,'created')
