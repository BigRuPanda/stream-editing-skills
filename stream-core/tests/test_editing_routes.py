from test_agent_context import ContextCase,CORE
from pathlib import Path
import subprocess,sys,re
class Routes(ContextCase):
    def test_ready_handoff(self):
        def read(path):
            return path.read_text(encoding="utf-8-sig")
        root=CORE.parent
        agents=read(CORE/'references/agents.md')
        self.assertIn('fork_turns="none"',agents)
        self.assertIn('followup_task',agents)
        self.assertIn('Не опрашивай',agents)
        self.assertIn('Не дублируй',agents)
        self.assertIn('одну согласованную правку',agents)
        self.assertIn('дефект с таймкодом',agents)
        self.assertIn('32',read(root/'stream-highlights-v2/references/parallel.md'))
        self.assertIn('дважды',read(root/'stream-shorts-v2/SKILL.md'))
        self.assertIn('одного художника',read(root/'stream-highlights-with-thumbnails-v2/SKILL.md'))
        for p in (CORE,root/'stream-shorts-v2',root/'stream-highlights-v2',root/'stream-highlights-with-thumbnails-v2'):
            for md in p.rglob('*.md'):
                for link in re.findall(r'\]\(([^ )]+\.md)(?:#[^)]*)?\)',read(md)):
                    if '://' not in link:self.assertTrue((md.parent/link).is_file(),link)
        for folder,file,cmd,flags in [('highlights','stream_edit','review-draft','--submit --roles --json --expected'),
                ('shorts','shorts','audit','--submit --roles --only'),('shorts','shorts','build','--decision --owner'),
                ('highlights','stream_edit','build','--decision --owner'),
                ('highlights-with-thumbnails','thumbnails','finish','--analysis-run --id'),
                ('highlights','finish_run','report','--id --keep-ref')]:
            script=root/f'stream-{folder}-v2/scripts'/(file+'.py')
            helptext=subprocess.check_output([sys.executable,'-B',script,cmd,'--help'],encoding='utf8')
            for flag in flags.split():self.assertIn(flag,helptext)
