"""Notificaciones por Telegram y correo: de ``sync`` (F-050) y de los fallos de ``s3``
(F-053), de ``consolidate`` y de la configuración (F-054).

Al terminar ``python -m trail_harvest sync`` se envía un resumen por los
canales configurados; ``s3`` y ``consolidate`` solo avisan si fallan. Las credenciales las guarda ``notify telegram`` /
``notify email`` en ``~/.config/trail-harvest/`` (0600), fuera de
``config.toml``; la sección ``[notify]`` solo dice cuándo avisar y por dónde.

Un fallo al notificar se anota en el log, pero nunca cambia el resultado de
la sincronización o de la réplica. La URL de Telegram lleva el token: ni ella ni el texto de
las excepciones de ``requests`` (que la incluyen) se muestran nunca.
"""

from __future__ import annotations

import getpass
import json
import logging
import smtplib
import ssl
import stat
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Any

import requests

from .common.fsutil import atomic_write_bytes
from .common.logging_setup import redact
from .common.runner import EXIT_INTERRUPTED, EXIT_ITEMS_FAILED, EXIT_LOCKED, EXIT_OK, EXIT_USAGE
from .config import NOTIFY_CHANNELS, NotifyConfig

log = logging.getLogger("trail_harvest.notify")

CREDENTIALS_DIR = Path("~/.config/trail-harvest")
TELEGRAM_API = "https://api.telegram.org"
TIMEOUT_S = 20
MAX_DIFFERENCES = 5  # por fuente, en el mensaje
# Ni un lock ocupado (otra sync ya está en ello) ni un Ctrl+C son fallos de la fuente.
NOT_FAILURES = (EXIT_OK, EXIT_LOCKED, EXIT_INTERRUPTED)

REQUIRED = {
    "telegram": ("token", "chat_id"),
    "email": ("host", "port", "security", "user", "password", "from", "to"),
}


class NotifyError(Exception):
    """No se ha podido notificar. El mensaje nunca contiene secretos."""


@dataclass(frozen=True)
class SourceOutcome:
    """Resultado de una fuente, listo para el mensaje."""

    source: str
    code: int
    downloaded: int
    text: str
    detail: tuple[str, ...] = ()  # líneas del resumen (F-052)
    differences: tuple[str, ...] = ()  # lo guardado que no coincide con la web (F-058)


# --------------------------------------------------------------------------- #
# Credenciales
# --------------------------------------------------------------------------- #


def credentials_path(channel: str) -> Path:
    return CREDENTIALS_DIR.expanduser() / f"{channel}.json"


def save_credentials(channel: str, data: dict[str, Any]) -> Path:
    path = credentials_path(channel)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write_bytes(path, (json.dumps(data, indent=2, sort_keys=True) + "\n").encode(), mode=0o600)
    return path


def load_credentials(channel: str) -> dict[str, Any]:
    path = credentials_path(channel)
    hint = f"Ejecuta `python -m trail_harvest notify {channel}`."
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        raise NotifyError(f"{channel} no está configurado. {hint}") from None
    except (OSError, ValueError) as e:
        raise NotifyError(f"{path} es ilegible ({type(e).__name__}). {hint}") from None
    if not isinstance(data, dict) or any(not data.get(k) for k in REQUIRED[channel]):
        raise NotifyError(f"{path} está incompleto. {hint}")
    if mode & 0o077:
        log.warning("%s tiene permisos %o; deberían ser 600", path, mode)
    return data


def active_channels(config: NotifyConfig) -> tuple[str, ...]:
    """Los de ``channels``; si no se indican, los que tengan credenciales guardadas."""
    if config.channels is not None:
        return config.channels
    return tuple(c for c in NOTIFY_CHANNELS if credentials_path(c).is_file())


# --------------------------------------------------------------------------- #
# Envío
# --------------------------------------------------------------------------- #


