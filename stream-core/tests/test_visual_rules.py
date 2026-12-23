import unittest
from pathlib import Path


class VisualRules(unittest.TestCase):
    def test_reaction_rules(self):
        root = Path(__file__).resolve().parents[2]
        def doc(path):
            return (root/path).read_text(encoding="utf-8").lower()
        editing = doc("stream-highlights-v2/references/editing.md")
        zoom = editing.split("## зумы по событию", 1)[1].split("\n## ", 1)[0]
        default = "на каждой читаемой смешной реакции"
        self.assertNotIn(default, zoom)
        self.assertIn("предпочти его", zoom)
        self.assertNotIn("привычн", zoom)
        self.assertIn("неясно", zoom)
        self.assertIn("умеренным", zoom)
        for cue in ("подач", "выразительн", "повтор", "самостоятельн", "фоновый смех"):
            self.assertIn(cue, zoom)
        for path in ("SKILL.md", "references/parallel.md"):
            self.assertNotIn(default, doc("stream-highlights-v2/" + path))
        self.assertRegex(zoom, r"коротк\w* и тих\w*")
        self.assertRegex(zoom, r"улыб\w* [^.]*не требуют")
        self.assertRegex(zoom, r"один (?:зум|крупный план)[^\n]*пауз")
        self.assertRegex(zoom, r"полн\w* масштаб[^.]*до [^.]*после")
        self.assertRegex(zoom, r"анимаци[^.]*запас|запас[^.]*анимаци")
        self.assertRegex(zoom, r"[Пп]лавн[^.]*всех (?:зумов|приближений)")
        self.assertIn("#склейка-внутри-сценки", zoom)
        self.assertIn("поясняющие надписи", doc("stream-core/references/visual.md"))
        self.assertIn("#визуальный-отбор", doc("stream-shorts-v2/references/editorial.md"))

    def test_retention(self):
        base = Path(__file__).resolve().parents[2] / "stream-highlights-v2"
        editing = (base / "references/editing.md").read_text("utf-8")
        self.assertIn("## Темп выпуска", editing)
        tempo = editing.split("## Темп выпуска", 1)[1].split("\n## ", 1)[0].lower()
        self.assertNotIn("исходно сохраняй всю сессию", tempo)
        self.assertIn("по обе стороны", tempo)
        self.assertNotIn("когда они не двигают историю матча или игры", tempo)
        self.assertNotIn("при сомнении оставляй", tempo)
        for text in ("закулись", "однообраз", "не задавай целевую длительность"):
            self.assertIn(text, tempo)
        self.assertIn("расшифровку всех вырезов", (base / "references/parallel.md").read_text("utf-8"))
        for path in ("SKILL.md", "references/editing.md", "references/parallel.md"):
            text = (base / path).read_text("utf-8")
            self.assertIn("#темп-выпуска", text)
            self.assertNotIn("#темп-игры", text)

    def test_independent_editorial_review(self):
        skill = Path(__file__).resolve().parents[2] / "stream-highlights-v2"
        route = (skill / "references/parallel.md").read_text("utf-8")
        editor, review = route.split("## Редактор выпуска", 1)[1].split("## Проверка черновика", 1)
        blind, comparison = review.split("После фиксации находок", 1)
        for stage in (editor, blind):
            self.assertIn("editing.md#проверка-сцены", stage)
        rules = (skill / "references/editing.md").read_text("utf-8")
        scene = rules.split("## Проверка сцены", 1)[1].split("\n## ", 1)[0]
        for link in ("#темп-выпуска", "#зумы-по-событию"):
            self.assertIn(link, scene)
        self.assertIn("весь черновик", blind)
        self.assertNotIn("preview-zoom", blind)
        self.assertNotIn("все уместные крупные планы", blind)
        self.assertRegex(blind, r"самостоятельно [^.]*таймкод")
        self.assertIn("plan.md#пробы-приближений", comparison)
        self.assertIn("промежутки", comparison)
        self.assertRegex(comparison, r"редких или частых зумах [^.]*фон вебки")
        self.assertRegex(comparison, r"Проверяющий [^.]*свои находки и все [^.]*карты")
        shared = (skill.parent / "stream-core/references/visual.md").read_text("utf-8")
        webcam = shared.split("## Просмотр вебки", 1)[1].split("\n## ", 1)[0]
        self.assertIn("panels", webcam)
        self.assertIn("последовательно", webcam)
        self.assertIn("review-window", shared)
        self.assertNotIn("--media $draft", shared)
        self.assertIn("партиями", comparison)
        self.assertIn("рабочей копии", comparison)
        self.assertNotIn("всем замечаниям с картой и пробами", comparison)
        self.assertIn("128–192", webcam)
        self.assertNotIn("обеих версий preview-zoom", shared)
        self.assertIn("1 кадр/с", webcam)
        self.assertNotIn("128–192", route)
        self.assertIn("### Решения перед сборкой", comparison)
        self.assertIn("agents.md#замечания", comparison)
        entry = (skill / "SKILL.md").read_text("utf-8")
        self.assertLess(entry.index("parallel.md#решения-перед-сборкой"), entry.index("`build`"))

    def test_review_decisions_cover_proposal_changes(self):
        skill = Path(__file__).resolve().parents[2] / "stream-highlights-v2"
        route = (skill / "references/parallel.md").read_text("utf-8")
        decisions = route.split("### Решения перед сборкой", 1)[1].split("\n## ", 1)[0].lower()
        self.assertIn("agents.md#замечания", decisions)
        self.assertIn("README.md#команда-remarks", route)
        self.assertIn("самостоятельную сценку", decisions)
        self.assertIn("до сборки", decisions)
        self.assertRegex(decisions, r"редактор [^.]*по умолчанию принима")
        for action in ("редактор меняет", "проверяющий отзывает"):
            self.assertRegex(decisions, action + r"[^.]*причин[^.]*той же строке")
        self.assertRegex(decisions, r"ведущий сверяет [^.]*всем замечаниям")
        self.assertIn("возвращает выпуск на доработку", decisions)

    def test_zoom_subject(self):
        root = Path(__file__).resolve().parents[2]
        def doc(path):
            return (root/path).read_text('utf-8')
        visual = doc('stream-core/references/visual.md')
        editing = doc('stream-highlights-v2/references/editing.md')
        effects = doc('stream-shorts-v2/references/effects.md')
        plan = doc('stream-highlights-v2/references/plan.md')
        self.assertIn("## Цель приближения", visual)
        self.assertIn("не приближай экран просто ради динамики", visual.lower())
        for text in (editing, effects):
            self.assertIn("#цель-приближения", text)
        self.assertIn("на весь экран", editing.lower())
        self.assertIn("отдельную вебку никогда не увеличивай", effects.lower())
        self.assertIn("exit: 0", plan)
        self.assertIn("enter: 0", plan)

    def test_one_review_log(self):
        root = Path(__file__).resolve().parents[2]
        agents = (root/'stream-core/references/agents.md').read_text('utf-8')
        self.assertIn('Таймкод | Замечание | Решение', agents)
        self.assertIn("шортс", agents.split("remarks.md")[0].split("## Замечания")[1].lower())
        self.assertNotIn('remarks.md` на выпуск', agents)
        self.assertIn('## Команда remarks', (root/'stream-core/README.md').read_text('utf-8'))
        self.assertNotIn('remarks.json', (root/'stream-shorts-v2/references/boundaries.md').read_text('utf-8'))
        for rel in ('stream-highlights-v2/references/parallel.md', 'stream-shorts-v2/references/boundaries.md'):
            route = (root/rel).read_text('utf-8').lower()
            self.assertNotIn('журнал правок зумов', route)
            self.assertIn('agents.md#замечания', route)

    def test_virtual_route_and_single_policy(self):
        root=Path(__file__).resolve().parents[2]
        long=root/'stream-highlights-v2'
        all_rules=[p.read_text('utf-8') for skill in (long,root/'stream-core',root/'stream-highlights-with-thumbnails-v2')
                   for p in skill.rglob('*.md')]
        text='\n'.join(all_rules)
        for line in ('Увеличивай вебку на выразительных реакциях','За каждую карту выпуска','Заноси предложения партиями'):
            self.assertEqual(text.count(line),1,line)
        for old in ('Проверь короткий фрагмент перед многочасовой обработкой','перед длинным запуском проверь путь сборки',
                    'сохраняет все оставленные кадры выпуска в `draft.mp4`'):
            self.assertNotIn(old,text)
        plan=(long/'references/plan.md').read_text('utf-8')
        for option in ('assemble-plan','--context','--windows','review-draft','--submit'):
            self.assertIn(option,plan)
