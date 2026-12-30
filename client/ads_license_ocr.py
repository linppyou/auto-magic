"""Read a local license image with an offline OCR engine."""

import json
import os
import subprocess
import sys
from pathlib import Path

_IMAGE_PATH = "AM_LICENSE_OCR_PATH"
_TIMEOUT = 20
_MAX_IMAGE_EDGE = 2200

# Built-in JavaScript for Automation bridges Vision without an Xcode or PyObjC dependency.
_VISION = """
ObjC.import('Foundation');
ObjC.import('Vision');

function run() {
    const path = $.NSProcessInfo.processInfo.environment.objectForKey('AM_LICENSE_OCR_PATH');
    const url = $.NSURL.fileURLWithPath(path);
    const request = $.VNRecognizeTextRequest.alloc.init;
    request.recognitionLanguages = $(['en-US']);
    request.usesLanguageCorrection = false;
    const handler = $.VNImageRequestHandler.alloc.initWithURLOptions(url, $.NSDictionary.dictionary);
    if (!handler.performRequestsError($([request]), null)) return '[]';

    const observations = request.results;
    const lines = [];
    for (let index = 0; index < observations.count; index++) {
        const observation = observations.objectAtIndex(index);
        const box = observation.boundingBox;
        const text = ObjC.unwrap(observation.topCandidates(1).firstObject.string);
        lines.push({text, x: box.origin.x, y: box.origin.y + box.size.height / 2});
    }
    lines.sort((a, b) => b.y - a.y || a.x - b.x);
    return JSON.stringify(lines.map(line => line.text));
}
"""


def _windows_ocr():
    import rapidocr
    from onnxruntime import disable_telemetry_events

    models = Path(rapidocr.__file__).resolve().parent / "models"
    model_paths = {
        "Det.model_path": models / "PP-OCRv6_det_small.onnx",
        "Cls.model_path": models / "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        "Rec.model_path": models / "PP-OCRv6_rec_small.onnx",
    }
    if any(not path.is_file() for path in model_paths.values()):
        raise FileNotFoundError("The bundled driver license OCR models are missing.")
    disable_telemetry_events()
    return rapidocr.RapidOCR(
        params={
            # Explicit paths keep model loading local, even without a network connection.
            **{key: str(path) for key, path in model_paths.items()},
            "Global.log_level": "error",
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    )


def check_windows_ocr() -> None:
    """Load the bundled models as part of the Windows installation self-test."""
    engine = _windows_ocr()
    # RapidOCR 3.10.1 initializes each native session on first use.
    engine._load_det_model()
    engine._load_cls_model()
    engine._load_rec_model()


def _windows_lines(path: Path) -> list[str]:
    import numpy
    from PySide6.QtCore import QSize, Qt
    from PySide6.QtGui import QImage, QImageReader

    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isEmpty():
        return []
    if max(size.width(), size.height()) > _MAX_IMAGE_EDGE:
        bounds = QSize(_MAX_IMAGE_EDGE, _MAX_IMAGE_EDGE)
        reader.setScaledSize(size.scaled(bounds, Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read().convertToFormat(QImage.Format.Format_BGR888)
    if image.isNull():
        return []
    pixels = numpy.ndarray(
        (image.height(), image.width(), 3),
        dtype=numpy.uint8,
        buffer=image.constBits(),
        strides=(image.bytesPerLine(), 3, 1),
    ).copy()
    result = _windows_ocr()(pixels)
    return list(result.txts or ())


def read_lines(path: Path) -> list[str]:
    """Return recognized lines, or an empty list if OCR is unavailable or fails."""
    if sys.platform == "win32":
        try:
            return _windows_lines(path)
        except Exception:
            # An OCR library failure should leave the form available for manual entry.
            return []
    if sys.platform != "darwin":
        return []

    try:
        # The selected path is data passed separately from the static program.
        result = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-"],
            input=_VISION,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={**os.environ, _IMAGE_PATH: str(path.resolve(strict=True))},
            encoding="utf-8",
            errors="strict",
            timeout=_TIMEOUT,
            check=True,
        )
        lines = json.loads(result.stdout)
    except (OSError, RuntimeError, UnicodeError, subprocess.SubprocessError, json.JSONDecodeError):
        return []
    if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
        return []
    return [line.strip() for line in lines if line.strip()]
