"""Immutable generated WAVs and conservative dependency accounting for one series."""

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import NamedTemporaryFile

from .package import digest, receipt_path, require_package, verification_batch


SHARED = 'Общие медиа'
GROUPS = {'music', 'effects', 'audio'}
_output = ContextVar('series_output', default=None)


@contextmanager
def series_output(root, run, kind):
    """Scope generated stems to one validated edit, including retries in the same process."""
    enabled = run and run.get('run_id') and run.get('mode') == 'edit' and run.get('format') == kind
    token = _output.set(root if enabled else None)
    try:
        yield
    finally:
        _output.reset(token)


def series_root():
    return _output.get() or os.environ.get('STREAM_SERIES_MEDIA_ROOT')


def _plain(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or path.resolve(strict=True) != path):
        raise ValueError(f'Linked series media path: {path}')
    return info


def _root(path):
    root = Path(path).absolute()
    if (root == Path(root.anchor) or any(part.casefold() == 'scratch' for part in root.parts)
            or not stat.S_ISDIR(_plain(root).st_mode)):
        raise ValueError(f'Expected a separate results directory: {root}')
    return root


def _check_file(path, expected):
    if not stat.S_ISREG(_plain(path).st_mode):
        raise ValueError(f'Invalid shared asset: {path}')
    if digest(path) != expected:
        raise ValueError(f'Shared media changed: {path}')
    return path


def store_asset(root: Path, group: str, src: Path) -> Path:
    """Publish a complete file without linking to or replacing the input."""
    root = _root(root)
    src = src.resolve(strict=True)
    if not src.is_file():
        raise ValueError(f'Expected a file: {src}')
    if group in ('source', 'edit'):
        return src
    if group not in GROUPS or src.suffix.lower() != '.wav':
        raise ValueError('Only prepared WAV media can be shared')
    directory = root
    for part in (SHARED, group):
        directory /= part
        directory.mkdir(exist_ok=True)
        _plain(directory)
    checksum = hashlib.sha256()
    output = NamedTemporaryFile(dir=directory, delete=False)
    temp = Path(output.name)
    try:
        with output, src.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                checksum.update(block)
                output.write(block)
        target = directory / (checksum.hexdigest() + '.wav')
        try:
            if os.name == 'nt':
                temp.rename(target)  # Windows rename fails if the destination exists.
            else:
                os.link(temp, target)
        except FileExistsError:
            return _check_file(target, checksum.hexdigest())
        return target
    finally:
        temp.unlink(missing_ok=True)


def source_wave(root, scratch, key, prepare):
    """Reuse a completed full-length extraction only for these exact run inputs."""
    directory = _root(root)
    for part in (SHARED, 'audio'):
        directory /= part
        directory.mkdir(exist_ok=True)
        _plain(directory)
    data = json.dumps(['source-mix-v2', key], separators=(',', ':')).encode()
    index = directory / (hashlib.sha256(data).hexdigest() + '.sha256')

    def entry(digest):
        # A valid WAV hash alone does not identify which track was extracted.
        proof = hashlib.sha256(data + b'\0' + digest).hexdigest().encode('ascii')
        return digest + b' ' + proof

    from .write_guard import exclusive
    with exclusive(index.with_suffix('.lock')):
        if index.exists():
            if not stat.S_ISREG(_plain(index).st_mode) or index.stat().st_size != 129:
                raise ValueError('Invalid source mix index')
            saved = index.read_bytes()
            if not re.fullmatch(b'[a-f0-9]{64}', saved[:64]) or saved != entry(saved[:64]):
                raise ValueError('Invalid source mix input or digest')
            digest = saved[:64].decode('ascii')
            path = directory / (digest + '.wav')
            if path.exists():
                return _check_file(path, digest)
        source = scratch / 'source-mix.wav'
        if source.exists():
            raise FileExistsError(source)
        prepare(source)
        result = store_asset(root, 'audio', source)
        with NamedTemporaryFile(dir=directory, delete=False) as handle:
            handle.write(entry(result.stem.encode('ascii')))
        Path(handle.name).replace(index)
        return result


def share_wave(stage, folder, manifest, relative, group):
    """Only newly prepared files under a private staging directory may be promoted."""
    configured = series_root()
    if not configured:
        return relative
    depth = 1 if 'episodes' in manifest else 2
    root = _root(Path(configured))
    if root != folder.parents[depth - 1] or (depth == 2 and folder.parent.name != manifest['id']):
        raise ValueError('Series media root must match the selected output directory')
    if depth == 1:
        if stage.parent.parent != root or not stage.parent.name.startswith('stream-prepare-') or stage.name != 'package':
            raise ValueError('Expected a private highlights staging directory')
    elif stage != folder or not stage.name.startswith('.building-'):
        raise ValueError('Expected a private short staging directory')
    source = stage / relative
    if not re.fullmatch(r'media/(?:background-music|sfx-\d+|source-mix|audio-\d+)\.wav', relative):
        raise ValueError('Expected a local prepared WAV')
    _plain(source)
    path = store_asset(root, group, source)
    ref = '../' * depth + path.relative_to(root).as_posix()
    manifest.setdefault('series_media', {})[ref] = path.stem
    source.unlink()
    return ref


