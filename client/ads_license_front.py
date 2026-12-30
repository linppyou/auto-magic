"""Extract form fields from the visible text of a US driver's license."""

import re
from collections.abc import Iterable, Sequence
from datetime import date
from unicodedata import normalize

US_STATES = frozenset(
    "AK AL AR AS AZ CA CO CT DC DE FL GA GU HI IA ID IL IN KS KY LA MA MD ME MI MN MO MP MS MT "
    "NC ND NE NH NJ NM NV NY OH OK OR PA PR RI SC SD TN TX UT VA VI VT WA WI WV WY".split()
)
# AAMVA visual fields 1 and 2 are the family and given names. Some cards use LN/FN instead.
_NAME_LABELS = {
    "family": r"(?:LAST|FAMILY) NAME|SURNAME|LN",
    "given": r"FIRST(?: (?:AND|&) MIDDLE)? NAMES?|GIVEN NAMES?|FN",
    "middle": r"MIDDLE NAME|MN",
    "suffix": r"(?:NAME )?SUFFIX",
    "full": r"(?:LEGAL |FULL |CARDHOLDER )?NAME",
}
_LABELS = {
    field: re.compile(rf"^(?:[12][.:]? )?(?:{label})(?: *[:.] *| +|$)(.*)$", re.I)
    for field, label in _NAME_LABELS.items()
}
# OCR can join a printed field number directly to the first letter of the name.
_NUMBERED_NAME = re.compile(r"^([12])(?: *[:.] *| +|(?=[^\W\d_])|$)(.*)$")
_NON_NAME = re.compile(
    r"^(?:DRIVER'?S? LICEN[CS]E|IDENTIFICATION CARD|FEDERAL LIMITS|NOT FOR FEDERAL|"
    r"ADDRESS|ADDR|ZIP|DL|DOB|ISS|ISSUED|EXP|EXPIRES|CLASS|REST|RSTR|END|"
    r"SEX|HGT|WGT|HAIR|EYES|DD|SSN|VETERAN|DONOR|NONE|UNKNOWN)(?:\W|$)",
    re.I,
)
_SUFFIX = re.compile(r"(?:JR|SR|I|II|III|IV|V|VI|VII|VIII|IX|X)\.?", re.I)
_HOUSE_NUMBER = r"[0-9]+[A-Z]?(?:-[0-9]+[A-Z]?)?"
_BOX = r"(?:P\.? ?O\.?|(?:RR|HC) [0-9]+) BOX"
_ADDRESS_LABEL = re.compile(
    rf"^(?:8(?:[.:] *| +)(?=(?:{_HOUSE_NUMBER}|{_BOX}) )|"
    r"(?:8[.:]? )?(?:STREET )?ADDR(?:ESS)?(?: *[.:] *| +))",
    re.I,
)
_HOUSE = re.compile(rf"^{_HOUSE_NUMBER} ", re.I)
_BOX_ADDRESS = re.compile(rf"{_BOX} [0-9]+[A-Z]?", re.I)
_UNIT = re.compile(r"^(?:(?:APT|UNIT|STE|SUITE|BLDG|FL|RM)\.? +|# *)[A-Z0-9]+(?:-[A-Z0-9]+)?$", re.I)
_LOCALITY = re.compile(r"^([^,]{1,80}?),? +([A-Z]{2}) +([0-9]{5})(?:[- ]([0-9]{4}))?$", re.I)
_DOB_LABEL = re.compile(r"^(?:3[.:]? *)?(?:D\.?O\.?B\.?|DATE OF BIRTH|BIRTH DATE)(?![A-Z])[.: ]*", re.I)
_DOB_US = re.compile(r"^([0-9]{1,2}) *([/-]) *([0-9]{1,2}) *\2 *([0-9]{4})(?= |$)")
_DOB_YEAR_FIRST = re.compile(r"^([0-9]{4}) *([/-]) *([0-9]{1,2}) *\2 *([0-9]{1,2})(?= |$)")
_ISSUE_OR_EXPIRY = re.compile(r"^(?:4[AB][.:]? *)?(?:ISS(?:UED)?|EXP(?:IRES)?)(?![A-Z])", re.I)


def _one(values: Iterable[str]) -> str:
    distinct = {}
    for value in values:
        if value:
            distinct.setdefault(value.casefold(), value)
    return next(iter(distinct.values())) if len(distinct) == 1 else ""


def _name_words(value: str) -> str:
    if not value or len(value) > 120 or _NON_NAME.match(value):
        return ""
    if any(pattern.match(value) for pattern in _LABELS.values()):
        return ""
    if not all(c.isalpha() or c in " .'’ʼʻ-" for c in value):
        return ""
    return value if all(any(c.isalpha() for c in word) for word in value.split()) else ""


def _ordered_full_name(value: str) -> str:
    sections = [part.strip() for part in value.split(",")]
    if not 1 <= len(sections) <= 3 or not all(_name_words(part) for part in sections):
        return ""
    if len(sections) > 1:
        sections[0], sections[1] = sections[1], sections[0]
    if len(sections) == 3 and not _SUFFIX.fullmatch(sections[2]):
        return ""
    return " ".join(sections)


def _given_name(value: str) -> tuple[str, str]:
    given, _, suffix = value.partition(",")
    suffix = suffix.strip()
    if suffix and not _SUFFIX.fullmatch(suffix):
        return "", ""
    return _name_words(given.strip()), suffix


