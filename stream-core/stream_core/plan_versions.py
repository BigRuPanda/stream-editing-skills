"""Immutable submitted maps. A scene number alone never identifies an edit."""
from pathlib import Path
import hashlib
import json
from tempfile import NamedTemporaryFile

from . import read_json
from . import materials as m
from .material_select import item_in
from .run import open_run
from .write_guard import exclusive


def scene_version(run, item):
    path = Path(run) / 'roles.json'
    if path.is_file():
        return read_json(path)['scenes'].get(item, {}).get('version')
    return None


def authorize(meta, journal, item, owner):
    if not owner or owner not in (meta['owner'], journal.get('editors', {}).get(item)):
        raise ValueError('Only the lead or assigned editor may submit this map')


def snapshot(run, item, payload, base):
    checksum = hashlib.sha256(payload).hexdigest()
    identity = m.digest([checksum, str(base)])
    directory = run / 'plans' / item / identity
    directory.mkdir(exist_ok=True, parents=True)
    target = directory / 'plan.json'
    with exclusive(directory / 'write.lock'):
        if not target.exists():
            with NamedTemporaryFile(dir=directory, delete=False) as f:
                tmp = Path(f.name)
                f.write(payload)
            try:
                tmp.rename(target)
            finally:
                tmp.unlink(missing_ok=True)
        if target.is_symlink() or m.file_hash(target) != checksum:
            raise ValueError('Corrupt map snapshot')
    return target, checksum


def submit_plan(run: Path, item: str, plan: Path, *, owner: str, expected: str | None,
                base_dir=None, _submitting=False) -> dict:
    run = Path(run).resolve()
    meta = open_run(run)
    m.safe_id(item)
    journal = m.inputs(run, meta).get('materials', {})
    authorize(meta, journal, item, owner)
    source = Path(plan).resolve(strict=True)
    payload = source.read_bytes()
    doc = json.loads(payload.decode('utf-8-sig'))
    item_in(doc, item)
    if doc.get('run_id', meta['run_id']) != meta['run_id']:
        raise ValueError('Map belongs to another run')
    active = journal.get('selected', {}).get(item, {}).get('work')
    old = journal.get('entries', {}).get(active, {})
    if base_dir is None and old.get('path') and (run/old['path']).resolve()==source:
        base_dir=old.get('base_dir')
    base = Path(base_dir or source.parent).resolve()
    path, checksum = snapshot(run, item, payload, base)
    version = scene_version(run, item)
    same = (old.get('sha256') == checksum and old.get('base_dir') == str(base)
            and old.get('version') == version and (run/old['path']).resolve()==path)
    ref = active if same else m.register(run, dict(
        item=item, kind='plan', path=path, sha256=checksum, version=version,
        base_dir=str(base), parent_ref=expected, submitted=True))
    selected = m.select(run, item, 'work', ref, owner=owner, expected=expected, _submitting=_submitting)
    if selected['status']=='selected' and 'episodes' in doc and owner==meta['owner']:
        def remember(data,j):
            if j['selected'][item].get('work')==ref:
                j['series']=[e['id'] for e in doc['episodes']]
        m.update(run,remember)
    return dict(selected, path=str(path) if selected['status']=='selected' else None,
                version=version, action='reused' if same else 'submitted' if selected['status']=='selected' else 'conflict')