def shared_asset(folder: Path, timeline: dict, ref: str) -> Path:
    """Resolve only a canonical declared file from this series, independently of cwd."""
    depth = 2 if 'id' in timeline and 'episodes' not in timeline else 1
    if depth == 2 and folder.parent.name != timeline['id']:
        raise ValueError('Unexpected clip directory')
    root = _root(folder.parents[depth - 1])
    digest = timeline.get('series_media', {}).get(ref)
    group = ref.split('/')[-2] if '/' in ref else ''
    if (group not in GROUPS or not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest)
            or ref != '../' * depth + f'{SHARED}/{group}/{digest}.wav'):
        raise ValueError(f'Undeclared or unsafe shared asset: {ref}')
    _plain(folder)
    _plain(root / SHARED)
    directory = root / SHARED / group
    _plain(directory)
    return _check_file(directory / (digest + '.wav'), digest)


def _references(data):
    if isinstance(data, dict):
        for key, value in data.items():
            if key in {'path', 'original', 'video', 'audio', 'file', 'hold_path'} and isinstance(value, str):
                yield value
            elif key in ('spring', 'inputs') and isinstance(value, list):
                yield from value
            else:
                yield from _references(value)
    elif isinstance(data, list):
        for item in data:
            yield from _references(item)


def _verified_paths(folder, data, receipts, source_override):
    """Rebuild the expected composition from the same adapters as check-package."""
    highlights = 'episodes' in data
    items = data['episodes'] if highlights else [data]
    ids = [item['id'] for item in items]
    expected = {receipt_path(folder, key) for key in ids}
    if not ids or len(expected) != len(ids) or set(receipts) != expected:
        raise ValueError(f'Incomplete verification receipts: {folder}')
    for path in receipts:
        _plain(path)
        proof = json.loads(path.read_text(encoding='utf-8-sig'))
        if (not isinstance(proof, dict) or type(proof.get('schema')) is not int
                or not isinstance(proof.get('files'), dict)
                or any(not isinstance(entry, dict) or type(entry.get('external')) is not bool
                       for entry in proof['files'].values())):
            raise ValueError(f'Invalid verification receipt: {path}')
    skill = 'stream-highlights-v2' if highlights else 'stream-shorts-v2'
    scripts = str(Path(__file__).resolve().parents[2] / skill / 'scripts')
    sys.path.insert(0, scripts)
    try:
        if highlights:
            from stream_edit import episode_files, package_files
            checked, source, audio = package_files(folder, source_override)
            if checked != data:
                raise ValueError(f'Timeline changed during verification: {folder}')
        else:
            from rendering import short_files
        paths = set(receipts)
        for item in items:
            files = (episode_files(folder, data, source, audio, item) if highlights
                     else short_files(folder, data))
            require_package(folder, item['id'], files)
            paths.update(path.resolve() for path in files.values())
        return paths
    finally:
        sys.path.remove(scripts)


@verification_batch()
def protected_paths(packages: list[Path], *, source_overrides=None) -> set[Path]:
    """Read each retained version anew. An incomplete map or receipt aborts accounting."""
    keep = set()
    for folder in set(packages):
        _plain(folder)
        timeline = folder / 'timeline.json'
        _plain(timeline)
        data = json.loads(timeline.read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict) or not isinstance(data.get('source'), dict) or not data['source'].get('path'):
            raise ValueError(f'Incomplete timeline: {timeline}')
        keep.add(timeline)
        keep.update((folder / value).resolve() for value in _references(data))
        recipe = folder / 'edit.json'
        if recipe.is_file():
            _plain(recipe)
            keep.add(recipe)
            keep.update((folder / value).resolve() for value in _references(
                json.loads(recipe.read_text(encoding='utf-8-sig'))))
        keep.update(shared_asset(folder, data, ref) for ref in data.get('series_media', {}))
        receipts = [path for path in folder.iterdir() if path.name.endswith('.verified.json')]
        if 'package_schema' in data and data['package_schema'] != 2:
            raise ValueError(f'Unexpected package schema: {timeline}')
        if receipts or 'package_schema' in data:
            try:
                keep.update(_verified_paths(folder, data, receipts, (source_overrides or {}).get(folder)))
            except (KeyError, TypeError, AttributeError) as error:
                raise ValueError(f'Invalid package metadata: {timeline}') from error
    return keep


def full_cleanup_files(run, generated, *, retained, originals):
    """Calculate sizes only. The caller supplies recorded files, inputs and all surviving versions."""
    root = _root(run)
    if not originals:
        raise ValueError('List original user inputs before calculating cleanup')
    keep = protected_paths(retained) | set(retained) | {path.resolve() for path in originals}
    sizes = {}
    for path in set(generated):
        if not path.is_relative_to(root) or path in keep or keep.intersection(path.parents):
            continue
        try:
            info = _plain(path)
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            sizes[path] = info.st_size
    return sizes
