"""Read the name, address, and birth date from a US driver's license barcode."""

import re
from datetime import date
from pathlib import Path

from .ads_license_front import US_STATES

# ANSI header, AAMVA revision (02 or later), jurisdiction revision and subfile count.
_HEADER = re.compile(rb"@\n\x1e\rANSI [0-9]{6}(?:0[2-9]|[1-9][0-9])[0-9]{2}([0-9]{2})")
_DRIVER_LICENSE = re.compile(rb"DL([0-9]{4})([0-9]{4})")
_WANTED = frozenset(b"DCS DAC DAD DCT DCU DDE DDF DDG DAG DAH DAI DAJ DAK DBB DCG".split())


def _birth_date(value: str) -> str:
    # AAMVA stores the US date of birth as MMDDCCYY.
    if not re.fullmatch(r"[0-9]{8}", value):
        return ""
    try:
        birthday = date(int(value[4:]), int(value[:2]), int(value[2:4]))
    except ValueError:
        return ""
    return birthday.isoformat() if birthday < date.today() else ""


def parse_aamva(payload: bytes) -> dict[str, str]:
    """Extract the relevant fields from the declared DL subfile only."""
    header = _HEADER.match(payload)
    if header is None or int(header[1]) == 0:
        return {}
    # The first subfile begins directly after the 10-byte designators. Its
    # declared length includes the two-byte type and terminating carriage return.
    designator = _DRIVER_LICENSE.match(payload, header.end())
    if designator is None:
        return {}
    offset, length = int(designator[1]), int(designator[2])
    if offset != header.end() + 10 * int(header[1]) or offset + length > len(payload):
        return {}
    document = payload[offset : offset + length]
    if not document.startswith(b"DL") or not document.endswith(b"\r") or b"\r" in document[:-1]:
        return {}

    values = {}
    for line in document[2:-1].split(b"\n"):
        code = line[:3]
        if code not in _WANTED:
            continue
        if code in values:
            return {}
        value = line[3:].decode("latin-1").strip()
        values[code] = (
            value if value.isprintable() and value.upper() not in {"NONE", "UNAVL", "UNAVAIL"} else ""
        )

    state = values.get(b"DAJ", "").upper()
    country = values.get(b"DCG", "").upper()
    if country != "USA" and (country or state not in US_STATES):
        return {}

    fields = {}
    family = values.get(b"DCS", "")
    given = values.get(b"DAC", "")
    middle = values.get(b"DAD", "")
    if not given:
        # Earlier AAMVA revisions stored first and middle names together.
        given = values.get(b"DCT", "").replace(",", " ")
        middle = ""
    if given and family and not any(values.get(code) == "T" for code in (b"DDE", b"DDF", b"DDG")):
        fields["full_name"] = " ".join(" ".join((given, middle, family, values.get(b"DCU", ""))).split())

    street = values.get(b"DAG", "")
    if street:
        fields["street"] = " ".join(filter(None, (street, values.get(b"DAH", ""))))
    if city := values.get(b"DAI", ""):
        fields["city"] = city
    if state in US_STATES:
        fields["state"] = state
    zip_match = re.fullmatch(r"([0-9]{5})(?:[- ]?([0-9]{4}))?", values.get(b"DAK", ""))
    if zip_match:
        postal, extension = zip_match.groups()
        fields["zip"] = postal + (f"-{extension}" if extension and extension != "0000" else "")
    if birthday := _birth_date(values.get(b"DBB", "")):
        fields["dob"] = birthday
    return {key: value for key, value in fields.items() if len(value) <= 256}


def read_barcode(path: Path) -> dict[str, str]:
    """Decode an image on the current device and leave uncertain data blank."""
    import zxingcpp
    from PySide6.QtGui import QImageReader

    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        return {}

    decoded = [
        fields
        for barcode in zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.PDF417)
        if (fields := parse_aamva(barcode.bytes))
    ]
    if decoded and all(fields == decoded[0] for fields in decoded[1:]):
        return decoded[0]
    return {}
