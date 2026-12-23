import json,os,sys,subprocess
from test_agent_context import ContextCase,CORE

class TextCLI(ContextCase):
    def test_default_windows_pipe(self):
        env=dict(os.environ,PYTHONIOENCODING="cp1251")
        env.pop("PYTHONUTF8",None)
        def run(*cmd):
            return subprocess.run([sys.executable,"-B",CORE/"analysis.py",cmd[0],"--run",self.folder,*cmd[1:]],env=env,capture_output=True)
        for t in (0,1):
            a=self.store("слова.json",dict(source=str(self.src),audio_track=t,offset=0,duration=60,ranges=[{"in":0,"out":60}],segments=[dict(start=1,end=2,text="время")]))
            r=run("speakers","--asr",a)
            if t:
                self.assertNotEqual(r.returncode,0)
                self.assertNotIn("UnboundLocalError",r.stderr.decode())
                continue
            self.assertEqual(r.returncode,0,r.stderr)
            self.assertEqual(json.loads((self.folder/"speaker-summary.json").read_bytes())["word_count"],1)
            text=run("context","--asr",a,"--span","0","3").stdout.decode()
            self.assertEqual(text.count("время"),1)
            self.assertNotIn("�",text)
            self.assertEqual(json.loads(run("context","--only","inputs","--fields","fps").stdout)["inputs"]["fps"],"60")
            self.assertEqual(run("review-audio","--asr",a,"--gaps",self.store("gaps.json",[])).returncode,0)
