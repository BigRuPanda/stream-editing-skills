from unittest.mock import patch
from test_agent_context import ContextCase

class ChatSources(ContextCase):
    def test_log_only(self):
        from stream_core.chat import match_chat, viewer_bursts
        log=self.store('viewers.json',{'messages':[{'time':36},{'time':35}]})
        self.assertEqual(viewer_bursts(None,[(0,60)]),[])
        bursts=viewer_bursts(log,[(30,45)])
        self.assertEqual([(b['kind'],b['start'],b['end']) for b in bursts],[('chat_burst',35,36)])
        game=dict(source_id=self.meta['source_id'],offset=1,messages=[dict(time=1,text='готов')])
        doc=dict(source=str(self.src),audio_track=0,segments=[dict(start=2,end=3,text='привет')])
        region={'in':0,'out':5,'screen':'game','mode':'none','confirmed':True,'chat':[0,.6,.4,.3]}
        def match(game=None,region=region):
            return match_chat(self.folder,(1,4),[region],doc,game)
        with patch("subprocess.Popen",side_effect=AssertionError('unexpected media access')):
            data=match(game)[0]
            self.assertEqual(data['log'],['готов'])
            self.assertEqual(data['text_spoken'],'привет')
            self.assertEqual(match()[0]['status'],'unclear')
            self.assertNotIn('готов',str(match(dict(game,source_id='other'))))
            self.assertEqual(match(game,dict(region,screen='desktop')),[])
            self.assertEqual(match(game,dict(region,confirmed=False)),[])
