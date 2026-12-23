from pathlib import Path
import unittest
class Routes(unittest.TestCase):
    def test_owner(self):
        root=Path(__file__).resolve().parents[2]
        long=(root/'stream-highlights-v2/SKILL.md').read_text(encoding='utf8')
        shared=(root/'stream-core/README.md').read_text(encoding='utf8')
        self.assertIn('analyze --run',shared)
        self.assertIn('build --run',shared)
        self.assertNotIn('Сразу запусти технического',long)
        self.assertIn('ready',long)
        self.assertIn('технический агент опционален',(root/'stream-core/references/agents.md').read_text(encoding='utf8').lower())
