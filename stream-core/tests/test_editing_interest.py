from test_agent_context import ContextCase,CORE
import re
class Interest(ContextCase):
    def test_message_only(self):
        base=CORE.parent/'stream-highlights-v2'
        txt=(base/'references/finish.md').read_text(encoding='utf8')
        self.assertIn('**Интересность**, **Длительность**',txt)
        icons={n:i for i,a,b in re.findall(r'([🔴🟠🟡🟢🔥]) (\d+)–(\d+)',txt) for n in range(int(a),int(b)+1)}
        self.assertEqual([icons[n] for n in range(1,11)],list("🔴🔴🟠🟠🟡🟡🟢🟢🔥🔥"))
        self.assertEqual(re.findall(r'[🟢🟠] (\d+)/10',txt),['8','3','8'])
        for f in [base/'scripts/finish_run.py',CORE.parent/'stream-shorts-v2/SKILL.md']:
            self.assertNotIn('Интересность',f.read_text(encoding='utf8'))
