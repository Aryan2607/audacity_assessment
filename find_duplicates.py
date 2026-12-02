#!/usr/bin/env python3
"""Detect and report duplicate contact records in messy CSV address books.

Handles real-world inconsistencies across names, emails, and phone numbers:
- Unicode/diacritics, case, and whitespace normalization
- Inverted names ("Last1 Last2, First"), second surnames, initials, nicknames, and typos
- Phone formatting variations (+CC, 00CC, local numbers, spaces/dashes, extensions)
- Spanish/European landline detection vs personal mobile numbers
- Email normalization (case, whitespace, Gmail dot/plus aliases, role emails, 1-edit typos)
- Transitive clustering via Union-Find on high-confidence links only
- Separation of definite duplicates, possible duplicates needing review, and shared-contact conflicts
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

# ---------------------------------------------------------------------------
# Reference tables (general, multilingual)
# ---------------------------------------------------------------------------

# Common ITU country calling codes ordered longest-first for unambiguous prefix matching.
KNOWN_COUNTRY_CODES: tuple[str, ...] = (
    # 3-digit
    "351", "352", "353", "354", "356", "357", "358", "359",
    "370", "371", "372", "373", "374", "375", "376", "380",
    "381", "385", "386", "420", "421", "502", "503", "504",
    "505", "506", "507", "591", "593", "595", "598", "852",
    "853", "886", "966", "971", "972",
    # 2-digit
    "20", "27", "30", "31", "32", "33", "34", "36", "39",
    "40", "41", "43", "44", "45", "46", "47", "48", "49",
    "51", "52", "53", "54", "55", "56", "57", "58",
    "60", "61", "62", "63", "64", "65", "66",
    "81", "82", "84", "86", "90", "91", "92", "93", "94", "95", "98",
    # 1-digit
    "1", "7",
)

# Typical national significant number lengths (for splitting CC when written without + or 00).
TYPICAL_NATIONAL_LENGTHS: dict[str, tuple[int, ...]] = {
    "1": (10,),
    "33": (9,),
    "34": (9,),
    "39": (9, 10),
    "44": (10,),
    "49": (10, 11),
    "52": (10,),
    "54": (10,),
    "55": (10, 11),
    "61": (9,),
    "91": (10,),
    "351": (9,),
}

# Countries where a leading national trunk '0' is dropped in E.164 international format.
TRUNK_ZERO_COUNTRIES: frozenset[str] = frozenset(
    {"31", "32", "33", "41", "43", "44", "46", "49", "61", "64", "81", "82", "90", "91"}
)

ROLE_EMAIL_LOCALS: frozenset[str] = frozenset(
    {
        "info", "sales", "ventas", "contacto", "contact", "admin", "administracion",
        "support", "soporte", "help", "ayuda", "hello", "hola", "office", "oficina",
        "team", "equipo", "hr", "rrhh", "billing", "facturacion", "noreply",
        "no-reply", "reception", "recepcion", "general", "comercial", "marketing",
    }
)

GMAIL_DOMAINS: frozenset[str] = frozenset({"gmail.com", "googlemail.com"})

HONORIFICS: frozenset[str] = frozenset(
    {
        "sr", "sra", "srta", "dr", "dra", "mr", "mrs", "ms", "miss",
        "prof", "ing", "lic", "don", "dona", "mx",
    }
)

NAME_SUFFIXES: frozenset[str] = frozenset({"jr", "sr", "ii", "iii", "iv", "phd", "md"})

NAME_PARTICLES: frozenset[str] = frozenset(
    {"de", "del", "la", "las", "los", "da", "das", "do", "dos", "van", "von", "y", "i"}
)

# Common Spanish + English diminutive/nickname equivalence groups (accent-stripped, lowercase).
NICKNAME_GROUPS: tuple[frozenset[str], ...] = (
    # Spanish
    frozenset({"javier", "javi"}),
    frozenset({"jose", "pepe", "pepito"}),
    frozenset({"francisco", "paco", "paquito", "curro", "fran", "kiko"}),
    frozenset({"dolores", "lola", "loli"}),
    frozenset({"antonio", "toni", "tono"}),
    frozenset({"ignacio", "nacho"}),
    frozenset({"enrique", "quique", "kike"}),
    frozenset({"manuel", "manu", "manolo"}),
    frozenset({"rafael", "rafa"}),
    frozenset({"eduardo", "edu"}),
    frozenset({"fernando", "fer", "nando"}),
    frozenset({"daniel", "dani"}),
    frozenset({"alejandro", "alex", "ale"}),
    frozenset({"alejandra", "alex", "ale"}),
    frozenset({"alberto", "berto"}),
    frozenset({"roberto", "rober", "bob", "rob"}),
    frozenset({"guillermo", "guille"}),
    frozenset({"jesus", "chucho", "suso"}),
    frozenset({"rosario", "charo"}),
    frozenset({"mercedes", "merche"}),
    frozenset({"pilar", "pili"}),
    frozenset({"teresa", "tere", "maite"}),
    frozenset({"isabel", "isa", "belen", "maribel"}),
    frozenset({"beatriz", "bea"}),
    frozenset({"patricia", "patri", "pat"}),
    frozenset({"cristina", "cris"}),
    frozenset({"natalia", "nati"}),
    frozenset({"concepcion", "concha", "conchi"}),
    frozenset({"encarnacion", "encarna"}),
    frozenset({"inmaculada", "inma"}),
    frozenset({"santiago", "santi"}),
    frozenset({"sebastian", "sebas"}),
    frozenset({"gabriel", "gabi"}),
    frozenset({"gabriela", "gabi"}),
    # English
    frozenset({"william", "will", "bill", "billy", "liam"}),
    frozenset({"robert", "rob", "bob", "bobby", "robbie"}),
    frozenset({"richard", "rick", "rich", "dick", "ricky"}),
    frozenset({"james", "jim", "jimmy", "jamie"}),
    frozenset({"michael", "mike", "mikey", "mick"}),
    frozenset({"joseph", "joe", "joey"}),
    frozenset({"thomas", "tom", "tommy"}),
    frozenset({"david", "dave", "davy"}),
    frozenset({"daniel", "dan", "danny"}),
    frozenset({"samuel", "sam", "sammy"}),
    frozenset({"benjamin", "ben", "benny"}),
    frozenset({"nicholas", "nick", "nicky"}),
    frozenset({"anthony", "tony"}),
    frozenset({"christopher", "chris"}),
    frozenset({"matthew", "matt", "matty"}),
    frozenset({"jonathan", "jon", "john", "johnny"}),
    frozenset({"andrew", "andy", "drew"}),
    frozenset({"alexander", "alex"}),
    frozenset({"elizabeth", "liz", "lizzy", "beth", "betty", "eliza"}),
    frozenset({"katherine", "catherine", "kate", "katie", "kathy", "cathy"}),
    frozenset({"margaret", "meg", "maggie", "peggy"}),
    frozenset({"jennifer", "jen", "jenny"}),
    frozenset({"susan", "sue", "susie"}),
    frozenset({"rebecca", "becca", "becky"}),
    frozenset({"stephanie", "steph"}),
    frozenset({"victoria", "vicky", "tori"}),
    frozenset({"edward", "ed", "eddie", "ted"}),
    frozenset({"charles", "charlie", "chuck"}),
    frozenset({"timothy", "tim", "timmy"}),
    frozenset({"kenneth", "ken", "kenny"}),
    frozenset({"steven", "stephen", "steve"}),
    frozenset({"gregory", "greg"}),
    frozenset({"patrick", "pat", "paddy"}),
)

NICKNAME_LOOKUP: dict[str, set[str]] = defaultdict(set)
for _group in NICKNAME_GROUPS:
    for _name in _group:
        NICKNAME_LOOKUP[_name].update(_group)

EXT_RE = re.compile(r"(?i)(?:\s*(?:ext\.?|extension|x|#)\s*(\d+))\s*$")
TOKEN_RE = re.compile(r"[a-z0-9]+")


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ParsedName:
    raw: str
    normalized: str
    given: str
    given_is_initial: bool
    surnames: tuple[str, ...]
    surname_initials: tuple[bool, ...]
    all_tokens: tuple[str, ...]


@dataclass(frozen=True)
class ParsedEmail:
    raw: str
    normalized: str
    canonical: str
    local: str
    domain: str
    is_role: bool


@dataclass(frozen=True)
class ParsedPhone:
    raw: str
    normalized: str
    country_code: str
    national: str
    extension: str
    is_landline: bool


@dataclass(frozen=True)
class Contact:
    index: int
    record_id: str
    raw_name: str
    raw_email: str
    raw_phone: str
    raw_city: str
    extra: dict[str, str]
    name: ParsedName
    email: ParsedEmail
    phone: ParsedPhone
    city_normalized: str


@dataclass(frozen=True)
class PairMatch:
    idx_a: int
    idx_b: int
    tier: str  # "DEFINITE" | "POSSIBLE" | "SHARED_CONTACT"
    score: int
    name_kind: str
    email_kind: str
    phone_kind: str
    reasons: tuple[str, ...]


@dataclass
class DuplicateGroup:
    group_id: int
    member_indices: list[int]
    links: list[PairMatch]
    suggested_record: dict[str, str]
    has_transitive_links: bool = False


@dataclass
class ReviewItem:
    left_label: str
    right_label: str
    left_indices: list[int]
    right_indices: list[int]
    best_match: PairMatch
    confidence_label: str  # "high" | "medium" | "low"


@dataclass
class AnalysisReport:
    contacts: list[Contact]
    detected_country_code: str | None
    definite_groups: list[DuplicateGroup]
    possible_reviews: list[ReviewItem]
    shared_contact_warnings: list[PairMatch]
    unique_indices: list[int]


# ---------------------------------------------------------------------------
# Normalization utilities
# ---------------------------------------------------------------------------

def strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if unicodedata.category(ch) != "Mn")


def normalize_text(text: str) -> str:
    return " ".join(strip_accents(text).lower().split())


def damerau_levenshtein(a: str, b: str) -> int:
    """Compute optimal string alignment (restricted Damerau-Levenshtein) distance."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if la == 0:
        return lb
    if lb == 0:
        return la
    if abs(la - lb) > 3:
        return abs(la - lb)

    prev2 = list(range(lb + 1))
    prev1 = [0] * (lb + 1)
    curr = [0] * (lb + 1)

    for i in range(1, la + 1):
        curr[0] = i
        ai = a[i - 1]
        for j in range(1, lb + 1):
            cost = 0 if ai == b[j - 1] else 1
            val = min(
                prev1[j] + 1,      # deletion
                curr[j - 1] + 1,   # insertion
                prev1[j - 1] + cost,  # substitution
            )
            if i > 1 and j > 1 and ai == b[j - 2] and a[i - 2] == b[j - 1]:
                val = min(val, prev2[j - 2] + 1)  # transposition
            curr[j] = val
        prev2, prev1, curr = prev1, curr, prev2

    return prev1[lb]


