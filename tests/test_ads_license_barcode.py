import pytest

from client.ads_license_barcode import parse_aamva, read_barcode


def _payload(*elements, version=b"11"):
    document = b"DL" + b"\n".join(elements) + b"\r"
    jurisdiction = b"ZXZXAEXAMPLE\nDAIOTHER CITY\r"
    header = b"@\n\x1e\rANSI 999999" + version + b"0002"
    designators = f"DL0041{len(document):04d}ZX{41 + len(document):04d}{len(jurisdiction):04d}"
    return header + designators.encode("ascii") + document + jurisdiction


def test_barcode_reads_only_requested_fields_in_dl_subfile():
    payload = _payload(
        "DCSFAÇADE".encode("latin-1"),
        b"DACSAMPLE",
        b"DADTEST",
        b"DCUJR",
        b"DAG12 SAMPLE RD",
        b"DAHAPT 3",
        b"DAIEXAMPLE CITY",
        b"DAJMA",
        b"DAK012340000",
        b"DCGUSA",
        b"DAQSAMPLE999",
        b"DBB01012000",
        b"DBD01012020",
        b"DBA01012030",
    )
    assert parse_aamva(payload) == {
        "full_name": "SAMPLE TEST FAÇADE JR",
        "street": "12 SAMPLE RD APT 3",
        "city": "EXAMPLE CITY",
        "state": "MA",
        "zip": "01234",
        "dob": "2000-01-01",
    }


def test_barcode_supports_older_combined_given_names_and_zip_extension():
    payload = _payload(
        b"DCSDEMO", b"DCTSAMPLE,TEST", b"DAJMA", b"DAK012345678", b"DBB02292000", version=b"02"
    )
    assert parse_aamva(payload) == {
        "full_name": "SAMPLE TEST DEMO",
        "state": "MA",
        "zip": "01234-5678",
        "dob": "2000-02-29",
    }


@pytest.mark.parametrize("value", [b"02/29/2000", b"20000229", b"02291999", b"01012999"])
def test_barcode_does_not_fill_an_invalid_birth_date(value):
    assert parse_aamva(_payload(b"DAJMA", b"DBB" + value)) == {"state": "MA"}


def test_barcode_leaves_truncated_and_unavailable_values_blank():
    payload = _payload(
        b"DACSAMPLE",
        b"DCSDEM",
        b"DDET",
        b"DAG12 SAMPLE RD",
        b"DAHNONE",
        b"DAIunavl",
        b"DAJMA",
        b"DAKBAD",
        b"DCGUSA",
    )
    assert parse_aamva(payload) == {"street": "12 SAMPLE RD", "state": "MA"}


def test_barcode_rejects_non_us_and_malformed_subfiles():
    assert parse_aamva(_payload(b"DAJON", b"DCGCAN", b"DACSAMPLE", b"DCSDEMO", b"DBB20000101")) == {}
    assert parse_aamva(_payload(b"DAJMA", b"DAJCA")) == {}
    assert parse_aamva(_payload(b"DAJMA").replace(b"DL0041", b"DL0042")) == {}
    assert parse_aamva(b"DAJMA\nDAK01234") == {}


@pytest.mark.parametrize("image_type", ["png", "jpg"])
def test_barcode_decodes_a_synthetic_image(tmp_path, image_type):
    zxingcpp = pytest.importorskip("zxingcpp")
    pytest.importorskip("PySide6.QtGui")
    from PySide6.QtGui import QImage, QTransform

    payload = _payload(
        b"DCSDEMO", b"DACSAMPLE", b"DAG12 SAMPLE RD", b"DAJMA", b"DAK01234", b"DCGUSA", b"DBB09151995"
    )
    barcode = zxingcpp.create_barcode(payload, zxingcpp.BarcodeFormat.PDF417)
    rendered = zxingcpp.write_barcode_to_image(barcode, scale=4)
    pixels = memoryview(rendered)
    height, width = pixels.shape
    image = QImage(pixels, width, height, width, QImage.Format.Format_Grayscale8)
    photo = tmp_path / f"sample.{image_type}"
    assert image.transformed(QTransform().rotate(90)).save(str(photo))
    assert read_barcode(photo) == {
        "full_name": "SAMPLE DEMO",
        "street": "12 SAMPLE RD",
        "state": "MA",
        "zip": "01234",
        "dob": "1995-09-15",
    }
