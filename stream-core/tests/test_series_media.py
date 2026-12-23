import gzip
import hashlib
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from media_fixture import CFG, CONFIG, K, MediaFixture, S
from stream_core.assets import full_cleanup_files, protected_paths, share_wave, shared_asset, store_asset
from stream_core.package import seal

L = K.parent / 'stream-highlights-v2/scripts'


def save(path, data):
    path.write_text(json.dumps(data), encoding='utf-8')


class SeriesMedia(MediaFixture):
    def setUp(self):
        super().setUp()
        self.root = self.root.resolve() / 'Моя серия'
        self.root.mkdir()
        self.original = self.root / 'оригинал.mp4'
        self.original.write_bytes(b'original')
        self.wave = self.root / 'мелодия.wav'
        self.wave.write_bytes(b'song')

    def tone(self):
        from probes import command
        command(CFG['ffmpeg'], '-v', 'error', '-y', '-f', 'lavfi', '-i',
                'sine=frequency=440:sample_rate=48000:duration=1', '-ac', 2, self.wave)

    def test_scoped_run_roots(self):
        from stream_core.assets import series_output, series_root

        def current(root):
            run = {'format': 'shorts', 'mode': 'edit', 'run_id': root.name}
            with series_output(root, run, 'shorts'):
                self.assertEqual(series_root(), root)
                with series_output(self.root, None, 'shorts'):
                    self.assertIsNone(series_root())
                with self.assertRaises(RuntimeError), series_output(self.root, run, 'shorts'):
                    raise RuntimeError('failed build')
                self.assertEqual(series_root(), root)
            self.assertIsNone(series_root())

        with patch.dict(os.environ):
            os.environ.pop('STREAM_SERIES_MEDIA_ROOT', None)
            roots = [self.root / str(i) for i in range(5)]
            for root in roots:
                root.mkdir()
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(current, roots))
            self.assertIsNone(series_root())
            with series_output(self.root, dict(run_id='x', mode='search', format='shorts'), 'shorts'):
                self.assertIsNone(series_root())
            with series_output(self.root, dict(run_id='x', mode='edit', format='shorts'), 'highlights'):
                self.assertIsNone(series_root())

    def test_highlight_run_sfx_and_portable(self):
        from probes import command
        from stream_core.media_identity import file_identity
        from stream_core.recheck import review_files
        from stream_core.review import record_review
        from stream_core.roles import apply_changes
        from stream_core.run import initialize

        self.tone()
        run = self.root / 'run'
        meta = initialize(run, self.media(60), L / 'asr-local.json', 'highlights', 'edit', 0)
        src = meta['analysis_source']
        scene = dict(id='sample', version=1, spans=[{'in': 0, 'out': 2}], decisions=['checked'])
        plan = self.root / 'plan.json'
        save(plan, dict(watch=[], episodes=[dict(id='sample', title='Sample', tags=['test'],
             description='Sample episode', titles=['One', 'Two', 'Three'], chapters=[dict(source=0, title='Intro')],
             keep=[{'in': 0, 'out': 2, 'kind': 'game'}],
             overlays=[{'kind': 'sfx', 'file': self.wave.name, 'in': 0, 'at': .5, 'duration': .5, 'gain_db': -8}])]))
        asr, events = run / 'asr.json', run / 'events.json'
        save(asr, dict(source=src, audio_track=0, segments=[], ranges=[{'in': 0, 'out': 8}]))
        save(events, dict(run_id=meta['run_id'], source=src, audio_track=0, timeline=[]))
        save(run / 'speaker-summary.json', dict(run_id=meta['run_id'], asr=str(asr), asr_id=file_identity(asr)))
        proposal = {key: meta[key] for key in ('run_id', 'source_id', 'audio_track')}
        apply_changes(run, dict(proposal, base_version=0, scene_ids=[], changes=[], scenes=[scene]), owner='lead')
        args = SimpleNamespace(run=run, asr=[asr], source=src, audio_track=0, events=events,
                               recheck_device='cpu', plan=plan)
        from stream_core import materials
        materials.assign(run,'sample','lead','ed',spans=[[0,2]])
        original_ref=materials.register(run,dict(kind='plan',item='sample',path=plan))
        materials.select(run,'sample','work',original_ref,owner='lead',expected=None)
        review_files(args, [(0, 2)], [], 'sample')
        record_review(run, scene, 'draft')
        cli = [sys.executable, '-B', L / 'stream_edit.py', '--ffmpeg', CFG['ffmpeg'], '--ffprobe', CFG['ffprobe']]
        for name, options in [('shared', ['--run', run]), ('portable', ['--run', run, '--portable']), ('legacy', [])]:
            folder = self.root / name
            command(*cli, 'prepare', src, plan, folder, '--audio-library', self.root, *options)
            timeline = json.loads((folder / 'timeline.json').read_text(encoding='utf-8-sig'))
            ref = timeline['episodes'][0]['overlays'][0]['path']
            self.assertIn(ref, timeline['assets'])
            if name != 'shared':
                self.assertNotIn('series_media', timeline)
                self.assertTrue((folder / ref).is_relative_to(folder / 'media'))
                continue
            self.assertIn(ref, timeline.get('series_media', {}))
            command(*cli, 'deliver', folder, '--encoder', 'cpu')
            marker = json.loads((folder / 'sample.verified.json').read_text(encoding='utf-8-sig'))
            self.assertTrue(marker['files']['shared:' + ref]['external'])
            self.assertIn(shared_asset(folder, timeline, ref), protected_paths([folder]))
        folder = self.root / 'shared'
        movie = folder / 'sample.mp4'
        final = dict(scene, movie=str(movie))
        record_review(run, final, 'final')
        command(*cli, 'verify', folder, '--project', '--run', run)
        timeline_path = folder / 'timeline.json'
        original = timeline_path.read_bytes()
        replaced = json.loads(original)
        replaced['episodes'][0]['draft_binding'] = '0' * 64
        save(timeline_path, replaced)
        receipt = folder / 'sample.verified.json'
        stamp = receipt.stat().st_mtime_ns
        with self.assertRaisesRegex(RuntimeError, 'draft'):
            command(*cli, 'verify', folder, '--project', '--run', run)
        self.assertEqual(stamp, receipt.stat().st_mtime_ns)
        timeline_path.write_bytes(original)
        old = json.loads(plan.read_text())
        old['episodes'][0]['overlays'][0]['gain_db'] = -4
        args.plan = self.root / 'next-plan.json'
        save(args.plan, old)
        new_ref=materials.register(run,dict(kind='plan',item='sample',path=args.plan,parent_ref=original_ref))
        materials.select(run,'sample','work',new_ref,owner='lead',expected=original_ref)
        review_files(args, [(0, 2)], [], 'sample')
        record_review(run, scene, 'draft')
        with self.assertRaisesRegex(ValueError, 'draft'):
            record_review(run, final, 'final')

    def test_prepare_reuses_only_verified_shared_mix(self):
        from probes import command
        source = self.root / 'two.mp4'
        command(CFG['ffmpeg'], '-v', 'error', '-i', self.media(60), '-map', '0:v', '-map', '0:a',
                '-map', '0:a', '-c', 'copy', source)
        plan = self.root / 'plan.json'
        save(plan, dict(watch=[], episodes=[dict(id='sample', title='Sample', tags=['test'],
             description='Sample episode', titles=['One', 'Two', 'Three'], chapters=[dict(source=0, title='Intro')],
             keep=[{'in': 0, 'out': 2, 'kind': 'game'}])]))
        prior = self.root / 'first'
        cli = [sys.executable, '-B', L / 'stream_edit.py']
        tools = ['--ffmpeg', CFG['ffmpeg'], '--ffprobe', CFG['ffprobe']]
        prepare = [*tools, 'prepare', source, plan, '--audio-track', '1']
        with patch.dict(os.environ, STREAM_SERIES_MEDIA_ROOT=str(self.root)):
            command(*cli, *prepare, prior)
            command(*cli, *tools, 'deliver', prior, '--encoder', 'cpu')
            self.assertIn('../', json.loads((prior / 'timeline.json').read_bytes())['audio']['path'])

            def revision(name):
                return command(sys.executable, '-B', '-c', """
import sys
sys.path.insert(0,sys.argv.pop(1))
import stream_edit
extract = stream_edit.MediaTools.prepare_audio
def count(*args):
    print('EXTRACT')
    return extract(*args)
stream_edit.MediaTools.prepare_audio = count
stream_edit.main()
""", L, *prepare, self.root / name, '--reuse-from', prior)

            self.assertNotIn('EXTRACT', revision('second'))
            (prior / 'sample.verified.json').write_text('{}')
            self.assertIn('EXTRACT', revision('third'))

    def test_short_run_music_and_sfx(self):
        from stream_core.run import initialize
        with patch.object(sys, 'path', [str(S), *sys.path]):
            import rendering
            import shorts
            from runtime import Runtime
            self.tone()
            run = initialize(self.root / 'run', self.media(60), CONFIG, 'shorts', 'edit', 0)
            source = Path(run['analysis_source'])
            runtime = Runtime(CONFIG)
            recipe = dict(id='demo', title='Demo', description='Demo', sfx=[{'file': str(self.wave), 'at': .25}],
                          cuts=[{'in': 0, 'out': .75, 'game': [0, 0, 72, 72], 'webcam': None}])
            manifest = shorts.normalize(recipe, shorts.source_details(runtime, source, 0))
            manifest.update(audio=list(rendering.full_audio_spans(manifest)), censors=[])
            versions = self.root / 'out/demo'
            versions.mkdir(parents=True)
            with shorts.verified_package(runtime, source, manifest, recipe, 'Demo\n', versions, self.root,
                                         'cpu', run=run, saved={}, music=(self.wave, 0, None, False)) as (stage, _):
                data = json.loads((stage / 'timeline.json').read_text(encoding='utf-8-sig'))
                target = versions / 'v001'
                self.assertTrue(rendering.relocate(stage, target, 'demo'))
                marker = json.loads((target / 'demo.verified.json').read_text(encoding='utf-8-sig'))
                kept = protected_paths([target])
                for cue in [data['music'], *data['sfx']]:
                    self.assertIn(cue['path'], data.get('series_media', {}))
                    self.assertTrue(marker['files']['shared:' + cue['path']]['external'])
                    self.assertIn(shared_asset(target, data, cue['path']), kept)

    def test_shared_versions(self):
        before = self.original.read_bytes()
        with ThreadPoolExecutor(max_workers=8) as pool:
            paths = list(pool.map(lambda _: store_asset(self.root, 'music', self.wave), range(20)))
        self.assertEqual(len(set(paths)), 1)
        first = paths[0]
        self.assertEqual(list(first.parent.iterdir()), [first])

        def version(name):
            folder = self.root / name
            folder.mkdir()
            music = store_asset(self.root, 'music', self.wave)
            ref = '../' + music.relative_to(self.root).as_posix()
            save(folder / 'timeline.json', {'music': {'path': ref}, 'source': {'path': str(self.original)},
                                            'series_media': {ref: music.stem}})
            return folder, music

        v1, a = version('ролик 1')
        other, b = version('ролик 2')
        self.wave.write_bytes(b'edit')
        v2, c = version('ролик 1 новая версия')
        self.assertEqual(a, b)
        self.assertNotEqual(b, c)
        self.assertIn(a, protected_paths([v1, v2, other]))
        self.assertEqual(store_asset(self.root, 'source', self.original), self.original)
        self.assertEqual(store_asset(self.root, 'edit', self.original), self.original)
        files = [a, a, b, c, c, self.original, v1 / 'timeline.json', v2 / 'timeline.json']
        approved = full_cleanup_files(self.root, files, retained=[other], originals=[self.original])
        self.assertEqual(set(approved), {c, v1 / 'timeline.json', v2 / 'timeline.json'})
        for path in approved:
            path.unlink()  # Simulate the separately approved manual action on the fixture.
        self.assertEqual(b.read_bytes(), b'song')
        self.assertEqual(self.original.read_bytes(), before)

    def test_invalid_links_and_changed_content(self):
        folder = self.root / 'монтаж'
        folder.mkdir()
        path = store_asset(self.root, 'music', self.wave)
        ref = '../' + path.relative_to(self.root).as_posix()
        timeline = {'series_media': {ref: path.stem}}
        self.assertEqual(shared_asset(folder, timeline, ref), path)
        with self.assertRaises(ValueError):
            shared_asset(folder, {}, ref)
        for bad in ('../мелодия.wav', path.as_posix(), ref.replace('../', '../../'), ref + ':stream'):
            with self.assertRaises(ValueError):
                shared_asset(folder, {'series_media': {bad: path.stem}}, bad)
        with self.assertRaises(ValueError):
            store_asset(self.root, '../other', self.wave)
        path.write_bytes(b'swap')
        with self.assertRaises(ValueError):
            shared_asset(folder, timeline, ref)
        with self.assertRaises(ValueError):
            store_asset(self.root, 'music', self.wave)
        self.assertEqual(path.read_bytes(), b'swap')

    def test_scan_reloads_other_packages_before_temporary_cleanup(self):
        with patch.object(sys, 'path', [str(L), *sys.path]):
            import finish_run
        scratch = self.root / 'scratch'
        scratch.mkdir()
        music = scratch / 'old-mix.wav'
        music.write_bytes(b'mix')
        trash = scratch / 'preview.mp4'
        trash.write_bytes(b'trash')
        scope = dict(run=str(self.root), source=None, bundles=[], keep=[], jobs=[])
        _, files = finish_run.scan(scope)
        self.assertEqual(len(files), 2)
        plan = json.dumps(dict(scope=scope, files=files)).encode()
        snapshot = self.root / finish_run.snapshot_name(plan)
        snapshot.write_bytes(plan)
        other = self.root / 'ранняя версия'
        other.mkdir()
        save(other / 'timeline.json', {'source': {'path': str(self.original)}, 'inputs': [str(music)]})
        receipt = other / 'old.verified.json'
        with patch('builtins.print'):
            self.assertEqual(finish_run.clean(snapshot), 1)
        self.assertEqual(music.read_bytes(), b'mix')
        self.assertFalse(trash.exists())
        receipt.write_bytes(b'{')
        with self.assertRaises(ValueError):
            finish_run.scan(scope)

    def test_external_timeline_lost_after_report(self):
        with patch.object(sys, 'path', [str(L), *sys.path]):
            import finish_run
        run = self.root / 'прогон'
        scratch = run / 'scratch'
        scratch.mkdir(parents=True)
        candidate = scratch / 'preview.mp4'
        candidate.write_bytes(b'leave on uncertainty')
        saved = self.root / 'другой выпуск'
        saved.mkdir()
        card = saved / 'timeline.json'
        save(card, {'source': {'path': str(self.original)}})
        args = SimpleNamespace(run=run, bundle=[], source=None, keep=[saved], premiere_job=[])
        with patch('builtins.print'):
            finish_run.report(args)
            snapshot, = run.glob('.stream-highlights-cleanup-*.json')
            card.unlink()
            with self.assertRaises((ValueError, FileNotFoundError)):
                finish_run.clean(snapshot)
        self.assertEqual(candidate.read_bytes(), b'leave on uncertainty')

    def test_incomplete_retained_receipt(self):
        with patch.object(sys, 'path', [str(L), *sys.path]):
            import stream_edit
        folder = self.root / 'episode'
        (folder / 'media').mkdir(parents=True)
        ref = 'media/example.wav'
        music = folder / ref
        music.write_bytes(b'mix')
        card = {'version': 3, 'package_schema': 2, 'audio': {},
                'source': {'path': str(self.original), 'signature': stream_edit.signature(self.original)},
                'assets': {ref: {'path': ref, 'signature': stream_edit.signature(music)}},
                'episodes': [{'id': 'demo', 'overlays': [{'path': ref}]}]}
        save(folder / 'timeline.json', card)
        files = {'timeline.json': folder / 'timeline.json', 'source': self.original, 'asset:' + ref: music}
        for name in ('demo.mp4', 'demo.prproj', 'demo.youtube.txt'):
            files[name] = folder / name
            files[name].write_bytes(b'checked')
        marker = folder / 'demo.verified.json'
        proof = seal(folder, 'demo', files)
        self.assertIn(music, protected_paths([folder]))
        proof['files']['demo.prproj']['external'] = 0
        save(marker, proof)
        with self.assertRaises(ValueError):
            protected_paths([folder])
        proof['files']['demo.prproj']['external'] = False
        for role in ('timeline.json', 'demo.prproj', 'source', 'asset:' + ref):
            with self.subTest(role=role):
                partial = dict(proof['files'])
                del partial[role]
                save(marker, {**proof, 'files': partial})
                with self.assertRaises(ValueError):
                    protected_paths([folder])
        proof['files']['demo.prproj']['path'] = '../оригинал.mp4'
        proof['files']['demo.prproj']['sha256'] = hashlib.sha256(self.original.read_bytes()).hexdigest()
        save(marker, proof)
        with self.assertRaises(ValueError):
            protected_paths([folder])

    def test_short_missing_shared_dependency(self):
        folder = self.root / 'demo' / 'v001'
        (folder / 'media').mkdir(parents=True)
        wave = store_asset(self.root, 'music', self.wave)
        ref = '../../' + wave.relative_to(self.root).as_posix()
        files = {}
        for name in ('demo.mp4', 'demo.prproj', 'edit.json', 'publication.txt', 'subtitles.srt', 'timeline.json'):
            files[name] = folder / name
            files[name].write_bytes(b'{}')
        save(files['timeline.json'], {'package_schema': 2, 'id': 'demo', 'source': {'path': str(self.original)},
                                      'series_media': {ref: wave.stem}, 'music': {'path': ref}})
        seal(folder, 'demo', {**files, 'shared:' + ref: wave})
        self.assertIn(wave, protected_paths([folder]))
        seal(folder, 'demo', files)
        with self.assertRaises(ValueError):
            protected_paths([folder])

    def test_highlights_portable_and_override(self):
        with patch.object(sys, 'path', [str(L), *sys.path]):
            import stream_edit as edit
        folder = self.root / 'выпуск 1'
        stage = self.root / 'stream-prepare-test' / 'package'
        (stage / 'media').mkdir(parents=True)
        wave = stage / 'media/audio-001.wav'
        wave.write_bytes(b'example')
        local = 'media/audio-001.wav'
        timeline = {'version': 3, 'source': {'path': str(self.original), 'signature': edit.signature(self.original)},
                    'audio': {}, 'assets': {local: {'path': local, 'signature': edit.signature(wave)}},
                    'episodes': [{'overlays': [{'kind': 'music', 'path': local}]}]}
        with patch.dict(os.environ, {'STREAM_SERIES_MEDIA_ROOT': str(self.root)}):
            edit.share_audio(stage, folder, timeline, portable=True)
            self.assertTrue(wave.exists())
            self.assertNotIn('series_media', timeline)
            edit.share_audio(stage, folder, timeline, portable=False)
        ref = timeline['episodes'][0]['overlays'][0]['path']
        self.assertIn(ref, timeline['series_media'])
        self.assertFalse(wave.exists())
        stage.rename(folder)
        save(folder / 'timeline.json', timeline)
        override = self.root / 'copy.mp4'
        override.write_bytes(self.original.read_bytes())
        with patch.object(sys, 'path', [str(L), *sys.path]):
            self.assertEqual(edit.package_files(folder, override)[1], override)
        timeline['episodes'][0]['overlays'][0]['path'] = '../мелодия.wav'
        save(folder / 'timeline.json', timeline)
        with patch.object(sys, 'path', [str(L), *sys.path]), self.assertRaises(ValueError):
            edit.package_files(folder, override)

    def test_reuse_verified_shared_audio_after_renumbering(self):
        with patch.object(sys, 'path', [str(L), *sys.path]):
            import stream_edit as edit
            previous = self.root / 'первая версия'
            previous.mkdir()
            stage = self.root / 'stream-prepare-test' / 'package'
            (stage / 'media').mkdir(parents=True)
            shared = store_asset(self.root, 'music', self.wave)
            ref = '../' + shared.relative_to(self.root).as_posix()
            info = {'path': ref, 'input_key': edit.revision_digest(self.wave), 'content_sha256': shared.stem}
            timeline = {'version': 3, 'package_schema': 2, 'audio': {},
                        'source': {'path': str(self.original), 'signature': edit.signature(self.original)},
                        'series_media': {ref: shared.stem}, 'assets': {ref: info},
                        'episodes': [{'id': 'demo', 'overlays': [{'path': ref}]}]}
            save(previous / 'timeline.json', timeline)
            files = {'timeline.json': previous / 'timeline.json', 'source': self.original, 'shared:' + ref: shared}
            for name in ('demo.mp4', 'demo.prproj', 'demo.youtube.txt'):
                files[name] = previous / name
                files[name].write_bytes(b'checked')
            seal(previous, 'demo', files)
            tools = SimpleNamespace(audio_samples=lambda _: 48000)
            new = 'media/audio-007.wav'
            copied = edit.copy_audio_assets(tools, stage, {self.wave: new}, 60, previous, timeline['assets'])
            self.assertEqual(copied[new]['content_sha256'], shared.stem)
            self.assertEqual((stage / new).read_bytes(), self.wave.read_bytes())

    def test_external_saved_version_and_inputs(self):
        with patch.object(sys, 'path', [str(L), *sys.path]):
            import finish_run
        run = self.root / 'прогон'
        scratch = run / 'scratch'
        scratch.mkdir(parents=True)
        used = scratch / 'original.wav'
        used.write_bytes(b'preserve me')
        saved = self.root / 'другой выпуск'
        saved.mkdir()
        save(saved / 'timeline.json', {'source': {'path': str(self.original)}, 'inputs': [str(used)]})
        scope = dict(run=str(run), source=None, bundles=[], keep=[str(saved)], jobs=[])
        self.assertEqual(finish_run.scan(scope)[1], {})
        self.assertEqual(full_cleanup_files(run, [self.original, used], retained=[saved],
                                           originals=[self.original]), {})
        with self.assertRaises(ValueError):
            full_cleanup_files(run, [used], retained=[], originals=[])
        with self.assertRaises(ValueError):
            store_asset(scratch, 'music', self.wave)
        with patch.dict(os.environ, {'STREAM_SERIES_MEDIA_ROOT': str(self.root)}):
            with self.assertRaises(ValueError):
                share_wave(saved, saved, {'episodes': []}, 'media/source-mix.wav', 'audio')

    def test_short_relocate_and_revision(self):
        with patch.object(sys, 'path', [str(S), str(L), *sys.path]):
            import rendering
        stage = self.root / 'demo' / '.building-1'
        (stage / 'media').mkdir(parents=True)
        target = stage.parent / 'v001'
        song = store_asset(self.root, 'music', self.wave)
        ref = '../../' + song.relative_to(self.root).as_posix()
        manifest = {'id': 'demo', 'music': {'path': ref}, 'series_media': {ref: song.stem}, 'encoder': 'cpu'}
        save(stage / 'timeline.json', manifest)
        project = stage / 'demo.prproj'
        project.write_bytes(gzip.compress(f'{song} {stage}'.encode()))
        save(stage / 'demo.verified.json', {'schema': 2, 'id': 'demo', 'files': {project.name: {
            'path': project.name, 'external': False, 'sha256': hashlib.sha256(project.read_bytes()).hexdigest()}}})
        self.assertTrue(rendering.relocate(stage, target, 'demo'))
        self.assertEqual(gzip.decompress((target / project.name).read_bytes()).decode(), f'{song} {target}')
        self.assertEqual(shared_asset(target, manifest, ref), song)
        with self.assertRaises(ValueError):
            rendering.package_asset(target, ref)
        next_stage = target.parent / '.building-2'
        (next_stage / 'media').mkdir(parents=True)
        new = {'id': 'demo', 'groups': []}
        rendering.copy_revision_media(next_stage, target, new, {'sound'})
        self.assertEqual((next_stage / new['music']['path']).resolve().read_bytes(), song.read_bytes())
        self.assertEqual(song.read_bytes(), b'song')
