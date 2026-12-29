"""Parse a whole parameter sheet before scheduling anything. Keep input values in memory."""

import csv
import io
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile

from ..storage import ClientError
from ..workflows import FLOWS, GROUPS, Request

HEADERS = ("环境ID", "工作流", "测试编号", "演示名称", "演示分组")
MAX_JOBS = 1000
MAX_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class Job:
    row_number: int
    request: Request


def template(path: Path):
    """Only a header, never an executable example row."""
    if path.suffix.lower() == ".csv":
        with path.open("w", encoding="utf-8-sig", newline="") as fp:
            csv.writer(fp).writerow(HEADERS)
        return
    if path.suffix.lower() != ".xlsx":
        raise ClientError("模板请使用 .xlsx 或 .csv 后缀。")
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "批量任务"
    sheet.freeze_panes = "A2"
    sheet.sheet_view.showGridLines = True
    sheet.append(HEADERS)
    sheet.row_dimensions[1].height = 28
    notes = (
        "从浏览器环境页复制已关闭的环境 ID，按文本填写。相同环境按行串行执行。",
        "从下拉框选择预览工作流。",
        "AM- 加 4 至 8 位数字，例如 AM-1001。",
        "请填 1 至 36 字的虚构名称。",
        "仅分组登记预览需要填写，普通登记请留空。",
    )
    for cell, width, note in zip(sheet[1], (26, 22, 19, 32, 18), notes, strict=True):
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="087A70")
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.comment = Comment(note, "Auto Magic")
        column = sheet.column_dimensions[cell.column_letter]
        column.width = width
        column.number_format = "@"
    for letter, names in (("B", FLOWS.values()), ("E", GROUPS)):
        validation = DataValidation(type="list", formula1='"' + ",".join(names) + '"', allow_blank=True)
        validation.showErrorMessage = True
        validation.error = "请使用下拉框里的选项。"
        validation.add(f"{letter}2:{letter}{MAX_JOBS + 1}")
        sheet.add_data_validation(validation)
    workbook.save(path)


def _excel(data: bytes):
    from openpyxl import load_workbook

    with ZipFile(io.BytesIO(data)) as archive:
        if len(archive.filelist) > 100 or sum(f.file_size for f in archive.filelist) > 12 * 1024**2:
            raise ClientError("表格解压后过大，请使用空白模板重新填写。")
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
    try:
        if len(book.sheetnames) != 1 or not book.worksheets or book.active.sheet_state != "visible":
            raise ClientError("请保留一张可见的任务工作表。")
        sheet = book.active
        # Do not silently drop rows because of stale Excel dimension metadata.
        sheet.reset_dimensions()
        for number, cells in enumerate(sheet.rows, 1):
            values = []
            for cell in cells:
                value = cell.value
                if value is None:
                    values.append("")
                elif cell.data_type in ("f", "e") or type(value) not in (str, int):
                    raise ClientError(f"第 {number} 行包含公式或非文本内容，请改用纯文本。")
                elif type(value) is int and len(str(value)) > 15:
                    raise ClientError(f"第 {number} 行数字过长，请从原始数据重新按文本填写。")
                else:
                    values.append(str(value))
            yield values
    finally:
        book.close()


def _parse(rows) -> list[Job]:
    titles = {value: key for key, value in FLOWS.items()}
    jobs = []
    for number, row in enumerate(rows, 1):
        if number > 10_000:
            raise ClientError("表格行数过多，请删除多余的空行。")
        values = [v.strip() for v in row]
        if number == 1:
            if tuple(values[:5]) != HEADERS or any(values[5:]):
                raise ClientError("首行应依次为 " + "、".join(HEADERS) + "。请使用模板填写。")
            continue
        if not any(values):
            continue
        if len(jobs) >= MAX_JOBS:
            raise ClientError(f"每批最多 {MAX_JOBS} 项任务，请分批导入。")
        if any(values[5:]):
            raise ClientError(f"第 {number} 行有多余的列。")
        code, flow, key, name, group = (values + [""] * 5)[:5]
        request = Request(code, titles.get(flow, flow), key, name, group)
        try:
            request.validate()
        except ClientError as exc:
            raise ClientError(f"第 {number} 行 · {exc}") from None
        jobs.append(Job(number, request))
    if not jobs:
        raise ClientError("没有任务，请在表头下至少填写一行。")
    return jobs


def load(path: Path) -> list[Job]:
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ClientError("表格超过 2 MiB，请分批导入。")
        if path.suffix.lower() == ".csv":
            return _parse(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True))
        if path.suffix.lower() == ".xlsx":
            return _parse(_excel(data))
        raise ClientError("请选择 .xlsx 或 UTF-8 编码的 .csv 文件。")
    except ClientError:
        raise
    except Exception:
        raise ClientError("无法读取表格，请检查文件权限、Excel 格式或 CSV 的 UTF-8 编码。") from None
