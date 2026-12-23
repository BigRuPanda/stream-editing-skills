import sys
from test_agent_context import ContextCase,CORE


class VisualBeats(ContextCase):
    def test_preview_keeps_only_selected_windows(self):
        sys.path.insert(0,str(CORE.parent/'stream-highlights-v2/scripts'))
        from stream_edit import normalized_preview
        info = dict(width=320,height=180,frames=600)
        raw = dict(id='a',keep=[{'in':0,'out':1,'kind':'game'},{'in':6,'out':8,'kind':'game'}])
        clips,frames,cameras = normalized_preview(raw,60,info)
        self.assertEqual(frames,180)
        self.assertEqual([x['in'] for x in clips],[0,360])
        with self.assertRaisesRegex(ValueError, 'Unsupported'):
            normalized_preview(dict(raw,required=[]),60,info)

    def test_removed_root_field_without_run(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from stream_core.metadata import prepare_plan
        sys.path.insert(0,str(CORE.parent/'stream-highlights-v2/scripts'))
        import stream_edit
        episode=dict(id='a',type='game',keep=[{'in':0,'out':2,'kind':'game'}],
                     titles=['A','B','C'],tags=['game'],description='body')
        plan=dict(watch=[],episodes=[episode],required_decisions=[])
        with self.assertRaisesRegex(ValueError,'Unsupported'):
            prepare_plan(plan,{})
        args=SimpleNamespace(plan=self.store('old.json',plan),bundle=self.root/'package',
                             source=self.src,episode=None,audio_track=0,reuse_from=None,audio_library=None)
        with patch.object(stream_edit,'inspect_source',return_value=dict(fps='60',frames=600)):
            with self.assertRaisesRegex(ValueError,'Unsupported'):
                stream_edit.prepare(args,None)
        self.assertFalse(args.bundle.exists())
