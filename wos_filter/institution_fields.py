"""Read complete institution names from WoS C3 fields, including legacy imports."""

from __future__ import annotations

import re
from functools import lru_cache

from .models import WosRecord
from .address_fields import raw_field_groups, record_address_terms


_AUTHOR_PREFIX = re.compile(r"^\s*\[[^\]]+\]\s*")
_GOVERNMENT_DEPARTMENT = re.compile(
    r"^(?:[\w .’'-]+\s+)?"
    r"(?:department|dept)\.?\s+of\s+(?:veterans['’]? affairs(?: medical cent(?:er|re))?|"
    r"(?:public )?health(?: and human services)?|"
    r"education|agriculture|energy|defen[cs]e|commerce|transportation|justice|labor)$", re.I)
_DEPARTMENT = re.compile(r"\b(?:department|dept|division|div|section|unit|program(?:me)?)\b", re.I)
_GENERIC_SCHOOL = re.compile(
    r"^(?:graduate\s+school$|(?:(?:the|graduate)\s+)?"
    r"(?:school|sch|faculty|fac|college|coll)\.?\s+of\s+"
    r"(?:medicine|med\b|medical|dentistry|dental|nursing|pharmacy|pharmaceutical|"
    r"pharmacology|science|sciences|engineering|biomedical|biotechnology|biology|"
    r"public health|health|basic|general|clinical|chemical|materials|future technology|arts and sciences|"
    r"veterinary|traditional chinese medicine)\b)", re.I)
_GENERIC_LAB = re.compile(r"^(?:(?:state|national|provincial)\s+)?key\s+lab(?:oratory)?\b", re.I)
_PARENT_ORGANIZATION = re.compile(
    r"\b(?:univ(?:ersit(?:y|ies))?|hosp(?:ital)?s?|inst(?:itute|itution)?s?|"
    r"acad(?:emy)?|coll(?:ege)?|polytechnic|politecnico|foundation|association|"
    r"corporation|company|inc|gmbh|nhs|cnrs|csic|inserm)\b|"
    r"\b(?:universit[àáäaet]|universität\w*|università\w*|universidade|universidad|"
    r"universite|université|institut(?:et)?|ospedale|hospitalar|klinikum|clinics?|"
    r"administration|council)\b|"
    r"\b(?:medical|health|cancer|cardiac|research)\s+(?:cent(?:er|re)|ctr)\b|"
    r"\b(?:heart|cardiovascular)\b.*\bcent(?:er|re)\b|"
    r"大学|医院|研究院|研究所|科学院", re.I)
_NAMED_SCHOOL = re.compile(r"^.+\s+(?:(?:medical|business)\s+school|school\s+of\s+.+)$", re.I)
_NAMED_MEDICINE = re.compile(r"^(?!traditional\b)(?:[A-Z][\w’'-]+\s+){2,}Medicine$")


@lru_cache(maxsize=32768)
def is_organization_subunit(value: str) -> bool:
    """Identify unit labels, without treating named schools or government as units.

    This deliberately does not remove every occurrence of 'School', 'Center',
    or 'Laboratory': these can be independent institutions.
    """
    value = re.sub(r"\s+", " ", value).strip(" ,.;")
    if _GOVERNMENT_DEPARTMENT.fullmatch(value):
        return False
    return bool(_DEPARTMENT.search(value) or _GENERIC_SCHOOL.match(value)
                or _GENERIC_LAB.match(value))


@lru_cache(maxsize=32768)
def organization_key(value: str) -> str:
    """Compare only mechanical spelling variants; never infer a parent by city."""
    value = value.casefold()
    for pattern, replacement in ((r"\buniv\b", "university"), (r"\bhosp\b", "hospital"),
                                 (r"\binst\b", "institute"), (r"\bacad\b", "academy"),
                                 (r"\bcoll\b", "college"), (r"\bctr\b", "center"),
                                 (r"\bcentre\b", "center"), (r"\bdept\b", "department"),
                                 (r"\bdiv\b", "division"), (r"\bmed\b", "medical"),
                                 (r"\bsci(?:ences)?\b", "science"),
                                 (r"\btechnol\b", "technology"),
                                 (r"\bnatl\b", "national")):
        value = re.sub(pattern, replacement, value)
    value = re.sub(r"\b(?:of|the|and)\b", "", value)
    return re.sub(r"[\W_]+", "", value)


def address_organization_terms(address: str, *, allow_opaque: bool = True) -> list[str]:
    """Read explicit parent organizations in one affiliation, never a bare unit.

    A department-only address yields no institution. No parent is inferred from
    another paper, a country, or a shared department name.
    """
    return list(_address_organization_terms(address, allow_opaque))


@lru_cache(maxsize=32768)
def _address_organization_terms(address: str, allow_opaque: bool) -> tuple[str, ...]:
    parts = [part.strip(" .") for part in _AUTHOR_PREFIX.sub("", address).split(",")]
    candidates = [part for part in parts if part and not is_organization_subunit(part)
                  and (_PARENT_ORGANIZATION.search(part)
                       or _NAMED_SCHOOL.fullmatch(part)
                       or _NAMED_MEDICINE.fullmatch(part)
                       or _GOVERNMENT_DEPARTMENT.fullmatch(part))]
    if candidates:
        return tuple(dict.fromkeys(candidates))
    # Retain an opaque leading organization for old manually named records.
    # After a unit, an unknown city/component is not evidence of an institution.
    first = parts[0] if parts else ""
    if (allow_opaque and first and not is_organization_subunit(first)
            and first.casefold() not in {"and", "or", "&"}):
        return (first,)
    return ()


def organization_terms(record: WosRecord) -> list[str]:
    """Institution-level C3 projection for analysis and interchange copies.

    Keep authoritative canonical C3 names. Where an old converter promoted a
    department into C3, recover its parent only from that same C1 address.
    Missing C3 is reconstructed from C1; complete existing C3 is not expanded
    indiscriminately with raw abbreviated aliases.
    """
    original = institution_terms(record)
    removed = {organization_key(term) for term in original if is_organization_subunit(term)}
    result = [term for term in original if not is_organization_subunit(term)]
    seen = {organization_key(term) for term in result}
    had_parent = bool(result)
    for address in record_address_terms(record):
        components = _AUTHOR_PREFIX.sub("", address).split(",")
        if had_parent and not any(organization_key(part) in removed for part in components):
            continue
        for term in address_organization_terms(address):
            key = organization_key(term)
            if key not in seen:
                result.append(term)
                seen.add(key)
    return result


def institution_terms(record: WosRecord) -> list[str]:
    """Rejoin physical WoS C3 continuation lines before splitting institutions.

    Old project JSON kept each C3 continuation line as a separate value. Its
    original raw block still marks which lines continue the same C3 field.
    """
    values = record.values("C3")
    if not values:
        return []
    if record.source_format == "wos_tagged" and record.raw_block:
        groups = raw_field_groups(record.raw_block, "C3")
        # A saved canonical edit must not be replaced by stale raw spellings.
        # Legacy projects stored either one joined value or each physical line.
        current_text = re.sub(r"\s+", " ", " ".join(values)).strip()
        raw_text = re.sub(r"\s+", " ", " ".join(part for group in groups for part in group)).strip()
        if groups and current_text == raw_text:
            values = [" ".join(parts) for parts in groups]
    terms = []
    seen = set()
    for value in values:
        for part in re.split(r"[;；]", value):
            term = re.sub(r"\s+", " ", part).strip(" ,，.。")
            if term and term.casefold() not in seen:
                terms.append(term)
                seen.add(term.casefold())
    return terms
