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


from copy import deepcopy


class Acceptance(unittest.TestCase):
    def test_acceptance_requires_evidence(self):
        from acceptance import accepted

        successful=dict(second_shout=True,frames_equal=True,full_mix=True,
                        package_guard=True,word_patch=True,source_links=True)
        self.assertTrue(accepted(successful))
        self.assertFalse(accepted({**successful, "full_mix": False}))
        for key in successful:
            with self.subTest(key=key):
                omitted = successful.copy()
                del omitted[key]
                self.assertFalse(accepted(omitted))
                for bad in (False, None, "skipped", 1):
                    self.assertFalse(accepted({**successful, key: bad}))

    def test_short_links_follow_the_selected_run_and_audio(self):
        import gzip
        from xml.etree import ElementTree as ET
        from probes import short_links
        from stream_core.assets import store_asset

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = root / 'sample.mp4'
            source.write_bytes(b'original')
            folder = root / 'sample' / 'v001'
            (folder / 'media').mkdir(parents=True)
            group = dict(video='media/g.mp4', audio='media/g.wav')
            groups = [folder / value for value in group.values()]
            for path in groups:
                path.write_bytes(b'group')
            manifest = dict(id='sample', source=dict(path=str(source), audio_track=0), groups=[group])
            run = dict(analysis_source=str(source), analysis_track=0)

            def check(*links):
                doc = ET.Element('PremiereData')
                for path, kinds in links:
                    media = ET.SubElement(doc, 'Media')
                    ET.SubElement(media, 'FilePath').text = str(path)
                    for kind in kinds:
                        ET.SubElement(media, kind + 'Stream')
                (folder / 'sample.prproj').write_bytes(gzip.compress(ET.tostring(doc)))
                return short_links(folder, manifest, run)

            legacy = [(groups[0], ['Video']), (groups[1], ['Audio'])]
            self.assertTrue(check(*legacy))
            self.assertFalse(check(legacy[0]))
            ref = manifest['project_source'] = dict(video=str(source), audio=None, track=0)
            embedded = (source, ['Video', 'Audio'])
            silent = (source, ['Video'])
            self.assertTrue(check(embedded))
            self.assertFalse(check(silent))
            self.assertFalse(check(embedded, embedded))
            self.assertFalse(check(embedded, *legacy))
            self.assertFalse(check(*legacy))
            run['analysis_source'] = str(groups[0])
            self.assertFalse(check(embedded))
            run['analysis_source'] = str(source)
            wav = store_asset(root, 'audio', groups[1])
            ref['audio'] = '../../' + wav.relative_to(root).as_posix()
            manifest['series_media'] = {ref['audio']: wav.stem}
            mix = (wav, ['Audio'])
            self.assertTrue(check(silent, mix))
            self.assertFalse(check(silent))
            self.assertFalse(check(embedded, mix))
            self.assertFalse(check(silent, mix, mix))

    def test_fresh_outputs(self):
        with TemporaryDirectory() as tmp:
            out=Path(tmp)/'new'
            cmd=[sys.executable,'-B',K/'tests/acceptance.py','--out',out]
            rc=subprocess.run(cmd,capture_output=True)
            self.assertEqual(rc.returncode,2,rc.stderr)
            data=json.loads((out/'summary.json').read_text(encoding='utf-8'))
            self.assertEqual(data['real_source'],'skipped')
            self.assertIs(data['passed'],False)
            self.assertIsNone(data['full_mix'])
            self.assertEqual(data['premiere'],'skipped')
            self.assertNotEqual(data['shorts_root'],data['highlights_root'])
            self.assertNotEqual(subprocess.run(cmd,capture_output=True).returncode,0)
