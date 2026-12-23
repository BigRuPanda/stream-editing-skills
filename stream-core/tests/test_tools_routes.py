from test_agent_context import ContextCase,CORE
from stream_core import review
import re


class Routes(ContextCase):
    def test_routes_for_five_roles(self):
        base=CORE.parent
        owner=CORE/'references/agents.md'
        guide=owner.read_text(encoding='utf-8')
        self.assertIn('## Инструменты',guide)
        labels=['Техагент','Редактор','Проверяющий выпуска','Художник','Проверяющий шортсов']
        for label in labels:
            path=re.search(r'\['+label+r'\]\(([^)#]+)',guide)[1]
            self.assertIn('agents.md#инструменты',(owner.parent/path).read_text(encoding='utf-8'))
        content=[p.read_text(encoding='utf-8-sig') for d in base.glob('stream-*') for p in d.rglob('*.md')]
        self.assertEqual(sum(text.count('Используй готовые инструменты, когда они подходят') for text in content),1)
        for file in [CORE/'README.md',base/'stream-shorts-v2/references/editorial.md']:
            self.assertIn('agents.md#инструменты',file.read_text(encoding='utf-8-sig'))

    def test_blind_materials(self):
        payload=review.draft_payload(dict(id='scene',version=1,decisions=['hidden']),'draft','cuts',speech='text')
        self.assertEqual(set(payload),{'id','version','draft','cuts','speech'})
