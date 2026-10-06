"""Deterministic text normalization used by deduplication, scoring and config validation.

Everything here is pure: same input, same output, no I/O. When a value cannot be
determined, the functions return ``None``/empty rather than guessing.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from itertools import pairwise
from typing import Final
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# --------------------------------------------------------------------------- text


def fold(text: str) -> str:
    """Unicode-normalize, casefold and collapse whitespace."""
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"\s+", " ", text).strip()


_PUNCT_KEEP_TECH: Final = re.compile(r"[^\w\s+#.]")  # keep c++, c#, .net, node.js


def _tokens(text: str) -> list[str]:
    text = fold(text).replace("&", " and ")
    text = _PUNCT_KEEP_TECH.sub(" ", text)
    # A dot is only meaningful inside a token (node.js, .net); strip sentence dots.
    tokens = [t.strip(".") if t not in {".net"} else t for t in text.split()]
    return [t for t in tokens if t]


# ------------------------------------------------------------------------ company

_LEGAL_SUFFIXES: Final = (
    ("private", "limited"),
    ("pvt", "ltd"),
    ("pte", "ltd"),
    ("pvt",),
    ("ltd",),
    ("limited",),
    ("inc",),
    ("incorporated",),
    ("llc",),
    ("llp",),
    ("corp",),
    ("corporation",),
    ("gmbh",),
    ("plc",),
    ("co",),
)


def normalize_company_name(name: str) -> str:
    """``"Acme Technologies Pvt. Ltd."`` -> ``"acme technologies"``."""
    tokens = [t for t in re.sub(r"[^\w\s]", " ", fold(name).replace("&", " and ")).split() if t]
    changed = True
    while changed and len(tokens) > 1:
        changed = False
        for suffix in _LEGAL_SUFFIXES:
            n = len(suffix)
            if len(tokens) > n and tuple(tokens[-n:]) == suffix:
                tokens = tokens[:-n]
                changed = True
                break
    return " ".join(tokens)


# -------------------------------------------------------------------------- title

_TITLE_ABBREVIATIONS: Final[Mapping[str, tuple[str, ...]]] = {
    "sr": ("senior",),
    "snr": ("senior",),
    "jr": ("junior",),
    "swe": ("software", "engineer"),
    "engg": ("engineering",),
    "mgr": ("manager",),
    "intl": ("international",),
}
_ROMAN: Final = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5"}


def normalize_title(title: str) -> str:
    """Lowercase, expand common abbreviations, roman level numerals -> digits."""
    raw = _tokens(title)
    out: list[str] = []
    for i, tok in enumerate(raw):
        if tok in _TITLE_ABBREVIATIONS:
            out.extend(_TITLE_ABBREVIATIONS[tok])
        elif tok in _ROMAN and i > 0:  # "Engineer II"; a leading "I" is not a level
            out.append(_ROMAN[tok])
        else:
            out.append(tok)
    return " ".join(out)


_LEVEL_TOKENS: Final[Mapping[str, str]] = {
    "intern": "intern",
    "interns": "intern",
    "internship": "intern",
    "trainee": "intern",
    "apprentice": "intern",
    "fresher": "new_grad",
    "graduate": "new_grad",
    "grad": "new_grad",
    "junior": "junior",
    "intermediate": "mid",
    "mid": "mid",
    "entry": "junior",
    "senior": "senior",
    "staff": "staff",
    "principal": "principal",
    "lead": "lead",
    "head": "head",
    "director": "director",
    "vp": "vp",
}
_ROLE_NOUNS: Final = frozenset(
    {"engineer", "developer", "scientist", "analyst", "designer", "manager", "sde", "associate"}
)


def extract_levels(normalized_title: str) -> frozenset[str]:
    """Seniority markers in a normalized title. Two titles with different sets are
    different openings, however similar the rest of the text is."""
    tokens = normalized_title.split()
    levels = {_LEVEL_TOKENS[t] for t in tokens if t in _LEVEL_TOKENS}
    for prev, tok in pairwise(tokens):
        if prev in _ROLE_NOUNS and tok.isdigit() and 1 <= int(tok) <= 6:
            levels.add(f"l{tok}")
        if prev == "group" and tok in {"product", "engineering", "technical"}:
            levels.add("group")  # "Group Product Manager": above PM/senior PM
    return frozenset(levels)


_TEAM_SPLIT: Final = re.compile(r"\s+[-–—|]\s+|,\s*|:\s+")
_PAREN: Final = re.compile(r"\(([^)]*)\)|\[([^\]]*)\]")


def extract_team(title: str) -> str | None:
    """Qualifier that distinguishes otherwise-identical titles:
    ``"Software Engineer (Payments)"`` -> ``"payments"``,
    ``"Software Engineer - Search"`` -> ``"search"``."""
    paren = _PAREN.search(title)
    if paren:
        inner = paren.group(1) or paren.group(2) or ""
        norm = normalize_title(inner)
        return norm or None
    parts = _TEAM_SPLIT.split(title, maxsplit=1)
    if len(parts) == 2:
        norm = normalize_title(parts[1])
        return norm or None
    return None


_REQ_PATTERNS: Final = (
    re.compile(
        r"(?i)\b(?:req(?:uisition)?|job)\s*(?:id|no\.?|number|#)?\s*[:#]\s*([A-Z0-9][A-Z0-9-]{3,})"
    ),
    re.compile(r"\b((?:JR|R|REQ)-?\d{4,})\b"),
)


def extract_requisition_id(text: str) -> str | None:
    for pattern in _REQ_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(1).upper().replace("-", "")
    return None


# ----------------------------------------------------------------------- location

_CITY_ALIASES: Final[Mapping[str, str]] = {
    "bangalore": "bengaluru",
    "bengaluru": "bengaluru",
    "blr": "bengaluru",
    "gurgaon": "gurugram",
    "gurugram": "gurugram",
    "bombay": "mumbai",
    "navi mumbai": "mumbai",
    "new delhi": "delhi",
    "delhi ncr": "delhi",
    "ncr": "delhi",
    "madras": "chennai",
    "calcutta": "kolkata",
    "poona": "pune",
    "hyderabad": "hyderabad",
    "secunderabad": "hyderabad",
    "noida": "noida",
    "greater noida": "noida",
    "mangalore": "mangaluru",
    "mangaluru": "mangaluru",
    "trivandrum": "thiruvananthapuram",
    "vizag": "visakhapatnam",
    "cochin": "kochi",
    "mysore": "mysuru",
    "baroda": "vadodara",
    "pondicherry": "puducherry",
    "bengaluru urban": "bengaluru",
}
_REMOTE_WORDS: Final = re.compile(r"(?i)\b(remote|work from home|wfh|anywhere|distributed)\b")
#: Work-mode qualifiers that often ride along with a city: "Bengaluru (Hybrid)".
_WORK_MODE_WORDS: Final = re.compile(
    r"(?i)\b(hybrid|on-?site|in[- ]office|work from office|wfo|office)\b"
)
_LOCATION_SPLIT: Final = re.compile(r"\s*(?:;|/|\||\bor\b|\band\b)\s*", re.IGNORECASE)
_COUNTRY_WORDS: Final = frozenset({"india", "in", "ind", "karnataka", "maharashtra", "telangana"})
#: Regions that may include India; never treated as a city or as "foreign".
_OPEN_REGIONS: Final = frozenset(
    {"apac", "asia", "asia pacific", "global", "worldwide", "international", "multiple locations"}
)


def normalize_city(city: str) -> str | None:
    key = fold(re.sub(r"[^\w\s]", " ", city))
    if not key or key in _COUNTRY_WORDS or key in _OPEN_REGIONS:
        return None
    return _CITY_ALIASES.get(key, key)


def normalize_locations(raw: str | None) -> tuple[frozenset[str], bool]:
    """``"Bangalore, India / Remote"`` -> (``{"bengaluru"}``, remote=True).

    Only the first comma segment of each alternative is treated as the city;
    country/state segments are dropped. Unknown input -> (empty, False).
    """
    if not raw or not raw.strip():
        return frozenset(), False
    remote = bool(_REMOTE_WORDS.search(raw))
    cities: set[str] = set()
    for part in _LOCATION_SPLIT.split(raw):
        cleaned = _REMOTE_WORDS.sub(" ", part)
        cleaned = _WORK_MODE_WORDS.sub(" ", cleaned)
        cleaned = re.sub(r"[()\[\]]", " ", cleaned)
        first = cleaned.split(",")[0].strip(" -")
        if not first:
            continue
        city = normalize_city(first)
        if city:
            cities.add(city)
    return frozenset(cities), remote


INDIAN_CITIES: Final = frozenset(
    {
        *_CITY_ALIASES.values(),
        "ahmedabad",
        "chandigarh",
        "coimbatore",
        "indore",
        "jaipur",
        "kochi",
        "lucknow",
        "mohali",
        "mysuru",
        "nagpur",
        "thiruvananthapuram",
        "vadodara",
        "visakhapatnam",
        "thane",
        "faridabad",
        "ghaziabad",
        "bhubaneswar",
        "bhopal",
        "surat",
        "nashik",
        "madurai",
        "gandhinagar",
        "dehradun",
        "guwahati",
        "patna",
        "ranchi",
        "raipur",
        "vijayawada",
        "tiruchirappalli",
        "goa",
        "panaji",
        "kanpur",
        "varanasi",
        "amritsar",
        "ludhiana",
        "jodhpur",
        "udaipur",
        "manipal",
        "hubli",
        "belagavi",
        "kozhikode",
        "thrissur",
        "puducherry",
        "mangaluru",
    }
)
_INDIA_TEXT: Final = re.compile(
    r"(?i)\b(india|bharat|karnataka|maharashtra|telangana|tamil nadu|haryana|uttar pradesh"
    r"|kerala|gujarat|west bengal)\b"
)

#: Location preference tokens (beyond city keys).
REMOTE_PREFERENCE: Final = "remote"
COUNTRY_PREFIX: Final = "country:"
_COUNTRY_NAMES: Final[Mapping[str, str]] = {"india": "in", "bharat": "in"}


def location_countries(raw: str | None, cities: frozenset[str]) -> frozenset[str]:
    """ISO-ish country codes a location refers to. Only India is recognised today; an
    unrecognised place yields nothing rather than a guess."""
    if any(c in INDIAN_CITIES for c in cities) or (raw and _INDIA_TEXT.search(raw)):
        return frozenset({"in"})
    return frozenset()


def is_foreign_location(raw: str | None, cities: frozenset[str]) -> bool:
    """True when the location names places and none of them is in India.

    Conservative in one direction only: an Indian city missing from INDIAN_CITIES (and
    without a state/"India" in the text) would read as foreign — the job is then blocked
    for location, never hidden, so the mistake is visible and fixable by adding the city.
    """
    return bool(cities) and not location_countries(raw, cities)


def normalize_location_preference(text: str) -> str | None:
    """``"Bangalore"`` -> ``"bengaluru"``, ``"India"`` -> ``"country:in"``,
    ``"Remote"`` -> ``"remote"``."""
    key = fold(re.sub(r"[^\w\s]", " ", text))
    if not key:
        return None
    if _REMOTE_WORDS.fullmatch(key):
        return REMOTE_PREFERENCE
    if key in _COUNTRY_NAMES:
        return COUNTRY_PREFIX + _COUNTRY_NAMES[key]
    return normalize_city(key)


# ---------------------------------------------------------------------------- url

_TRACKING_PARAMS: Final = frozenset(
    {
        "ref",
        "refid",
        "referrer",
        "source",
        "src",
        "trk",
        "trackingid",
        "fbclid",
        "gclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "_hsenc",
        "_hsmi",
        "_hsmkt",
        "gh_src",
        "lever-source",
        "lever-origin",
        "lever-via",
        "ashby_source",
        "utm",
    }
)


def canonicalize_url(url: str | None) -> str | None:
    """Stable form of a job URL for duplicate detection.

    Lower-cases scheme/host, drops ``www.``, fragments, tracking parameters and trailing
    slashes, and sorts the remaining query. Identifying parameters such as ``gh_jid``
    are kept.
    """
    if not url or not url.strip():
        return None
    parts = urlsplit(url.strip())
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return None
    host = parts.hostname or ""
    host = host.lower().removeprefix("www.")
    if parts.port and parts.port not in {80, 443}:
        host = f"{host}:{parts.port}"
    query = sorted(
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS and not k.lower().startswith("utm_")
    )
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if len(path) > 1:
        path = path.rstrip("/")
    return urlunsplit(("https", host, path, urlencode(query), ""))


# ------------------------------------------------------------------------- skills


def normalize_skill(skill: str, aliases: Mapping[str, str] | None = None) -> str:
    key = fold(skill).strip(" .,;:")
    key = re.sub(r"\s+", " ", key)
    if aliases:
        return aliases.get(key, key)
    return key


def normalize_skills(
    skills: list[str] | tuple[str, ...], aliases: Mapping[str, str] | None = None
) -> list[str]:
    """Normalize and de-duplicate while preserving first-seen order."""
    seen: dict[str, None] = {}
    for skill in skills:
        norm = normalize_skill(skill, aliases)
        if norm:
            seen.setdefault(norm, None)
    return list(seen)


# --------------------------------------------------------------------- experience

_NUM: Final = r"(\d{1,2}(?:\.\d)?)"
_YEARS: Final = r"\s*(?:\+\s*)?(?:years?|yrs?)"
_EXPERIENCE_PATTERNS: Final = (
    (re.compile(rf"(?i){_NUM}\s*(?:-|–|to)\s*{_NUM}{_YEARS}"), "range"),
    (re.compile(rf"(?i)(?:minimum|min\.?|at least|atleast)\s*(?:of\s*)?{_NUM}{_YEARS}"), "min"),
    (re.compile(rf"(?i){_NUM}\s*\+{_YEARS}"), "min"),
    (
        re.compile(rf"(?i){_NUM}{_YEARS}\s*(?:\+|or more|and above|of (?:\w+\s){{0,3}}experience)"),
        "min",
    ),
)
_FRESHER: Final = re.compile(r"(?i)\b(fresher|freshers|no experience required|0\s*years?)\b")


def parse_experience_years(text: str | None) -> tuple[float | None, float | None]:
    """Extract (min, max) years of experience from a phrase. (None, None) if unknown."""
    if not text:
        return None, None
    for pattern, kind in _EXPERIENCE_PATTERNS:
        match = pattern.search(text)
        if match:
            if kind == "range":
                lo, hi = float(match.group(1)), float(match.group(2))
                return (min(lo, hi), max(lo, hi))
            return float(match.group(1)), None
    if _FRESHER.search(text):
        return 0.0, 0.0
    return None, None


# --------------------------------------------------------------- graduation years

_YEAR: Final = r"(20[2-3]\d)"
_GRAD_PATTERNS: Final = (
    re.compile(
        rf"(?i){_YEAR}((?:\s*(?:/|,|&|and|or|-|–)\s*{_YEAR})*)\s*"
        r"(?:batch|grads?|graduates|graduating|pass[- ]?outs?|passouts?)\b"
    ),
    re.compile(rf"(?i)\b(?:batch|class)\s+(?:of\s+)?{_YEAR}((?:\s*(?:/|,|&|and|or)\s*{_YEAR})*)"),
    re.compile(
        rf"(?i)\bgraduat(?:ing|ion|e)\s+(?:in|by|year:?)\s+{_YEAR}((?:\s*(?:/|,|&|and|or)\s*{_YEAR})*)"
    ),
)


def extract_graduation_years(text: str | None) -> frozenset[int]:
    """Batch/graduation years a posting targets, e.g. "2026/2027 batch" -> {2026, 2027}."""
    if not text:
        return frozenset()
    years: set[int] = set()
    for pattern in _GRAD_PATTERNS:
        for match in pattern.finditer(text):
            years.update(int(y) for y in re.findall(_YEAR, match.group(0)))
    return frozenset(years)
