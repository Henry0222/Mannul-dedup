"""Conservative Scopus reference boundaries and explicit-metadata conversion.

The References column uses semicolons both between authors and between cited
works. Keep complete original strings and only normalize a citation when its
author, year and source are separable without supplying missing metadata.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re


_YEAR = r"(?:18|19|20|21)\d{2}"
_INITIALS = r"[A-Z]\.?(?:[ -]?[A-Z]\.?){0,7}"
_SURNAME_WORD = r"[^\W\d_]+(?:[-'’][^\W\d_]+)*"
_AUTHOR = re.compile(
    rf"^(?P<surname>{_SURNAME_WORD}(?:[ \t]+{_SURNAME_WORD}){{0,7}}?)"
    rf"(?:,\s*|[ \t]+)(?P<initials>{_INITIALS})"
    rf"(?=\s*(?:[,;]|\({_YEAR}\)|$))"
)
_AUTHOR_ONLY = re.compile(
    rf"^{_SURNAME_WORD}(?:[ \t]+{_SURNAME_WORD}){{0,7}}?"
    rf"(?:,\s*|[ \t]+){_INITIALS}$"
)
_DOI = re.compile(r"(?:https?://(?:dx\.)?doi\.org/|\bDOI\s*:?\s*)?(10\.\d{4,9}/[^\s<>;,]+)", re.I)
_VOLUME = re.compile(r"(?P<volume>\d+[A-Za-z]?)(?:\s*\((?P<issue>[^()]+)\))?")
_PAGE = re.compile(r"([A-Za-z]*\d+[A-Za-z]?)(?:\s*[-–—]\s*[A-Za-z]*\d+[A-Za-z]?)?")
_WOS = re.compile(rf"^[^,;]+,\s*{_YEAR}[a-z]?,\s*[^,;]+(?:,|$)", re.I)


@dataclass(frozen=True)
class ScopusReference:
    raw: str
    value: str
    status: str
    reason: str
    start: int = 0
    end: int = 0
    metadata: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ScopusReferenceList:
    raw: str
    entries: tuple[ScopusReference, ...]


def _author_prefix(value: str) -> tuple[str, str] | None:
    """Return explicit first author and text after the complete author list."""
    remaining = value.lstrip()
    first = ""
    while True:
        match = _AUTHOR.match(remaining[:400])
        if not match:
            return (first, remaining) if first else None
        if not first:
            initials = re.sub(r"[. -]", "", match["initials"])
            first = match["surname"].strip() + " " + initials
        tail = remaining[match.end():].lstrip()
        if tail.startswith("("):
            return first, tail
        if not tail:
            return first, ""
        if tail[0] not in ",;":
            return None
        remaining = tail[1:].lstrip()
        if re.match(r"^et\s+al\.?\s*[,;]", remaining, re.I):
            remaining = re.sub(r"^et\s+al\.?\s*[,;]\s*", "", remaining, count=1, flags=re.I)
            return first, remaining
        if not _AUTHOR.match(remaining[:400]):
            return first, remaining


def _raw(raw: str, reason: str, start: int, end: int) -> ScopusReference:
    return ScopusReference(raw, raw.strip(), "raw", reason, start, end)


def normalize_scopus_reference(raw: str, *, start: int = 0, end: int | None = None) -> ScopusReference:
    """Normalize supported legacy and author-year Scopus citations, or retain raw."""
    end = start + len(raw) if end is None else end
    value = re.sub(r"\s+", " ", raw).strip()
    if not value:
        return _raw(raw, "empty", start, end)
    if _WOS.match(value):
        # This can already be a repaired/native CR. Do not reinterpret it.
        return ScopusReference(raw, raw.strip(), "already_wos", "existing_wos_structure", start, end)
    author = _author_prefix(value)
    if not author:
        return _raw(raw, "first_author_not_explicit", start, end)
    first_author, body = author
    doi_matches = list(_DOI.finditer(body))
    if len(doi_matches) > 1:
        return _raw(raw, "multiple_doi_values", start, end)
    doi = ""
    if doi_matches:
        match = doi_matches[0]
        if body[match.end():].strip(" .,)"):
            return _raw(raw, "doi_not_terminal_metadata", start, end)
        doi = match[1].rstrip(".")
        while doi.endswith(")") and doi.count(")") > doi.count("("):
            doi = doi[:-1]
        body = body[:match.start()].rstrip(" ,.;")
    style = "legacy"
    leading_year = re.match(rf"^\(({_YEAR})\)\s*[.,]?\s*(.*)$", body)
    if leading_year:
        style = "author_year"
        year, body = leading_year.groups()
        if re.search(rf"\({_YEAR}\)", body):
            return _raw(raw, "multiple_parenthesized_years", start, end)
    else:
        terminal_year = re.search(rf",\s*\(({_YEAR})\)\s*\.?$", body)
        if not terminal_year:
            return _raw(raw, "year_position_not_unambiguous", start, end)
        year = terminal_year[1]
        body = body[:terminal_year.start()].rstrip(" ,.;")
    chunks = [chunk.strip() for chunk in body.rstrip(" .;").split(",")]
    if any(not chunk for chunk in chunks):
        return _raw(raw, "empty_metadata_component", start, end)
    page = ""
    if chunks and re.match(r"^pp?\.\s*", chunks[-1], re.I):
        page_text = re.sub(r"^pp?\.\s*", "", chunks.pop(), flags=re.I)
        page_match = _PAGE.fullmatch(page_text)
        if not page_match:
            return _raw(raw, "page_metadata_not_unambiguous", start, end)
        page = page_match[1]
    elif (style == "author_year" and len(chunks) >= 3 and
          _VOLUME.fullmatch(chunks[-2]) and _PAGE.fullmatch(chunks[-1])):
        # An explicit author-year citation's final comma field is a page range.
        # A lone number remains ambiguous with an issue/article number.
        if re.search(r"[-–—]", chunks[-1]):
            page = _PAGE.fullmatch(chunks.pop())[1]
    elif chunks and re.match(r"^(?:art\.?\s*(?:no\.?|number)|article\s+(?:no\.?|number))\s*", chunks[-1], re.I):
        chunks.pop()  # Explicit article number is not a first page.
    numeric: list[re.Match] = []
    while chunks and (match := _VOLUME.fullmatch(chunks[-1])):
        numeric.insert(0, match)
        chunks.pop()
    if len(numeric) > 2 or (len(numeric) == 2 and numeric[0]["issue"]):
        return _raw(raw, "volume_issue_metadata_not_unambiguous", start, end)
    volume = numeric[0]["volume"] if numeric else ""
    if len(numeric) == 2 and volume.isdigit() and 1800 <= int(volume) <= 2199:
        return _raw(raw, "year_like_volume_before_second_number", start, end)
    if not numeric and not page:
        return _raw(raw, "source_boundary_without_publication_metadata", start, end)
    if len(chunks) == 2:
        journal = chunks[-1]
    elif len(chunks) > 2:
        # Without a source dictionary, commas may belong to either the title
        # or a complete journal name. The last chunk is not a proven source.
        return _raw(raw, "title_source_comma_boundary_ambiguous", start, end)
    elif style == "author_year" and len(chunks) == 1 and ". " in chunks[0]:
        title, _, journal = chunks[0].rpartition(". ")
        # Full unpunctuated sources are separable here; dotted abbreviations
        # cannot safely be distinguished from a sentence-ending title.
        if chunks[0].count(". ") != 1 or not title or len(journal.split()) < 2 or "." in journal:
            return _raw(raw, "title_source_sentence_boundary_ambiguous", start, end)
    else:
        return _raw(raw, "journal_not_separable_from_title", start, end)
    if (not journal or len(journal) > 180 or
            re.match(r"^(?:and|part|section|series)\b", journal, re.I) or
            journal.count("(") != journal.count(")") or
            re.search(r"https?://|\(\d{4}\)|^pp?\.", journal)):
        return _raw(raw, "journal_metadata_not_unambiguous", start, end)
    result = [first_author, year, journal]
    if volume:
        result.append("V" + volume)
    if page:
        result.append("P" + page)
    if doi:
        result.append("DOI " + doi)
    metadata = {"first_author": first_author, "year": year, "journal": journal,
                "journal_basis": "literal_source_publication_field_not_guessed_abbreviation",
                "volume": volume, "first_page": page, "doi": doi, "style": style}
    return ScopusReference(raw, ", ".join(result), "normalized",
                           "explicit_author_year_source_metadata", start, end, metadata)


def _closed_payload(value: str) -> bool:
    """Recognize a complete boundary even when the citation has no author."""
    tail = re.sub(r"\s+", " ", value).strip()
    if _AUTHOR_ONLY.fullmatch(tail[:201]) and len(tail) <= 200:
        return False
    if normalize_scopus_reference(tail).status != "raw":
        return True
    return bool(re.search(rf",\s*\({_YEAR}\)\s*\.?$", tail) and
                tail.count(",") >= 2 and
                re.search(r",\s*(?:\d+[A-Za-z]?(?:\s*\([^()]+\))?|pp?\.\s*[^,]+)\s*,", tail))


def parse_scopus_references(raw: str) -> ScopusReferenceList:
    """Recover complete works without treating author semicolons as references.

    Unknown boundaries remain grouped as one raw item. Full source text plus
    offsets are returned so the original cell remains exactly recoverable.
    """
    if not raw.strip():
        return ScopusReferenceList(raw, ())
    spans: list[tuple[int, int]] = []
    start = 0
    # Inspect only the fragment since the previous semicolon for cheap author
    # recognition. Normalize accumulated text only when a payload may close it.
    previous = 0
    for delimiter in re.finditer(r";\s*", raw):
        fragment = raw[previous:delimiter.start()].strip()
        previous = delimiter.end()
        if len(fragment) <= 200 and _AUTHOR_ONLY.fullmatch(fragment):
            continue
        if not re.search(_YEAR, fragment):
            continue
        if _closed_payload(raw[start:delimiter.start()]):
            spans.append((start, delimiter.start()))
            start = delimiter.end()
    if raw[start:].strip():
        spans.append((start, len(raw)))
    entries = tuple(normalize_scopus_reference(raw[begin:end], start=begin, end=end)
                    for begin, end in spans)
    return ScopusReferenceList(raw, entries)
