from test_agent_context import ContextCase,CORE
import sys

class Humor(ContextCase):
    def test_public_text_and_caption_timing(self):
        from stream_core.find_profanity import match_key
        sys.path.insert(0,str(CORE.parent/'stream-shorts-v2/scripts'))
        from dialogue import spoken_captions,word_spans
        from rendering import srt_text
        row=[0,1.5,"Вот а#а тут",{"patch":[[1,.5,1.0]]}]
        [shown]=spoken_captions(dict(captions=[row]))
        spans,_=word_spans(shown,[(.25,0,.5,"вот"),(1.25,1,1.5,"тут")],[.25,1.25])
        self.assertEqual([(round(a*60),round(b*60),i) for a,b,i in spans],[(0,30,0),(30,60,1),(60,90,2)])
        self.assertIn((.5,1.,1),spans)
        self.assertIn(shown[2],srt_text(dict(captions=[{'in':0,'out':90,'text':shown[2]}])))
        self.assertIsNone(match_key("писюн",set()))
        rules=(CORE/'references/speech.md').read_text(encoding="utf-8")
        self.assertEqual(rules.count("Летающий писюн"),1)
        for folder,file in [('highlights','editing'),('shorts','publication'),('shorts','effects'),('highlights-with-thumbnails','thumbnails')]:
            text=(CORE.parent/f'stream-{folder}-v2/references/{file}.md').read_text(encoding='utf8')
            if file == 'publication':
                self.assertIn('stream-core/references/metadata.md',text)
                text=(CORE/'references/metadata.md').read_text(encoding='utf8')
            self.assertIn('speech.md#юмор-и-текст',text)