def _telegram_call(token: str, method: str, payload: dict[str, Any] | None = None) -> Any:
    try:
        resp = requests.post(f"{TELEGRAM_API}/bot{token}/{method}", json=payload or {}, timeout=TIMEOUT_S)
        body = resp.json()
    except requests.RequestException as e:  # su texto lleva la URL, con el token
        raise NotifyError(f"Telegram: error de red o de respuesta ({type(e).__name__})") from None
    if not isinstance(body, dict) or not body.get("ok"):
        why = body.get("description") if isinstance(body, dict) else None
        raise NotifyError(f"Telegram: HTTP {resp.status_code} ({why or 'sin detalle'})")
    return body.get("result")


def send_telegram(cred: dict[str, Any], subject: str, body: str) -> None:
    _telegram_call(cred["token"], "sendMessage", {"chat_id": cred["chat_id"], "text": f"{subject}\n\n{body}"})


def send_email(cred: dict[str, Any], subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, cred["from"], cred["to"]
    msg["Date"], msg["Message-ID"] = formatdate(localtime=True), make_msgid(domain="trail-harvest.local")
    msg.set_content(body)
    context = ssl.create_default_context()
    try:
        smtp: smtplib.SMTP
        if cred["security"] == "ssl":
            smtp = smtplib.SMTP_SSL(cred["host"], int(cred["port"]), timeout=TIMEOUT_S, context=context)
        else:
            smtp = smtplib.SMTP(cred["host"], int(cred["port"]), timeout=TIMEOUT_S)
        with smtp:
            if cred["security"] != "ssl":
                smtp.starttls(context=context)  # si el servidor no lo admite, falla: nunca en claro
            smtp.login(cred["user"], cred["password"])
            smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        raise NotifyError(f"correo: usuario o contraseña rechazados (SMTP {e.smtp_code})") from None
    except (smtplib.SMTPException, OSError, ValueError) as e:
        raise NotifyError(f"correo: no se ha podido enviar ({type(e).__name__})") from None


SENDERS: dict[str, Callable[[dict[str, Any], str, str], None]] = {
    "telegram": send_telegram,
    "email": send_email,
}


def send_all(channels: Sequence[str], subject: str, body: str) -> list[str]:
    """Envía por cada canal; el fallo de uno no impide los demás. Devuelve los que fallaron."""
    failed = []
    for channel in channels:
        try:
            SENDERS[channel](load_credentials(channel), subject, body)
            log.info("Notificación enviada por %s", channel)
        except NotifyError as e:
            log.warning("No se ha podido notificar: %s", e)
            failed.append(channel)
        except Exception as e:  # noqa: BLE001 - notificar nunca debe tumbar una sync ya terminada
            log.warning("No se ha podido notificar por %s: error inesperado (%s)", channel, type(e).__name__)
            failed.append(channel)
    return failed


# --------------------------------------------------------------------------- #
# Resumen de una sync
# --------------------------------------------------------------------------- #


def verify_reminder(config: NotifyConfig, last: datetime | None, now: datetime | None = None) -> str:
    """Recordatorio de ``verify`` si toca (F-054); vacío si no."""
    return _reminder(config.verify_days, last, now, "de los datos", "los datos", "verify")


def s3_verify_reminder(config: NotifyConfig, last: datetime | None, now: datetime | None = None) -> str:
    """Recordatorio de ``s3 --verify`` si toca (F-056); vacío si no."""
    return _reminder(config.s3_verify_days, last, now, "de la copia en S3", "la copia en S3", "s3 --verify")


def _reminder(every: int, last: datetime | None, now: datetime | None, of_what: str, what: str, command: str) -> str:
    if not every:
        return ""
    if last is None:
        why = f"Aún no consta ninguna comprobación completa {of_what}"
    else:
        days = ((now or datetime.now(UTC)) - last).days
        if days <= every:
            return ""
        why = f"Hace {days} días que no se comprueba {what}" if what.startswith("la ") else f"Hace {days} días que no se comprueban {what}"
    return f"ℹ {why}: python -m trail_harvest {command}"


def build_message(outcomes: Sequence[SourceOutcome], reminder: str = "") -> tuple[str, str]:
    new = sum(o.downloaded for o in outcomes)
    failed = [o.source for o in outcomes if o.code not in NOT_FAILURES]
    subject = f"trail-harvest: {new} descargadas" if new else "trail-harvest: sin novedades"
    if failed:
        subject += f", fallos en {', '.join(failed)}"
    different = [o.source for o in outcomes if o.differences]
    if different:
        subject += f", datos distintos en {', '.join(different)}"
    lines = []
    for o in outcomes:
        lines.append(f"{'✗' if o.code not in NOT_FAILURES else '✓'} {o.source}: {o.text}")
        lines += [f"   {line}" for line in o.detail]
        lines += [f"   {line}" for line in _difference_lines(o.differences)]
    if reminder:
        lines += ["", reminder]
    return subject, "\n".join(lines)


def _difference_lines(texts: Sequence[str]) -> list[str]:
    if not texts:
        return []
    lines = ["⚠ No coincide con lo guardado (se conserva lo tuyo):", *(f"  {t}" for t in texts[:MAX_DIFFERENCES])]
    if len(texts) > MAX_DIFFERENCES:
        lines.append(f"  … y {len(texts) - MAX_DIFFERENCES} más (ver el log)")
    return lines


def should_notify(config: NotifyConfig, outcomes: Sequence[SourceOutcome]) -> bool:
    if any(o.code == EXIT_INTERRUPTED for o in outcomes):
        return False  # la ha cortado el usuario (o el apagado)
    if config.when == "always" or any(o.code not in NOT_FAILURES or o.differences for o in outcomes):
        return True
    return config.when == "changes" and any(o.downloaded for o in outcomes if o.source not in config.ignore_new)


def notify_sync(config: NotifyConfig, outcomes: Sequence[SourceOutcome], reminder: str = "") -> bool:
    """Devuelve si el aviso ha salido por algún canal. ``reminder`` se añade, pero no basta para avisar."""
    channels = active_channels(config)
    if not channels or not should_notify(config, outcomes):
        return False
    return len(send_all(channels, *build_message(outcomes, reminder))) < len(channels)


# --------------------------------------------------------------------------- #
# Fallos de la réplica en S3 (F-053), de la consolidación y de la configuración (F-054)
# --------------------------------------------------------------------------- #

MAX_ERRORS = 5
MAX_ERROR_CHARS = 300


class ErrorCollector(logging.Handler):
    """Guarda los errores que se anotan en el log mientras está activo: son el motivo del fallo."""

    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(redact(record.getMessage()).strip())

    def __enter__(self) -> ErrorCollector:
        logging.getLogger().addHandler(self)
        return self

    def __exit__(self, *exc: object) -> None:
        logging.getLogger().removeHandler(self)


def _error_lines(errors: Sequence[str]) -> list[str]:
    lines = [e if len(e) <= MAX_ERROR_CHARS else e[: MAX_ERROR_CHARS - 1] + "…" for e in errors]
    if len(lines) > MAX_ERRORS:  # el último es el resumen
        hidden = len(lines) - MAX_ERRORS
        lines = [*lines[: MAX_ERRORS - 1], f"… y {hidden} más (ver el log)", lines[-1]]
    return lines or ["Sin detalle: ver el log"]


def build_s3_message(errors: Sequence[str]) -> tuple[str, str]:
    footer = "No se ha borrado nada. La próxima ejecución lo volverá a intentar."
    return "trail-harvest: fallos en la copia en S3", "\n".join([*_error_lines(errors), "", footer])


def build_consolidate_message(errors: Sequence[str]) -> tuple[str, str]:
    footer = "Lo descargado no se toca, y el fichero consolidado anterior se conserva."
    return "trail-harvest: fallos en la consolidación", "\n".join([*_error_lines(errors), "", footer])


def build_config_message(error: str) -> tuple[str, str]:
    footer = "No se ha sincronizado nada, y así seguirá hasta que se corrija."
    return "trail-harvest: error en la configuración", "\n".join([*_error_lines([redact(error)]), "", footer])


def _notify_failure(config: NotifyConfig, code: int, message: tuple[str, str]) -> None:
    """Avisa solo si falla, sea cual sea ``when``: todos sus valores incluyen los fallos."""
    channels = active_channels(config)
    if channels and code not in NOT_FAILURES:
        send_all(channels, *message)


def notify_s3(config: NotifyConfig, code: int, errors: Sequence[str]) -> None:
    _notify_failure(config, code, build_s3_message(errors))


def notify_consolidate(config: NotifyConfig, code: int, errors: Sequence[str]) -> None:
    _notify_failure(config, code, build_consolidate_message(errors))


def notify_config_error(error: str, config: NotifyConfig | None = None) -> None:
    """Sin una configuración que se pueda leer, por todos los canales con credenciales."""
    _notify_failure(config or NotifyConfig(), EXIT_USAGE, build_config_message(error))


# --------------------------------------------------------------------------- #
# Configuración: notify telegram | email | test
# --------------------------------------------------------------------------- #

TEST_MESSAGE = ("trail-harvest: prueba", "Las notificaciones funcionan.")


def _ask(prompt: str, default: str = "") -> str:
    value = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip() or default
    if not value:
        raise NotifyError(f"falta un dato: {prompt}")
    return value


def _find_chat(token: str) -> str:
    """Chat desde el que se ha escrito al bot. Cualquiera puede escribirle: se confirma."""
    chats: dict[str, str] = {}
    for update in _telegram_call(token, "getUpdates") or []:
        chat = (update.get("message") or {}).get("chat") or {}
        if chat.get("id") is not None:
            name = chat.get("title") or chat.get("username") or chat.get("first_name") or "sin nombre"
            chats[str(chat["id"])] = str(name)
    for chat_id, name in reversed(chats.items()):
        if input(f"¿Enviar las notificaciones a «{name}» (chat {chat_id})? [s/N]: ").strip().lower() in ("s", "si", "sí"):
            return chat_id
    raise NotifyError("no hay ningún chat elegido: escribe un mensaje al bot y repite, o usa --chat-id")


def _setup_telegram(chat_id: str | None) -> dict[str, Any]:
    print("Crea un bot con @BotFather (/newbot) y copia su token.")
    token = getpass.getpass("Token del bot: ").strip()
    if not token:
        raise NotifyError("falta el token del bot")
    bot = _telegram_call(token, "getMe")
    if chat_id is None:
        input(f"Bot válido: @{bot.get('username')}. Escríbele cualquier mensaje desde Telegram y pulsa Intro…")
        chat_id = _find_chat(token)
    return {"token": token, "chat_id": chat_id}


def _setup_email() -> dict[str, Any]:
    print("Con Gmail y otros hace falta una «contraseña de aplicación», no la de la cuenta.")
    host = _ask("Servidor SMTP", "smtp.gmail.com")
    port = _ask("Puerto (465: SSL, 587: STARTTLS)", "465")
    if not port.isdigit():
        raise NotifyError("el puerto debe ser un número")
    user = _ask("Usuario")
    password = getpass.getpass("Contraseña de aplicación: ")
    if not password:
        raise NotifyError("falta la contraseña")
    sender = _ask("Remitente", user)
    return {
        "host": host,
        "port": int(port),
        "security": "ssl" if port == "465" else "starttls",
        "user": user,
        "password": password,
        "from": sender,
        "to": _ask("Destinatario", sender),
    }


def run_setup(channel: str, chat_id: str | None = None) -> int:
    """Pide los datos, envía una prueba y solo entonces los guarda."""
    if not sys.stdin.isatty():
        log.error("notify %s es interactivo: ejecútalo en una terminal", channel)
        return EXIT_USAGE
    try:
        cred = _setup_telegram(chat_id) if channel == "telegram" else _setup_email()
        SENDERS[channel](cred, *TEST_MESSAGE)
        path = save_credentials(channel, cred)
    except NotifyError as e:
        log.error("%s. No se ha guardado nada.", e)
        return EXIT_ITEMS_FAILED
    except (KeyboardInterrupt, EOFError):
        print()
        return EXIT_INTERRUPTED
    log.info("Mensaje de prueba enviado. Configuración guardada en %s (permisos 600).", path)
    return EXIT_OK


def run_test(config: NotifyConfig) -> int:
    channels = active_channels(config)
    if not channels:
        log.error("No hay ningún canal configurado: `notify telegram` o `notify email`")
        return EXIT_USAGE
    return EXIT_ITEMS_FAILED if send_all(channels, *TEST_MESSAGE) else EXIT_OK
