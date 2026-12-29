"""Keep the credential and its intended destination bound together."""

import hashlib
import sys
from uuid import uuid4

from . import ClientError


def _backend():
    # Explicit native backends prevent fallback to an unprotected file backend.
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring

        vault = WinVaultKeyring()
        vault.persist = "local machine"
        return vault
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring

        return Keyring()
    from keyring.backends.SecretService import Keyring

    return Keyring()


def _service(origin: str) -> str:
    return "AutoMagic/" + hashlib.sha256(origin.encode()).hexdigest()


def read(origin: str, ref: str) -> str:
    try:
        value = _backend().get_password(_service(origin), ref)
    except Exception:
        raise ClientError("无法读取系统凭据库，请检查当前用户权限。") from None
    if not value:
        raise ClientError("系统凭据缺失，请重新登录。")
    return value


def write(origin: str, value: str) -> str:
    ref = str(uuid4())
    try:
        _backend().set_password(_service(origin), ref, value)
    except Exception:
        raise ClientError("无法写入系统凭据库，请检查权限后重试。") from None
    return ref


def forget(origin: str, ref: str) -> bool:
    if not ref:
        return True
    try:
        _backend().delete_password(_service(origin), ref)
        return True
    except Exception:
        # A prior cleanup can succeed before the local receipt is recorded.
        try:
            return _backend().get_password(_service(origin), ref) is None
        except Exception:
            return False


def probe(origin: str) -> None:
    """Verify local storage before rotating the active device credential."""
    marker = uuid4().hex
    ref = write(origin, marker)
    try:
        if read(origin, ref) != marker:
            raise ClientError("系统凭据库自检失败。")
    finally:
        forget(origin, ref)
