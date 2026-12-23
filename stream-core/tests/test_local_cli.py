from test_agent_context import ContextCase,CORE
from stream_core.batch import progress
import sys,subprocess,json,io
from contextlib import redirect_stderr

class Cli(ContextCase):
    def call(self,path,*a):
        return subprocess.run([sys.executable,'-B',path,*a],capture_output=True,encoding='utf-8')
    def test_help_and_output(self):
        for name,cmd,flag in [('stream-core/analysis.py','context','--compare-asr'),
            ('stream-core/analysis.py','json diff','--tolerance'),
            ('stream-highlights-v2/scripts/stream_edit.py','preview-zoom','--zoom'),
            ('stream-shorts-v2/scripts/shorts.py','audit','--events'),
            ('stream-highlights-with-thumbnails-v2/scripts/thumbnails.py','frame','--crop')]:
            result=self.call(CORE.parent/name,*cmd.split(),'--help')
            self.assertEqual(result.returncode,0,result.stderr)
            for token in ('--verbose',flag,'Example'):
                self.assertIn(token,result.stdout)
        data=self.call(CORE/'analysis.py','context','--run',self.folder,'--only','inputs','--fields','fps')
        self.assertEqual(json.loads(data.stdout)['inputs'],{'fps':'60'})
        opts=['json','view',self.folder/'missing.json']
        terse=self.call(CORE/'analysis.py',*opts)
        full=self.call(CORE/'analysis.py',*opts,'--verbose')
        self.assertNotEqual(terse.returncode,0)
        self.assertIn('missing.json',terse.stderr)
        self.assertIn('Traceback',full.stderr)
    def test_one_policy(self):
        def message(verbose):
            with redirect_stderr(io.StringIO()) as buf:
                progress(1,verbose=verbose)('clip-3','ready',dict(summary='ok',warning='check voice',
                    path='evidence.json',raw='frame'*100),None)
                return buf.getvalue()
        concise=message(False)
        for t in ('clip-3','check voice','evidence.json'):
            self.assertIn(t,concise)
        self.assertLess(len(concise),len(message(True)))
