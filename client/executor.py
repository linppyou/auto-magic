"""One tracked Python execution, usable without Qt, scheduler or a control server."""

import argparse
import sqlite3
import sys
from pathlib import Path

from filelock import FileLock, Timeout

from contracts.tasks import TaskEvent

from . import storage, workflows
from .hubstudio import Environments
from .storage import ClientError
from .tasks import journal
from .tasks.resources import REASONS, Monitor
from .tasks.sheets import Job


def run_one(
    hub: Environments,
    request: workflows.Request,
    initial: TaskEvent,
    *,
    notify=lambda _: None,
    progress=lambda _: None,
    allow_open=lambda: True,
) -> workflows.Result:
    """Persist every transition before proceeding. No task inputs enter the journal."""
    if initial.run_id != request.run_id or initial.workflow_id != request.workflow_id:
        raise ClientError("执行参数与排队记录不匹配。")
    last = initial

    def transition(step, status="running", **outcome):
        nonlocal last
        event = journal.advance(last, step, status, **outcome)
        journal.save(hub.data_dir, event)
        last = event
        notify(event)

    def guard():
        if allow_open():
            return True
        if last.step != "resources":
            transition("resources")
            progress("资源不足，等待恢复后再启动…")
        return False

    try:
        result = workflows.execute(hub, request, progress, on_step=transition, before_open=guard)
    except Exception as exc:
        uncertain = last.step in {"open", "connect", "execute", "verify", "close"}
        result = workflows.Result(
            request.run_id,
            request.code,
            request.workflow_id,
            outcome="unknown" if uncertain else "failed",
            detail=str(exc) if isinstance(exc, ClientError) else "本次执行中断，请核实。",
            failed_step=last.step,
            error_code="INTERNAL",
            cleanup="请核实环境是否已释放。" if uncertain else "",
        )
    transition(
        "finish",
        result.outcome,
        error_code=result.error_code or None,
        failed_step=result.failed_step or None,
        needs_check=bool(result.cleanup),
    )
    return result


def debug(root: Path, request: workflows.Request) -> int:
    request.validate()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with FileLock(root / "app.lock", timeout=0):
        if (root / "updates/switch.json").exists():
            raise ClientError("有尚未完成的更新，请先通过启动器恢复。")
        storage.initialize(root)
        journal.recover(root)
        hub = Environments(root)
        monitor = Monitor()
        initial = journal.enqueue(root, [Job(1, request)], storage.profile(root))[0]
        print(f"任务 {initial.run_id}", flush=True)

        def check():
            _, reason = monitor.read(fresh=True).capacity(1)
            if reason:
                print(REASONS[reason], flush=True)
                raise workflows.LaunchStopped(False)
            return True

        result = run_one(
            hub,
            request,
            initial,
            notify=lambda event: print(event.sequence, journal.STEPS[event.step], flush=True),
            allow_open=check,
        )
        print(journal.OUTCOMES[result.outcome], result.detail, result.cleanup)
        return int(result.outcome != "previewed" or bool(result.cleanup))


def main() -> int:
    if any(arg in sys.argv[1:] for arg in ("--ads", "--ads-editor", "--ads-resume", "--ads-template")):
        return ads_main()
    parser = argparse.ArgumentParser(description="在本机已授权且已关闭的 Hubstudio 环境中调试一条预览。")
    parser.add_argument("--environment", required=True)
    parser.add_argument("--workflow", choices=workflows.FLOWS, default="registration")
    parser.add_argument("--key", default="AM-1001")
    parser.add_argument("--name", default="预览样例")
    parser.add_argument("--group", choices=workflows.GROUPS, default="")
    args = parser.parse_args()
    try:
        return debug(
            storage.client_dir(),
            workflows.Request(args.environment, args.workflow, args.key, args.name, args.group),
        )
    except ClientError as exc:
        print(str(exc))
    except Timeout:
        print("本数据目录已有客户端运行，请先关闭或指定独立的 AM_CLIENT_DIR。")
    except (OSError, sqlite3.Error):
        print("无法读写本机数据目录。")
    return 1


def ads_main() -> int:
    from . import ads, ads_catalog
    from .ads_inputs import load_tasks, parse_json_tasks, write_template

    parser = argparse.ArgumentParser(description="运行已发布的 Google Ads 工作流或打开管理员编辑器。")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--ads", metavar="FILE", help="输入 Excel、JSON 文件或 - 从标准输入读取 JSON")
    action.add_argument("--ads-editor", action="store_true", help="独立调试管理员工作流")
    action.add_argument("--ads-resume", metavar="TASK_ID", help="核对并接续指定任务")
    action.add_argument("--ads-template", metavar="FILE", type=Path, help="保存空白 Excel 模板")
    parser.add_argument("--environment", help="管理员调试环境 ID")
    parser.add_argument("--ads-supplement", type=Path, help="接续时重新提供完整的任务文件")
    parser.add_argument(
        "--continue-api", action="store_true", help="查询通过后执行原任务已授权的 API 计划"
    )
    args = parser.parse_args()
    if args.ads_supplement and not args.ads_resume:
        parser.error("请配合 --ads-resume 使用补充资料。")
    if args.continue_api and (not args.ads_resume or args.ads_supplement):
        parser.error("--continue-api 仅用于 --ads-resume 继续已保存的 API 计划。")
    root = storage.client_dir()
    try:
        if args.ads_template:
            write_template(args.ads_template)
            return 0
        if args.ads_editor and not (
            args.environment and args.environment.isascii() and args.environment.isdigit()
        ):
            parser.error("请通过 --environment 指定管理员调试环境。")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with FileLock(root / "app.lock", timeout=0):
            if (root / "updates/switch.json").exists():
                raise ClientError("正在切换客户端版本，请稍后执行。")
            storage.initialize(root)
            journal.recover(root)
            if args.ads_editor:
                ads.open_editor(root, args.environment, ready=lambda msg: print(msg, flush=True))
                return 0
            if args.ads_resume:
                results = [
                    ads.resume(
                        root,
                        args.ads_resume,
                        supplement=args.ads_supplement,
                        continue_api=args.continue_api,
                    )
                ]
            else:
                tasks = (
                    parse_json_tasks(sys.stdin.read(24 * 1024 * 1024 + 1))
                    if args.ads == "-"
                    else load_tasks(Path(args.ads))
                )
                ads_catalog.sync(root)
                results = ads.run_batch(
                    root, tasks, lambda _: None, lambda: False, limit=journal.get_limit(root)
                )
            for result in results:
                ads.output(result)
            if not args.ads_resume and len(results) < len(tasks):
                raise ClientError("已有环境需要保留现场，部分后续任务尚未执行。")
            return int(
                any(
                    row["status"]
                    not in {
                        "completed",
                        "verified",
                        "reviewing",
                        "api_approved",
                        "api_pending",
                        "api_test",
                        "api_disabled",
                    }
                    for row in results
                )
            )
    except ClientError as exc:
        print(str(exc), file=sys.stderr)
    except Timeout:
        print("当前数据目录正由其他客户端使用。", file=sys.stderr)
    except (OSError, sqlite3.Error):
        print("无法读取或保存任务。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
