"""Developer-only commands. Never included in an automatic client update."""

import argparse
import subprocess
import sys
from pathlib import Path
from threading import Event

from .package import OUTPUT, PACKAGE, URL, build


def main():
    parser = argparse.ArgumentParser(description="Auto Magic · Automa 本机预览")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("build", help="从固定版本源码构建自部署 ZIP")
    commands.add_parser("serve", help="启动原版工作流使用的只读表单")
    commands.add_parser("native", help="在独立 Chromium 测试官方原包")
    for command in ("local", "hub"):
        test = commands.add_parser(command, help="在独立 Chromium 或指定 Hubstudio 环境验证自部署包")
        test.add_argument("--archive", type=Path, default=OUTPUT / PACKAGE)
        test.add_argument("--screenshots", type=Path)
        if command == "hub":
            test.add_argument("--environment", required=True)
            test.add_argument(
                "--interactive", action="store_true", help="打开插件供本机试用，等待回车后关闭"
            )
            test.add_argument("--sha256", required=True, help="从可信构建机取得的包摘要")
    args = parser.parse_args()
    if args.action == "build":
        print(build())
        return 0
    if args.action == "serve":
        from .fixture import serve

        with serve():
            print(f"只读预览页 {URL}，按 Ctrl+C 结束。", flush=True)
            Event().wait()
    from playwright.sync_api import Error

    from client.storage import ClientError

    from .check import CheckFailed, run

    archive = getattr(args, "archive", OUTPUT / PACKAGE)
    environment = getattr(args, "environment", None)
    digest = ""
    if args.action == "local":
        digest = archive.with_suffix(".zip.sha256").read_text("ascii").split()[0]
    if args.action == "hub":
        if not environment.isascii() or not environment.isdecimal():
            parser.error("请指定单个数字环境 ID。")
        digest = args.sha256
    try:
        run(
            archive,
            digest,
            environment=environment,
            baseline=args.action == "native",
            screenshots=getattr(args, "screenshots", None),
            interactive=getattr(args, "interactive", False),
        )
    except (CheckFailed, ClientError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except Error as exc:
        print(f"浏览器检查未完成（{type(exc).__name__}），请复核内核、扩展及页面。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        print(f"操作失败（{type(exc).__name__}），请检查文件、摘要、构建工具和端口。", file=sys.stderr)
        sys.exit(1)
