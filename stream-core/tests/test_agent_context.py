"""In-memory-sized run fixtures. No decoding or external tools."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
from stream_core import write_json
from stream_core.media_identity import file_identity


class ContextCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / 'run'
        self.src = self.root / 'исходник'
        self.src.write_text('fixture', encoding='utf-8')
        cfg = self.root / 'config.json'
        write_json(cfg, {'ffmpeg': 'mock'})
        self.meta = dict(version=1, run_id='current', format='highlights', owner='lead',
                         source=str(self.src), editing_source=None, source_id=file_identity(self.src), audio_track=0,
                         analysis_track=0, analysis_source=str(self.src), analysis_video_index=1,
                         duration=60, fps='60', config=str(cfg), pts_deltas='large-private-table',
                         config_hash=hashlib.sha256(cfg.read_bytes()).hexdigest())
        self.store('run.json', self.meta)
        self.store('timebase.json', {**self.meta, 'units':'original_seconds', 'audio_rate':48000,
                                    'offset_to_original':0})

    def store(self, name, data):
        path = self.folder / name
        write_json(path, data)
        return path


class Parameters(ContextCase):
    def test_bootstrap_and_fields(self):
        from stream_core.agent_context import parameters
        self.assertEqual(parameters(self.folder, ['channel', 'analysis_track']), {'analysis_track':0})
        self.store('agent-inputs.json',dict(run_id='current',channel='ExampleChannel',footer_file=None,
                                            paths={'events':'events.json'}))
        result=parameters(self.folder,['analysis_source','channel'])
        self.assertEqual(result, {'analysis_source':str(self.src),'channel':'ExampleChannel'})
        self.assertEqual(parameters(self.folder,['paths.events','footer_file']),
                         {'paths.events':'events.json','footer_file':None})
        for key in ('paths','pts_deltas','history'):
            with self.assertRaises(ValueError):
                parameters(self.folder,[key])
        self.store('agent-inputs.json',dict(run_id='old'))
        with self.assertRaises(ValueError):
            parameters(self.folder,['channel'])
        text=(CORE/'references/agents.md').read_text(encoding='utf-8')
        for token in ('fork_turns="none"', 'followup_task', 'до `init`', 'дорожк', 'конфигурац'):
            self.assertIn(token,text)
