from pathlib import Path
import json
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

K = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(K))
S = K.parent/'stream-shorts-v2/scripts'
CONFIG=S/'asr-local.json'
CFG=json.loads(CONFIG.read_text(encoding="utf-8-sig"))


class MediaFixture(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)

    def media(self, fps=30, color=None, variable=False):
        source=self.root / f'video{fps}.mp4'
        src=(f'color=c={color}' if color else 'testsrc2')+f'=s=160x90:r={fps}:d=8'
        if color:
            src=src.replace('=s=',':s=')
        filters=['-vf',"select='not(eq(n,40))'"] if variable else []
        subprocess.run([CFG['ffmpeg'],'-v','error','-y','-f','lavfi','-i',src,
            '-f','lavfi','-i','anullsrc=r=48000:cl=stereo:d=8',*filters,'-fps_mode','passthrough',
            '-c:v','libx264','-c:a','aac','-movflags','+faststart',source],check=True)
        return source
