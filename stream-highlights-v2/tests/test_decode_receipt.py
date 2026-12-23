import errno
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))

from media_export import MediaTools, verify_video
import decode_receipt


class DecodeReceiptTests(unittest.TestCase):
    def setUp(self):
        config = json.loads((SCRIPTS / 'asr-local.json').read_text(encoding='utf-8-sig'))
        self.tools = MediaTools(config['ffmpeg'], config['ffprobe'])
        self.folder = Path(self.enterContext(TemporaryDirectory(dir=SCRIPTS.parent.parent)))
        self.path = self.folder / 'sample.mp4'
        self.receipt = self.folder / '.sample.mp4.decode.json'
        self.tools.encode('-f', 'lavfi', '-i', 'testsrc2=s=32x32:r=30:d=0.2',
                          '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo:d=0.2',
                          '-c:v', 'libx264', '-c:a', 'aac', self.path)
        self.timeline = {'fps': '30', 'width': 32, 'height': 32}
        self.episode = {'frames': 6}

    def verify(self, **kwargs):
        verify_video(self.tools, self.path, self.timeline, self.episode, decode=True, **kwargs)

    def test_reuses_full_decode_for_the_same_bytes(self):
        with patch.object(self.tools, 'encode', wraps=self.tools.encode) as encode:
            self.verify()
            self.verify()
        self.assertEqual(encode.call_count, 1)

    def test_rechecks_edited_bytes_even_with_same_size_and_mtime(self):
        self.verify()
        details = self.path.stat()
        payload = self.path.read_bytes().replace(b'Lavc', b'Savc', 1)
        self.assertNotEqual(payload, self.path.read_bytes())
        self.path.write_bytes(payload)
        os.utime(self.path, ns=(details.st_atime_ns, details.st_mtime_ns))
        with patch.object(self.tools, 'encode', wraps=self.tools.encode) as encode:
            self.verify()
            self.verify()
        self.assertEqual(encode.call_count, 1)

    def test_malformed_receipt_is_replaced_after_successful_decode(self):
        self.receipt.write_text('{broken', encoding='utf-8')
        self.verify()
        self.assertRegex(json.loads(self.receipt.read_text(encoding='utf-8'))['sha256'], r'^[0-9a-f]{64}$')

    def test_force_redecodes_a_previously_verified_file(self):
        self.verify()
        with patch.object(self.tools, 'encode', wraps=self.tools.encode) as encode:
            self.verify(force_decode=True)
            self.verify()
        self.assertEqual(encode.call_count, 1)

    def test_failed_decode_never_creates_a_receipt(self):
        with patch.object(self.tools, 'encode', side_effect=subprocess.CalledProcessError(1, 'ffmpeg')):
            with self.assertRaises(subprocess.CalledProcessError):
                self.verify()
        self.assertFalse(self.receipt.exists())

    def test_read_only_package_still_verifies_after_a_successful_decode(self):
        error = PermissionError(errno.EACCES, 'Access denied')
        with patch.object(decode_receipt.tempfile, 'NamedTemporaryFile', side_effect=error):
            with patch.object(self.tools, 'encode', wraps=self.tools.encode) as encode:
                self.verify()
        self.assertEqual(encode.call_count, 1)
        self.assertFalse(self.receipt.exists())

    def test_promotion_can_publish_a_verified_mp4_without_a_sidecar(self):
        error = PermissionError(errno.EACCES, 'Access denied')
        with patch.object(decode_receipt.tempfile, 'NamedTemporaryFile', side_effect=error):
            self.verify()
        destination = self.folder / 'published' / self.path.name
        destination.parent.mkdir()
        decode_receipt.promote_verified_video(self.path, destination)
        self.assertTrue(destination.is_file())

    def test_failed_forced_decode_invalidates_the_old_receipt(self):
        self.verify()
        with patch.object(self.tools, 'encode', side_effect=subprocess.CalledProcessError(1, 'ffmpeg')):
            with self.assertRaises(subprocess.CalledProcessError):
                self.verify(force_decode=True)
        self.assertFalse(self.receipt.exists())

    def test_file_change_between_decode_and_receipt_fails_closed(self):
        encode = self.tools.encode

        def change_file_after_decode(*args):
            encode(*args)
            with self.path.open('ab') as video:
                video.write(b'changed')

        with patch.object(self.tools, 'encode', side_effect=change_file_after_decode):
            with self.assertRaisesRegex(ValueError, 'changed during'):
                self.verify()
        self.assertFalse(self.receipt.exists())

    def test_structural_checks_still_run_on_a_cache_hit(self):
        self.verify()
        self.episode['frames'] += 1
        with self.assertRaisesRegex(ValueError, 'frame count'):
            self.verify()

    def test_exact_copy_can_carry_a_receipt_to_a_new_package(self):
        self.verify()
        destination = self.folder / 'copy.mp4'
        shutil.copy2(self.path, destination)
        decode_receipt.carry_decode_receipt(self.path, destination)
        self.path = destination
        with patch.object(self.tools, 'encode', wraps=self.tools.encode) as encode:
            self.verify()
        self.assertEqual(encode.call_count, 0)
