"""The skill served at recordstick.com/skill.md and in recordstick-skill.zip matches skills/recordstick/SKILL.md."""
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = (ROOT / "skills" / "recordstick" / "SKILL.md").read_bytes()


def test_site_copy_matches():
    assert (ROOT / "site" / "skill.md").read_bytes() == SKILL, "run: cp skills/recordstick/SKILL.md site/skill.md"


def test_zip_matches():
    with zipfile.ZipFile(ROOT / "site" / "recordstick-skill.zip") as z:
        assert z.read("recordstick/SKILL.md") == SKILL, "rebuild site/recordstick-skill.zip from skills/"
