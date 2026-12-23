from threading import Barrier, Lock, Event
from test_agent_context import ContextCase
from stream_core import batch


class Jobs(ContextCase):
    def test_nested_budget(self):
        lock, bar = Lock(), Barrier(3,timeout=3)
        count = peak = 0

        def inner(k):
            nonlocal count, peak
            with lock:
                count += 1
                peak = max(peak, count)
            if k == 1:
                bar.wait()
            with lock:
                count -= 1
            return k

        def outer(i):
            return batch.map_jobs([1,2],inner,jobs=3)
        self.assertEqual(batch.map_jobs(range(3),outer,jobs=3),[[1,2]]*3)
        self.assertEqual(peak,3)
        with self.assertRaises(ValueError):
            batch.run_items(['x'],inner,jobs=0)

    def test_progress_order(self):
        done, signal = [], Event()

        def run(k):
            if k == 'a':
                self.assertTrue(signal.wait(3))
            if k == 'c':
                raise ValueError('bad')
            return k

        def finish(k,state,value,reason):
            done.append(k)
            if k == 'b':
                signal.set()
        states=batch.run_items(['a','b','c'],run,jobs=2,on_done=finish,errors={})
        self.assertEqual(done[0],'b')
        self.assertEqual(list(states),['a','b','c'])
        self.assertEqual(states['c'],'blocked')
        with self.assertRaises(AssertionError):
            batch.run_items(['x','y'],lambda k: self.fail(k),jobs=2)

    def test_corrupt_media_is_local(self):
        import wave,zlib
        from xml.etree.ElementTree import ParseError
        for exc in (EOFError,ParseError,wave.Error,zlib.error):
            def check(key):
                if key=='b':
                    raise exc('damaged asset')
            errors={}
            result=batch.run_items(['a','b','c'],check,errors=errors,jobs=1)
            self.assertEqual(result['c'],'ready')
            self.assertEqual(set(errors),{'b'})

    def test_verbose_progress(self):
        from contextlib import redirect_stderr
        import io,json
        output=io.StringIO()
        with redirect_stderr(output):
            batch.run_items(['one'],lambda key:{'summary':'line','paths':['path']},
                            on_done=batch.progress(1,verbose=True))
        self.assertEqual(json.loads(output.getvalue())['result']['paths'],['path'])

    def test_errors_in_requested_order(self):
        errors={}
        ready=Event()
        def fail(k):
            if k=='z':
                self.assertTrue(ready.wait(3))
            raise ValueError(k)
        def done(k,*rest):
            if k=='a':
                ready.set()
        batch.run_items(['z','a'],fail,errors=errors,on_done=done,jobs=2)
        self.assertEqual(list(errors),['z','a'])
