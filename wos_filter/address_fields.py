"""Read independent C1 addresses without losing WoS physical line wrapping."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import WosRecord


# These are suffix spellings found in bibliographic exports, not a geopolitical
# classification. Keep source spellings here; display aliases are applied later.
_COUNTRY_SUFFIXES = """
Afghanistan|Albania|Algeria|Andorra|Angola|Antigua and Barbuda|Argentina|Armenia|
Australia|Austria|Azerbaijan|Bahamas|Bahrain|Bangladesh|Barbados|Belarus|Belgium|
Belize|Benin|Bhutan|Bolivia|Bosnia and Herzegovina|Botswana|Brazil|Brunei|Bulgaria|
Burkina Faso|Burundi|Cabo Verde|Cambodia|Cameroon|Canada|Cape Verde|
Central African Republic|Chad|Chile|China|Colombia|Comoros|Congo|Costa Rica|
Croatia|Cuba|Cyprus|Czech Republic|Czechia|Democratic Republic of the Congo|
Denmark|Djibouti|Dominica|Dominican Republic|Ecuador|Egypt|El Salvador|
Equatorial Guinea|Eritrea|Estonia|Eswatini|Ethiopia|Fiji|Finland|France|Gabon|
Gambia|Georgia|Germany|Ghana|Greece|Grenada|Guatemala|Guinea|Guinea-Bissau|
Guyana|Haiti|Honduras|Hungary|Iceland|India|Indonesia|Iran|Iraq|Ireland|Israel|
Italy|Ivory Coast|Cote Ivoire|Cote d'Ivoire|Côte d'Ivoire|Jamaica|Japan|Jordan|Kazakhstan|
Kenya|Kiribati|Kosovo|Kuwait|Kyrgyzstan|Laos|Latvia|Lebanon|Lesotho|Liberia|
Libya|Liechtenstein|Lithuania|Luxembourg|Madagascar|Malawi|Malaysia|Maldives|
Mali|Malta|Marshall Islands|Mauritania|Mauritius|Mexico|Micronesia|Moldova|
Monaco|Mongolia|Montenegro|Morocco|Mozambique|Myanmar|Namibia|Nauru|Nepal|
Netherlands|New Zealand|Nicaragua|Niger|Nigeria|North Korea|North Macedonia|
Norway|Oman|Pakistan|Palau|Palestine|Panama|Papua New Guinea|Paraguay|Peru|
Philippines|Poland|Portugal|Qatar|Romania|Russia|Russian Federation|Rwanda|
Saint Kitts and Nevis|Saint Lucia|Saint Vincent and the Grenadines|Samoa|
San Marino|Sao Tome and Principe|Saudi Arabia|Senegal|Serbia|Seychelles|
Sierra Leone|Singapore|Slovakia|Slovenia|Solomon Islands|Somalia|South Africa|
South Korea|South Sudan|Spain|Sri Lanka|Sudan|Suriname|Swaziland|Sweden|
Switzerland|Syria|Taiwan|Tajikistan|Tanzania|Thailand|Timor-Leste|Togo|Tonga|
Trinidad and Tobago|Tunisia|Turkey|Turkiye|Türkiye|Turkmenistan|Tuvalu|Uganda|
Ukraine|United Arab Emirates|United Kingdom|United States|United States of America|
Uruguay|Uzbekistan|Vanuatu|Vatican City|Venezuela|Vietnam|Viet Nam|Yemen|Zambia|
Zimbabwe|England|Scotland|Wales|Northern Ireland|North Ireland|Hong Kong|Macao|Macau|Puerto Rico|
Guam|Greenland|Faroe Islands|French Polynesia|New Caledonia|Reunion|Réunion|
Curaçao|Curacao|Aruba|Bermuda|Cayman Islands|Virgin Islands|US Virgin Islands|
USA|U.S.A|U.S.A.|US|U.S.|UK|U.K.|U Arab Emirates|Peoples R China|People's R China|
People's Republic of China|People s Republic of China|PR China|P R China|
Republic of Korea|Korea|Korea, Republic of|Korea, South|Korea, North|
Iran, Islamic Republic of|Republic of Serbia|中国
"""
_SUFFIX_NAMES = {re.sub(r"\s+", " ", name).strip()
                 for name in _COUNTRY_SUFFIXES.split("|") if name.strip()}
_COUNTRY_END = re.compile(
    r"(?<![\w])(?:" + "|".join(re.escape(name).replace(r"\ ", r"\s+") for name in
                               sorted(_SUFFIX_NAMES, key=len, reverse=True)) + r")$",
    re.IGNORECASE,
)
_LINE_BREAKS = r"\r\n\v\f\x1c-\x1e\x85\u2028\u2029"
_AUTHOR_PREFIX = re.compile(r"^\s*\[[^\]]+\]\s*")
_NON_ADDRESS_FRAGMENTS = {"and", "or", "&"}
_US_STATE_TAILS = {
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado",
    "connecticut", "delaware", "florida", "hawaii", "idaho", "illinois",
    "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine", "maryland",
    "massachusetts", "michigan", "minnesota", "mississippi", "missouri",
    "montana", "nebraska", "nevada", "new hampshire", "new jersey", "new mexico",
    "new york", "north carolina", "north dakota", "ohio", "oklahoma", "oregon",
    "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee",
    "texas", "utah", "vermont", "virginia", "washington", "west virginia",
    "wisconsin", "wyoming", "district of columbia", "washington dc",
    *"al ak az ar ca co ct de fl ga hi id il in ia ks ky la me md ma mi mn ms mo "
    "mt ne nv nh nj nm ny nc nd oh ok or pa ri sc sd tn tx ut vt va wa wv wi wy dc".split(),
}


def _key(value: str) -> str:
    return " ".join(value.casefold().split())


def raw_field_groups(raw_block: str, tag: str) -> list[list[str]]:
    """Read tagged values and their physical continuations from a raw record."""
    return [list(group) for group in _raw_field_groups(raw_block, tag)]


@lru_cache(maxsize=24576)
def _raw_field_groups(raw_block: str, tag: str) -> tuple[tuple[str, ...], ...]:
    pattern = _field_group_pattern(tag)
    groups = []
    for match in pattern.finditer(raw_block):
        first, *rest = match.group().splitlines()
        groups.append((first[3:].strip(), *(line[3:].strip() for line in rest if line.startswith("   "))))
    return tuple(groups)


@lru_cache(maxsize=16)
def _field_group_pattern(tag: str) -> re.Pattern:
    line = rf"[^{_LINE_BREAKS}]*"
    # WoS continuations sometimes follow blank separators in legacy files.
    breaks = rf"(?:\r\n|[{_LINE_BREAKS}])"
    continuation = rf"{breaks}(?:[^\S{_LINE_BREAKS}]*{breaks})*   {line}"
    return re.compile(rf"(?<![^{_LINE_BREAKS}]){re.escape(tag)} {line}(?:{continuation})*")


def split_address_groups(value: str) -> list[str]:
    """Return alternating addresses and their unchanged separators.

    Semicolons inside an author bracket belong to the author list. Outside a
    bracket, a semicolon separates addresses just as a new author bracket does.
    """
    return list(_split_address_groups(value))


@lru_cache(maxsize=32768)
def _split_address_groups(value: str) -> tuple[str, ...]:
    boundaries: list[tuple[int, int]] = []
    depth = 0
    position = 0
    while position < len(value):
        char = value[position]
        if char == "[":
            depth += 1
        elif char == "]":
            depth = max(0, depth - 1)
        elif depth == 0 and char in ";；":
            end = position + 1
            while end < len(value) and (value[end].isspace() or value[end] in ";；"):
                end += 1
            boundaries.append((position, end))
            position = end
            continue
        elif depth == 0 and char.isspace():
            end = position + 1
            while end < len(value) and value[end].isspace():
                end += 1
            if end < len(value) and re.match(r"\[[^\]]+\]\s", value[end:]):
                boundaries.append((position, end))
            position = end
            continue
        position += 1
    output: list[str] = []
    previous = 0
    for start, end in boundaries:
        output.extend((value[previous:start], value[start:end]))
        previous = end
    output.append(value[previous:])
    return tuple(output)


def split_address_values(values: list[str]) -> list[str]:
    """Split inline address groups, keeping each source address in order."""
    return [group.strip() for value in values for group in _split_address_groups(value)[::2]
            if group.strip()]


@lru_cache(maxsize=32768)
def _country_span(value: str, *, known_only: bool = False) -> tuple[int, int] | None:
    # Leave final punctuation outside the replacement span, including the final
    # dot in U.S.A. The country matcher recognizes both dotted forms.
    end = len(value.rstrip(" \t\r\n.;；。"))
    core = value[:end]
    match = _COUNTRY_END.search(core)
    if match:
        return match.start(), match.end()
    if known_only or "," not in core:
        return None
    start = core.rfind(",") + 1
    while start < end and core[start].isspace():
        start += 1
    country = core[start:end]
    if (country and "@" not in country and len(country) <= 60
            and _key(country) not in _US_STATE_TAILS):
        return start, end
    return None


def country_from_address(value: str) -> str:
    """Read one address's country, including a country after state/postal text."""
    span = _country_span(value)
    return value[slice(*span)] if span else ""


