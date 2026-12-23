"""Read-only projections over arbitrary JSON files, independent of a stream run."""
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import re


def _invalid(token):
    raise ValueError(f'Invalid JSON number: {token}')


def load(path):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'),parse_float=Decimal,parse_constant=_invalid)
    except ValueError as exc:
        raise ValueError(f'{path}: {exc}') from exc


def encode(value):
    # Decimal is deliberately written as a JSON number, without a float round-trip.
    if isinstance(value,Decimal):
        if not value.is_finite():
            raise ValueError('Non-finite number')
        return str(value)
    if isinstance(value,dict):
        return '{'+','.join(encode(k)+':'+encode(v) for k,v in value.items())+'}'
    if isinstance(value,(list,tuple)):
        return '['+','.join(map(encode,value))+']'
    return json.dumps(value,ensure_ascii=False,allow_nan=False)


def pointer(value,path):
    if not path:
        return value
    if not path.startswith('/') or re.search('~(?![01])',path):
        raise ValueError('Use JSON Pointer, e.g. /episodes/0/keep')
    for key in path[1:].split('/'):
        key=key.replace('~1','/').replace('~0','~')
        if isinstance(value,dict) and key in value:
            value=value[key]
        elif isinstance(value,list) and re.fullmatch('0|[1-9][0-9]*',key) and int(key)<len(value):
            value=value[int(key)]
        else:
            raise ValueError(f'No JSON value at {path}')
    return value


def kind(value):
    if value is None: return 'null'
    if isinstance(value,bool): return 'boolean'
    if isinstance(value,(int,float,Decimal)): return 'number'
    if isinstance(value,dict): return 'object'
    return 'array' if isinstance(value,list) else 'string'


def shape(value):
    result=dict(type=kind(value))
    if isinstance(value,(str,dict,list)):
        result['length']=len(value)
    if isinstance(value,list):
        result['types']=dict(Counter(map(kind,value)))
        result['fields']=sorted({k for row in value if isinstance(row,dict) for k in row})
    return result


def fields_of(value,fields):
    if not fields:
        return value
    if not isinstance(value,dict):
        raise ValueError('--fields requires objects')
    missing=[f for f in fields if f not in value]
    if missing:
        raise ValueError(f'Missing fields: {missing}')
    return {f:value[f] for f in fields}


def project(value, *, fields=None, ids=None, key='id', start=0, stop=None, mode='view'):
    if start<0 or (stop is not None and stop<start):
        raise ValueError('Expected --range 0 <= START <= STOP')
    rows=value if isinstance(value,list) else [value]
    if ids:
        counts=Counter(str(row[key]) for row in rows if isinstance(row,dict) and key in row)
        invalid={i:counts[i] for i in ids if counts[i]!=1}
        if invalid:
            raise ValueError(f'Missing or ambiguous --id (match counts): {invalid}')
        rows=[row for row in rows if isinstance(row,dict) and key in row and str(row[key]) in ids]
    rows=rows[start:stop]
    if mode=='structure':
        if isinstance(value,list):
            return [shape([fields_of(r,fields) for r in rows])]
        if isinstance(value,dict):
            return [dict(name=k,**shape(v)) for k,v in fields_of(value,fields).items()]
    selected=[fields_of(r,fields) for r in rows]
    if mode=='summary':
        result=dict(count=len(selected),types=dict(Counter(map(kind,selected))))
        for k in ('version','duration','duration_seconds'):
            values=[row[k] for row in selected if isinstance(row,dict) and k in row]
            if values:
                result[k]=values
        return [result]
    return selected


def page(rows, *, offset=0, limit=50, full=False):
    if offset<0 or limit<1:
        raise ValueError('Use --offset >= 0 and --limit >= 1')
    shown=[]
    shortened=False
    size=0
    if full:
        offset=0
        shown=rows
    else:
        for index,row in enumerate(rows[offset:offset+limit],offset):
            length=len(encode(row))
            if size+length>6800:
                if not shown:
                    shown.append(dict(index=index,type=kind(row),characters=length,abbreviated=True))
                    shortened=True
                break
            shown.append(row)
            size+=length+1
    end=offset+len(shown)
    result=dict(summary={'count':len(rows)},items=shown,total=len(rows),offset=offset,
                shown=len(shown),truncated=shortened or end<len(rows) or offset>0,
                next_offset=end if end<len(rows) else None)
    if result['truncated']:
        result['more']='--offset <next_offset> or --full or --out NEW_FILE'
    return result


def _options(p):
    p.add_argument('--path',default='',help='JSON Pointer, e.g. /episodes/0')
    p.add_argument('--fields',nargs='+',help='Top-level fields in selected objects')
    p.add_argument('--key',default='id',help='Identity field within each array (default id)')
    p.add_argument('--limit',type=int,default=50,help='Maximum rows per page (default 50)')
    p.add_argument('--offset',type=int,default=0,help='Zero-based page offset')
    p.add_argument('--full',action='store_true',help='Print the entire selection')
    p.add_argument('--out',type=Path,help='Save entire selection to a new file')


def configure(commands):
    group=commands.add_parser('json',help='View or compare JSON files without --run')
    sub=group.add_subparsers(dest='operation',required=True)
    view=sub.add_parser('view',help='Inspect structure, fields and individual items')
    view.add_argument('file',type=Path)
    view.add_argument('--id',action='append',help='Object ID to include, repeatable')
    view.add_argument('--range',type=int,nargs=2,default=(0,None),metavar=('START','STOP'),help='Zero-based half-open range')
    mode=view.add_mutually_exclusive_group()
    mode.add_argument('--summary',action='store_true',help='Counts, explicit versions and durations')
    mode.add_argument('--structure',action='store_true',help='Show fields, types and sizes')
    _options(view)
    diff=sub.add_parser('diff',help='Changes between two files within the same JSON Pointer')
    diff.add_argument('old',type=Path)
    diff.add_argument('new',type=Path)
    diff.add_argument('--mode',choices=('auto','id','sequence','index'),default='auto',help='Array matching strategy (default auto)')
    diff.add_argument('--tolerance',default='0',help='Absolute numeric tolerance (default 0, exact)')
    _options(diff)


def command(args):
    if args.operation=='view':
        mode='structure' if args.structure else 'summary' if args.summary else 'view'
        value=pointer(load(args.file),args.path)
        rows=project(value,fields=args.fields,ids=args.id,key=args.key,
                     start=args.range[0],stop=args.range[1],mode=mode)
    else:
        from .json_diff import diff_rows
        from decimal import InvalidOperation
        try:
            tol=Decimal(args.tolerance)
        except InvalidOperation as exc:
            raise ValueError('Invalid --tolerance') from exc
        rows=diff_rows(pointer(load(args.old),args.path),pointer(load(args.new),args.path),
                       mode=args.mode,key=args.key,tolerance=tol,fields=args.fields)
    result=page(rows,offset=args.offset,limit=args.limit,full=args.full or bool(args.out))
    if args.operation=='diff':
        result['summary']['changes']=dict(Counter(row['kind'] for row in rows))
        groups=Counter(row['path'].split('/')[1] if row['path'] else '/' for row in rows)
        result['summary']['sections']=dict(groups.most_common(10))
        if len(groups)>10 or (not args.full and not args.out and len(encode(result))>8000):
            result['summary']['section_count']=len(groups)
            result['summary'].pop('sections')
    text=encode(result)
    if args.out:
        with args.out.open('x',encoding='utf8') as f:
            f.write(text+'\n')
        return encode(dict(path=str(args.out),count=len(rows)))
    return text
