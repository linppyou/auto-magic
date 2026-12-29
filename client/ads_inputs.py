"""Shared Google Ads task input for the editor, local client, CLI and Excel importer."""

import base64
import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit

from .storage import ClientError
from .tasks import sheets

MODES = {"create": "首次开户", "resume": "接续开户", "check": "仅检查状态", "api": "Ads API 接入"}
API_ACTIONS = {
    "create_project": "创建独立 Cloud 项目",
    "enable_api": "启用 Google Ads API",
    "apply_explorer": "申请 Explorer 权限",
}
ACTIONS = {
    "settings": "确认账号设置",
    "save_payment": "保存付款方式",
    "terms": "同意条款",
    "submit_billing": "提交账单资料",
    "submit_identity": "提交验证资料",
    "pay": "一次性付款",
    **API_ACTIONS,
}
BILLING = {
    "name": "付款人姓名",
    "street": "账单街道",
    "city": "账单城市",
    "state": "账单州",
    "zip": "账单邮编",
    "card_number": "银行卡号",
    "expiry": "有效期 MM/YY",
    "cvv": "卡片安全码",
    "advisor_contact": "接受顾问联系",
    "email_promotions": "接受推广邮件",
}
IDENTITY = {
    "full_name": "法定姓名",
    "street": "居住街道",
    "city": "居住城市",
    "state": "居住州",
    "zip": "居住邮编",
    "dob": "出生日期 YYYY-MM-DD",
    "ssn": "SSN",
    "document_type": "证件类型",
    "front": "证件正面或护照",
    "back": "证件背面",
    "manages_others": "代管其他组织账号",
    "payer_self": "本人支付广告费",
    "eu_political": "投放欧盟政治广告",
}
BOOLEAN_FIELDS = {"manages_others", "payer_self", "eu_political", "advisor_contact", "email_promotions"}
DOCUMENTS = {"passport": "护照", "drivers_license": "驾照"}
REGION = {"country": "US", "timezone": "America/Los_Angeles", "currency": "USD"}
MODES_BY_LABEL = {label: key for key, label in MODES.items()}
MAX_ATTACHMENT = 8 * 1024 * 1024
MAX_JSON = 24 * 1024 * 1024
MAX_BULK_DATA = 64 * 1024 * 1024


@dataclass(frozen=True)
class AdsRequest:
    task_id: str
    environment: str
    mode: str
    version: str = ""
    params: dict = field(default_factory=dict, repr=False)
    authorization: dict = field(default_factory=dict, repr=False)


def _object(value, allowed, label):
    if not isinstance(value, dict) or set(value).difference(allowed):
        raise ClientError(f"{label}格式错误或包含不支持的字段。")
    return value


def _text(value, label, length=256):
    if not isinstance(value, str) or len(value) > length or not value.isprintable():
        raise ClientError(f"{label}请使用不超过 {length} 字符的单行文本。")
    return value.strip()