def parse_email(raw: str) -> ParsedEmail:
    cleaned = raw.strip().lower()
    if not cleaned or "@" not in cleaned:
        return ParsedEmail(raw=raw, normalized="", canonical="", local="", domain="", is_role=False)

    parts = cleaned.split("@")
    if len(parts) != 2 or not parts[0] or not parts[1] or "." not in parts[1]:
        return ParsedEmail(raw=raw, normalized="", canonical="", local="", domain="", is_role=False)

    local, domain = parts[0].strip(), parts[1].strip()
    normalized = f"{local}@{domain}"

    canon_domain = "gmail.com" if domain in GMAIL_DOMAINS else domain
    canon_local = local.split("+", 1)[0]
    if canon_domain == "gmail.com":
        canon_local = canon_local.replace(".", "")
    canonical = f"{canon_local}@{canon_domain}"

    is_role = canon_local in ROLE_EMAIL_LOCALS
    return ParsedEmail(
        raw=raw,
        normalized=normalized,
        canonical=canonical,
        local=local,
        domain=domain,
        is_role=is_role,
    )


def _extract_intl_country_code(digits: str) -> tuple[str, str]:
    for cc in KNOWN_COUNTRY_CODES:
        if digits.startswith(cc) and len(digits) - len(cc) >= 6:
            return cc, digits[len(cc):]
    return "", digits


def _is_likely_landline(cc: str, national: str) -> bool:
    if not cc or not national:
        return False
    if cc == "34" and len(national) == 9:
        return national[0] in ("8", "9")
    if cc == "44" and len(national) == 10:
        return national[0] in ("1", "2", "3", "8")
    if cc == "33" and len(national) == 9:
        return national[0] in ("1", "2", "3", "4", "5", "8", "9")
    if cc == "351" and len(national) == 9:
        return national[0] == "2"
    if cc == "39" and national.startswith("0"):
        return True
    if cc == "49" and not national.startswith(("15", "16", "17")):
        return True
    return False


def detect_default_country_code(raw_phones: Iterable[str]) -> str | None:
    counts: Counter[str] = Counter()
    for raw in raw_phones:
        s = raw.strip()
        if not s:
            continue
        s = EXT_RE.sub("", s).strip()
        digits = "".join(ch for ch in s if ch.isdigit())
        if s.startswith("+") and len(digits) >= 8:
            cc, _ = _extract_intl_country_code(digits)
            if cc:
                counts[cc] += 1
        elif s.startswith("00") and len(digits) >= 10:
            cc, _ = _extract_intl_country_code(digits[2:])
            if cc:
                counts[cc] += 1
    if not counts:
        return None
    return counts.most_common(1)[0][0]


def parse_phone(raw: str, default_country_code: str | None = None) -> ParsedPhone:
    s = raw.strip()
    if not s:
        return ParsedPhone(raw=raw, normalized="", country_code="", national="", extension="", is_landline=False)

    ext = ""
    ext_match = EXT_RE.search(s)
    if ext_match:
        ext = ext_match.group(1)
        s = s[:ext_match.start()].strip()

    has_plus = s.startswith("+")
    digits = "".join(ch for ch in s if ch.isdigit())
    has_00 = (not has_plus) and s.startswith("00") and len(digits) >= 10

    if len(digits) < 6:
        return ParsedPhone(raw=raw, normalized="", country_code="", national="", extension=ext, is_landline=False)

    cc = ""
    national = digits

    if has_plus:
        cc, national = _extract_intl_country_code(digits)
    elif has_00:
        cc, national = _extract_intl_country_code(digits[2:])
    elif default_country_code:
        expected_lens = TYPICAL_NATIONAL_LENGTHS.get(default_country_code, ())
        if (
            digits.startswith(default_country_code)
            and expected_lens
            and (len(digits) - len(default_country_code)) in expected_lens
        ):
            cc = default_country_code
            national = digits[len(default_country_code):]
        else:
            cc = default_country_code
            national = digits

    if cc in TRUNK_ZERO_COUNTRIES and national.startswith("0") and len(national) >= 8:
        national = national[1:]

    normalized = f"+{cc}{national}" if cc else national
    is_landline = _is_likely_landline(cc, national)

    return ParsedPhone(
        raw=raw,
        normalized=normalized,
        country_code=cc,
        national=national,
        extension=ext,
        is_landline=is_landline,
    )


