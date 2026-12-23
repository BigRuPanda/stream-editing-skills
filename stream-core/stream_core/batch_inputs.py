"""Explicit batch inputs. File modification times never select an edit."""
from collections import defaultdict
from pathlib import Path
import re

from . import read_json
from .batch import ITEM_ERRORS


def add_selection(parser):
    parser.add_argument('--folder', type=Path, help='Directory of plans or packages')
    parser.add_argument('--id', action='append', dest='ids', help='Only this ID (repeatable)')
    parser.add_argument('--versions', choices=('ask','latest','all'), default='ask')


def file_version(path):
    match = re.search(r'(?:^|[-_.])v(\d+)$', path.stem, re.I)
    return int(match[1]) if match else None


def identify_plan(path):
    if path.suffix.lower() != '.json' or not path.is_file():
        return None
    data = read_json(path)
    if not isinstance(data, dict) or 'cuts' not in data or path.name in ('timeline.json','edit.json'):
        return None
    return data.get('id','draft'), file_version(path)


def identify_package(path):
    if not path.is_dir():
        return None
    version = re.fullmatch(r'v(\d+)', path.name, re.I)
    if not version and not (path/'timeline.json').is_file():
        return None
    data = read_json(path/'timeline.json')
    if version and data.get('id') != path.parent.name:
        raise ValueError(f'Unexpected package ID at {path}')
    return data['id'], int(version[1]) if version else None


def candidates(directory):
    if not directory.is_dir():
        raise ValueError(f'Expected a folder: {directory}')
    yield from sorted(directory.iterdir())
    yield from sorted(p for p in directory.glob('*/v[0-9]*') if p.is_dir() and re.fullmatch(r'v\d+',p.name,re.I))


def select_items(paths, *, directory, identify, ids=(), versions='ask'):
    if bool(paths) == bool(directory):
        raise ValueError('Choose explicit inputs or --folder')
    if versions not in ('ask','latest','all'):
        raise ValueError('Unknown version selector')
    groups = defaultdict(list)
    errors = {}
    invalid = defaultdict(list)
    seen = set()
    for entry in (candidates(directory) if directory else paths):
        path = Path(entry).resolve()
        if path in seen:
            continue
        seen.add(path)
        hint = None
        if directory and identify is identify_package and re.fullmatch(r'v\d+',path.name,re.I):
            hint = path.parent.name
        if path.suffix.lower()=='.json' and file_version(path) is not None:
            hint = re.sub(r'[-_.]v\d+$','',path.stem,flags=re.I)
        try:
            identity = identify(path)
            if identity is None:
                if directory and not hint:
                    continue
                raise ValueError(f'Unrecognized input: {path}')
            key, version = identity
            if not isinstance(key,str) or not key or key in ('.','..') or not re.fullmatch(r'[\w.-]+',key):
                raise ValueError('Invalid item ID')
            if version is not None and (type(version) is not int or version < 0):
                raise ValueError('Invalid version')
            groups[key].append((key,version,path))
        except ITEM_ERRORS as error:
            if hint:
                invalid[hint].append((file_version(path),f'{path}: {error}'))
            else:
                errors[str(path)] = str(error)

    result = []
    for key in dict.fromkeys(ids or [*groups,*invalid]):
        entries = groups.get(key, [])
        if key in invalid:
            broken = invalid[key]
            if (versions=='latest' and entries and all(e[1] is not None for e in entries)
                    and all(v is not None and v<max(e[1] for e in entries) for v,_ in broken)):
                pass
            elif versions=='all' and entries:
                for v,reason in broken:
                    errors[f'{key}@v{v}']=reason
            else:
                errors[key] = 'Invalid revision: ' + ', '.join(reason for _,reason in broken)
                continue
        if not entries:
            errors[key] = 'No matching input'
        elif len(entries) == 1:
            result.extend(entries)
        elif versions == 'ask' or any(e[1] is None for e in entries) or len({e[1] for e in entries}) != len(entries):
            errors[key] = 'Select explicitly: ' + ', '.join(str(e[2]) for e in entries)
        else:
            entries.sort(key=lambda e:e[1])
            result.extend(entries if versions == 'all' else entries[-1:])
    if not result and not errors:
        raise ValueError('No matching inputs')
    return result, errors


def from_args(args, paths, identify):
    return select_items(paths, directory=getattr(args,'folder',None), identify=identify,
                        ids=getattr(args,'ids',None), versions=getattr(args,'versions','ask'))


def named(rows):
    return {(key if version is None else f'{key}@v{version}'):path for key,version,path in rows}