def _image(value, label, directory):
    # A browser's JSON can only carry selected file bytes. File paths are accepted
    # from a native picker or relative to a local sheet explicitly opened by the user.
    if isinstance(value, dict):
        _object(value, {"mimeType", "data"}, label)
        data = value.get("data")
        if not isinstance(data, str) or len(data) > 4 * ((MAX_ATTACHMENT + 2) // 3):
            raise ClientError(f"{label}内容无效或超过 8 MiB。")
        try:
            raw = base64.b64decode(data, validate=True)
        except ValueError:
            raise ClientError(f"{label}图片编码无效。") from None
    else:
        try:
            if isinstance(value, Path):
                path = value
            elif directory and isinstance(value, str) and value:
                relative = PureWindowsPath(value)
                if relative.anchor or ".." in relative.parts or ":" in value:
                    raise ClientError(f"{label}只能填写任务文件目录内的相对路径。")
                path = directory.joinpath(*relative.parts).resolve(strict=True)
                if not path.is_relative_to(directory):
                    raise ClientError(f"{label}文件超出了任务文件所在目录。")
            else:
                raise ClientError(f"{label}请提供本机选择的图片。")
            if not path.is_file():
                raise ClientError(f"无法读取{label}。")
            with path.open("rb") as stream:
                raw = stream.read(MAX_ATTACHMENT + 1)
        except (OSError, ValueError, RuntimeError):
            raise ClientError(f"无法读取{label}。") from None
    if raw.startswith(b"\xff\xd8\xff") and raw.endswith(b"\xff\xd9"):
        mime = "image/jpeg"
    elif raw.startswith(b"\x89PNG\r\n\x1a\n") and raw.endswith(b"IEND\xaeB`\x82"):
        mime = "image/png"
    else:
        raise ClientError(f"{label}需要有效的 JPG 或 PNG 图片。")
    if len(raw) > MAX_ATTACHMENT or (isinstance(value, dict) and value.get("mimeType") != mime):
        raise ClientError(f"{label}类型不匹配或超过 8 MiB。")
    return {"mimeType": mime, "data": base64.b64encode(raw).decode("ascii")}


def _section(value, fields, label, directory):
    result = {}
    for name, raw in _object(value, fields, label).items():
        title = fields[name]
        if name in BOOLEAN_FIELDS:
            if type(raw) is not bool:
                raise ClientError(f"{title}请输入布尔值。")
            result[name] = raw
        elif name in ("front", "back"):
            result[name] = _image(raw, title, directory)
        elif text := _text(raw, title):
            result[name] = text
    return result


def _materials(params, directory):
    billing = _section(params.get("billing", {}), BILLING, "账单资料", directory)
    identity = _section(params.get("identity", {}), IDENTITY, "验证资料", directory)
    if "card_number" in billing:
        number = re.sub("[ -]", "", billing["card_number"])
        if not re.fullmatch("[0-9]{13,19}", number):
            raise ClientError("银行卡号格式错误。")
        billing["card_number"] = number
    if "expiry" in billing and not re.fullmatch(r"(0[1-9]|1[0-2])/[0-9]{2}", billing["expiry"]):
        raise ClientError("有效期格式应为 MM/YY。")
    if "cvv" in billing and not re.fullmatch("[0-9]{3,4}", billing["cvv"]):
        raise ClientError("卡片安全码格式错误。")
    if "dob" in identity:
        try:
            valid = date.fromisoformat(identity["dob"])
        except ValueError:
            raise ClientError("出生日期格式应为 YYYY-MM-DD。") from None
        if valid.isoformat() != identity["dob"] or valid >= date.today():
            raise ClientError("出生日期无效。")
    if "ssn" in identity:
        digits = identity["ssn"].replace("-", "")
        if not re.fullmatch("[0-9]{4}|[0-9]{9}", digits):
            raise ClientError("SSN 需要四位或九位数字。")
        identity["ssn"] = digits
    if "document_type" in identity and identity["document_type"] not in DOCUMENTS:
        raise ClientError("证件类型仅支持驾照或护照。")
    if ("front" in identity or "back" in identity) and "document_type" not in identity:
        raise ClientError("提供图片时请指定证件类型。")
    if identity.get("document_type") == "passport" and "back" in identity:
        raise ClientError("护照只需要一张图片。")
    return billing, identity


def _authorization(value):
    auth = _object(value, {"actions", "amount", "currency"}, "任务预授权")
    actions = auth.get("actions", [])
    if not isinstance(actions, list) or any(not isinstance(a, str) or a not in ACTIONS for a in actions):
        raise ClientError("预授权动作无效。")
    if len(set(actions)) != len(actions):
        raise ClientError("同一任务的授权动作不能重复。")
    result = {"actions": list(actions)}
    if "pay" in actions:
        amount = _text(auth.get("amount"), "授权金额", 16)
        if auth.get("currency") != "USD" or not re.fullmatch(
            r"(?:0|[1-9][0-9]*)(?:\.[0-9]{1,2})?", amount
        ):
            raise ClientError("付款须指定 USD 和最多两位小数的金额。")
        if Decimal(amount) <= 0:
            raise ClientError("授权金额必须大于零。")
        result.update(amount=format(Decimal(amount), ".2f"), currency="USD")
    elif "amount" in auth or "currency" in auth:
        raise ClientError("请先指定一次性付款授权，再填写授权金额和币种。")
    return result


def _website(value):
    url = _text(value, "网站地址", 2048)
    if "://" not in url:
        url = "https://" + url
    try:
        parsed = urlsplit(url)
        valid = (
            parsed.scheme in ("http", "https")
            and "." in (parsed.hostname or "").strip(".")
            and parsed.username is None
            and parsed.password is None
            and (parsed.port is None or parsed.port > 0)
            and not re.search(r"\s|\\", url)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ClientError("请填写有效的 HTTP 或 HTTPS 网站地址。")
    return parsed._replace(path=parsed.path or "/").geturl()


def parse_request(raw: dict, *, directory: Path | None = None) -> AdsRequest:
    """Validate one task. Only a local file loader may supply its base directory."""
    _object(raw, {"task_id", "environment", "mode", "version", "params", "authorization"}, "任务")
    task_id = _text(raw.get("task_id", ""), "任务编号", 64)
    environment = _text(raw.get("environment", ""), "环境 ID", 32)
    mode = _text(raw.get("mode", ""), "任务模式")
    version = _text(raw.get("version", ""), "工作流版本", 64)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", task_id):
        raise ClientError("请填写唯一任务编号，可用英文、数字、下划线、点和连字符，首位须为字母或数字。")
    if not re.fullmatch("[0-9]{1,32}", environment):
        raise ClientError("请选择目标环境或提供文本格式的环境 ID。")
    if mode not in MODES:
        raise ClientError("任务模式应为 create、resume、check 或 api。")
    if version and not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ClientError("工作流版本应为数字版本号，例如 1.0.0。")
    data = _object(
        raw.get("params", {}),
        {"email", "cid", "website_url", "billing", "identity", "api_project", *REGION},
        "任务参数",
    )
    email = _text(data.get("email", ""), "Google 邮箱", 254).lower()
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ClientError("Google 邮箱格式错误。")
    cid = _text(data.get("cid", ""), "Ads CID", 12)
    if cid and not re.fullmatch(r"[0-9]{10}|[0-9]{3}-[0-9]{3}-[0-9]{4}", cid):
        raise ClientError("Ads CID 需要十位数字。")
    if not email and not cid:
        raise ClientError("请填写目标 Google 邮箱或 Ads CID。")
    if mode == "create" and not (email and data.get("website_url")):
        raise ClientError("首次开户需要指定 Google 邮箱和网站地址。")
    params = {"email": email, "cid": cid.replace("-", "")}
    auth = _authorization(raw.get("authorization", {}))
    project = _text(data.get("api_project", ""), "Cloud 项目 ID", 30)
    grants = set(auth["actions"])
    if project or mode == "api" or grants.intersection(API_ACTIONS):
        if mode == "check" or not email or (mode == "api" and not cid):
            raise ClientError("API 接入需要 Google 邮箱，独立任务还需 CID，不能使用仅检查开户模式。")
        if project != "new" and not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project):
            raise ClientError("请填写明确的 Cloud 项目 ID，或用 new 指定新项目。")
        if ("create_project" in grants) != (project == "new"):
            raise ClientError("只有 new 项目需要并允许授权创建独立 Cloud 项目。")
        params["api_project"] = project
    if mode == "api":
        if grants.difference(API_ACTIONS) or any(data.get(k) for k in set(data) - set(params)):
            raise ClientError("独立 API 任务仅接受邮箱、CID、项目和 API 专属授权。")
        return AdsRequest(task_id, environment, mode, version, params, auth)
    if mode == "check":
        if auth["actions"] or data.get("billing") or data.get("identity") or data.get("website_url"):
            raise ClientError("仅检查状态时请移除提交授权、网站、账单和验证资料。")
    else:
        if any(data.get(key, value) != value for key, value in REGION.items()):
            raise ClientError("本流程仅支持美国、洛杉矶时区和 USD。")
        params.update(REGION)
        if data.get("website_url"):
            params["website_url"] = _website(data["website_url"])
        billing, identity = _materials(data, directory)
        params.update(billing=billing, identity=identity)
    return AdsRequest(task_id, environment, mode, version, params, auth)


# Keep the task key and target first. Only fields actually supplied by each
# row are materialized; an empty consent column grants no action.
_COLUMNS = {
    "task_id": "任务编号",
    "environment": "环境ID",
    "mode": "任务模式",
    "params.email": "Google 邮箱",
    "params.cid": "Ads CID",
    "params.website_url": "网站地址",
    **{f"params.billing.{key}": title for key, title in BILLING.items()},
    **{f"params.identity.{key}": title for key, title in IDENTITY.items()},
    **{f"allow.{key}": f"授权 · {title}" for key, title in ACTIONS.items() if key not in API_ACTIONS},
    "authorization.amount": "付款授权金额",
    "authorization.currency": "付款授权币种",
}
_OLD_WIDTH = len(_COLUMNS)
_COLUMNS.update({
    "params.api_project": "Cloud 项目 ID（可选）",
    **{f"allow.{key}": f"授权 · {title}" for key, title in API_ACTIONS.items()},
})


def write_template(path: Path):
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    if path.suffix.lower() != ".xlsx":
        raise ClientError("模板文件名需要使用 .xlsx 后缀。")
    book = Workbook()
    sheet = book.active
    sheet.title = "Google Ads"
    sheet.freeze_panes = "D2"
    sheet.append(list(_COLUMNS.values()))
    sheet.row_dimensions[1].height = 28
    for key, cell in zip(_COLUMNS, sheet[1], strict=True):
        column = sheet.column_dimensions[cell.column_letter]
        column.width = max(19, len(cell.value) * 2 + 3)
        column.number_format = "@"
        cell.font = Font(color="FFFFFF", bold=True)
        color = "89602B" if key.startswith(("allow.", "authorization.")) else "087A70"
        cell.fill = PatternFill("solid", fgColor=color)
        field_name = key.split(".")[-1]
        options = ()
        hint = key
        if key == "mode":
            options = tuple(MODES.values())
        elif field_name == "document_type":
            options = tuple(DOCUMENTS.values())
        elif field_name in ("front", "back"):
            hint = "相对于此工作簿所在文件夹的 JPG 或 PNG 路径，最大 8 MiB。"
        elif field_name in BOOLEAN_FIELDS or key.startswith("allow."):
            options = ("是", "否")
            if key.startswith("allow."):
                hint = "选“是”仅授权本次任务执行这一项。空白与“否”均为未授权。"
        elif field_name == "currency":
            options = ("USD",)
        elif key == "task_id":
            hint = "为每项独立业务填写唯一编号。接续原任务请从执行记录操作。"
        cell.comment = Comment(hint, "Auto Magic")
        if options:
            rule = DataValidation(type="list", formula1='"' + ",".join(options) + '"', allow_blank=True)
            rule.showErrorMessage = True
            rule.error = "请选择列表中的内容。"
            sheet.add_data_validation(rule)
            rule.add(f"{cell.column_letter}2:{cell.column_letter}{sheets.MAX_JOBS + 1}")
    book.save(path)


def _boolean(value, field_name):
    if value in ("是", "true"):
        return True
    if value in ("否", "false"):
        return False
    raise ClientError(f"{_COLUMNS[field_name]}请填写“是”或“否”。")


def _from_row(cells):
    if any(cells[len(_COLUMNS) :]):
        raise ClientError("请移除多出的列。")
    raw = {"authorization": {"actions": []}}
    for path, cell in zip(_COLUMNS, cells):
        value = cell.strip()
        if not value:
            continue
        if path.startswith("allow."):
            if _boolean(value, path):
                raw["authorization"]["actions"].append(path.removeprefix("allow."))
            continue
        *keys, name = path.split(".")
        parent = raw
        for key in keys:
            parent = parent.setdefault(key, {})
        if name in BOOLEAN_FIELDS:
            value = _boolean(value, path)
        elif name == "mode":
            value = MODES_BY_LABEL.get(value, value)
        elif name == "document_type":
            value = next((k for k, v in DOCUMENTS.items() if v == value), value)
        parent[name] = value
    return raw


def _sheet_rows(data):
    width = 0
    for row_number, cells in enumerate(sheets._excel(data), 1):
        if row_number == 1:
            width = _OLD_WIDTH if not any(cells[_OLD_WIDTH:]) else len(_COLUMNS)
            if cells[:width] != list(_COLUMNS.values())[:width] or any(cells[width:]):
                raise ClientError("请使用 Google Ads 专用任务模板并保留表头。")
        elif any(cells[width:]):
            raise ClientError(f"第 {row_number} 行存在没有表头的数据。")
        elif row_number > 10_000:
            raise ClientError("表格行数过多，请删除多余的空行。")
        elif any(c.strip() for c in cells):
            try:
                yield row_number, _from_row(cells)
            except ClientError as exc:
                raise ClientError(f"第 {row_number} 行 · {exc}") from None


def _validate_rows(rows, directory):
    requests = []
    seen = set()
    attachment_bytes = 0
    for number, row in rows:
        if len(requests) >= sheets.MAX_JOBS:
            raise ClientError(f"每批最多 {sheets.MAX_JOBS} 项任务，请分批导入。")
        try:
            request = parse_request(row, directory=directory)
            if request.task_id in seen:
                raise ClientError("本批次任务编号重复。")
            seen.add(request.task_id)
            identity = request.params.get("identity", {})
            for side in ("front", "back"):
                attachment_bytes += len(identity.get(side, {}).get("data", ""))
            if attachment_bytes > MAX_BULK_DATA:
                raise ClientError("本批次图片编码后超过 64 MiB，请分批导入。")
            requests.append(request)
        except ClientError as exc:
            raise ClientError(f"第 {number} 行 · {exc}") from None
    if not requests:
        raise ClientError("没有任务，请至少提供一条记录。")
    return requests


def load_sheet_bytes(data: bytes, *, directory: Path | None = None) -> list[AdsRequest]:
    if len(data) > sheets.MAX_BYTES:
        raise ClientError("表格超过 2 MiB，请分批导入。")
    try:
        return _validate_rows(_sheet_rows(data), directory)
    except ClientError:
        raise
    except Exception:
        raise ClientError("无法读取 Excel 文件，请核对工作簿格式。") from None


def editor_row(data: bytes, number: int, attachments: dict) -> AdsRequest:
    """Read exactly the selected draft row. Browser filenames confer no local filesystem access."""
    if len(data) > sheets.MAX_BYTES or type(number) is not int or not 1 <= number <= sheets.MAX_JOBS:
        raise ClientError("请选择 2 MiB 以内的工作簿和有效的任务序号。")
    try:
        row = next(
            (item for index, (_, item) in enumerate(_sheet_rows(data), 1) if index == number), None
        )
        if row is None:
            raise ClientError("未找到所选序号的任务。")
        identity = row.get("params", {}).get("identity", {})
        for side in ("front", "back"):
            expected = identity.get(side)
            if not expected:
                continue
            file = attachments.get(side)
            if not file or file.get("name") != PureWindowsPath(expected).name:
                raise ClientError(f"请手动选择与表格中{IDENTITY[side]}文件名匹配的图片。")
            identity[side] = {"mimeType": file["mimeType"], "data": file["data"]}
        return parse_request(row)
    except ClientError:
        raise
    except Exception:
        raise ClientError("无法读取 Excel 任务，请核对所选行。") from None


def _unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ClientError("JSON 含有重复的字段名。")
        obj[key] = value
    return obj


def parse_json_tasks(text: str, *, directory: Path | None = None) -> list[AdsRequest]:
    if len(text) > MAX_JSON:
        raise ClientError("JSON 过大，请分批导入。")
    try:
        parsed = json.loads(text, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        raise ClientError("请提供有效的 JSON 任务对象或任务数组。") from None
    rows = parsed if isinstance(parsed, list) else [parsed]
    return _validate_rows(enumerate(rows, 1), directory)


def load_tasks(path: Path) -> list[AdsRequest]:
    if path.suffix.lower() not in (".json", ".xlsx"):
        raise ClientError("请选择 Google Ads 的 Excel 或 JSON 文件。")
    try:
        directory = path.resolve(strict=True).parent
        with path.open("rb") as stream:
            if path.suffix.lower() == ".xlsx":
                return load_sheet_bytes(stream.read(sheets.MAX_BYTES + 1), directory=directory)
            data = stream.read(MAX_JSON + 1)
            if len(data) > MAX_JSON:
                raise ClientError("JSON 文件超过 24 MiB，请分批导入。")
            return parse_json_tasks(data.decode("utf-8-sig"), directory=directory)
    except (OSError, ValueError, RuntimeError):
        raise ClientError("无法读取文件，请核对本机文件权限和编码。") from None
