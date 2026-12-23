import gzip
import hashlib
import os
import sys
from unittest.mock import patch

from media_fixture import CFG, K, S, MediaFixture
from probes import L, command
from stream_core import read_json, write_json
from stream_core.package import digest, require_package, seal, verification_batch


def changed(path):
    stamp = path.stat()
    original = path.read_bytes()
    path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    return original


class Packages(MediaFixture):
    def setUp(self):
        super().setUp()
        self.cli = [sys.executable, '-B', K / 'analysis.py', 'check-package']
        self.folder = self.root / 'clip' / 'v001'
        self.folder.mkdir(parents=True)
        self.receipt = self.folder / 'clip.verified.json'

    def test_same_size_new_srt(self):
        files = {name: self.folder / name for name in (
            'clip.mp4', 'clip.prproj', 'subtitles.srt', 'publication.txt', 'timeline.json', 'edit.json',
            'clip.thumbnail.jpg')}
        files['music'] = self.root / 'общая музыка.wav'
        for file in files.values():
            file.write_bytes(b'old')
        data = seal(self.folder, 'clip', {**files, 'self': self.receipt})
        self.assertEqual(read_json(self.receipt), data)
        self.assertEqual(data['files']['subtitles.srt']['path'], 'subtitles.srt')
        self.assertTrue(data['files']['music']['external'])
        require_package(self.folder, 'clip', files)
        for file in files.values():
            with self.subTest(file=file):
                old = changed(file)
                with self.assertRaises(ValueError):
                    require_package(self.folder, 'clip', files)
                file.write_bytes(old)
        new = self.folder / 'new'
        new.write_bytes(b'old')
        for other in ({**files, 'added': new}, {**files, 'music': new}, dict(list(files.items())[:-1])):
            with self.assertRaises(ValueError):
                require_package(self.folder, 'clip', other)
        files['music'].unlink()
        with self.assertRaises(ValueError):
            require_package(self.folder, 'clip', files)

    def test_hash_cache_lasts_one_batch(self):
        common = self.root / 'audio.wav'
        common.write_bytes(b'first')
        for key in ('one', 'two'):
            seal(self.folder, key, {'audio': common})
        with patch('hashlib.file_digest', wraps=hashlib.file_digest) as hashed, verification_batch():
            for key in ('one', 'two'):
                require_package(self.folder, key, {'audio': common})
            self.assertEqual(hashed.call_count, 1)
            with verification_batch():
                old = changed(common)
                with self.assertRaises(ValueError):
                    require_package(self.folder, 'two', {'audio': common})
                common.write_bytes(old)
        changed(common)
        with verification_batch(), self.assertRaises(ValueError):
            require_package(self.folder, 'one', {'audio': common})

    def test_release_and_ready_series(self):
        folder = self.folder
        sys.path.insert(0, str(S))
        try:
            from editorial import receipt, selection_hash
            from publication import prepare_publication
            from rendering import short_files
        finally:
            sys.path.pop(0)
        source = {'path': 'video.mp4', 'frames': 60, 'audio_track': 0}
        data = dict(version=2, description_footer='', run_id='a'*32, source=source['path'], frames=60, audio_track=0, revisions=[],
                    clips=[dict(id='clip', purpose='reaction')])
        data['original_sha256'] = selection_hash(data)
        manifest = dict(version=1, package_schema=2, id='clip', description_footer='', source=source,
                        cuts=[{'in': 0, 'out': 60, 'at': 0, 'game': True}], audio=[])
        manifest['editorial'] = receipt(data, manifest)
        recipe = dict(id='clip',title='Game',title_variants=['Win','Replay'],description='Round',
                      hashtags=['#replay','#team','#round','#win','#score'],tags=['game'])
        text = prepare_publication(recipe, manifest)
        write_json(folder/'edit.json',recipe)
        (folder/'publication.txt').write_text(text,encoding='utf-8-sig',newline='')
        write_json(folder / 'timeline.json', manifest)
        (folder / 'media').mkdir()
        for name in ('clip.mp4', 'clip.prproj', 'subtitles.srt', 'media/asset.png'):
            (folder / name).write_bytes(b'old')
        with self.assertRaises(ValueError):
            short_files(folder, {**manifest, 'project_source': {'video': str(self.root / 'other.mp4')}})
        selection, report, handoff = (self.root / name for name in ('selection.json', 'report.json', 'handoff.json'))
        write_json(selection, data)
        write_json(report, dict(clips=[dict(id='clip', package=str(folder))]))
        release = [sys.executable, '-B', S / 'shorts.py', 'release', '--selection', selection, '--report', report,
                   '--out', self.root, '--handoff', handoff]
        check = [*self.cli, '--format', 'shorts', '--bundle', folder, '--id', 'clip']
        for argv in (check, release):
            with self.assertRaises(RuntimeError):
                command(*argv)
        self.assertFalse(handoff.exists())
        seal(folder, 'clip', short_files(folder, manifest))
        from stream_core.package import bind_acceptance
        bind_acceptance(folder,'clip',dict(id='clip',version=1,run_id=data['run_id'],decision='d'*64),
                        dict(id='clip',version=1,run_id=data['run_id'],approved=['final'],pending=[],status='ok'))
        command(*check)
        for name in ('subtitles.srt', 'clip.prproj'):
            file = folder / name
            original = changed(file)
            for argv in (check, release):
                with self.assertRaises(RuntimeError):
                    command(*argv)
            self.assertFalse(handoff.exists())
            file.write_bytes(original)
        (folder / 'media' / 'new.png').write_bytes(b'added')
        with self.assertRaises(RuntimeError):
            command(*check)
        (folder / 'media' / 'new.png').unlink()
        command(*release)
        self.assertEqual(read_json(handoff)['rows'][0]['number'], 1)
        old = handoff.read_bytes()
        changed(folder / 'subtitles.srt')
        with self.assertRaises(RuntimeError):
            command(*release)
        self.assertEqual(handoff.read_bytes(), old)

    def test_highlight_delivery_rejects_obsolete_packages(self):
        folder = self.root / 'bundle'
        source = self.media()
        plan = self.root / 'plan.json'
        episode = dict(id='clip', title='Sample', keep=[{'in': 0, 'out': 2, 'kind': 'game'}],
                       chapters=[dict(source=0, title='Intro')], titles=['One', 'Two', 'Three'],
                       description='Sample episode', tags=['test'])
        write_json(plan, dict(watch=[], episodes=[episode]))
        cli = [sys.executable, '-B', L / 'stream_edit.py', '--ffmpeg', CFG['ffmpeg'], '--ffprobe', CFG['ffprobe']]
        check = [*self.cli, '--format', 'highlights', '--bundle', folder, '--id', 'clip']
        command(*cli, 'prepare', source, plan, folder)
        command(*cli, 'deliver', folder, '--encoder', 'cpu')
        command(*check)
        receipt = folder / 'clip.verified.json'
        project = folder / 'clip.prproj'
        command(*cli, 'projects', folder, '--source', source)
        command(*cli, 'verify', folder, '--project')
        generated = read_json(folder / '.clip.generated.json')
        self.assertEqual(generated['project_sha256'], digest(project))
        old = changed(project)
        with self.assertRaises(RuntimeError):
            command(*cli, 'projects', folder, '--source', source)
        self.assertNotEqual(project.read_bytes(), old)
        project.write_bytes(old)
        timeline = read_json(folder / 'timeline.json')
        self.assertEqual(timeline.pop('package_schema'), 2)
        receipt.unlink()
        with self.assertRaises(RuntimeError):
            command(*check)
        write_json(folder / 'timeline.json', timeline)
        original = project.read_bytes()
        project.write_bytes(b'broken manual project')
        with self.assertRaises(RuntimeError):
            command(*check)
        self.assertEqual(project.read_bytes(), b'broken manual project')
        self.assertFalse(receipt.exists())
        project.write_bytes(original)
        manual = gzip.compress(gzip.decompress(original), compresslevel=1, mtime=42)
        project.write_bytes(manual)
        with self.assertRaises(RuntimeError):
            command(*check)
        self.assertFalse(receipt.exists())
        self.assertEqual(project.read_bytes(), manual)
        self.assertEqual(read_json(folder / '.clip.generated.json'), generated)
        timeline['package_schema']=2
        write_json(folder/'timeline.json',timeline)
        project.write_bytes(original)
        command(*cli,'verify',folder,'--project')
        command(*check)
        changed(folder / 'clip.youtube.txt')
        with self.assertRaises(RuntimeError):
            command(*check)
        with self.assertRaises(RuntimeError):
            command(sys.executable, '-B', L / 'finish_run.py', 'report', self.root, '--bundle', folder)

    def test_failed_run_keeps_old_receipt(self):
        source = self.media(fps=60)
        scratch = self.root / 'scratch'
        scratch.mkdir()
        with patch.object(sys, 'path', [str(S), *sys.path]):
            from rendering import build_package, verify
            from shorts import Runtime, map_audio, normalize, source_details
            runtime = Runtime(None)
            recipe = {'id': 'clip', 'title': 'Demo', 'description': 'Demo',
                      'cuts': [{'in': 0, 'out': .25, 'game': [0, 0, 90, 90], 'webcam': None}]}
            manifest = normalize(recipe, source_details(runtime, source, 0))
            manifest['audio'] = map_audio([{'in': 0, 'out': 12000, 'at': 0}], manifest['groups'])
            manifest['censors'] = []
            build_package(runtime, source, manifest, recipe, 'Demo\n', self.folder, scratch, 'cpu')
            verify(runtime, self.folder, decode=True, scratch=scratch)
        saved = self.receipt.read_bytes()
        project = self.folder / 'clip.prproj'
        project.write_bytes(gzip.compress(gzip.decompress(project.read_bytes()), compresslevel=1, mtime=42))
        cli = [sys.executable, '-B', S / 'shorts.py', 'verify', self.folder]
        with self.assertRaises(RuntimeError):
            command(*cli, '--run', self.root / 'missing-review')
        self.assertEqual(self.receipt.read_bytes(), saved)
        command(*cli)
        self.assertNotEqual(self.receipt.read_bytes(), saved)

    def test_cover_failure_preserves_previous_pair(self):
        # Separate process to isolate the two formats' media_export modules.
        scripts = K.parent / 'stream-highlights-with-thumbnails-v2/scripts'
        command(sys.executable, '-B', '-c', """
import sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import thumbnails as t
from stream_core.package import digest, seal
folder = Path(sys.argv[2])
movie, jpg, draft = folder/'clip.mp4', folder/'clip.thumbnail.jpg', folder/'draft.jpg'
marker = folder/'clip.verified.json'
movie.write_bytes(b'old movie')
jpg.write_bytes(b'old jpg')
draft.write_bytes(b'new jpg')
cover = dict(image=draft, target=jpg, sha256=digest(draft))
base = {'movie': movie}
seal(folder, 'clip', {**base, 'cover': jpg})
prior = jpg.read_bytes(), marker.read_bytes()
timeline = {'episodes': [{'id': 'clip'}]}
with patch.object(t, 'package_files', return_value=(timeline, movie, movie)), \\
     patch.object(t, 'episode_files', return_value={**base, 'cover': jpg}):
    for mode in ('stale-draft', 'stale-base', 'write-error'):
        movie.write_bytes(b'new movie' if mode == 'stale-base' else b'old movie')
        draft.write_bytes(b'bad jpg' if mode == 'stale-draft' else b'new jpg')
        try:
            with patch('stream_core.package.write_json', side_effect=OSError('full disk')) as writer:
                t.publish_cover(folder, 'clip', cover, None)
        except (ValueError, OSError):
            assert writer.called == (mode == 'write-error'), mode
        else:
            raise AssertionError(mode)
        assert prior == (jpg.read_bytes(), marker.read_bytes()), mode
    t.publish_cover(folder, 'clip', cover, None)
    assert jpg.read_bytes() == b'new jpg'
    assert marker.read_bytes() != prior[1]
""", scripts, self.folder)

    def test_cover_cannot_revalidate_changed_movie(self):
        from stream_core.package import attach_cover
        movie = self.folder / 'clip.mp4'
        movie.write_bytes(b'movie')
        files = {'movie': movie}
        seal(self.folder, 'clip', files)
        cover = self.folder / 'clip.thumbnail.jpg'
        cover.write_bytes(b'jpg')
        saved = self.receipt.read_bytes()
        old = changed(movie)
        with self.assertRaises(ValueError):
            attach_cover(self.folder, 'clip', files, cover, digest(cover))
        self.assertEqual(saved, self.receipt.read_bytes())
        movie.write_bytes(old)
        with self.assertRaises(ValueError):
            attach_cover(self.folder, 'clip', files, cover, 'wrong')
        attach_cover(self.folder, 'clip', files, cover, digest(cover))
        require_package(self.folder, 'clip', {**files, 'cover': cover})
        changed(cover)
        with self.assertRaises(ValueError):
            require_package(self.folder, 'clip', {**files, 'cover': cover})
