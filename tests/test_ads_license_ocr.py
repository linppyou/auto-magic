from pathlib import Path
from struct import pack

import pytest

from client import ads_license_ocr
from client.ads_license_front import parse_front_lines


@pytest.fixture
def ocr_dependencies(monkeypatch):
    rapidocr = pytest.importorskip("rapidocr")
    onnxruntime = pytest.importorskip("onnxruntime")
    from rapidocr.inference_engine.onnxruntime.main import DownloadFile

    def reject_download(*args, **kwargs):
        pytest.fail("Bundled OCR attempted to resolve a model through its downloader.")

    monkeypatch.setattr(DownloadFile, "run", reject_download)
    return rapidocr, onnxruntime


@pytest.fixture
def ocr_app(ocr_dependencies, monkeypatch):
    from PySide6.QtWidgets import QApplication

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    yield QApplication.instance() or QApplication([])


def _write_front(path: Path, *, rotate: bool) -> None:
    from PySide6.QtGui import QColor, QFont, QImage, QPainter, QTransform

    photo = QImage(1101, 680, QImage.Format.Format_RGB32)
    photo.fill(QColor("white"))
    painter = QPainter(photo)
    font = QFont("Arial")
    font.setPixelSize(40)
    painter.setFont(font)
    painter.setPen(QColor("black"))
    lines = (
        "DRIVER LICENSE",
        "LN SAMPLE",
        "FN AVERY MORGAN",
        "4219 DEMO AVE",
        "EXAMPLE CITY, CA 90210",
        "DOB 01/23/1987",
    )
    for index, line in enumerate(lines):
        painter.drawText(190, 115 + index * 72, line)
    painter.end()

    if rotate:
        photo = photo.transformed(QTransform().rotate(-90))
    assert photo.save(str(path))
    if rotate:
        # EXIF orientation 6 instructs the JPEG reader to rotate the pixels clockwise.
        orientation = b"Exif\0\0II*\0\x08\0\0\0" + pack("<HHHIHHI", 1, 0x0112, 3, 1, 6, 0, 0)
        encoded = path.read_bytes()
        segment = b"\xff\xe1" + pack(">H", len(orientation) + 2) + orientation
        path.write_bytes(encoded[:2] + segment + encoded[2:])


def test_bundled_ocr_uses_local_models_and_disables_telemetry(ocr_dependencies, monkeypatch):
    rapidocr, onnxruntime = ocr_dependencies
    model_dir = Path(rapidocr.__file__).resolve().parent / "models"
    original_disable = onnxruntime.disable_telemetry_events
    calls = []

    def disable_telemetry():
        calls.append(True)
        original_disable()

    monkeypatch.setattr(onnxruntime, "disable_telemetry_events", disable_telemetry)
    config = ads_license_ocr._windows_ocr().cfg
    for task in ("Det", "Cls", "Rec"):
        model = Path(config[task].model_path)
        assert model.is_file() and model.is_relative_to(model_dir)
    assert calls == [True]


def test_bundled_ocr_requires_all_models(ocr_dependencies, monkeypatch, tmp_path):
    rapidocr, _ = ocr_dependencies
    monkeypatch.setattr(rapidocr, "__file__", str(tmp_path / "__init__.py"))
    with pytest.raises(FileNotFoundError, match="bundled.*models"):
        ads_license_ocr._windows_ocr()


@pytest.mark.parametrize(("name", "rotate"), [("驾照测试.png", False), ("驾照测试.jpg", True)])
def test_bundled_ocr_reads_front_license_fields(ocr_app, tmp_path, name, rotate):
    path = tmp_path / name
    _write_front(path, rotate=rotate)

    assert parse_front_lines(ads_license_ocr._windows_lines(path)) == {
        "full_name": "AVERY MORGAN SAMPLE",
        "street": "4219 DEMO AVE",
        "city": "EXAMPLE CITY",
        "state": "CA",
        "zip": "90210",
        "dob": "1987-01-23",
    }


def test_bundled_ocr_rejects_corrupt_images(ocr_app, tmp_path):
    path = tmp_path / "broken.jpg"
    path.write_bytes(b"broken JPEG")

    assert ads_license_ocr._windows_lines(path) == []
