"""Document-local JSON comparison. Never approves an edit."""
from collections import Counter
from decimal import Decimal
from difflib import SequenceMatcher
from .json_inspect import kind


def _token(x):
    if isinstance(x,dict):
        return ('object',tuple(sorted((k,_token(v)) for k,v in x.items())))
    if isinstance(x,list):
        return ('array',tuple(map(_token,x)))
    return (kind(x),Decimal(str(x)) if kind(x)=='number' else x)


def _child(path,name):
    return path+'/'+str(name).replace('~','~0').replace('/','~1')


def _ids(rows,key):
    if all(isinstance(row,dict) and isinstance(row.get(key),(int,str))
           and not isinstance(row[key],bool) and row[key]!='' for row in rows):
        return [row[key] for row in rows]
    return None


def diff_rows(old,new,*,mode='auto',key='id',tolerance=Decimal('0'),fields=None):
    if mode not in ('auto','id','sequence','index'):
        raise ValueError('Choose --mode auto, id, sequence or index')
    if not tolerance.is_finite() or tolerance<0:
        raise ValueError('Use a finite nonnegative --tolerance')
    output=[]

    def change(path,action,**kw):
        output.append(dict(path=path,kind=action,**kw))

    def visit(a,b,path):
        if kind(a)!=kind(b):
            change(path,'replace',old=a,new=b)
        elif isinstance(a,dict):
            for name in sorted(a.keys()|b.keys()):
                child=_child(path,name)
                if name not in a:
                    change(child,'add',new=b[name])
                elif name not in b:
                    change(child,'remove',old=a[name])
                else:
                    visit(a[name],b[name],child)
        elif isinstance(a,list):
            sequence(a,b,path)
        elif kind(a)=='number':
            x,y=Decimal(str(a)),Decimal(str(b))
            if x!=y and (not tolerance or abs(x-y)>tolerance):
                change(path,'replace',old=a,new=b)
        elif a!=b:
            change(path,'replace',old=a,new=b)

    def sequence(a,b,path):
        if _token(a)==_token(b) and mode!='id':
            return
        left,right=_ids(a,key),_ids(b,key)
        if mode in ('auto','id'):
            available=left is not None and right is not None
            duplicate=any(v is not None and len(set(v))!=len(v) for v in (left,right))
            if mode=='id' and (not available or duplicate):
                raise ValueError(f'Expected unique {key} in both arrays at {path or "/"}')
            if duplicate:
                change(path,'ambiguous',key=key)
            if available and not duplicate:
                prev={v:i for i,v in enumerate(left)}
                now={v:i for i,v in enumerate(right)}
                common=prev.keys() & now.keys()
                order={v:i for i,v in enumerate(x for x in left if x in common)}
                current={v:i for i,v in enumerate(x for x in right if x in common)}
                for ident,i in prev.items():
                    if ident not in now:
                        change(_child(path,i),'remove',old=a[i],old_index=i)
                for ident,j in now.items():
                    child=_child(path,j)
                    if ident not in prev:
                        change(child,'add',new=b[j],new_index=j)
                        continue
                    i=prev[ident]
                    if order[ident]!=current[ident]:
                        change(child,'move',id=ident,old_index=i,new_index=j)
                    visit(a[i],b[j],child)
                return
        if mode=='index':
            for i in range(max(len(a),len(b))):
                child=_child(path,i)
                if i>=len(a):change(child,'add',new=b[i])
                elif i>=len(b):change(child,'remove',old=a[i])
                else:visit(a[i],b[i],child)
            return
        x,y=list(map(_token,a)),list(map(_token,b))
        cx,cy=Counter(x),Counter(y)
        if any((cx[t]>1 or cy[t]>1) and cx[t]!=cy[t] for t in cx.keys()|cy.keys()):
            change(path,'ambiguous',reason='Repeated items')
        matcher=SequenceMatcher(None,x,y,autojunk=False)
        edits=[entry for entry in matcher.get_opcodes() if entry[0]!='equal']
        # Pair unique tokens globally, including a move embedded in a larger delete.
        inserted={y[n]:n for _,_,_,j,stop in edits for n in range(j,stop)
                  if cx[y[n]]==cy[y[n]]==1}
        moved={i:inserted[x[i]] for _,start,end,_,_ in edits for i in range(start,end)
               if x[i] in inserted}
        destinations=set(moved.values())
        for i,j in moved.items():
            change(path,'move',old_index=i,new_index=j)
        for tag,i,end,j,stop in edits:
            before=[n for n in range(i,end) if n not in moved]
            after=[n for n in range(j,stop) if n not in destinations]
            if len(before)==len(after):
                for left_index,right_index in zip(before,after):
                    visit(a[left_index],b[right_index],_child(path,right_index))
            else:
                action='replace' if before and after else ('add' if after else 'remove')
                change(path,action,old_index=before[0] if before else i,new_index=after[0] if after else j,
                       old=[a[n] for n in before],new=[b[n] for n in after])

    if fields:
        def project(value):
            if isinstance(value,list):
                keep_key=mode in ('auto','id') and _ids(value,key) is not None
                if not all(isinstance(x,dict) for x in value):
                    raise ValueError('--fields expects an array of objects')
                return [{k:v for k,v in row.items() if k in fields or (keep_key and k==key)}
                        for row in value]
            if isinstance(value,dict):
                return {k:v for k,v in value.items() if k in fields}
            raise ValueError('--fields expects objects')
        old,new=map(project,(old,new))
    visit(old,new,'')
    return output
