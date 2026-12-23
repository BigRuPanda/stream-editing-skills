from test_agent_context import ContextCase

class Detail(ContextCase):
    def test_blind_cut(self):
        from stream_core.draft_frames import resolve_draft_frame
        m=dict(fps='60',source_frames=500,container_origin='1',video_base='1/600')
        p=dict(intervals=[[0,60,100,160],[60,90,400,430]],points=[600+10*i for i in range(500) if i!=237])
        self.assertEqual(resolve_draft_frame(p,59,m)['source_frame'],159)
        right=resolve_draft_frame(p,60,m)
        self.assertEqual((right['source_frame'],right['pts']),(400,4600))
        with self.assertRaises(ValueError):resolve_draft_frame(p,90,m)
        self.assertFalse(resolve_draft_frame(dict(p,points=[]),60,m)['exact'])

    def test_missing_first_picture_is_not_an_excluded_picture(self):
        from stream_core.draft_frames import resolve_draft_frame
        m=dict(fps='60',source_frames=500,container_origin='1',video_base='1/600')
        p=dict(intervals=[[0,60,100,160],[60,90,400,430]],points=[600+10*i for i in range(500) if i!=400])
        self.assertFalse(resolve_draft_frame(p,60,m)['exact'])

    def test_neutral_tables(self):
        from stream_core.draft_frames import neutral_tables
        from stream_core.sheets import _cuts
        table=self.folder/'map.tsv'
        table.write_text("draft_in_frame\tdraft_out_frame\tsource_in_frame\tsource_out_frame\tfps\n0\t60\t400\t460\t60\n")
        speech=self.folder/'speech.tsv'
        speech.write_text("draft_in\tdraft_out\tsource_in\tsource_out\tstatus\ttext\n0\t1\t400\t460\tok\tHi\n")
        neutral_tables(table,self.folder)
        for f in (self.folder/'cuts.tsv',speech):
            self.assertNotIn('source_',f.read_text())
            self.assertNotIn('400',f.read_text())
        self.assertEqual(_cuts(self.folder/'cuts.tsv'),[(0,1,0,1)])
