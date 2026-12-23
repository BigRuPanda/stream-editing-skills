import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import rendering


class RevisionTests(unittest.TestCase):
    def test_revision_keys_include_render_clock_and_project(self):
        manifest = {'source': {'audio_track': 0}, 'groups': [], 'audio': [], 'censors': [],
                    'frames': 60, 'fps': 60, 'project_source': {'video': 'old.mp4'}}

        def revision(**changes):
            return rendering.revision_inputs(Path('source.mp4'), {**manifest, **changes}, {}, None,
                                             'cpu', source_stamp='fixture')

        baseline = revision()
        for changed in (revision(project_source={'video': 'new.mp4'}), revision(fps=30),
                        revision(direct_clock={'pts_digest': 'other'})):
            self.assertNotEqual(changed['picture'], baseline['picture'])
            self.assertNotEqual(changed['sound'], baseline['sound'])

    def test_publication_visual_and_sound_inputs_are_independent(self):
        with TemporaryDirectory() as temp:
            source = Path(temp) / 'source.mp4'
            source.write_bytes(b'source')
            music = Path(temp) / 'music.wav'
            music.write_bytes(b'one')
            manifest = {'source': {'audio_track': 0}, 'groups': [], 'audio': [], 'censors': [],
                        'caption_graphics': [], 'cuts': [], 'captions': [], 'frames': 60, 'fps': 60}
            recipe = {'id': 'test', 'title': 'First', 'description': 'Description', 'cuts': []}
            baseline = rendering.revision_inputs(source, manifest, recipe, None, 'auto')
            other = {**recipe, 'title': 'Other', 'description': 'Other text', 'hashtags': ['new']}
            self.assertEqual(rendering.revision_inputs(source, manifest, other, None, 'auto'), baseline)
            with_music = rendering.revision_inputs(source, manifest, recipe, (music, 0, None, False), 'auto')
            self.assertEqual(with_music['picture'], baseline['picture'])
            self.assertNotEqual(with_music['sound'], baseline['sound'])
            music.write_bytes(b'two')
            self.assertNotEqual(rendering.revision_inputs(source, manifest, recipe, (music, 0, None, False), 'auto')['sound'],
                                with_music['sound'])
            changed = rendering.revision_inputs(source, {**manifest, 'hooks': [{'text': 'new'}]}, recipe, None, 'auto')
            self.assertNotEqual(changed['picture'], baseline['picture'])
            self.assertEqual(changed['sound'], baseline['sound'])

    def test_revision_rejects_a_modified_movie(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            movie = folder / 'test.mp4'
            movie.write_bytes(b'first')
            inputs = {'picture': 'a', 'sound': 'b', 'groups': 'c'}
            self.assertEqual(rendering.previous_revision(folder, 'test'), {})
            rendering.record_revision(movie, inputs)
            self.assertEqual(rendering.previous_revision(folder, 'test'), inputs)
            movie.write_bytes(b'other')
            self.assertEqual(rendering.previous_revision(folder, 'test'), {})

    def test_revision_invalidates_in_place_source_changes_with_restored_mtime(self):
        with TemporaryDirectory() as temp:
            source = Path(temp) / 'source.mp4'
            source.write_bytes(b'old')
            manifest = {'source': {'audio_track': 0}, 'groups': [], 'audio': [], 'censors': [], 'frames': 60}
            first = rendering.revision_inputs(source, manifest, {}, None, 'auto')
            stat = source.stat()
            source.write_bytes(b'new')
            os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            self.assertNotEqual(rendering.revision_inputs(source, manifest, {}, None, 'auto'), first)