def _tokenize_name_segment(segment: str) -> list[tuple[str, bool]]:
    """Split a name segment into (token, is_initial) pairs."""
    cleaned = strip_accents(segment).lower()
    raw_parts = re.split(r"[\s\-]+", cleaned.strip())
    result: list[tuple[str, bool]] = []
    for part in raw_parts:
        if not part:
            continue
        ends_dot = part.endswith(".")
        tok = "".join(TOKEN_RE.findall(part))
        if not tok:
            continue
        is_initial = len(tok) == 1 or (ends_dot and len(tok) == 1)
        result.append((tok, is_initial))
    return result


def parse_name(raw: str) -> ParsedName:
    s = raw.strip()
    if not s:
        return ParsedName(
            raw=raw,
            normalized="",
            given="",
            given_is_initial=False,
            surnames=(),
            surname_initials=(),
            all_tokens=(),
        )

    comma_parts = [p.strip() for p in s.split(",") if p.strip()]
    inverted = False
    given_seg_tokens: list[tuple[str, bool]] = []
    surname_seg_tokens: list[tuple[str, bool]] = []

    if len(comma_parts) == 2:
        right_toks = _tokenize_name_segment(comma_parts[1])
        if right_toks and not (len(right_toks) == 1 and right_toks[0][0] in NAME_SUFFIXES):
            inverted = True
            surname_seg_tokens = _tokenize_name_segment(comma_parts[0])
            given_seg_tokens = right_toks

    if inverted:
        combined = given_seg_tokens + surname_seg_tokens
    else:
        combined = _tokenize_name_segment(s)

    # Strip leading honorifics and trailing suffixes
    while len(combined) > 1 and combined[0][0] in HONORIFICS:
        combined.pop(0)
        if inverted and given_seg_tokens:
            given_seg_tokens.pop(0)
    while len(combined) > 1 and combined[-1][0] in NAME_SUFFIXES:
        combined.pop()
        if inverted and surname_seg_tokens:
            surname_seg_tokens.pop()

    if not combined:
        return ParsedName(
            raw=raw,
            normalized="",
            given="",
            given_is_initial=False,
            surnames=(),
            surname_initials=(),
            all_tokens=(),
        )

    normalized = " ".join(tok for tok, _ in combined)

    if inverted and given_seg_tokens and surname_seg_tokens:
        g_clean = [(t, init) for t, init in given_seg_tokens if t not in NAME_PARTICLES] or given_seg_tokens
        s_clean = [(t, init) for t, init in surname_seg_tokens if t not in NAME_PARTICLES] or surname_seg_tokens
        given, given_is_initial = g_clean[0]
        extra_given = g_clean[1:]
        surnames = tuple(t for t, _ in s_clean)
        surname_initials = tuple(init for _, init in s_clean)
        all_tokens = tuple([given] + [t for t, _ in extra_given] + list(surnames))
    else:
        filtered = [(t, init) for t, init in combined if t not in NAME_PARTICLES] or combined
        given, given_is_initial = filtered[0]
        surnames = tuple(t for t, _ in filtered[1:])
        surname_initials = tuple(init for _, init in filtered[1:])
        all_tokens = tuple(t for t, _ in filtered)

    return ParsedName(
        raw=raw,
        normalized=normalized,
        given=given,
        given_is_initial=given_is_initial,
        surnames=surnames,
        surname_initials=surname_initials,
        all_tokens=all_tokens,
    )


# ---------------------------------------------------------------------------
# Field comparison logic
# ---------------------------------------------------------------------------

def _is_gender_ending_variant(a: str, b: str) -> bool:
    """Prevent gendered given-name pairs (e.g. maria/mario, luis/luisa) from fuzzy-matching."""
    if len(a) == len(b) and len(a) >= 4 and a[:-1] == b[:-1] and {a[-1], b[-1]} == {"a", "o"}:
        return True
    shorter, longer = (a, b) if len(a) < len(b) else (b, a)
    if len(longer) == len(shorter) + 1 and longer[:-1] == shorter and longer[-1] in ("a", "o"):
        return True
    return False


def _compare_token(
    t1: str,
    init1: bool,
    t2: str,
    init2: bool,
    *,
    is_given: bool,
) -> str:
    """Return token relation: exact | initial | nickname | fuzzy | none."""
    if t1 == t2:
        return "exact"

    if init1 or init2:
        if t1[0] == t2[0]:
            return "initial"
        return "none"

    if is_given:
        if t2 in NICKNAME_LOOKUP.get(t1, ()):
            return "nickname"
        if _is_gender_ending_variant(t1, t2):
            return "none"
        shorter, longer = (t1, t2) if len(t1) <= len(t2) else (t2, t1)
        if len(shorter) >= 4 and len(longer) >= len(shorter) + 2 and longer.startswith(shorter):
            return "nickname"

    # Never fuzzy-match tokens whose embedded numbers differ (e.g. "unit1" vs "unit2")
    if [ch for ch in t1 if ch.isdigit()] != [ch for ch in t2 if ch.isdigit()]:
        return "none"

    min_len = min(len(t1), len(t2))
    if min_len >= 4:
        dist = damerau_levenshtein(t1, t2)
        if dist == 1 or (min_len >= 8 and dist <= 2):
            return "fuzzy"

    return "none"


def _match_surnames(
    s1: tuple[str, ...],
    i1: tuple[bool, ...],
    s2: tuple[str, ...],
    i2: tuple[bool, ...],
) -> str:
    """Compare surname lists, handling Spanish multi-surname subsets and initials.

    Returns: exact | subset | fuzzy | initial | partial | none | missing
    """
    if not s1 or not s2:
        return "missing"

    if s1 == s2:
        return "exact"

    # Ensure (short, long) ordering for subsequence check
    if len(s1) <= len(s2):
        short_s, short_i, long_s, long_i = s1, i1, s2, i2
    else:
        short_s, short_i, long_s, long_i = s2, i2, s1, i1

    # Ordered subsequence alignment: every surname in the shorter list must match one in the longer list
    pos = 0
    relations: list[str] = []
    for tok_s, init_s in zip(short_s, short_i):
        matched_rel = "none"
        while pos < len(long_s):
            rel = _compare_token(tok_s, init_s, long_s[pos], long_i[pos], is_given=False)
            pos += 1
            if rel != "none":
                matched_rel = rel
                break
        if matched_rel == "none":
            break
        relations.append(matched_rel)

    if len(relations) == len(short_s):
        if "initial" in relations:
            return "initial"
        if "fuzzy" in relations:
            return "fuzzy"
        if len(short_s) == len(long_s):
            return "exact"
        return "subset"

    # Check if at least the primary surname matches while a second surname differs
    # (e.g. "Sánchez López" vs "Sánchez Ruiz") -> do not treat as strong match
    return "none"


