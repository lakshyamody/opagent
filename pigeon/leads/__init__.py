"""Reddit lead lists with Aman's reddit-leads skill, as it runs inside Kestrel (npmiaman/kestrel, kestrel/leads).

The skill (skill/) and its scripts (scripts/) are Kestrel's, unchanged. Reddit is read only through Pigeon's
reader on the VM, over ssh (reader.py), the way the skill has always read it: no Reddit app, no scraping.
"""
from pathlib import Path


def skill_dir() -> Path:
    return Path(__file__).resolve().parent / "skill"