def country_address_terms(value: str) -> list[str]:
    """Read every country in bracketed or semicolon-separated C1 addresses."""
    return [country for group in split_address_values([value])
            if (country := country_from_address(group))]


def replace_country_suffix(value: str, mapping: dict[str, str]) -> str:
    """Replace the terminal country without consuming state/postal information."""
    span = _country_span(value)
    if span is None:
        return value
    start, end = span
    country = value[start:end]
    target = mapping.get(_key(country)) or mapping.get(_key(country + "."))
    if target is None:
        # Existing saved rules may use the whole comma-tail as their variant.
        tail_start = value.rfind(",", 0, end) + 1
        while tail_start < end and value[tail_start].isspace():
            tail_start += 1
        target = mapping.get(_key(value[tail_start:end]))
    if target is None:
        return value
    trailing = value[end:]
    if trailing.startswith(".") and target.endswith("."):
        target = target[:-1]
    return value[:start] + target + trailing


def is_address_boundary(previous: str, continuation: str) -> bool:
    """Decide whether a C1 physical continuation starts another address."""
    if not previous.strip() or not continuation.strip():
        return False
    if _AUTHOR_PREFIX.match(continuation):
        return True
    # Exporters often place each complete unbracketed affiliation on its own
    # continuation line. A wrapped line that has not reached its country joins.
    span = _country_span(previous, known_only=True)
    if span is None or "," not in previous[:span[0]]:
        # A native row may be complete but omit its country. Keep a following
        # explicitly named institution on its own row; an arbitrary wrapped
        # fragment such as 'Medicine, City, Country' is not sufficient.
        if previous.rstrip().endswith(".") and "," in previous and "," in continuation:
            from .institution_fields import address_organization_terms
            if address_organization_terms(continuation, allow_opaque=False):
                return True
            # Reprint/postal addresses can begin with a city or street rather
            # than an institution. A complete country tail still marks them
            # as another row, except after an unfinished abbreviated unit.
            next_span = _country_span(continuation, known_only=True)
            abbreviated = re.search(r"\b(?:Dept|Div|Inst|Univ|Sch|Hosp|Fac|Med|Sci|Ctr|Res)\.$",
                                    previous.rstrip(), re.I)
            return bool(not abbreviated and next_span and "," in continuation[:next_span[0]])
        return False
    # "University of South Africa" can end a wrapped institution name; the
    # country suffix alone is insufficient until it occupies the country tail.
    tail_prefix = previous[previous.rfind(",", 0, span[0]) + 1:span[0]].strip()
    return not tail_prefix or bool(re.fullmatch(r"(?:[A-Z]{2,3}\s*)?[\d\s-]*", tail_prefix))