def compare_names(n1: ParsedName, n2: ParsedName) -> str:
    """Classify similarity between two parsed names.

    Returns one of:
    - MISSING
    - EXACT_NORMALIZED
    - STRONG_VARIANT
    - NICKNAME_OR_FUZZY
    - INITIAL_MATCH
    - PARTIAL_SINGLE_TOKEN
    - FIRST_ONLY_CONFLICT
    - SURNAME_ONLY_CONFLICT
    - CONFLICT
    """
    if not n1.normalized or not n2.normalized:
        return "MISSING"

    if n1.normalized == n2.normalized:
        return "EXACT_NORMALIZED"

    # Reordered full token set without comma (e.g. "García María" vs "María García")
    if len(n1.all_tokens) >= 2 and set(n1.all_tokens) == set(n2.all_tokens):
        return "STRONG_VARIANT"

    # Single-token name handling (e.g. "María" vs "María García")
    if not n1.surnames or not n2.surnames:
        single, multi = (n1, n2) if not n1.surnames else (n2, n1)
        if not multi.surnames:
            rel = _compare_token(single.given, single.given_is_initial, multi.given, multi.given_is_initial, is_given=True)
            return "EXACT_NORMALIZED" if rel == "exact" else ("NICKNAME_OR_FUZZY" if rel in ("nickname", "fuzzy") else "CONFLICT")
        for tok in multi.all_tokens:
            rel = _compare_token(single.given, single.given_is_initial, tok, len(tok) == 1, is_given=True)
            if rel in ("exact", "nickname", "fuzzy"):
                return "PARTIAL_SINGLE_TOKEN"
        return "CONFLICT"

    given_rel = _compare_token(n1.given, n1.given_is_initial, n2.given, n2.given_is_initial, is_given=True)
    surname_rel = _match_surnames(n1.surnames, n1.surname_initials, n2.surnames, n2.surname_initials)

    if given_rel != "none" and surname_rel not in ("none", "missing"):
        if given_rel == "initial" or surname_rel == "initial":
            return "INITIAL_MATCH"
        if given_rel in ("nickname", "fuzzy") or surname_rel == "fuzzy":
            return "NICKNAME_OR_FUZZY"
        if surname_rel == "subset":
            return "STRONG_VARIANT"
        return "EXACT_NORMALIZED"

    if surname_rel in ("exact", "subset", "fuzzy") and given_rel == "none":
        return "SURNAME_ONLY_CONFLICT"

    if given_rel in ("exact", "nickname") and surname_rel == "none":
        return "FIRST_ONLY_CONFLICT"

    return "CONFLICT"


def compare_emails(e1: ParsedEmail, e2: ParsedEmail) -> str:
    """Return: MISSING | EXACT | CANONICAL | ROLE | TYPO | DIFFERENT."""
    if not e1.normalized or not e2.normalized:
        return "MISSING"
    if e1.normalized == e2.normalized:
        return "ROLE" if (e1.is_role or e2.is_role) else "EXACT"
    if e1.canonical == e2.canonical:
        return "ROLE" if (e1.is_role or e2.is_role) else "CANONICAL"
    # Genuine 1-edit email typo:
    # (a) identical local part with 1-edit domain typo (e.g. gmial.com vs gmail.com), or
    # (b) identical domain with 1-edit non-digit typo in a long local part (>= 6 chars).
    if e1.local == e2.local and min(len(e1.domain), len(e2.domain)) >= 6:
        if damerau_levenshtein(e1.domain, e2.domain) == 1:
            return "TYPO"
    if (
        e1.domain == e2.domain
        and min(len(e1.local), len(e2.local)) >= 6
        and [ch for ch in e1.local if ch.isdigit()] == [ch for ch in e2.local if ch.isdigit()]
    ):
        if damerau_levenshtein(e1.local, e2.local) == 1:
            return "TYPO"
    return "DIFFERENT"


def compare_phones(p1: ParsedPhone, p2: ParsedPhone) -> str:
    """Return: MISSING | EXACT_MOBILE | EXACT_LANDLINE | DIFFERENT."""
    if not p1.normalized or not p2.normalized:
        return "MISSING"
    if p1.normalized == p2.normalized:
        # Different extensions on the same switchboard number indicate different people
        if p1.extension and p2.extension and p1.extension != p2.extension:
            return "DIFFERENT"
        return "EXACT_LANDLINE" if (p1.is_landline or p2.is_landline) else "EXACT_MOBILE"
    return "DIFFERENT"


def evaluate_pair(c1: Contact, c2: Contact, min_review_score: int = 20) -> PairMatch | None:
    email_kind = compare_emails(c1.email, c2.email)
    phone_kind = compare_phones(c1.phone, c2.phone)
    name_kind = compare_names(c1.name, c2.name)

    has_email_match = email_kind in ("EXACT", "CANONICAL", "ROLE", "TYPO")
    has_phone_match = phone_kind in ("EXACT_MOBILE", "EXACT_LANDLINE")
    has_compatible_name = name_kind in (
        "EXACT_NORMALIZED",
        "STRONG_VARIANT",
        "NICKNAME_OR_FUZZY",
        "INITIAL_MATCH",
        "PARTIAL_SINGLE_TOKEN",
    )

    if not has_email_match and not has_phone_match and not has_compatible_name:
        return None

    # Compute transparent composite score
    score = 0
    reasons: list[str] = []

    if email_kind == "EXACT":
        score += 65
        reasons.append(f"exact email ({c1.email.normalized})")
    elif email_kind == "CANONICAL":
        score += 55
        reasons.append(f"canonical email alias ({c1.email.normalized} ~ {c2.email.normalized})")
    elif email_kind == "ROLE":
        score += 20
        reasons.append(f"shared role email ({c1.email.normalized})")
    elif email_kind == "TYPO":
        score += 35
        reasons.append(f"near-identical email typo ({c1.email.normalized} ~ {c2.email.normalized})")

    if phone_kind == "EXACT_MOBILE":
        score += 60
        reasons.append(f"exact phone ({c1.phone.normalized})")
    elif phone_kind == "EXACT_LANDLINE":
        score += 40
        reasons.append(f"exact landline ({c1.phone.normalized})")

    name_points = {
        "EXACT_NORMALIZED": 45,
        "STRONG_VARIANT": 40,
        "NICKNAME_OR_FUZZY": 35,
        "INITIAL_MATCH": 25,
        "PARTIAL_SINGLE_TOKEN": 15,
        "MISSING": 0,
        "FIRST_ONLY_CONFLICT": -10,
        "SURNAME_ONLY_CONFLICT": -35,
        "CONFLICT": -45,
    }
    score += name_points[name_kind]

    if name_kind == "EXACT_NORMALIZED":
        reasons.append(f"exact normalized name ('{c1.raw_name}' / '{c2.raw_name}')")
    elif name_kind == "STRONG_VARIANT":
        reasons.append(f"name variant ('{c1.raw_name}' ~ '{c2.raw_name}')")
    elif name_kind == "NICKNAME_OR_FUZZY":
        reasons.append(f"nickname/fuzzy name ('{c1.raw_name}' ~ '{c2.raw_name}')")
    elif name_kind == "INITIAL_MATCH":
        reasons.append(f"name initial match ('{c1.raw_name}' ~ '{c2.raw_name}')")
    elif name_kind == "PARTIAL_SINGLE_TOKEN":
        reasons.append(f"partial name match ('{c1.raw_name}' ~ '{c2.raw_name}')")
    elif name_kind == "SURNAME_ONLY_CONFLICT":
        reasons.append(f"conflicting first names ('{c1.raw_name}' vs '{c2.raw_name}')")
    elif name_kind == "FIRST_ONLY_CONFLICT":
        reasons.append(f"same first name, different surname ('{c1.raw_name}' vs '{c2.raw_name}')")
    elif name_kind == "CONFLICT":
        reasons.append(f"conflicting names ('{c1.raw_name}' vs '{c2.raw_name}')")

    # Corroborating city context (when available)
    if c1.city_normalized and c2.city_normalized:
        if c1.city_normalized == c2.city_normalized:
            score += 10
            reasons.append(f"same city ({c1.raw_city.strip()})")
        else:
            score -= 10
            reasons.append(f"different cities ({c1.raw_city.strip()} vs {c2.raw_city.strip()})")

    # Note conflicting contact details when neither email nor phone matched
    if not has_email_match and not has_phone_match:
        if email_kind == "DIFFERENT":
            score -= 5
            reasons.append("different emails")
        if phone_kind == "DIFFERENT":
            score -= 5
            reasons.append("different phones")
    elif has_phone_match and email_kind == "DIFFERENT" and name_kind in ("SURNAME_ONLY_CONFLICT", "CONFLICT"):
        reasons.append("different emails")

    clamped_score = max(0, min(100, score))

    # --- Tier classification ---
    # 1. Hard name conflict alongside a shared contact identifier -> SHARED_CONTACT warning
    if name_kind in ("SURNAME_ONLY_CONFLICT", "CONFLICT"):
        if has_phone_match or email_kind in ("EXACT", "CANONICAL", "ROLE"):
            return PairMatch(
                idx_a=c1.index,
                idx_b=c2.index,
                tier="SHARED_CONTACT",
                score=clamped_score,
                name_kind=name_kind,
                email_kind=email_kind,
                phone_kind=phone_kind,
                reasons=tuple(reasons),
            )
        return None

    # 2. Definite duplicate (requires a strong contact identifier + non-conflicting name)
    is_definite = False
    if name_kind != "FIRST_ONLY_CONFLICT":
        if email_kind in ("EXACT", "CANONICAL"):
            is_definite = True
        elif phone_kind == "EXACT_MOBILE":
            is_definite = True
        elif phone_kind == "EXACT_LANDLINE" and has_compatible_name:
            is_definite = True
        elif email_kind == "TYPO" and name_kind in ("EXACT_NORMALIZED", "STRONG_VARIANT"):
            is_definite = True
        elif email_kind == "ROLE" and name_kind in ("EXACT_NORMALIZED", "STRONG_VARIANT") and (
            has_phone_match or (c1.city_normalized and c1.city_normalized == c2.city_normalized)
        ):
            is_definite = True

    if is_definite:
        return PairMatch(
            idx_a=c1.index,
            idx_b=c2.index,
            tier="DEFINITE",
            score=clamped_score,
            name_kind=name_kind,
            email_kind=email_kind,
            phone_kind=phone_kind,
            reasons=tuple(reasons),
        )

    # 3. Possible duplicate (needs human review)
    is_possible = False
    if name_kind == "FIRST_ONLY_CONFLICT" and (email_kind in ("EXACT", "CANONICAL") or has_phone_match):
        is_possible = True
    elif phone_kind == "EXACT_LANDLINE" and name_kind == "MISSING":
        is_possible = True
    elif email_kind == "ROLE" and (has_compatible_name or name_kind == "MISSING"):
        is_possible = True
    elif name_kind in ("EXACT_NORMALIZED", "STRONG_VARIANT", "NICKNAME_OR_FUZZY") and clamped_score >= min_review_score:
        is_possible = True

    if is_possible:
        return PairMatch(
            idx_a=c1.index,
            idx_b=c2.index,
            tier="POSSIBLE",
            score=clamped_score,
            name_kind=name_kind,
            email_kind=email_kind,
            phone_kind=phone_kind,
            reasons=tuple(reasons),
        )

    return None


