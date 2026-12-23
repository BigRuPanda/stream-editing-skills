import errno
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))

from rendering import build_package, relocate, verify
from shorts import Runtime, map_audio, normalize, source_details


class DecodeReceiptTests(unittest.TestCase):
    def test_published_package_reuses_decode_but_still_checks_package_files(self):
        runtime = Runtime(None)
        with TemporaryDirectory(dir=SCRIPTS.parent.parent) as temp:
            folder = Path(temp).resolve()
            stage = folder / '.building-test'
            stage.mkdir()
            destination = folder / 'v001'
            scratch = folder / 'scratch'
            scratch.mkdir()
            source = folder / 'source.mp4'
            runtime.tools.encode('-f', 'lavfi', '-i', 'testsrc2=s=128x72:r=60:d=0.5',
                                 '-f', 'lavfi', '-i', 'sine=r=48000:d=0.5',
                                 '-c:v', 'libx264', '-c:a', 'aac', '-ac', 2, source)
            recipe = {'id': 'demo', 'title': 'Demo', 'description': 'Demo',
                      'cuts': [{'in': 0, 'out': .25, 'game': [0, 0, 72, 72], 'webcam': None}]}
            manifest = normalize(recipe, source_details(runtime, source, 0))
            manifest['audio'] = map_audio([{'in': 0, 'out': 12000, 'at': 0}], manifest['groups'])
            manifest['censors'] = []
            build_package(runtime, source, manifest, recipe, 'Demo\n', stage, scratch, 'cpu')

            error = OSError(errno.EROFS, 'Read-only file system')
            with patch('decode_receipt.tempfile.NamedTemporaryFile', side_effect=error):
                verify(runtime, stage, decode=True, scratch=scratch)
            self.assertFalse((stage / '.demo.mp4.decode.json').exists())

            with patch.object(runtime.tools, 'encode', wraps=runtime.tools.encode) as encode:
                verify(runtime, stage, decode=True, scratch=scratch)
                self.assertTrue(relocate(stage, destination, manifest['id']))
                verify(runtime, destination, decode=True, scratch=scratch)
                full_decodes = [call for call in encode.call_args_list if '-xerror' in call.args]
                self.assertEqual(len(full_decodes), 1)

                (destination / 'subtitles.srt').write_text('modified', encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'SRT subtitles differ'):
                    verify(runtime, destination, decode=True, scratch=scratch)
