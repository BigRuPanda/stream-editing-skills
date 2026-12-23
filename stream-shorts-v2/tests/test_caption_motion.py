from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from PIL import Image, ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import rendering


def manifest():
    phrase = {'top': 0, 'text': 'Вот невероятно!'}
    return {'cuts': [], 'captions': [], 'frames': 31, 'encoder': 'cpu', 'groups': [],
            'caption_graphics': [{**phrase, 'in': 0, 'out': 1, 'active': 0},
                                 {**phrase, 'in': 1, 'out': 27, 'active': 1},
                                 {**phrase, 'in': 27, 'out': 31, 'active': None}]}


class CaptionMotionTests(unittest.TestCase):
    def test_spring_changes_only_the_yellow_word_and_returns_to_rest(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp).resolve()
            (folder / 'media').mkdir()
            timeline = manifest()
            rendering.prepare_graphics(None, timeline, folder)
            fast, steady, pause = timeline['caption_graphics']
            self.assertNotIn('spring', fast)
            self.assertNotIn('spring', pause)
            self.assertIn('spring', steady)
            visuals = rendering.caption_visuals(timeline)
            self.assertEqual((visuals[0]['in'], visuals[0]['out']), (0, 1))
            self.assertEqual([frame for cue in visuals for frame in range(cue['in'], cue['out'])], list(range(31)))
            self.assertEqual(visuals[-2]['path'], steady['path'])
            self.assertEqual(visuals[-1]['path'], pause['path'])
            for entry in (fast, steady):
                with Image.open(folder / entry['path']) as image:
                    self.assertIn((255, 218, 71, 255), {color for _, color in image.getcolors(65536)})
            with Image.open(folder / steady['path']) as still, Image.open(folder / steady['spring'][4]) as motion:
                self.assertIsNone(ImageChops.difference(still.crop((0, 825, 385, 930)).convert('RGB'),
                                                         motion.crop((0, 825, 385, 930)).convert('RGB')).getbbox())
                changed = ImageChops.difference(still.convert('RGB'), motion.convert('RGB')).getbbox()
                self.assertIsNotNone(changed)
                self.assertGreaterEqual(changed[0], 385)
                self.assertIn((255, 218, 71, 255), {color for _, color in motion.getcolors(65536)})

    def test_picture_reuse_copies_each_used_animation_asset(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp).resolve()
            previous, new = folder / 'previous', folder / 'new'
            (previous / 'media').mkdir(parents=True)
            (new / 'media').mkdir(parents=True)
            timeline = manifest()
            timeline['editorial'] = {'run_id': 'same'}
            rendering.prepare_graphics(None, timeline, previous)
            rendering.write_json(previous / 'timeline.json', timeline)
            copied = manifest()
            self.assertEqual(rendering.copy_revision_media(new, previous, copied, {'picture'}), 'cpu')
            self.assertEqual(copied['graphic_bounds'], timeline['graphic_bounds'])
            self.assertNotEqual(copied['graphic_bounds'][timeline['caption_graphics'][0]['path']], rendering.FULL_FRAME)
            assets = rendering.caption_visuals(timeline)
            self.assertTrue(any(cue['path'] != timeline['caption_graphics'][1]['path']
                                for cue in assets if cue['active'] == 1))
            for cue in assets:
                self.assertEqual((new / cue['path']).read_bytes(), (previous / cue['path']).read_bytes())

    def test_old_caption_cues_are_still_usable_with_their_png(self):
        old = {'in': 4, 'out': 8, 'top': 0, 'text': 'Вот.', 'active': 0, 'path': 'media/caption-01.png'}
        self.assertEqual(rendering.caption_visuals({'captions': [], 'caption_graphics': [old]}), [old])

    def test_legacy_pillow_preserves_all_rgba_bytes(self):
        from unittest.mock import patch
        from graphic_assets import crop_rgba
        original = Image.Image.getbbox

        def legacy_bbox(image):
            return original(image)

        image = Image.new('RGBA', (1080, 1920))
        image.putpixel((540, 900), (0, 0, 0, 255))
        image.putpixel((1, 1), (12, 14, 16, 0))
        with patch.object(Image.Image, 'getbbox', legacy_bbox):
            tile, x, y = crop_rgba(image)
        self.assertEqual((tile.size, x, y), (image.size, 0, 0))
        self.assertTrue(tile.tobytes() == image.tobytes())

    def test_compact_spring(self):
        from graphic_assets import crop_rgba
        for size in [(9, 9), (1080, 1920)]:
            blank, x, y = crop_rgba(Image.new('RGBA', size))
            self.assertEqual((blank.size, x, y, blank.getbbox()), (size, 0, 0, None))
        hidden = Image.new('RGBA', (1080, 1920))
        hidden.putpixel((540, 900), (255, 255, 255, 1))
        hidden.putpixel((0, 0), (12, 14, 16, 0))
        self.assertEqual(crop_rgba(hidden)[0].size, hidden.size)
        for text, top in [('Вот!', 0), ('Вот так\nневероятно!', 0), ('Край!', -875)]:
            with self.subTest(text=text), TemporaryDirectory() as temp:
                root = Path(temp)
                full, small = root / 'full', root / 'small'
                timelines = []
                for folder, compact in [(full, False), (small, True)]:
                    (folder / 'media').mkdir(parents=True)
                    data = manifest()
                    data['caption_graphics'] = [{'in': 0, 'out': 15, 'text': text, 'top': top, 'active': 0}]
                    rendering.prepare_graphics(None, data, folder, compact=compact)
                    timelines.append(data)
                cues = rendering.caption_visuals(timelines[1])
                from runtime import Runtime
                hashes = []
                for folder, data in zip((full, small), timelines):
                    concat = rendering.graphics_manifest('captions', cues, 15, folder, folder, data['graphic_bounds'])
                    result = subprocess.run([
                        Runtime(None).tools.ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=1080x1920:r=60',
                        '-f', 'concat', '-safe', '0', '-i', concat, '-filter_complex',
                        '[1:v]format=rgba,fps=60[cap];[0:v][cap]overlay=0:0:eof_action=repeat:format=yuv420',
                        '-frames:v', '15', '-f', 'framemd5', '-'], capture_output=True, check=True)
                    hashes.append([line for line in result.stdout.splitlines() if not line.startswith(b'#')])
                self.assertEqual(len(hashes[0]), 15)
                self.assertEqual(*hashes)
                for cue in cues:
                    path = cue['path']
                    bounds = timelines[1]['graphic_bounds'][path]
                    x, y, w, h = bounds
                    placement = rendering.caption_motion_values(timelines[1], path)
                    if top < 0:
                        self.assertEqual(bounds, rendering.FULL_FRAME)
                        self.assertIsNone(placement)
                    else:
                        self.assertLess(w * h, 1080 * 1920)
                        self.assertTrue(all(v % 2 == 0 for v in bounds))
                        self.assertEqual(placement['1'], [(x + w / 2) / 1080, (y + h / 2) / 1920])
                        self.assertTrue(all((v * 32).is_integer() for v in placement['1']))
                    with Image.open(full / path) as original, Image.open(small / path) as tile:
                        self.assertEqual(tile.size, (w, h))
                        if placement:
                            left, upper, right, bottom = tile.getbbox()
                            self.assertGreaterEqual(min(left, upper, w - right, h - bottom), 8)
                        restored = Image.new('RGBA', original.size)
                        restored.paste(tile, (x, y))
                        self.assertTrue(restored.tobytes() == original.tobytes())
                        for frame in range(cue['in'], cue['out']):
                            base = Image.new('RGBA', original.size, (frame, 37, 128, 255))
                            expected = Image.alpha_composite(base, original)
                            base.alpha_composite(tile, (x, y))
                            self.assertTrue(expected.tobytes() == base.tobytes())

    def test_single_word_change(self):
        from unittest.mock import patch
        with TemporaryDirectory() as temp:
            root = Path(temp)
            old, new = root / 'old', root / 'new'
            for folder in (old, new):
                (folder / 'media').mkdir(parents=True)
            data = manifest()
            data.update(id='demo', editorial={'run_id': 'same'}, hooks=[
                {'text': 'Заголовок', 'top': 0, 'position': 'top'}],
                markers=[{'shape': 'ring', 'size': 38}, {'shape': 'arrow', 'size': 38}],
                        channel='Test', cuts=[{'at': 0, 'in': 0, 'out': 31, 'game': [None, [0, 420]]}])
            rendering.prepare_graphics(None, data, old)
            rendering.write_json(old / 'timeline.json', data)
            movie = old / 'demo.mp4'
            movie.touch()
            rendering.record_revision(movie, {'picture': 'old'})
            bounds = data['graphic_bounds']
            self.assertNotEqual(bounds[data['caption_graphics'][0]['path']], rendering.FULL_FRAME)
            old_asset = old / data['caption_graphics'][0]['path']
            old_digest = rendering.revision_digest(old_asset)
            data['caption_graphics'][0]['text'] = 'Как невероятно!'
            unaffected = set(data['graphic_assets']) - {data['caption_graphics'][0]['path']}
            with patch.object(rendering, 'caption_image', wraps=rendering.caption_image) as draw, \
                    patch.object(rendering, 'hook_image', side_effect=AssertionError), \
                    patch('markers.marker_image', side_effect=AssertionError), \
                    patch.object(rendering, 'channel_image', side_effect=AssertionError):
                layers = rendering.prepare_graphics(None, data, new, previous=old)
                self.assertEqual(draw.call_count, 1)
            self.assertEqual(layers.reused, unaffected)
            self.assertEqual(old_digest, rendering.revision_digest(old_asset))
            self.assertNotEqual(old_digest, rendering.revision_digest(new / data['caption_graphics'][0]['path']))
            for path in unaffected:
                self.assertEqual(data['graphic_bounds'][path], bounds[path])
                self.assertEqual(rendering.revision_digest(old / path), rendering.revision_digest(new / path))
            changed = data['caption_graphics'][1]['path']
            (old / changed).write_bytes(b'changed')
            again = root / 'again'
            (again / 'media').mkdir(parents=True)
            layers = rendering.prepare_graphics(None, data, again, previous=old)
            self.assertNotIn(changed, layers.reused)
            self.assertEqual(rendering.revision_digest(again / changed), rendering.revision_digest(new / changed))
            data['editorial']['run_id'] = 'different'
            other = root / 'other'
            (other / 'media').mkdir(parents=True)
            self.assertFalse(rendering.prepare_graphics(None, data, other, previous=old).reused)

    def test_mask_reuse_requires_the_same_picture_for_blur(self):
        from graphic_assets import Artwork
        from privacy import make_privacy_media
        from runtime import Runtime
        runtime = Runtime(None)
        with TemporaryDirectory() as temp:
            root = Path(temp)
            picture = root / 'picture.mp4'
            old = root / 'white'
            for name in ('white', 'same', 'blue'):
                folder = root / name
                (folder / 'media').mkdir(parents=True)
                if name != 'same':
                    runtime.tools.encode('-f', 'lavfi', '-i', f'color={name}:s=120x120:r=60:d=0.1',
                                         '-c:v', 'libx264', '-threads:v', 2, picture)
                data = {'id': 'demo', 'editorial': {'run_id': 'same'}}
                layers = Artwork(data, folder, old if folder != old else None)
                masks = [{'in': 0, 'out': 3, 'mode': mode, 'rect': [10, 10, 60, 60]} for mode in ('blur', 'black')]
                make_privacy_media(runtime, folder, masks, picture, layers=layers)
                if name == 'white':
                    rendering.write_json(old / 'timeline.json', data)
                    movie = old / 'demo.mp4'
                    movie.touch()
                    rendering.record_revision(movie, {'picture': 'old'})
                elif name == 'same':
                    self.assertEqual(layers.reused, {m['path'] for m in masks})
                else:
                    self.assertEqual(layers.reused, {masks[1]['path']})

    def test_title_phase_is_shared_only_for_identical_ink(self):
        from hook_effect import hook_preview_cues
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            hooks = []
            for index, color in enumerate(('red', 'red', 'blue')):
                path = f'{index}.png'
                Image.new('RGBA', (7, 7), color).save(folder / path)
                hooks.append({'path': path, 'in': 0, 'out': 4, 'animation': 'rise-fade', 'animation_frames': 60})
            previews = hook_preview_cues(hooks, folder, folder)
            starts = [cue['path'] for cue in previews if cue['in'] == 1]
            self.assertEqual(starts[0], starts[1])
            self.assertNotEqual(starts[0], starts[2])

    def test_compact_project_round_trip(self):
        from shorts import normalize, Runtime, map_audio, source_details
        with TemporaryDirectory() as temp:
            folder = Path(temp).resolve()
            (folder / 'media').mkdir()
            runtime = Runtime(None)
            source = folder / 'original.mp4'
            runtime.tools.encode('-f', 'lavfi', '-i', 'color=white:s=120x120:r=60:d=0.1',
                                 '-f', 'lavfi', '-i', 'anullsrc=r=48000:d=0.1',
                                 '-c:v', 'libx264', '-threads:v', 2, '-c:a', 'aac', source)
            data = normalize({'id': 'demo', 'title': 'Demo', 'description': 'Demo', 'cuts': [
                {'in': 0, 'out': .1, 'game': [0, 0, 120, 120], 'webcam': None}]},
                source_details(runtime, source, 0))
            group, = data['groups']
            data['audio'] = map_audio([{'in': 0, 'out': 4800, 'at': 0}], [group])
            data['caption_graphics'] = [{'in': 0, 'out': 6, 'text': 'Проверка', 'top': 0, 'active': 0}]
            rendering.prepare_project_source(runtime, source, data, folder, folder)
            rendering.prepare_graphics(None, data, folder)
            data.pop('graphic_bounds')
            data.pop('graphic_assets')
            rendering.premiere(folder, data)
            rendering.verify_project(folder, data)
            folder = folder / 'new'
            (folder / 'media').mkdir(parents=True)
            data['editorial'] = {'run_id': 'new'}
            rendering.prepare_graphics(None, data, folder)
            self.assertNotEqual(data['graphic_bounds'][data['caption_graphics'][0]['path']], rendering.FULL_FRAME)
            rendering.premiere(folder, data)
            rendering.verify_project(folder, data)
            without_bounds = dict(data)
            without_bounds.pop('graphic_bounds')
            with self.assertRaisesRegex(ValueError, 'caption dimensions'):
                rendering.verify_project(folder, without_bounds)
            data['graphic_bounds'][data['caption_graphics'][0]['path']][0] += 1
            with self.assertRaisesRegex(ValueError, 'Motion'):
                rendering.verify_project(folder, data)

    def test_ffmpeg_path_identity_for_blur_and_picture(self):
        from unittest.mock import patch
        from graphic_assets import Artwork
        from privacy import make_privacy_media
        from runtime import Runtime
        runtime = Runtime(None)
        runtime.tools.ffmpeg = 'ffmpeg'
        with TemporaryDirectory() as temp, patch.dict(os.environ, {'PATH': temp}):
            root = Path(temp)
            executable = root / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
            picture = root / 'picture.mp4'
            picture.write_bytes(b'picture')
            mask = {'in': 0, 'out': 3, 'mode': 'blur', 'rect': [0, 0, 60, 60]}
            data = {'id': 'demo', 'editorial': {'run_id': 'same'}, 'privacy': [mask],
                    'source': {'audio_track': 0}, 'groups': [], 'audio': [], 'censors': [], 'frames': 3}
            old = root / 'first'
            revisions = []
            for name in ('first', 'same', 'changed', 'missing', 'missing-again'):
                folder = root / name
                (folder / 'media').mkdir(parents=True)
                if name in ('first', 'changed'):
                    executable.write_bytes(name.encode())
                    executable.chmod(0o755)
                if name == 'missing':
                    executable.unlink()
                layers = Artwork(data, folder, old if folder != old else None)
                with patch.object(runtime.tools, 'encode', side_effect=lambda *args: args[-1].write_bytes(b'blur')):
                    make_privacy_media(runtime, folder, [mask], picture, layers=layers)
                self.assertEqual(bool(layers.reused), name == 'same')
                revisions.append(rendering.revision_inputs(picture, data, {}, None, 'auto',
                                                           ffmpeg=runtime.tools.ffmpeg)['picture'])
                if name == 'first':
                    rendering.write_json(old / 'timeline.json', data)
                    movie = old / 'demo.mp4'
                    movie.touch()
                    rendering.record_revision(movie, {'picture': revisions[0]})
            self.assertEqual(revisions[0], revisions[1])
            self.assertEqual(len(set(revisions)), 4)

    @unittest.skipUnless(os.name == 'nt', 'Windows CreateProcess extension handling')
    def test_ffmpeg_cmd_cannot_shadow_exe_identity(self):
        import shutil
        from unittest.mock import patch
        from graphic_assets import digest, executable_identity
        with TemporaryDirectory() as temp:
            root = Path(temp)
            first, second = root / 'first', root / 'second'
            first.mkdir()
            second.mkdir()
            shadow, binary = first / 'ffmpeg.cmd', second / 'ffmpeg.exe'
            shadow.write_text('@echo cmd')
            binary.write_bytes(b'first')
            with patch.dict(os.environ, {'PATH': os.pathsep.join(map(str, (first, second))),
                                         'PATHEXT': '.CMD;.EXE'}):
                self.assertEqual(Path(shutil.which('ffmpeg')), shadow)
                original = executable_identity('ffmpeg')
                self.assertEqual(original, digest(binary))
                binary.write_bytes(b'second')
                self.assertNotEqual(executable_identity('ffmpeg'), original)
                self.assertEqual(executable_identity('ffmpeg'), digest(binary))

    @unittest.skipUnless(os.name == 'nt', 'Windows explicit path without an extension')
    def test_ffmpeg_explicit_path_uses_literal_file(self):
        from graphic_assets import digest, executable_identity
        with TemporaryDirectory() as temp:
            literal = Path(temp) / 'ffmpeg'
            sibling = literal.with_suffix('.exe')
            literal.write_bytes(b'literal')
            sibling.write_bytes(b'sibling')
            original = executable_identity(str(literal))
            self.assertEqual(original, digest(literal))
            self.assertEqual(executable_identity(str(sibling)), digest(sibling))
            sibling.write_bytes(b'changed sibling')
            self.assertEqual(executable_identity(str(literal)), original)
            literal.write_bytes(b'changed literal')
            self.assertNotEqual(executable_identity(str(literal)), original)
            self.assertEqual(executable_identity(str(literal)), digest(literal))
            literal.unlink()
            self.assertNotEqual(executable_identity(str(literal)), executable_identity(str(literal)))