# ---------------------------------------------------------------------------
# Blocking, clustering, and golden record synthesis
# ---------------------------------------------------------------------------

class UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


def generate_candidate_pairs(contacts: Sequence[Contact]) -> set[tuple[int, int]]:
    """Use blocking keys to avoid O(n^2) explosion on large address books."""
    n = len(contacts)
    if n <= 300:
        return {(i, j) for i in range(n) for j in range(i + 1, n)}

    blocks: dict[str, list[int]] = defaultdict(list)
    for c in contacts:
        idx = c.index
        if c.email.canonical:
            blocks[f"e:{c.email.canonical}"].append(idx)
            # Catches 1-edit domain typos (same local part) and local-part typos (same domain)
            blocks[f"el:{c.email.local}"].append(idx)
            if len(c.email.local) >= 6:
                blocks[f"ed:{c.email.local[:4]}@{c.email.domain}"].append(idx)
        if c.phone.normalized:
            blocks[f"p:{c.phone.normalized}"].append(idx)
        for tok in c.name.all_tokens:
            if len(tok) >= 2:
                blocks[f"nt:{tok}"].append(idx)
        if len(c.name.given) >= 2 and c.name.surnames and len(c.name.surnames[0]) >= 4:
            blocks[f"nf:{c.name.given[:2]}:{c.name.surnames[0][:4]}"].append(idx)

    pairs: set[tuple[int, int]] = set()
    for members in blocks.values():
        if len(members) < 2:
            continue
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                pairs.add((a, b) if a < b else (b, a))
    return pairs


def _display_name_natural(raw: str) -> str:
    """Convert 'Last1 Last2, First' into natural display order 'First Last1 Last2'."""
    s = " ".join(raw.strip().split())
    parts = [p.strip() for p in s.split(",") if p.strip()]
    if len(parts) == 2:
        right_toks = _tokenize_name_segment(parts[1])
        if right_toks and not (len(right_toks) == 1 and right_toks[0][0] in NAME_SUFFIXES):
            return f"{parts[1]} {parts[0]}"
    return s


def _name_richness_key(contact: Contact) -> tuple[int, int, int, int]:
    """Prefer fuller, properly accented, non-initial names."""
    natural = _display_name_natural(contact.raw_name)
    has_initial = 1 if (contact.name.given_is_initial or any(contact.name.surname_initials)) else 0
    non_ascii = sum(1 for ch in natural if ord(ch) > 127)
    token_count = len(contact.name.all_tokens)
    return (-has_initial, token_count, non_ascii, len(natural))


def _synthesize_best_name(members: Sequence[Contact]) -> str:
    named = [m for m in members if m.raw_name.strip()]
    if not named:
        return ""

    best = max(named, key=_name_richness_key)
    best_display = _display_name_natural(best.raw_name)

    # If another member has a strictly fuller given name (e.g. 'Javier' vs 'Javi' or 'J.')
    # while sharing compatible surnames, upgrade the given name while preserving accents.
    best_given_tok = best.name.given
    best_given_raw = best_display.split()[0] if best_display.split() else ""
    for m in named:
        if m is best or not m.name.given or m.name.given_is_initial:
            continue
        rel = _compare_token(
            best_given_tok, best.name.given_is_initial, m.name.given, m.name.given_is_initial, is_given=True
        )
        if rel in ("initial", "nickname") and len(m.name.given) > len(best_given_tok):
            m_display = _display_name_natural(m.raw_name)
            m_given_raw = m_display.split()[0] if m_display.split() else ""
            if m_given_raw:
                best_given_tok = m.name.given
                best_given_raw = m_given_raw

    parts = best_display.split()
    if parts and best_given_raw:
        parts[0] = best_given_raw
        return " ".join(parts)
    return best_display


