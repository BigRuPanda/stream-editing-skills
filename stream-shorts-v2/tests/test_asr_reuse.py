import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import wave


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'


class AsrReuseTests(unittest.TestCase):
    def test_batch_uses_one_cpu_model_for_retained_audio_and_mute_checks(self):
        config = json.loads((SCRIPTS / 'asr-local.json').read_text(encoding='utf-8'))
        with TemporaryDirectory(dir=SCRIPTS.parent) as temp:
            root = Path(temp)
            source = root / 'source.wav'
            with wave.open(str(source), 'wb') as audio:
                audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                audio.writeframes(b'\x00\x40' * 32000)
            loads = root / 'loads.txt'
            (root / 'onnxruntime.py').write_text(
                'class SessionOptions: pass\n'
                'class InferenceSession: pass\n'
                'def get_available_providers(): return ["CPUExecutionProvider"]\n', encoding='utf-8')
            (root / 'onnx_asr.py').write_text(
                'from pathlib import Path\n'
                'from types import SimpleNamespace\n'
                'class Recognizer:\n'
                '    def with_timestamps(self): return self\n'
                '    def recognize(self, pcm, *, sample_rate):\n'
                '        if pcm[3520]: return SimpleNamespace(tokens=["shit"], timestamps=[0.2])\n'
                '        return SimpleNamespace(tokens=[], timestamps=[])\n'
                'def load_model(name, *, path, providers, sess_options):\n'
                '    assert name == "gigaam-v4-rnnt" and providers == ["CPUExecutionProvider"]\n'
                '    with path.joinpath("loads.txt").open("a") as log: log.write("load\\n")\n'
                '    return Recognizer()\n', encoding='utf-8')
            config.update(python=sys.executable, python_paths=[str(root), *config['python_paths']], dll_paths=[],
                          models={'gigaam': str(root)})
            config_path = root / 'config.json'
            config_path.write_text(json.dumps(config), encoding='utf-8')
            result_path = root / 'results.json'
            program = '''
import json
from pathlib import Path
import sys
from runtime import Runtime

config, source, result_path = map(Path, sys.argv[1:])
runtime = Runtime(config)
results = []
for batch, starts in enumerate(((0, 6), (0,))):
    with runtime.asr_batch():
        for i, start in enumerate(starts):
            clip = f'short-{batch}-{i}'
            scratch = source.parent / clip
            scratch.mkdir()
            _, censors = runtime.censor(source, 0, 120, [{'in': start, 'out': start + 60, 'at': 0}],
                                        60, {'id': clip}, scratch, 'auto')
            transcript = json.loads((scratch / 'gigaam.json').read_text(encoding='utf-8'))
            results.append([transcript['device'], transcript['model'], transcript['ranges'], censors[0]['decision']])
result_path.write_text(json.dumps(results), encoding='utf-8')
'''
            process = subprocess.run([sys.executable, '-X', 'utf8', '-B', '-c', program,
                                      str(config_path), str(source), str(result_path)], cwd=SCRIPTS,
                                     capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(process.returncode, 0, process.stderr)
            first = ['cpu', 'gigaam-v4-rnnt', [{'in': 0.0, 'out': 1.0}], 'standard']
            second = ['cpu', 'gigaam-v4-rnnt', [{'in': 0.1, 'out': 1.1}], 'standard']
            self.assertEqual(json.loads(result_path.read_text(encoding='utf-8')), [first, second, first])
            self.assertEqual(loads.read_text(encoding='utf-8').splitlines(), ['load', 'load'])


if __name__ == '__main__':
    unittest.main()
