from test_agent_context import ContextCase
from unittest.mock import patch
from stream_core import batch_cache as cache, assets, frames, sheets
from stream_core.batch import map_jobs
from stream_core import write_json


class Cache(ContextCase):
    def test_one_read_per_revision(self):
        path=self.store('word.json',{'n':1})
        with patch.object(cache,'read_json',wraps=cache.read_json) as read:
            with cache.batch_scope('a'):
                values=map_jobs([path,path],cache.cached_json,jobs=2)
                self.assertEqual(values,[{'n':1}]*2)
                self.assertEqual(read.call_count,1)
                write_json(path,{'n':2})
                self.assertEqual(cache.cached_json(path)['n'],2)
                self.assertEqual(read.call_count,2)
            with cache.batch_scope('b'):
                cache.cached_json(path)
                self.assertEqual(read.call_count,3)

    def test_frame_order_and_precision(self):
        manifest={'items':[dict(id=str(n),t=n,span=[n,n+1],mode='exact',required=True) for n in (30,2,68)]}
        def recover(c,p,s,q,m):
            return frames.FrameResult(q.id,q.t,None,None,'missing')
        with patch.object(frames.subprocess,'check_output',return_value=b'{"streams":[{"index":0,"codec_type":"video","width":16,"height":16,"duration":"70"}]}'), \
             patch.object(frames,'_read',return_value=[]), patch.object(frames,'_recover',recover):
            def run(j):
                return sheets.check_frames({'ffprobe':'mock'},self.src,0,manifest,self.root/str(j),jobs=j)
            serial,parallel=run(1),run(3)
            self.assertEqual(serial,parallel)
            self.assertEqual([x['id'] for x in parallel],['30','2','68'])
            self.assertEqual(serial[0]['status'],'incomplete')

    def test_one_mix(self):
        calls=[]
        def prepare(p):
            calls.append(p)
            p.write_bytes(b'fake mix')
        def extract(n):
            tmp=self.root/str(n)
            tmp.mkdir()
            return assets.source_wave(self.root,tmp,['a',1],prepare)
        with cache.batch_scope('mix'):
            results=map_jobs([1,2],extract,jobs=2)
        self.assertEqual(len(set(results)),1)
        self.assertEqual(len(calls),1)

    def test_word_index_in_one_batch(self):
        from stream_core import agent_context as ctx
        a=self.store('same.json',dict(run_id='current',source=str(self.src),audio_track=0,
                     ranges=[{'in':0,'out':10}],segments=[dict(start=0,end=1,text='a'),dict(start=5,end=6,text='b')]))
        with cache.batch_scope('current'),patch.object(ctx,'index_words',wraps=ctx.index_words) as index:
            texts=[ctx.extract(self.folder,[span],['speech'],dict(asr=[a]))['speech'][0]['text']
                   for span in [(0,2),(4,7)]]
            self.assertEqual(texts,['a','b'])
            self.assertEqual(index.call_count,1)
