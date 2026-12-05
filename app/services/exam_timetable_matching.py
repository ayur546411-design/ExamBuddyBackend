"""
Matches timetable branches (as printed in the university's exam timetable) to
rows in `departments`. Pure functions, no DB or ORM imports, so the Alembic
seed migration can use them too.
"""
import re
from typing import Iterable, Optional, Sequence, Tuple

# branch_key -> names/codes a department row may use for that branch.
BRANCH_ALIASES = {
    "IT": ["information technology", "it"],
    "CSE": ["computer science & engineering", "computer science and engineering", "cse", "cs"],
    "ECE": ["electronics & communication engineering", "electronics and communication engineering",
            "electronics & communication", "ece", "ec"],
    "CE": ["civil engineering", "civil", "ce"],
    "IPE": ["industrial & production engineering", "industrial and production engineering",
            "industrial & production", "ipe", "ip"],
    "CHE": ["chemical engineering", "chemical", "che", "ch"],
    "ME": ["mechanical engineering", "mechanical", "me"],
    "EE": ["electrical engineering", "electical engineering", "electrical", "ee"],
    "AVFX": ["animation and vfx", "animation & vfx", "vfx and animation", "vfx & animation", "vfx", "avfx", "av"],
    "AIDS": ["artificial intelligence and data science", "artificial intelligence & data science",
             "ai&ds", "ai & ds", "aids", "ai-ds", "ad"],
}


def normalize(value: Optional[str]) -> str:
    text = (value or "").lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


# Words around a branch name in department rows, e.g. "Department of Information
# Technology", "B.Tech. VFX & Animation", "Electrical Engineering Branch".
_NAME_PREFIXES = ("department of ", "dept of ", "b tech ", "btech ")
_NAME_SUFFIXES = (" branch", " department", " dept")


def department_name_key(value: Optional[str]) -> str:
    text = normalize(value)
    changed = True
    while changed:
        changed = False
        for p in _NAME_PREFIXES:
            if text.startswith(p):
                text, changed = text[len(p):], True
        for sfx in _NAME_SUFFIXES:
            if text.endswith(sfx):
                text, changed = text[: -len(sfx)], True
    return text


def match_department(branch_key: str, departments: Iterable[Tuple[str, str, Optional[str]]]) -> Optional[str]:
    """
    departments: (id, name, code) tuples. Returns the matching department id,
    or None when no department, or more than one, matches.
    Names are compared first; codes only when no name matches.
    """
    aliases = {normalize(a) for a in BRANCH_ALIASES.get(branch_key, [])}
    if not aliases:
        return None
    rows: Sequence = list(departments)
    by_name = [d[0] for d in rows if department_name_key(d[1]) in aliases]
    if len(by_name) == 1:
        return by_name[0]
    if len(by_name) > 1:
        return None
    by_code = [d[0] for d in rows if d[2] and normalize(d[2]) in aliases]
    return by_code[0] if len(by_code) == 1 else None