def _full_name(lines: Sequence[str]) -> tuple[str, set[int]]:
    parts: dict[str, list[str]] = {field: [] for field in _LABELS}
    numbered: list[tuple[str, int, int, str, str]] = []
    name_rows: set[int] = set()
    for i, line in enumerate(lines):
        next_line = lines[i + 1] if i + 1 < len(lines) else ""
        for key, pattern in _LABELS.items():
            if match := pattern.match(line):
                value = match[1] or next_line
                if key == "given":
                    given, suffix = _given_name(value)
                    if given:
                        name_rows.add(i if match[1] else i + 1)
                        parts["given"].append(given)
                        if suffix:
                            parts["suffix"].append(suffix)
                elif name := (_ordered_full_name(value) if key == "full" else _name_words(value)):
                    name_rows.add(i if match[1] else i + 1)
                    parts[key].append(name)
                break
        else:
            if match := _NUMBERED_NAME.match(line):
                value = match[2] or next_line
                name, suffix = _given_name(value) if match[1] == "2" else (_name_words(value), "")
                if name:
                    value_row = i if match[2] else i + 1
                    numbered.append((match[1], i, value_row, name, suffix))

    for first, second in zip(numbered, numbered[1:]):
        first_number, _, family_row, family, _ = first
        second_number, given_label_row, given_row, given, suffix = second
        if first_number == "1" and second_number == "2" and family_row + 1 == given_label_row:
            name_rows.update((family_row, given_row))
            parts["family"].append(family)
            parts["given"].append(given)
            if suffix:
                parts["suffix"].append(suffix)

    chosen = {key: _one(values) for key, values in parts.items()}
    if any(values and not chosen[key] for key, values in parts.items()):
        return "", name_rows
    name = ""
    if chosen["given"] and chosen["family"]:
        name = " ".join(chosen[key] for key in ("given", "middle", "family", "suffix") if chosen[key])
    return _one((name, chosen["full"])), name_rows


def _street(value: str) -> str:
    value = _ADDRESS_LABEL.sub("", value).strip(" ,")
    if _BOX_ADDRESS.fullmatch(value):
        return value
    match = _HOUSE.match(value)
    if not match or len(value) > 120:
        return ""
    street_name = value[match.end() :]
    if _NON_NAME.match(street_name) or not any(c.isalpha() for c in street_name):
        return ""
    return value if all(c.isalnum() or c in " .,#'-’/" for c in value) else ""


def _locality(value: str) -> tuple[str, str, str] | None:
    if (match := _LOCALITY.fullmatch(value)) and match[2].upper() in US_STATES:
        city = _name_words(match[1].strip())
        if city:
            return city, match[2].upper(), match[3] + (f"-{match[4]}" if match[4] else "")
    return None


def _address(lines: Sequence[str], name_rows: set[int]) -> dict[str, str]:
    locations = {}
    for i, line in enumerate(lines):
        street = ""
        # The last comma, if present, usually separates city and state. Work back to the street.
        for comma in reversed([j for j, c in enumerate(line) if c == ","]):
            if (street := _street(line[:comma])) and (location := _locality(line[comma + 1 :].strip())):
                break
        else:
            location = _locality(line)
            if not location:
                continue
            previous = lines[i - 1] if i > 0 and i - 1 not in name_rows else ""
            street = _street(previous)
            if (
                i > 1
                and i - 2 not in name_rows
                and _UNIT.fullmatch(previous)
                and (street := _street(lines[i - 2]))
            ):
                street = f"{street} {previous}"
        key = tuple(value.casefold() for value in location)
        _, streets = locations.setdefault(key, (location, []))
        streets.append(street)

    if len(locations) != 1:
        return {}
    (city, state, zip_code), streets = next(iter(locations.values()))
    result = {"city": city, "state": state, "zip": zip_code}
    if street := _one(streets):
        result["street"] = street
    return result


def _birth_date(lines: Sequence[str]) -> str:
    dates = []
    today = date.today()
    for i, line in enumerate(lines):
        label = _DOB_LABEL.match(line)
        if label is None:
            continue
        value = line[label.end() :] or (lines[i + 1] if i + 1 < len(lines) else "")
        if match := _DOB_US.match(value):
            month, _, day, year = match.groups()
        elif match := _DOB_YEAR_FIRST.match(value):
            year, _, month, day = match.groups()
        else:
            continue
        trailing = value[match.end() :].strip()
        if trailing and not _ISSUE_OR_EXPIRY.match(trailing):
            continue
        try:
            birthday = date(int(year), int(month), int(day))
        except ValueError:
            continue
        if birthday < today:
            dates.append(birthday.isoformat())
    return _one(dates)


def parse_front_lines(lines: Sequence[str]) -> dict[str, str]:
    """Accept OCR lines in visual order and omit ambiguous or unrecognized fields."""
    cleaned = [" ".join(normalize("NFKC", line).split()) for line in lines]
    cleaned = [line for line in cleaned if line]
    name, name_rows = _full_name(cleaned)
    result = _address(cleaned, name_rows)
    if name:
        result["full_name"] = name
    if birthday := _birth_date(cleaned):
        result["dob"] = birthday
    return result
