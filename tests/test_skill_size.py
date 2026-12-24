"""Agents read SKILL.md on every use and a channel's file before its first command, so both stay short."""
from pathlib import Path

import pytest

SKILL = Path(__file__).parents[1] / "skills" / "research-sources"
LIMITS = {"SKILL.md": 1850, "references/x.md": 1700, "references/reddit.md": 1000}
CHANNEL_LIMIT = 700


@pytest.mark.parametrize("path", sorted(SKILL.rglob("*.md")), ids=lambda path: path.stem)
def test_skill_page_stays_short(path):
    name = path.relative_to(SKILL).as_posix()
    limit = LIMITS.get(name, CHANNEL_LIMIT)
    words = len(path.read_text(encoding="utf-8").split())
    assert words <= limit, (
        f"{name} is {words} words (limit {limit}). Cut what the output, --help or another page already says. "
        "Keep account limits and stop rules. Raise the limit only for a rule that cannot fit."
    )