def build_suggested_record(members: Sequence[Contact]) -> dict[str, str]:
    best_name = _synthesize_best_name(members)

    # Collect unique normalized emails (preserving order)
    emails: list[str] = []
    seen_emails: set[str] = set()
    for m in members:
        if m.email.normalized and m.email.canonical not in seen_emails:
            seen_emails.add(m.email.canonical)
            emails.append(m.email.normalized)

    # Collect unique normalized phones (preserving order)
    phones: list[str] = []
    seen_phones: set[str] = set()
    for m in members:
        if m.phone.normalized and m.phone.normalized not in seen_phones:
            seen_phones.add(m.phone.normalized)
            phones.append(m.phone.normalized)

    cities: list[str] = []
    seen_cities: set[str] = set()
    for m in members:
        if m.city_normalized and m.city_normalized not in seen_cities:
            seen_cities.add(m.city_normalized)
            cities.append(m.raw_city.strip())

    return {
        "name": best_name,
        "emails": "; ".join(emails),
        "phones": "; ".join(phones),
        "cities": "; ".join(cities),
        "source_ids": ", ".join(m.record_id for m in members),
    }


def analyze_contacts(
    contacts: Sequence[Contact],
    *,
    detected_country_code: str | None = None,
    min_review_score: int = 20,
) -> AnalysisReport:
    candidate_pairs = generate_candidate_pairs(contacts)

    definite_matches: list[PairMatch] = []
    possible_matches: list[PairMatch] = []
    shared_warnings: list[PairMatch] = []

    for i, j in sorted(candidate_pairs):
        pm = evaluate_pair(contacts[i], contacts[j], min_review_score=min_review_score)
        if pm is None:
            continue
        if pm.tier == "DEFINITE":
            definite_matches.append(pm)
        elif pm.tier == "POSSIBLE":
            possible_matches.append(pm)
        elif pm.tier == "SHARED_CONTACT":
            shared_warnings.append(pm)

    # Cluster ONLY definite matches via conflict-aware Union-Find (highest score first).
    # Prevents a blank/partial bridge record from merging two records with conflicting names.
    uf = UnionFind(len(contacts))
    comp_members_live: dict[int, list[int]] = {idx: [idx] for idx in range(len(contacts))}
    accepted_definite: list[PairMatch] = []
    for pm in sorted(definite_matches, key=lambda m: (-m.score, m.idx_a, m.idx_b)):
        ra, rb = uf.find(pm.idx_a), uf.find(pm.idx_b)
        if ra == rb:
            accepted_definite.append(pm)
            continue

        members_a = comp_members_live[ra]
        members_b = comp_members_live[rb]
        has_conflict = any(
            compare_names(contacts[ma].name, contacts[mb].name) in ("SURNAME_ONLY_CONFLICT", "CONFLICT")
            for ma in members_a
            for mb in members_b
        )
        if has_conflict:
            shared_warnings.append(
                PairMatch(
                    idx_a=pm.idx_a,
                    idx_b=pm.idx_b,
                    tier="SHARED_CONTACT",
                    score=pm.score,
                    name_kind="CONFLICT",
                    email_kind=pm.email_kind,
                    phone_kind=pm.phone_kind,
                    reasons=pm.reasons + ("blocked transitive merge due to conflicting names in linked records",),
                )
            )
            continue

        uf.union(ra, rb)
        new_root = uf.find(ra)
        old_root = rb if new_root == ra else ra
        comp_members_live[new_root].extend(comp_members_live.pop(old_root))
        accepted_definite.append(pm)

    definite_matches = sorted(accepted_definite, key=lambda m: (m.idx_a, m.idx_b))

    comp_members: dict[int, list[int]] = defaultdict(list)
    for idx in range(len(contacts)):
        comp_members[uf.find(idx)].append(idx)

    # Map each component root to its DuplicateGroup (only size >= 2)
    definite_groups: list[DuplicateGroup] = []
    root_to_group_id: dict[int, int] = {}

    for root, members in sorted(comp_members.items(), key=lambda kv: kv[1][0]):
        if len(members) < 2:
            continue
        group_id = len(definite_groups) + 1
        root_to_group_id[root] = group_id
        member_set = set(members)
        group_links = [
            pm for pm in definite_matches if pm.idx_a in member_set and pm.idx_b in member_set
        ]
        # Detect whether the group relied on transitive closure (i.e. not a complete clique of DEFINITE edges)
        max_edges = len(members) * (len(members) - 1) // 2
        has_transitive = len(group_links) < max_edges
        definite_groups.append(
            DuplicateGroup(
                group_id=group_id,
                member_indices=members,
                links=group_links,
                suggested_record=build_suggested_record([contacts[m] for m in members]),
                has_transitive_links=has_transitive,
            )
        )

    # Deduplicate possible matches at the entity/cluster level so we don't repeat
    # e.g. (10 vs 1), (10 vs 6), (10 vs 13) separately when {1, 6, 13} is already Group #1.
    entity_pair_best: dict[tuple[int, int], PairMatch] = {}
    for pm in possible_matches:
        ra, rb = uf.find(pm.idx_a), uf.find(pm.idx_b)
        if ra == rb:
            continue  # Already merged into the same definite cluster!
        key = (ra, rb) if ra < rb else (rb, ra)
        existing = entity_pair_best.get(key)
        if existing is None or pm.score > existing.score:
            entity_pair_best[key] = pm

    possible_reviews: list[ReviewItem] = []
    for (ra, rb), pm in sorted(entity_pair_best.items(), key=lambda kv: (-kv[1].score, kv[0])):
        left_members = comp_members[ra]
        right_members = comp_members[rb]
        left_label = (
            f"Duplicate Group #{root_to_group_id[ra]} (IDs {', '.join(contacts[i].record_id for i in left_members)})"
            if ra in root_to_group_id
            else f"ID {contacts[left_members[0]].record_id} ({contacts[left_members[0]].raw_name})"
        )
        right_label = (
            f"Duplicate Group #{root_to_group_id[rb]} (IDs {', '.join(contacts[i].record_id for i in right_members)})"
            if rb in root_to_group_id
            else f"ID {contacts[right_members[0]].record_id} ({contacts[right_members[0]].raw_name})"
        )
        conf = "high" if pm.score >= 55 else ("medium" if pm.score >= 35 else "low")
        possible_reviews.append(
            ReviewItem(
                left_label=left_label,
                right_label=right_label,
                left_indices=left_members,
                right_indices=right_members,
                best_match=pm,
                confidence_label=conf,
            )
        )

    # Filter shared-contact warnings to only those not already in same definite cluster
    filtered_warnings = [
        pm for pm in sorted(shared_warnings, key=lambda m: (m.idx_a, m.idx_b))
        if uf.find(pm.idx_a) != uf.find(pm.idx_b)
    ]

    flagged: set[int] = set()
    for g in definite_groups:
        flagged.update(g.member_indices)
    for r in possible_reviews:
        flagged.update(r.left_indices)
        flagged.update(r.right_indices)
    for w in filtered_warnings:
        flagged.add(w.idx_a)
        flagged.add(w.idx_b)

    unique_indices = [i for i in range(len(contacts)) if i not in flagged]

    return AnalysisReport(
        contacts=list(contacts),
        detected_country_code=detected_country_code,
        definite_groups=definite_groups,
        possible_reviews=possible_reviews,
        shared_contact_warnings=filtered_warnings,
        unique_indices=unique_indices,
    )


# ---------------------------------------------------------------------------
# CSV loading
# ---------------------------------------------------------------------------

def _pick_column(fieldnames: Sequence[str], explicit: str | None, candidates: Sequence[str]) -> str | None:
    lower_map = {f.strip().lower(): f for f in fieldnames}
    if explicit:
        key = explicit.strip().lower()
        if key not in lower_map:
            raise ValueError(f"Column '{explicit}' not found in CSV headers: {list(fieldnames)}")
        return lower_map[key]
    for cand in candidates:
        if cand in lower_map:
            return lower_map[cand]
    return None


