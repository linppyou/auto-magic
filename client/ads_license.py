"""Local recognition of driver's license fields used by Ads."""

from pathlib import Path

from . import ads_license_barcode, ads_license_ocr
from .ads_inputs import MAX_ATTACHMENT
from .ads_license_front import parse_front_lines


def recognize_license(path: Path, side: str) -> dict[str, str]:
    try:
        if not path.is_file() or not 0 < path.stat().st_size <= MAX_ATTACHMENT:
            return {}
    except OSError:
        return {}
    if side == "back":
        return ads_license_barcode.read_barcode(path)
    return parse_front_lines(ads_license_ocr.read_lines(path))
