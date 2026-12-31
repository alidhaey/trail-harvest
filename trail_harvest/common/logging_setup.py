"""Configuración de logging: consola legible + fichero detallado, sin secretos."""

from __future__ import annotations

import logging
import re
import sys
from datetime import date
from pathlib import Path

from .fsutil import make_private_dir

_REDACTIONS: list[tuple[re.Pattern[str], str]] = [
    # JWT (tokens DI / JWT_WEB / bearer de la Personal API)
    (re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]*"), "[REDACTED-JWT]"),
    # Tokens personales de Lichess (lip_…), estén donde estén
    (re.compile(r"\blip_[A-Za-z0-9_-]+"), "lip_[REDACTED]"),
    # Token de un bot de Telegram (va en la URL de su API)
    (re.compile(r"\d{6,}:[A-Za-z0-9_-]{30,}"), "[REDACTED-BOT]"),
    # Cabeceras "ApiKey <clave>" / "Bearer <token>"
    (re.compile(r"\b(ApiKey|Bearer)\s+[^\s\"',}]+"), r"\1 [REDACTED]"),
    # pares clave=valor / "clave": "valor" con nombres sensibles
    (
        re.compile(
            r"""(?ix)
            (["']?(?:password|passwd|pwd|token|access_token|refresh_token|
                     di_token|di_refresh_token|authorization|cookie|
                     api_key|apikey|personal_api_key|client_secret)["']?
             \s*[:=]\s*)
            (?:(?:Bearer|ApiKey)\s+)?["']?[^\s"',}]+["']?
            """
        ),
        r"\1[REDACTED]",
    ),
]


def redact(text: str) -> str:
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


class RedactingFilter(logging.Filter):
    """Elimina tokens y contraseñas de cualquier mensaje antes de emitirlo."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - un mensaje mal formado no debe romper el log
            return True
        cleaned = redact(message)
        if cleaned != message or record.args:
            record.msg = cleaned
            record.args = None
        return True


def setup_logging(
    *, verbose: bool, log_dir: Path | None, name: str = "garmin"
) -> Path | None:
    """Configura el logging raíz. Devuelve la ruta del fichero de log, si hay.

    Consola: INFO (DEBUG con ``verbose``) con mensajes cortos.
    Fichero: siempre DEBUG con fecha, en ``<log_dir>/<name>-YYYY-MM-DD.log``.
    """
    # Un error al escribir el log (p. ej. `sync --dry-run | head`) no debe
    # llenar la salida de tracebacks ni afectar a la sincronización.
    logging.raiseExceptions = False
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    root.setLevel(logging.DEBUG)
    redactor = RedactingFilter()

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)-7s %(name)s: %(message)s" if verbose else "%(message)s",
            datefmt="%H:%M:%S",
        )
    )
    console.addFilter(redactor)
    root.addHandler(console)

    log_path: Path | None = None
    if log_dir is not None:
        make_private_dir(log_dir.parent)  # la carpeta de datos: a veces lo primero que se crea es el log
        log_dir.mkdir(exist_ok=True)
        log_path = log_dir / f"{name}-{date.today().isoformat()}.log"
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
        )
        file_handler.addFilter(redactor)
        root.addHandler(file_handler)

    # Librerías ruidosas: solo avisos, salvo en modo verbose.
    for noisy in ("garminconnect", "urllib3", "curl_cffi", "boto3", "botocore"):
        logging.getLogger(noisy).setLevel(logging.INFO if verbose else logging.WARNING)

    return log_path
