"""Initial account provisioning, schema updates and device revocation."""

import argparse
import getpass
import os
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .auth import NewUser, add_user
from .db import Settings, build_engine, migrate, utc_now
from .installations import link_legacy, revoke_session
from .models import Audit, Device, Installation


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m server.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="Apply migrations to the configured database")
    create = commands.add_parser("create-user")
    create.add_argument("name")
    create.add_argument("--role", choices=("member", "admin"), default="member")
    revoke = commands.add_parser("revoke-device")
    revoke.add_argument("device_id", type=UUID)
    link = commands.add_parser(
        "link-devices", help="Merge verified legacy records from one installation"
    )
    link.add_argument("--current", required=True, type=UUID)
    link.add_argument("--previous", required=True, type=UUID, nargs="+")
    args = parser.parse_args(argv)
    engine = build_engine(Settings.from_env())
    try:
        if args.command == "migrate":
            migrate(engine)
            return
        now = utc_now()
        with Session(engine) as db:
            if args.command == "create-user":
                password = os.environ.get("AM_PASSWORD") or getpass.getpass("Password: ")
                try:
                    credentials = NewUser(username=args.name, password=password)
                except ValidationError:
                    parser.error("用户名应为 1–64 个可显示字符，首尾禁止空白。密码不能为空")
                add_user(db, credentials, args.role, "cli", now)
            elif args.command == "link-devices":
                link_legacy(db, str(args.current), [str(v) for v in args.previous], now)
            else:
                station = db.get(Installation, str(args.device_id))
                device = db.get(Device, station.current_device_id if station else str(args.device_id))
                if not device:
                    parser.error("设备不存在")
                device.enabled = False
                revoke_session(device)
                db.add(
                    Audit(
                        actor="cli", action="revoke_device", resource=device.device_id, occurred_at=now
                    )
                )
            db.commit()
    except IntegrityError:
        parser.error("记录已存在或数据冲突")
    except ValueError as error:
        parser.error(str(error))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
