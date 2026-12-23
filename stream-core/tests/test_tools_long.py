from test_agent_context import ContextCase,CORE
import sys,subprocess


SETUP="""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch,Mock
core,root=map(Path,sys.argv[1:])
sys.path[:0]=[str(core.parent/d/'scripts') for d in ('stream-highlights-v2','stream-highlights-with-thumbnails-v2')]
import stream_edit as edit
import thumbnails as cover
"""

class Episodes(ContextCase):
    def execute(self,code):
        subprocess.run([sys.executable,'-B','-c',SETUP+code,CORE,self.root],check=True,capture_output=False)

    def test_stable_episodes(self):
        self.execute("""
from threading import Event
gate=Event()
def ensure(folder,timeline,source,audio,episode):
    if episode['id']=='b':raise ValueError('bad')
    if episode['id']=='a':assert gate.wait(4)
    if episode['id']=='c':gate.set()
m={'episodes':[{'id':k} for k in 'abc']}
argv=['edit','queue',str(root),str(root),'--jobs','3']
with patch.object(sys,'argv',argv),patch.object(edit,'package_files',return_value=(m,None,None)),patch.object(edit,'worker_ready',return_value=True),patch.object(edit,'check_episode_assets'),patch.object(edit,'ensure_project',ensure),patch.object(edit,'enqueue',return_value='job') as enqueue:
    try: edit.main()
    except ValueError as exc: assert 'blocked b' in str(exc)
    assert enqueue.call_count==1 and [r['id'] for r in enqueue.call_args.args[-1]]==['a','c']
""")

    def test_cover_files(self):
        self.execute("""
paths=[]
def canvas(op,path,target):
    if op=='duration-check':paths.append(path)
    target.write_bytes(b'fake')
args=SimpleNamespace(run=root,bundle=[root],source=None,jobs=2)
covers={k:dict(image=root/k,target=root/k) for k in 'ac'}
from PIL import Image
for row in covers.values():
    Image.new('RGB',(1280,720)).save(row['image'],format='JPEG')
rows=[(n,k,'row') for n,k in enumerate('ac')]
with patch.object(cover,'delivery',return_value=(rows,{})),patch.object(cover,'checked_covers',return_value=covers),patch.object(cover,'publish_cover'),patch.object(cover,'recheck_cover'),patch.object(cover,'canvas',canvas):
    cover.finish(args)
assert len(paths)==len(set(paths))==3,paths
""")

    def test_export_budget(self):
        self.execute("""
from stream_core.batch import map_jobs
from threading import current_thread
seen={}
def part(k):
    seen[k]=[current_thread().ident]
    def job():
        seen[k].append(current_thread().ident)
    edit.render_and_project(job,job,jobs=2)
map_jobs(['a','b'],part,jobs=2)
assert all(len(set(ids))==1 and len(ids)==3 for ids in seen.values())
""")

    def test_occupied_draft_directory(self):
        self.execute("""
with patch.object(edit,'draft_inputs',side_effect=AssertionError('started an invalid attempt')):
    try: edit.review_draft(SimpleNamespace(folder=root),None)
    except ValueError as exc: assert 'folder' in str(exc)
    else: raise AssertionError('occupied destination accepted')
""")
