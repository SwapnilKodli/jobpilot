"""Is a listing within the search at all?

ATS job-board APIs return every opening on a board (Databricks: ~900), not just the
ones matching a search. The manager drops listings whose title matches none of the
search's keywords *before* storing them; they are counted as out of scope, not lost
silently. With no keywords, everything is in scope.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from jobpilot.pipeline.normalize import normalize_title


def title_in_scope(title: str, keywords: Sequence[str]) -> bool:
    if not keywords:
        return True
    norm = normalize_title(title)
    for keyword in keywords:
        phrase = normalize_title(keyword)
        if phrase and re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", norm):
            return True
    return False
