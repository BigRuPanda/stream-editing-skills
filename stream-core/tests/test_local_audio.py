from test_agent_context import ContextCase
from unittest.mock import patch
from types import SimpleNamespace
from stream_core import events,measure,read_json
import subprocess,sys

def muted(cmd,*args,**kw):
    if '-map' not in cmd or cmd[cmd.index('-map')+1]!='0:a:0':
        raise AssertionError(str(cmd))
    return SimpleNamespace(stdout=bytes(2*int(cmd[cmd.index('-ac')+1])*round(16000*float(cmd[cmd.index('-t')+1]))))

class LocalAudio(ContextCase):
    def test_two_ends_only(self):
        self.assertEqual(events.edge_windows([30,530],600),[(27.5,32.5),(527.5,532.5)])
        self.assertEqual(events.edge_windows([1,3],4),[(0,4)])
        with patch.object(measure,'run_tool',side_effect=muted) as audio:
            a=events.prepare_events(self.folder,[5,50],None)
            self.assertEqual(len(read_json(a)['ranges']),2)
            self.assertEqual(audio.call_count,2)
            self.assertEqual(events.prepare_events(self.folder,[5,50],None),a)
            self.assertEqual(audio.call_count,2)
            self.assertNotEqual(events.prepare_events(self.folder,[5,25],None),a)
            self.assertEqual(audio.call_count,3)
            with self.assertRaises(ValueError):events.local_events(self.folder,[(0,40),(40,60)])
            self.assertEqual(audio.call_count,3)

    def test_overlap_and_freshness(self):
        with patch.object(measure,'run_tool',side_effect=muted) as audio:
            a=events.prepare_events(self.folder,[9,10],None)
            self.assertEqual(audio.call_count,1)
            other=self.store('events.json',dict(run_id='current',source=str(self.src),audio_track=1,timeline=[]))
            with self.assertRaises(ValueError):events.prepare_events(self.folder,[9,10],other)
        with patch.object(measure,'run_tool',return_value=SimpleNamespace(stdout=b'')):
            with self.assertRaises(ValueError):events.prepare_events(self.folder,[40],None)

    def test_shorter_audio_end(self):
        # Original with a known track boundary before video EOF.
        self.meta.update(audio_offset=0,audio_duration='899/15')
        self.store('run.json',self.meta)
        self.store('timebase.json',dict(self.meta,units='original_seconds',audio_rate=48000,offset_to_original=0))
        def actual(cmd):
            at=float(cmd[cmd.index('-ss')+1])
            length=min(899/15-at,float(cmd[cmd.index('-t')+1]))
            return SimpleNamespace(stdout=bytes(4*round(16000*length)))
        with patch.object(measure,'run_tool',side_effect=actual):
            doc=read_json(events.prepare_events(self.folder,[60],None))
        self.assertAlmostEqual(doc['ranges'][-1]['out'],899/15)
