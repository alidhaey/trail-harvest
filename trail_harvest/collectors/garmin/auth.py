"""Autenticación con Garmin Connect.

Reglas:
- ``open_session`` solo usa los tokens guardados. Nunca hace login SSO por
  sí mismo, salvo que haya una terminal y el usuario lo acepte.
- ``interactive_login`` (subcomando ``login``) es el único punto que hace
  SSO + MFA. Credenciales por ``GARMIN_EMAIL``/``GARMIN_PASSWORD`` o prompt.
- Los tokens los escribe la librería: ``<tokens_dir>/garmin_tokens.json``,
  0600 dentro de un directorio 0700, de forma atómica. Los refrescos a mitad
  de ejecución también se persisten solos.
- Nunca se loguean contraseñas ni tokens.
"""

from __future__ import annotations

import contextlib
import getpass
import logging
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING

from .client import AuthRequiredError, translated

if TYPE_CHECKING:
    from garminconnect import Garmin

log = logging.getLogger(__name__)

DEFAULT_TOKENS_DIR = Path("~/.garminconnect")
TOKEN_FILENAME = "garmin_tokens.json"


def token_file(tokens_dir: Path) -> Path:
    return tokens_dir.expanduser() / TOKEN_FILENAME


def _new_api(email: str | None = None, password: str | None = None) -> Garmin:
    from garminconnect import Garmin

    # retry_attempts=0: los reintentos son nuestros (common.pacing).
    return Garmin(
        email=email,
        password=password,
        prompt_mfa=prompt_mfa if email else None,
        retry_attempts=0,
    )


def prompt_mfa() -> str:
    code = input("Código MFA de Garmin: ").strip()
    if not code:
        raise AuthRequiredError("No se introdujo código MFA")
    return code


def resolve_credentials() -> tuple[str, str]:
    """Credenciales desde el entorno o, si faltan, por prompt (getpass)."""
    email = os.environ.get("GARMIN_EMAIL") or input("Email de Garmin Connect: ").strip()
    password = os.environ.get("GARMIN_PASSWORD") or getpass.getpass("Contraseña: ")
    if not email or not password:
        raise AuthRequiredError("Email y contraseña son obligatorios")
    return email, password


def _check_token_permissions(path: Path) -> None:
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return
    if mode & 0o077:
        log.warning("Permisos %o en %s; corrigiendo a 600", mode, path)
        with contextlib.suppress(OSError):
            path.chmod(0o600)


def open_session(tokens_dir: Path) -> Garmin:
    """Abre una sesión solo con tokens guardados (sin credenciales).

    Lanza ``AuthRequiredError`` si no hay tokens o Garmin los rechaza, y
    ``RateLimitedError``/``ServerError`` si Garmin no responde bien.
    """
    path = token_file(tokens_dir)
    if not path.exists():
        raise AuthRequiredError(f"No hay tokens en {path}")
    _check_token_permissions(path)
    api = _new_api()
    with translated():
        api.login(tokenstore=str(tokens_dir.expanduser()))
    log.debug("Sesión abierta con tokens guardados")
    return api


def interactive_login(tokens_dir: Path, *, force: bool = False) -> Garmin:
    """Login SSO completo (con MFA si la cuenta lo tiene) y guarda los tokens."""
    tokens_dir = tokens_dir.expanduser()
    path = token_file(tokens_dir)

    if not force and path.exists():
        try:
            api = open_session(tokens_dir)
        except AuthRequiredError:
            log.info("Los tokens guardados ya no son válidos; hace falta login.")
        else:
            log.info("Ya hay una sesión válida en %s (usa --force para rehacerla).", path)
            return api

    email, password = resolve_credentials()
    api = _new_api(email, password)
    del password  # la librería borra su copia tras el login

    # Con --force (o tokens inválidos) apartamos el fichero viejo para que la
    # librería haga login con credenciales; si falla, lo restauramos.
    backup: Path | None = None
    if path.exists():
        backup = path.with_name(path.name + ".bak")
        os.replace(path, backup)
    try:
        log.info("Iniciando sesión en Garmin Connect (puede tardar ~20 s)...")
        with translated():
            api.login(tokenstore=str(tokens_dir))
            # login() ya guarda los tokens, pero silencia errores al escribir:
            # lo repetimos para que un fallo de disco no pase desapercibido.
            api.client.dump(str(tokens_dir))
    except BaseException:
        if backup is not None and not path.exists():
            os.replace(backup, path)
        raise
    if backup is not None:
        with contextlib.suppress(OSError):
            backup.unlink()
    _check_token_permissions(path)
    log.info("Sesión iniciada. Tokens guardados en %s", path)
    return api