def load_contacts_csv(
    csv_path: Path,
    *,
    default_country_code: str | None = None,
    id_col: str | None = None,
    name_col: str | None = None,
    email_col: str | None = None,
    phone_col: str | None = None,
    city_col: str | None = None,
) -> tuple[list[Contact], str | None]:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            return [], default_country_code

        col_id = _pick_column(reader.fieldnames, id_col, ("id", "contact_id", "record_id"))
        col_name = _pick_column(reader.fieldnames, name_col, ("name", "full_name", "fullname", "contact_name", "nombre"))
        col_first = _pick_column(reader.fieldnames, None, ("first_name", "firstname", "given_name"))
        col_last = _pick_column(reader.fieldnames, None, ("last_name", "lastname", "surname", "family_name"))
        col_email = _pick_column(reader.fieldnames, email_col, ("email", "e-mail", "email_address", "mail", "correo"))
        col_phone = _pick_column(
            reader.fieldnames, phone_col, ("phone", "phone_number", "telephone", "tel", "mobile", "telefono", "movil")
        )
        col_city = _pick_column(reader.fieldnames, city_col, ("city", "ciudad", "location", "town"))

        rows = list(reader)

    raw_phones = [(r.get(col_phone) or "") for r in rows] if col_phone else []
    eff_cc = default_country_code or detect_default_country_code(raw_phones)

    contacts: list[Contact] = []
    known_cols = {c for c in (col_id, col_name, col_first, col_last, col_email, col_phone, col_city) if c}

    for idx, row in enumerate(rows):
        rec_id = (row.get(col_id) or "").strip() if col_id else str(idx + 1)
        if not rec_id:
            rec_id = str(idx + 1)

        if col_name:
            raw_name = (row.get(col_name) or "").strip()
        elif col_first or col_last:
            first_v = (row.get(col_first) or "").strip() if col_first else ""
            last_v = (row.get(col_last) or "").strip() if col_last else ""
            raw_name = " ".join(part for part in (first_v, last_v) if part)
        else:
            raw_name = ""

        raw_email = (row.get(col_email) or "") if col_email else ""
        raw_phone = (row.get(col_phone) or "") if col_phone else ""
        raw_city = (row.get(col_city) or "").strip() if col_city else ""
        extra = {k: (v or "").strip() for k, v in row.items() if k not in known_cols and k is not None}

        contacts.append(
            Contact(
                index=idx,
                record_id=rec_id,
                raw_name=raw_name,
                raw_email=raw_email,
                raw_phone=raw_phone,
                raw_city=raw_city,
                extra=extra,
                name=parse_name(raw_name),
                email=parse_email(raw_email),
                phone=parse_phone(raw_phone, default_country_code=eff_cc),
                city_normalized=normalize_text(raw_city),
            )
        )

    return contacts, eff_cc


# ---------------------------------------------------------------------------
# Reporting (console, JSON, CSV)
# ---------------------------------------------------------------------------

def _fmt_contact_row(c: Contact) -> str:
    email_disp = c.raw_email.strip() or "(none)"
    phone_disp = c.raw_phone.strip() or "(none)"
    city_disp = f" | {c.raw_city}" if c.raw_city else ""
    return f"  - [ID {c.record_id:>2}] {c.raw_name:<22} | {email_disp:<28} | {phone_disp:<18}{city_disp}"


def format_text_report(report: AnalysisReport, *, include_possible: bool = True) -> str:
    lines: list[str] = []
    total = len(report.contacts)
    dup_records = sum(len(g.member_indices) for g in report.definite_groups)
    redundant_records = dup_records - len(report.definite_groups)

    lines.append("=" * 84)
    lines.append("DUPLICATE CONTACTS REPORT")
    lines.append("=" * 84)
    lines.append(f"Total records scanned        : {total}")
    if report.detected_country_code:
        lines.append(f"Phone default country code   : +{report.detected_country_code}")
    lines.append(
        f"Definite duplicate groups    : {len(report.definite_groups)} "
        f"({dup_records} records -> {redundant_records} redundant)"
    )
    lines.append(f"Estimated unique contacts    : {total - redundant_records} (before manual review)")
    if include_possible:
        lines.append(f"Possible duplicates (review) : {len(report.possible_reviews)}")
        lines.append(f"Shared-contact warnings      : {len(report.shared_contact_warnings)}")
    lines.append(f"Unflagged unique records     : {len(report.unique_indices)}")

    # Section 1: Definite duplicate groups
    lines.append("")
    lines.append("-" * 84)
    lines.append(f"1. DEFINITE DUPLICATES ({len(report.definite_groups)} groups)")
    lines.append("-" * 84)
    if not report.definite_groups:
        lines.append("  None found.")
    for group in report.definite_groups:
        trans_note = " [linked transitively]" if group.has_transitive_links else ""
        lines.append(f"\nGroup #{group.group_id} ({len(group.member_indices)} records){trans_note}:")
        for idx in group.member_indices:
            lines.append(_fmt_contact_row(report.contacts[idx]))
        lines.append("  Match evidence:")
        for link in group.links:
            id_a = report.contacts[link.idx_a].record_id
            id_b = report.contacts[link.idx_b].record_id
            lines.append(f"    * ID {id_a} <-> ID {id_b} (score {link.score}/100): {'; '.join(link.reasons)}")
        s = group.suggested_record
        city_part = f" | City: {s['cities']}" if s["cities"] else ""
        lines.append(
            f"  Suggested merged record: {s['name']} | "
            f"Email(s): {s['emails'] or '(none)'} | Phone(s): {s['phones'] or '(none)'}{city_part}"
        )

    if include_possible:
        # Section 2: Possible duplicates for human review
        lines.append("")
        lines.append("-" * 84)
        lines.append(f"2. POSSIBLE DUPLICATES - NEEDS HUMAN REVIEW ({len(report.possible_reviews)})")
        lines.append("-" * 84)
        if not report.possible_reviews:
            lines.append("  None found.")
        for item in report.possible_reviews:
            pm = item.best_match
            lines.append(
                f"\n  [{item.confidence_label.upper()} | score {pm.score}/100] "
                f"{item.left_label}  <->  {item.right_label}"
            )
            lines.append(f"    Reason: {'; '.join(pm.reasons)}")
            # Show concise details for the best-matching representative records
            for idx in (pm.idx_a, pm.idx_b):
                lines.append("  " + _fmt_contact_row(report.contacts[idx]))

        # Section 3: Shared contact / conflict warnings
        lines.append("")
        lines.append("-" * 84)
        lines.append(
            f"3. SHARED CONTACT WARNINGS - LIKELY DIFFERENT PEOPLE, NOT MERGED "
            f"({len(report.shared_contact_warnings)})"
        )
        lines.append("-" * 84)
        if not report.shared_contact_warnings:
            lines.append("  None found.")
        for pm in report.shared_contact_warnings:
            ca, cb = report.contacts[pm.idx_a], report.contacts[pm.idx_b]
            lines.append(f"\n  [NOT MERGED] ID {ca.record_id} ({ca.raw_name}) <-> ID {cb.record_id} ({cb.raw_name})")
            lines.append(f"    Reason: {'; '.join(pm.reasons)}")
            lines.append("  " + _fmt_contact_row(ca))
            lines.append("  " + _fmt_contact_row(cb))

    lines.append("")
    lines.append("=" * 84)
    return "\n".join(lines)


