from test_agent_context import ContextCase,CORE
from subprocess import run
from decimal import Decimal
import sys,json

class View(ContextCase):
    def show(self,*args,ok=True):
        p=run([sys.executable,'-B',CORE/'analysis.py','json','view',*args],
              capture_output=True,text=True,encoding='utf-8')
        self.assertEqual(p.returncode==0,ok,p.stderr)
        return json.loads(p.stdout) if ok else p.stderr

    def test_standalone(self):
        value={'x.y/z':[dict(id='один',keep=[]),dict(id='выпуск-2',keep=[{'in':5,'out':7}],junk=0)]}
        source=self.store('данные.json',value)
        before=source.read_bytes()
        doc=self.show(source,'--path','/x.y~1z','--id','выпуск-2','--fields','id','keep')
        self.assertEqual(doc['items'],[{'id':'выпуск-2','keep':[{'in':5,'out':7}]}])
        self.assertEqual(self.show(source,'--path','/x.y~1z','--range','0','1')['total'],1)
        self.assertTrue(self.show(source,'--structure')['items'])
        self.assertTrue(self.show(source,'--fields','missing',ok=False))
        self.assertTrue(self.show(source,'--out',source,ok=False))
        self.assertEqual(before,source.read_bytes())

    def test_page(self):
        path=self.store('many.json',list(range(3000)))
        page=self.show(path)
        self.assertEqual((page['total'],page['shown'],page['next_offset']),(3000,50,50))
        self.assertEqual(page['items']+self.show(path,'--offset','50')['items'],list(range(100)))
        out=self.root/'all.json'
        self.show(path,'--out',out)
        self.assertEqual(len(json.loads(out.read_text())['items']),3000)
        long=self.show(self.store('long.json',{'text':'я'*20000}))
        self.assertTrue(long['truncated'])
        self.assertLessEqual(len(json.dumps(long,ensure_ascii=False)),8000)


class Diff(ContextCase):
    def test_sequence(self):
        from stream_core.json_diff import diff_rows
        old=[{'in':i*15,'out':i*15+10} for i in range(16)]
        new=[{'in':0,'out':2},{'in':4,'out':6},{'in':8,'out':10}]+old[1:]
        diff=diff_rows(old,new)
        self.assertEqual(len(diff),1)
        self.assertEqual((diff[0]['old'],diff[0]['new']),(old[:1],new[:3]))

    def test_scope(self):
        from stream_core.json_diff import diff_rows
        a=dict(id='a',webcams=[dict(id='reaction',start=1)])
        b=dict(id='b',webcams=[dict(id='reaction',start=5)])
        self.assertEqual({d['kind'] for d in diff_rows([a,b],[b,a])},{'move'})
        self.assertEqual([d['kind'] for d in diff_rows([a,b],[dict(id='c'),a,b])],['add'])
        self.assertIn('ambiguous',[d['kind'] for d in diff_rows([a,a],[a,b])])
        with self.assertRaises(ValueError):diff_rows([a,a],[a,b],mode='id')
        self.assertEqual(diff_rows([a,b],[dict(a,other=True),b],fields=['webcams']),[])

    def test_exact_numbers(self):
        from stream_core.json_diff import diff_rows
        self.assertTrue(diff_rows(15.833333,15.833334))
        self.assertFalse(diff_rows(15.833333,15.833334,tolerance=Decimal('0.000001')))
        self.assertTrue(diff_rows(True,1))
        self.assertTrue(diff_rows({},dict(x=None)))
        self.assertFalse(diff_rows([dict(x=1)],[dict(x=1.01)],tolerance=Decimal('.01')))
        self.assertEqual(diff_rows(dict(a=1,b=2),dict(b=2,a=1)),[])
        self.assertTrue(diff_rows(10**45,10**45+1))
        a=self.store('old.json',dict(x=1))
        b=self.store('new.json',dict(x=2))
        r=run([sys.executable,'-B',CORE/'analysis.py','json','diff',a,b],capture_output=True,encoding='utf-8')
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(json.loads(r.stdout)['items'][0]['path'],'/x')

    def test_block_move_is_not_add_and_remove(self):
        from stream_core.json_diff import diff_rows
        changes=diff_rows(['a','b','c','d'],['c','d','a','b'])
        self.assertEqual([x['kind'] for x in changes],['move','move'])
        mixed=diff_rows([1,2,3],[3,4,1,2])
        self.assertEqual(sorted(c['kind'] for c in mixed),['add','move'])
        self.assertEqual(next(c for c in mixed if c['kind']=='add')['new'],[4])

    def test_move_with_delete(self):
        from stream_core.json_diff import diff_rows
        changes=diff_rows([1,2,3,4],[4,1,2])
        self.assertEqual(sorted(c['kind'] for c in changes),['move','remove'])
        self.assertEqual(next(c for c in changes if c['kind']=='remove')['old'],[3])
