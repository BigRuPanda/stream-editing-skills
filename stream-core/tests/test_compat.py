import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

K = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(K))
S = K.parent / 'stream-shorts-v2' / 'scripts'
L = K.parent / 'stream-highlights-v2' / 'scripts'
CONFIG = S / 'asr-local.json'
CFG = json.loads(CONFIG.read_text(encoding='utf-8-sig'))


class Compatibility(unittest.TestCase):
    def test_old_paths(self):
        with TemporaryDirectory(prefix="тест пути ") as tmp:
            for scripts in (S,L):
                for app in ("transcribe", "diarize"):
                    out = subprocess.run([sys.executable, "-B", scripts / (app+".py"), "--help"],
                                         cwd=tmp, capture_output=True)
                    self.assertEqual(out.returncode, 0, out.stderr)
                probe = f"import sys; sys.path.insert(0,{str(scripts)!r}); import onnx_speech; print(onnx_speech.__file__)"
                path = subprocess.check_output([sys.executable,"-B","-c",probe],cwd=tmp,encoding="utf-8").strip()
                self.assertEqual(Path(path), K / "stream_core" / "onnx_speech.py")

    def test_config_and_patches(self):
        from stream_core.config import resolve_config
        from unittest.mock import patch
        self.assertEqual(resolve_config(CONFIG,L), CONFIG)
        self.assertEqual(resolve_config(None,L), L/"asr-local.json")
        sys.path.insert(0,str(S))
        try:
            import onnx_speech
            from stream_core.onnx_speech import GigaAMSession
            session=GigaAMSession(CONFIG,'cpu')
            with patch("onnx_speech.load_recognizer",return_value=("local",.04)) as loader:
                self.assertEqual(session.load(),session.load())
                self.assertEqual(loader.call_count,1)
        finally:
            sys.path.pop(0)
