"""Content receipts for verified versions. Adapters decide which paths belong to a package."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
from pathlib import Path
import re

from . import read_json, write_json
from .media_identity import file_identity
from .batch_cache import Reads


_hashes = ContextVar("package_hashes", default=None)


@contextmanager
def verification_batch():
    """Never reuse a digest from an earlier handoff."""
    if _hashes.get() is not None:
        yield
        return
    token = _hashes.set(Reads())
    try:
        yield
    finally:
        _hashes.reset(token)


def digest(path: Path) -> str:
    cache = _hashes.get()
    stamp = file_identity(path)
    if stamp[0] == "sha256":
        return stamp[1]
    def compute():
        with path.open('rb') as handle:
            value = hashlib.file_digest(handle, 'sha256').hexdigest()
        if stamp != file_identity(path):
            raise ValueError(f'Файл изменился во время проверки: {path}')
        return value
    return compute() if cache is None else cache.get((path, tuple(stamp)), compute)


def receipt_path(folder, key):
    if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", key):
        raise ValueError(f"Invalid package ID: {key!r}")
    return folder / f"{key}.verified.json"


def check_schema(timeline):
    if timeline.get("package_schema") != 2:
        raise ValueError("Unsupported package schema")
    from .material_select import check_editorial_fields
    check_editorial_fields(timeline, *timeline.get("episodes", []))
    if "editorial" in timeline:
        check_editorial_fields(timeline["editorial"]["clip"])


def _snapshot(folder, key, files):
    root = folder.resolve(strict=True)
    marker = receipt_path(root, key)
    records = {}
    for role, file in files.items():
        if file.is_symlink():
            raise ValueError(f"{key}: ссылка вместо файла — {file}")
        path = file.resolve()
        if path == marker:
            continue
        if not path.is_file():
            raise ValueError(f"{key}: отсутствует {role} — {file}")
        external = not path.is_relative_to(root)
        stored = path if external else path.relative_to(root)
        records[role] = {"path": stored.as_posix(), "external": external, "sha256": digest(path)}
    if not records:
        raise ValueError(f"{key}: пустой пакет")
    return {"schema": 2, "id": key, "files": records}


def mark_checking(folder,key):
    from .write_guard import exclusive
    marker=receipt_path(folder,key)
    with exclusive(marker.with_suffix('.lock')):
        if marker.is_symlink():
            raise ValueError('Unsafe receipt path')
        old=read_json(marker) if marker.exists() else {}
        write_json(marker,dict(old,id=key,status='checking'))


def package_stamp(saved):
    from .materials import digest as checksum
    return checksum({k:v for k,v in saved['files'].items() if k!='cover'})


def seal(folder: Path, key: str, files: dict[str, Path], *, steps=None) -> dict:
    checked = _snapshot(folder, key, files)
    if steps is not None:
        checked['checks'] = steps
    marker=receipt_path(folder,key)
    from .write_guard import exclusive
    with exclusive(marker.with_suffix('.lock')):
        if marker.is_symlink():
            raise ValueError('Unsafe receipt')
        if marker.is_file():
            prior=read_json(marker)
            if prior.get('files')==checked['files'] and 'acceptance' in prior:
                checked['acceptance']=prior['acceptance']
        write_json(marker, checked)
    return checked


def _checked_base(folder, key, files, *, replace_cover=False):
    marker = receipt_path(folder, key)
    if not marker.is_file() or marker.is_symlink():
        raise ValueError(f"{key}: нет подтверждения версии. Повтори полную проверку пакета.")
    saved = read_json(marker)
    if replace_cover and isinstance(saved, dict) and isinstance(saved.get("files"), dict):
        saved["files"].pop("cover", None)
    if isinstance(saved,dict):
        saved.pop('checks',None)
        saved.pop('acceptance',None)
    if saved != _snapshot(folder, key, files):
        raise ValueError(f"{key}: состав или содержимое пакета изменились. Повтори полную проверку.")
    return saved


def require_package(folder: Path, key: str, files: dict[str, Path]) -> None:
    _checked_base(folder, key, files)


def attach_cover(folder, key, base, cover, expected_digest):
    """Only add a checked JPG to the same verified base, even after a slow canvas render."""
    _checked_base(folder,key,base,replace_cover=True)
    saved=read_json(receipt_path(folder,key))
    value=saved.get('acceptance')
    if value and value['binding']!=_binding(saved,value):
        raise ValueError('Invalid acceptance binding')
    entry = _snapshot(folder, key, {"cover": cover})["files"]["cover"]
    if entry["external"] or entry["sha256"] != expected_digest:
        raise ValueError(f"{key}: обложка не совпадает с проверенной")
    saved["files"]["cover"] = entry
    if value:
        value["binding"]=_binding(saved,value)
    write_json(receipt_path(folder, key), saved)


def shared_files(folder, timeline, used=None):
    if not timeline.get("series_media"):
        return {}
    from .assets import shared_asset
    return {"shared:" + ref: shared_asset(folder, timeline, ref) for ref in timeline["series_media"]
            if used is None or ref in used}


def _binding(saved,selection):
    from .materials import digest as checksum
    return checksum([saved['schema'],saved['id'],saved['files'],{k:v for k,v in selection.items() if k!='binding'}])


def _verified(folder,key):
    marker=receipt_path(folder,key)
    if not marker.is_file() or marker.is_symlink():
        raise ValueError('Missing technical receipt')
    saved=read_json(marker)
    files={k:folder/r['path'] for k,r in saved['files'].items()}
    require_package(folder,key,files)
    if (folder/(key+'.mp4')).resolve() not in {v.resolve() for v in files.values()}:
        raise ValueError('Missing movie')
    return saved


def bind_acceptance(folder,key,selection,proof):
    from .write_guard import exclusive
    marker=receipt_path(folder,key)
    with exclusive(marker.with_suffix('.lock')):
        saved=_verified(folder,key)
        if (proof.get('status')!='ok' or proof.get('pending') or 'final' not in proof.get('approved',[])
                or proof.get('id')!=key or any(selection.get(k)!=proof[k] for k in ('id','version','run_id'))
                or not re.fullmatch('[a-f0-9]{64}',selection['decision'])
                or proof.get('decision',selection['decision'])!=selection['decision']):
            raise ValueError('Current final approval required')
        if 'decision' in proof and proof.get('package_stamp')!=package_stamp(saved):
            raise ValueError('Package changed after final acceptance')
        artifact=proof.get('artifacts',{}).get('movie')
        if artifact and digest(folder/(key+'.mp4'))!=artifact['sha256']:
            raise ValueError('Different accepted movie')
        value={k:selection[k] for k in ('id','version','run_id','decision')}
        value['methods']=[{k:r[k] for k in ('owner','method','result','required','origin') if k in r}
                          for r in proof.get('methods',[])]
        value.update(status='selected',binding=None)
        value['binding']=_binding(saved,value)
        write_json(marker,dict(saved,acceptance=value))
    return marker


def retire(folder,key,decision,status='revoked'):
    from .write_guard import exclusive
    marker=receipt_path(folder,key)
    if not marker.exists():
        return
    with exclusive(marker.with_suffix('.lock')):
        saved=read_json(marker)
        value=saved.get('acceptance',{})
        if value.get('decision')==decision:
            value['status']=status
            value['binding']=_binding(saved,value)
            write_json(marker,saved)


def require_selected(folder,key,*,request=None):
    saved=_verified(folder,key)
    value=saved.get('acceptance',{})
    if (value.get('status')!='selected' or value.get('id')!=key or value.get('binding')!=_binding(saved,value)
            or request is not None and request!=value['version']):
        raise ValueError(f'{key}: choose the accepted package and requested version')
    if any(x['required'] and x['result']!='done' for x in value['methods']):
        raise ValueError('Pending required check')
    return value
