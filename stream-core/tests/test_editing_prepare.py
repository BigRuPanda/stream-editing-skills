from test_tools_evidence import EvidenceFixture
from stream_core import materials as m, read_json
from pathlib import Path
from unittest.mock import Mock

class Prepare(EvidenceFixture):
    def test_declared_map_only(self):
        from stream_core.workflow import prepare_review
        def episode(key,i):return dict(id=key,keep=[{'in':i,'out':i+2,'kind':'talk'}])
        plan=self.store('draft.json',dict(episodes=[episode('one',1),episode('b',10),episode('c',15)],shared=[]))
        def adapter(snapshot):
            self.assertEqual(len(read_json(Path(snapshot['path']))['episodes']),3)
            return dict(action='prepared',pending=[],attempt='test')
        def submit(file,expected=None,roles=None):
            return prepare_review(self.folder,'one',file,owner='lead',expected=expected,roles=roles,adapter=adapter)
        result=submit(plan)
        first=result['work_ref']
        again=submit(plan,first)
        self.assertEqual(again['work_ref'],first)
        override=self.store('new.json',dict(episode('one',1),mix_gain_db=-2))
        current=submit(override,first)
        self.assertNotEqual(first,current['work_ref'])
        self.assertNotIn('next_command',current)
        self.assertEqual(list(m.inputs(self.folder)['materials']['selected']),['one'])
        with self.assertRaises(ValueError):submit(plan,first)
        with self.assertRaises(ValueError):submit(plan,current['work_ref'],dict(base_version=-1))
        self.assertEqual(m.lookup(self.folder,'one','work')['ref'],current['work_ref'])
        self.assertEqual(read_json(self.folder/'roles.json')['version'],0)
