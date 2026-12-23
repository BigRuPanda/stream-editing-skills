from test_agent_context import ContextCase
from stream_core import read_json
from unittest.mock import patch
from PIL import Image
from stream_core.frames import FrameResult
from stream_core.sample_sheets import sample_groups, render_samples


class SampleSheets(ContextCase):
    def setUp(self):
        super().setUp()
        self.movie=self.folder/'samples.mp4'
        self.movie.write_bytes(b'local sample')
        self.changes = dict(version=3, fps='60', cuts=[[0,1],[3,4]])
        self.table = self.folder/'samples.tsv'
        self.header = 'kind edge version sample_in sample_out draft_in draft_out source_in source_out'
        self.table.write_text(('\n'.join([self.header,
            'clip 1 3 0 20 40 60 40 60', 'clip 1 3 20 40 60 80 180 200',
            'separator 2 3 40 100', 'clip 2 3 100 120 100 120 220 240'])
            .replace(' ', '\t')),encoding='utf-8')

    def test_pair_and_end(self):
        pair, end = sample_groups(self.table,self.changes)
        self.assertEqual([p["draft_frame"] for p in pair],[59,60])
        self.assertEqual([p["sample_frame"] for p in pair],[19,20])
        self.assertEqual([p["sample_frame"] for p in end],[119])
        with self.assertRaises(ValueError):
            sample_groups(self.table,dict(self.changes,version=4))
        with self.assertRaises(ValueError):
            sample_groups(self.table,dict(self.changes,cuts=[[0,1],[2,3]]))

    def test_missing_side(self):
        self.table.write_text('\n'.join(self.table.read_text().splitlines()[:2]))
        with self.assertRaises(ValueError):
            sample_groups(self.table,self.changes)

    def proof(self):
        from stream_core.review import evidence_digest
        from stream_core.draft_changes import stamp
        changes=dict(self.changes,attempt='attempt1',run_id=self.meta['run_id'],id='one')
        folder='review/one/3/attempt1/'
        path=self.store(folder+'changes.json',changes)
        files=[dict(path=str(p.resolve()),sha256=stamp(p)) for p in (self.movie,self.table)]
        self.store(folder+'proof.json',dict(changes=evidence_digest(changes),proofs=[dict(files=files,covered=[1,2])]))
        return path

    def test_wrong_sample_not_decoded(self):
        plan=dict(samples=dict(table=str(self.table),changes=str(self.proof())))
        other=self.folder/'wrong.mp4'
        other.write_bytes(b'changed')
        for p in (other,self.movie):
            if p==self.movie:
                self.movie.write_bytes(b'changed')
            with patch('stream_core.sample_sheets.read_many',side_effect=AssertionError('decoded a foreign sample')):
                with self.assertRaisesRegex(ValueError,'sample.*proof'):
                    render_samples(self.folder,p,0,plan,self.folder/'forbidden',jobs=1)
            self.assertFalse((self.folder/'forbidden').exists())

    def test_page(self):
        path = self.proof()
        plan = dict(samples=dict(table=str(self.table),changes=str(path)),rows=1,columns=1)
        def decode(run,media,stream,requests,**kwargs):
            for r in reversed(requests):
                img = Image.new("RGB",(640,360),'red' if r.t<1/3 else 'blue')
                yield FrameResult(r.id,r.t,r.t,img)
        dest=self.folder/'sheets'
        with patch('stream_core.sample_sheets.read_many',side_effect=decode):
            render_samples(self.folder,self.movie,0,plan,dest,jobs=1)
        doc=read_json(dest/'pages.json')
        pair=doc['frames'][:2]
        self.assertEqual([p['sample_frame'] for p in doc['frames']],[19,20,119])
        self.assertEqual(len({p["page"] for p in pair}),1)
        with Image.open(dest/pair[0]['page']) as img:
            self.assertEqual(img.size,(1280,386))
            self.assertGreater(img.getpixel((310,180))[0],220)
            self.assertGreater(img.getpixel((950,180))[2],220)
        self.assertNotEqual(doc['frames'][2]['page'],pair[0]['page'])

    def test_new_material_in_reel(self):
        changes=dict(self.changes,coverage=dict(unseen=[[50,60],[70,72],[80,85]]))
        groups=sample_groups(self.table,changes)
        self.assertEqual([[p['sample_frame'] for p in g] for g in groups],[[10],[19,20],[30],[119]])

    def test_unseen_on_boundary_not_duplicated(self):
        changes=dict(self.changes,coverage=dict(unseen=[[59,61]]))
        groups=sample_groups(self.table,changes)
        self.assertEqual([p['draft_frame'] for g in groups for p in g],[59,60,119])
