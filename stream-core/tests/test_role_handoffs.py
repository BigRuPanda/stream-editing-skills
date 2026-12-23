from pathlib import Path
import re
import unittest

ROOT=Path(__file__).resolve().parents[2]
CORE=ROOT/'stream-core'
S=ROOT/'stream-shorts-v2'
L=ROOT/'stream-highlights-v2'
T=ROOT/'stream-highlights-with-thumbnails-v2'
RULE=CORE/'references/agents.md'


def read(path):
    return path.read_text(encoding='utf-8-sig')


class HandOffs(unittest.TestCase):
    def test_clean_routes(self):
        for caller in [S/'SKILL.md',L/'SKILL.md',T/'SKILL.md',L/'references/parallel.md',S/'references/boundaries.md']:
            with self.subTest(path=caller.name):
                self.assertIn('stream-core/references/agents.md#чистый-старт',read(caller))
        routes=[(L/'references/parallel.md','Редактор выпуска'),(L/'references/parallel.md','Проверка черновика'),
                (L/'references/parallel.md','Диагностика'),
                (S/'references/boundaries.md','Независимый проверяющий'),
                (T/'references/thumbnails.md','Карточка выпуска')]
        for file,title in routes:
            anchor=title.lower().replace(' ','-')
            self.assertIn('## '+title,read(file))
            self.assertIn(file.relative_to(ROOT).as_posix()+'#'+anchor,read(RULE))

    def test_resume_and_replacement(self):
        rules=read(RULE)
        self.assertIn('followup_task',rules)
        self.assertIn('сообщи пользователю',rules)
        self.assertIn('предложи пользователю выбрать',rules)
        self.assertIn('разрешённого этапа',rules)
        self.assertIn('исключи дубль',rules)
        p=read(L/'references/parallel.md')
        self.assertIn('При замене до фиксации',p)
        self.assertLess(p.index('нейтральное задание'),p.index('После фиксации находок'))
        self.assertIn('черновика',p)

    def test_single_owner(self):
        profiles=[f.parents[1] for f in ROOT.glob('*/references/channel.json')]
        files=[p for d in [CORE,S,L,T,*profiles]
               for p in d.rglob('*.md')]
        text=[read(p) for p in files]
        self.assertEqual(sum(s.count('fork_turns="none"') for s in text),1)
        self.assertEqual(sum(s.count('Отдельного агента по спикерам нет') for s in text),1)
        self.assertNotIn('fork_turns="all"',''.join(text))
        for p in files:
            for dest in re.findall(r'\]\(([^)#]+\.md)(?:#[^)]*)?\)',read(p)):
                if 'agents.md' in dest:
                    self.assertEqual((p.parent/dest).resolve(),RULE)
