from unittest.mock import patch

from test_agent_context import ContextCase
from stream_core import measure


class Measurements(ContextCase):
    def test_cache_io_failures_preserve_measurement_rows(self):
        run = self.folder
        manifest = dict(self.meta,analysis_audio_index=0)
        settings = {'algorithm': 'test_rows_v1'}
        temporary_file = measure.tempfile.NamedTemporaryFile
        calls = []

        def collect(metadata):
            calls.append(True)
            yield 1
            yield 2
            metadata['complete'] = True

        def rows():
            return list(measure.measurement_rows(run, manifest, (0, 4), settings, collect, {}))

        for operation in ('write', 'flush'):
            with self.subTest(operation=operation):
                def failing_file(*args, **kwargs):
                    file = temporary_file(*args, **kwargs)
                    original = getattr(file, operation)

                    def fail(*items):
                        if operation == 'flush' or items == (b'[2]\n',):
                            raise OSError('cache I/O failed')
                        return original(*items)

                    setattr(file, operation, fail)
                    return file

                with patch.object(measure.tempfile, 'NamedTemporaryFile', side_effect=failing_file):
                    self.assertEqual(rows(), [1, 2])
                self.assertEqual(list((run / 'measurements').iterdir()), [])

        def failing_replay(*_):
            yield 1
            raise OSError('read failed after first cached row')

        with patch.object(measure, '_replay_measurement', failing_replay):
            self.assertEqual(rows(), [1, 2])
        self.assertEqual(len(calls), 3)
        self.assertEqual(rows(), [1, 2])
        self.assertEqual(len(calls), 3)

        def failing_decoder(_):
            yield 1
            raise OSError('decoder failed')

        with patch.object(measure.tempfile, 'NamedTemporaryFile', side_effect=PermissionError('read-only')):
            with self.assertRaisesRegex(OSError, 'decoder failed'):
                list(measure.measurement_rows(run, manifest, (0, 3), settings, failing_decoder, {}))

    def test_key_covers_source_revision_and_settings(self):
        run = dict(run_id='run', config_hash='config', analysis_source='/source', source_id=['revision', 1],
                   analysis_video_index=1, analysis_audio_index=0, analysis_track=0, fps='60', pts_digest='clock')
        span = (1, 4)
        settings = dict(algorithm='local-levels-1', grid=[16000,.125,30], channels=2, filters='aresample')
        key = measure.measurement_key(run, span, settings)
        for field, value in dict(run_id='other', config_hash='different', analysis_source='/other',
                                 source_id=['revision', 2], analysis_video_index=2, analysis_audio_index=3,
                                 analysis_track=1, fps='30', pts_digest='other').items():
            with self.subTest(field=field):
                self.assertNotEqual(key, measure.measurement_key(dict(run, **{field: value}), span, settings))
        self.assertNotEqual(key, measure.measurement_key(run, (1, 5), settings))
        for field, value in dict(algorithm='local-levels-2', grid=[16000,.25,30], channels=1,
                                 filters='different').items():
            with self.subTest(field=field):
                self.assertNotEqual(key, measure.measurement_key(run, span, dict(settings, **{field: value})))
