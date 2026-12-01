"""Keep each SKILL.md focused: detail belongs in references read on demand."""
from pathlib import Path
import unittest

SKILLS = Path(__file__).resolve().parents[1] / "skills"
MAX_LINES = 150


class SkillBudgetTests(unittest.TestCase):
    def test_skill_files_stay_within_the_line_budget(self):
        for path in sorted(SKILLS.glob("*/SKILL.md")):
            with self.subTest(skill=path.parent.name):
                lines = len(path.read_text(encoding="utf-8").splitlines())
                self.assertLessEqual(lines, MAX_LINES, "move detail into references/ or delete a rule")


if __name__ == "__main__":
    unittest.main()
