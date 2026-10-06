from __future__ import annotations

import pytest

from jobpilot.pipeline.scope import title_in_scope
from jobpilot.pipeline.text import html_to_text


def test_html_to_text_keeps_structure() -> None:
    markup = (
        "<h2>About us</h2><p>We build&nbsp;tools.</p>"
        "<ul><li>Python</li><li>SQL &amp; dbt</li></ul>"
        "<script>track()</script><style>p{}</style><p>Apply now</p>"
    )
    assert (
        html_to_text(markup) == "About us\n\nWe build tools.\n\n• Python\n• SQL & dbt\n\nApply now"
    )


def test_html_to_text_handles_entity_escaped_html() -> None:
    escaped = "&lt;p&gt;Requires 2+ years of experience&lt;/p&gt;&lt;p&gt;Remote&lt;/p&gt;"
    assert html_to_text(escaped, unescape_first=True) == "Requires 2+ years of experience\n\nRemote"


@pytest.mark.parametrize("empty", [None, "", "   ", "<div> </div>"])
def test_html_to_text_empty(empty: str | None) -> None:
    assert html_to_text(empty) is None


@pytest.mark.parametrize(
    ("title", "keywords", "expected"),
    [
        ("Senior Software Engineer, Payments", ["software engineer"], True),
        ("SWE Intern", ["software engineer"], True),  # abbreviation expanded
        ("Forward Deployed Engineer (FDE)", ["fde"], True),
        ("Account Executive", ["software engineer", "product engineer"], False),
        ("Engineering Manager", ["engineer"], False),  # whole words only
        ("Anything at all", [], True),
    ],
)
def test_title_in_scope(title: str, keywords: list[str], expected: bool) -> None:
    assert title_in_scope(title, keywords) is expected