def build_json_payload(report: AnalysisReport) -> dict:
    def serialize_contact(c: Contact) -> dict:
        return {
            "id": c.record_id,
            "name": c.raw_name,
            "email": c.raw_email.strip(),
            "phone": c.raw_phone.strip(),
            "city": c.raw_city,
            "normalized": {
                "name": c.name.normalized,
                "email": c.email.normalized,
                "phone": c.phone.normalized,
                "phone_is_landline": c.phone.is_landline,
            },
        }

    dup_records = sum(len(g.member_indices) for g in report.definite_groups)
    redundant_records = dup_records - len(report.definite_groups)

    return {
        "summary": {
            "total_records": len(report.contacts),
            "detected_country_code": report.detected_country_code,
            "definite_duplicate_groups": len(report.definite_groups),
            "records_in_definite_groups": dup_records,
            "redundant_records": redundant_records,
            "estimated_unique_contacts": len(report.contacts) - redundant_records,
            "possible_duplicates": len(report.possible_reviews),
            "shared_contact_warnings": len(report.shared_contact_warnings),
            "unflagged_unique_records": len(report.unique_indices),
        },
        "definite_duplicates": [
            {
                "group_id": g.group_id,
                "transitive": g.has_transitive_links,
                "members": [serialize_contact(report.contacts[i]) for i in g.member_indices],
                "links": [
                    {
                        "id_a": report.contacts[l.idx_a].record_id,
                        "id_b": report.contacts[l.idx_b].record_id,
                        "score": l.score,
                        "reasons": list(l.reasons),
                    }
                    for l in g.links
                ],
                "suggested_merged_record": g.suggested_record,
            }
            for g in report.definite_groups
        ],
        "possible_duplicates": [
            {
                "confidence": item.confidence_label,
                "score": item.best_match.score,
                "left": item.left_label,
                "right": item.right_label,
                "left_ids": [report.contacts[i].record_id for i in item.left_indices],
                "right_ids": [report.contacts[i].record_id for i in item.right_indices],
                "reasons": list(item.best_match.reasons),
            }
            for item in report.possible_reviews
        ],
        "shared_contact_warnings": [
            {
                "id_a": report.contacts[w.idx_a].record_id,
                "id_b": report.contacts[w.idx_b].record_id,
                "members": [
                    serialize_contact(report.contacts[w.idx_a]),
                    serialize_contact(report.contacts[w.idx_b]),
                ],
                "reasons": list(w.reasons),
            }
            for w in report.shared_contact_warnings
        ],
        "unflagged_unique_ids": [report.contacts[i].record_id for i in report.unique_indices],
    }


def write_csv_report(report: AnalysisReport, output_path: Path) -> None:
    """Export a spreadsheet-friendly CSV classifying every contact record."""
    idx_to_group: dict[int, DuplicateGroup] = {}
    for g in report.definite_groups:
        for idx in g.member_indices:
            idx_to_group[idx] = g

    idx_review_notes: dict[int, list[str]] = defaultdict(list)
    for item in report.possible_reviews:
        note = (
            f"possible duplicate ({item.confidence_label}, score {item.best_match.score}) "
            f"between {item.left_label} and {item.right_label}: {'; '.join(item.best_match.reasons)}"
        )
        for idx in item.left_indices + item.right_indices:
            idx_review_notes[idx].append(note)

    idx_warning_notes: dict[int, list[str]] = defaultdict(list)
    for w in report.shared_contact_warnings:
        ca, cb = report.contacts[w.idx_a], report.contacts[w.idx_b]
        idx_warning_notes[w.idx_a].append(f"shared contact warning with ID {cb.record_id}: {'; '.join(w.reasons)}")
        idx_warning_notes[w.idx_b].append(f"shared contact warning with ID {ca.record_id}: {'; '.join(w.reasons)}")

    fieldnames = [
        "id",
        "status",
        "duplicate_group",
        "name",
        "email",
        "phone",
        "city",
        "normalized_phone",
        "notes",
    ]
    with output_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for c in report.contacts:
            group = idx_to_group.get(c.index)
            notes: list[str] = []
            if group:
                status = "definite_duplicate"
                group_label = f"DUP-{group.group_id}"
                for l in group.links:
                    if l.idx_a == c.index or l.idx_b == c.index:
                        other_idx = l.idx_b if l.idx_a == c.index else l.idx_a
                        other_id = report.contacts[other_idx].record_id
                        notes.append(f"matches ID {other_id} ({'; '.join(l.reasons)})")
            elif c.index in idx_warning_notes:
                status = "shared_contact_warning"
                group_label = ""
            elif c.index in idx_review_notes:
                status = "possible_duplicate"
                group_label = ""
            else:
                status = "unique"
                group_label = ""

            notes.extend(idx_review_notes.get(c.index, []))
            notes.extend(idx_warning_notes.get(c.index, []))

            writer.writerow(
                {
                    "id": c.record_id,
                    "status": status,
                    "duplicate_group": group_label,
                    "name": c.raw_name,
                    "email": c.raw_email.strip(),
                    "phone": c.raw_phone.strip(),
                    "city": c.raw_city,
                    "normalized_phone": c.phone.normalized,
                    "notes": " | ".join(notes),
                }
            )


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Find and report duplicate contact records in a CSV file based on phone, email, and name."
    )
    parser.add_argument(
        "csv_file",
        nargs="?",
        default="contacts.csv",
        help="Path to the input contacts CSV file (default: contacts.csv).",
    )
    parser.add_argument(
        "--default-country-code",
        dest="default_country_code",
        help="Default phone country code digits for local numbers (e.g. 34, 1, 44). Auto-detected if omitted.",
    )
    parser.add_argument(
        "--min-review-score",
        type=int,
        default=20,
        help="Minimum score (0-100) to include a name-only match in possible duplicates (default: 20).",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Only display definite duplicates in console output (hide review & warning sections).",
    )
    parser.add_argument(
        "-o",
        "--output",
        dest="text_out",
        default="result.txt",
        help="Write the text report to a file (default: result.txt; pass '-' to disable).",
    )
    parser.add_argument("--json", dest="json_out", help="Write full structured report to a JSON file.")
    parser.add_argument("--csv", dest="csv_out", help="Write per-contact annotated report to a CSV file.")
    parser.add_argument("--id-col", help="Override ID column name.")
    parser.add_argument("--name-col", help="Override name column name.")
    parser.add_argument("--email-col", help="Override email column name.")
    parser.add_argument("--phone-col", help="Override phone column name.")
    parser.add_argument("--city-col", help="Override city column name.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    args = build_arg_parser().parse_args(argv)
    csv_path = Path(args.csv_file)
    if not csv_path.exists():
        print(f"Error: file not found: {csv_path}", file=sys.stderr)
        return 1

    default_cc = args.default_country_code.lstrip("+") if args.default_country_code else None

    contacts, detected_cc = load_contacts_csv(
        csv_path,
        default_country_code=default_cc,
        id_col=args.id_col,
        name_col=args.name_col,
        email_col=args.email_col,
        phone_col=args.phone_col,
        city_col=args.city_col,
    )

    report = analyze_contacts(
        contacts,
        detected_country_code=detected_cc,
        min_review_score=args.min_review_score,
    )

    text_report = format_text_report(report, include_possible=not args.strict)
    print(text_report)

    if args.text_out and args.text_out != "-":
        text_path = Path(args.text_out)
        text_path.write_text(text_report + "\n", encoding="utf-8")
        print(f"\nText report written to: {text_path}")

    if args.json_out:
        json_path = Path(args.json_out)
        json_path.write_text(json.dumps(build_json_payload(report), indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"JSON report written to: {json_path}")

    if args.csv_out:
        csv_out_path = Path(args.csv_out)
        write_csv_report(report, csv_out_path)
        print(f"CSV report written to: {csv_out_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
