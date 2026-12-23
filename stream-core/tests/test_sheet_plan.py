from media_fixture import MediaFixture, CONFIG
from stream_core.sheets import render_pages
from stream_core import read_json
from PIL import Image


class Pages(MediaFixture):
    def test_independent_sampling(self):
        src=self.media(30)
        def run(hz):
            return render_pages(CONFIG,src,0,dict(columns=2,rows=2,cell=[80,45],adaptive=False,
                windows=[{'in':0,'out':4,'hz':hz,'crop':[0,0,80,40]}]),self.root/str(hz))
        slow,fast=run(.5),run(2)
        self.assertEqual([len(slow),len(fast)],[2,8])
        self.assertEqual(fast[0]['actual'],0)
        self.assertEqual(len({x['page'] for x in fast}),2)
        with Image.open(self.root/'2'/fast[0]['page']) as sheet:
            self.assertEqual(sheet.width,160)

    def test_vfr_boundary(self):
        src=self.media(30,variable=True)
        cuts=self.root/'cuts.tsv'
        cuts.write_text("draft_in\tdraft_out\tsource_in\tsource_out\n00:00.000\t00:01.333\t00:00.000\t00:01.333\n00:01.333\t00:08.000\t00:11.333\t00:18.000\n")
        win={'in':40/30,'out':42/30,'hz':1}
        plan={'windows':[win],'cuts':str(cuts)}
        rows=render_pages(CONFIG,src,0,plan,self.root/'vfr')
        self.assertAlmostEqual(rows[0]['actual'],41/30,places=4)
        self.assertAlmostEqual(rows[0]['source_time'],10+41/30,places=4)
        win.update(mode='exact',required=True)
        with self.assertRaisesRegex(ValueError,'mandatory'):
            render_pages(CONFIG,src,0,plan,self.root/'strict')

    def test_exact_join_at_frame_one(self):
        from stream_core.sheets import _cuts
        cuts=self.root/'exact.tsv'
        cuts.write_text("draft_in draft_out source_in source_out fps draft_in_frame draft_out_frame source_in_frame source_out_frame\n"
                        "0 0.017 0 0.017 60 0 1 0 1\n0.017 1.000 3.000 3.983 60 1 60 180 239\n".replace(" ","\t"))
        self.assertEqual(_cuts(cuts)[1][0],1/60)