def join_address_continuations(parts: list[str], *, independent_lines: bool = False) -> list[str]:
    """Rejoin wrapped text while preserving complete independent addresses.

    A known row-oriented converter may assert ``independent_lines``. That keeps
    its explicitly separate affiliations even when an address lacks a country.
    """
    if independent_lines:
        return split_address_values(parts)
    addresses: list[str] = []
    current = ""
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if is_address_boundary(current, part):
            addresses.extend(split_address_values([current]))
            current = part
        else:
            current = (current + " " + part).strip()
    if current:
        addresses.extend(split_address_values([current]))
    return addresses


def record_address_terms(record: WosRecord) -> list[str]:
    """Read C1 groups, recovering an unchanged legacy parse from its raw lines.

    Fields remain authoritative after edits. Raw values are used only when
    their combined text matches the current fields; this never mutates a record.
    """
    values = record.values("C1")
    if not values:
        return []
    if record.source_format == "wos_tagged" and record.raw_block:
        groups = raw_field_groups(record.raw_block, "C1")
        raw_values = [part for group in groups for part in group]
        current_text = " ".join(" ".join(values).split())
        raw_text = " ".join(" ".join(raw_values).split())
        if groups and current_text == raw_text:
            independent = (record.source_kind.casefold() == "scopus"
                           or record.text("UT").upper().startswith("SCOPUS:")
                           or record.text("DB").casefold() == "scopus")
            values = [address for group in groups for address in
                      join_address_continuations(group, independent_lines=independent)]
    return [address for address in split_address_values(values)
            if _key(address) not in _NON_ADDRESS_FRAGMENTS]


def institution_address_terms(record: WosRecord) -> list[str]:
    """Read institutions from C1 without promoting departments into C3."""
    from .institution_fields import address_organization_terms
    return [term for address in record_address_terms(record)
            for term in address_organization_terms(address)]
