"""Fichero de configuración de ``sync --all`` (F-026), ``consolidate`` (F-036), ``backup`` (F-041),
las notificaciones (F-050) y ``s3`` (F-051).

``~/.config/trail-harvest/config.toml`` (o ``--config``)::

    data_dir = "~/datos/trail-harvest"
    sources = ["garmin", "garmin-health", "strava", "lichess", "chesscom", "fics"]
    consolidate_dir = "consolidate"   # F-036; relativo a data_dir
    backup_dir = "/media/usb/trail-harvest-backup"   # F-041; ruta absoluta

    [garmin]
    formats = ["original", "gpx"]
    max_cooldowns = 1

    [notify]                      # F-050
    when = "changes"              # changes | always | failures
    summary = true                # F-052: lo nuevo y los totales
    verify_days = 30              # F-054: recordar `verify`; 0: nunca
    s3_verify_days = 180          # F-056: recordar `s3 --verify`; 0: nunca

    [s3]                          # F-051
    bucket = "mi-bucket"
    prefix = "trail-harvest"
    profile = "default"           # de ~/.aws

``[notify]`` y ``[s3]`` tienen sus propias claves. Las demás secciones son
opcionales, una por fuente, y cada una lleva opciones del ``sync`` de esa fuente, con
``_`` en vez de ``-`` (``min_delay`` → ``--min-delay``). Sin cuentas (cada
recolector usa la de su token o usuario guardado) y sin secretos (siguen en
sus ficheros 0600). Sin fichero, valen los valores por defecto.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_FILE = Path("~/.config/trail-harvest/config.toml")

# Orden por defecto: Garmin antes que Strava, para que Strava enlace lo que
# Garmin acaba de traer en vez de descargarlo.
KNOWN_SOURCES = ("garmin", "garmin-health", "strava", "lichess", "chesscom", "fics")
# Las que se pueden elegir en verify y status: los datos de salud van con garmin.
DATA_SOURCES = tuple(s for s in KNOWN_SOURCES if s != "garmin-health")

NOTIFY_CHANNELS = ("telegram", "email")
NOTIFY_WHEN = ("changes", "always", "failures")

# Las decide sync --all o no van en el fichero (cuentas: F-026).
RESERVED_OPTIONS = {
    "data_dir": "va arriba del todo, fuera de las secciones",
    "consolidate_dir": "va arriba del todo, fuera de las secciones",
    "backup_dir": "va arriba del todo, fuera de las secciones",
    "dry_run": "se pasa a sync --all",
    "verbose": "se pasa a sync --all (-v)",
    "user": "las cuentas no van en el fichero: guárdala con el subcomando de la fuente",
}


class ConfigError(Exception):
    """El fichero de configuración no es válido."""


@dataclass(frozen=True)
class NotifyConfig:
    when: str = "changes"
    channels: tuple[str, ...] | None = None  # None: los que tengan credenciales
    ignore_new: tuple[str, ...] = ()  # fuentes cuyas novedades no bastan para avisar
    summary: bool = False  # lo nuevo y los totales de cada fuente (F-052)
    verify_days: int = 30  # recordar `verify` si hace más días que no se pasa; 0: nunca (F-054)
    s3_verify_days: int = 180  # lo mismo con `s3 --verify`, si hay sección [s3] (F-056)


@dataclass(frozen=True)
class S3Config:
    bucket: str
    prefix: str = ""  # sin '/' en los extremos
    profile: str | None = None  # None: la cadena de credenciales normal de AWS
    region: str | None = None

    @property
    def url(self) -> str:
        return f"s3://{self.bucket}/{self.prefix}"


@dataclass(frozen=True)
class Config:
    data_dir: Path | None = None
    sources: tuple[str, ...] = KNOWN_SOURCES
    consolidate_dir: Path | None = None  # tal cual; relativo a data_dir (F-036)
    backup_dir: Path | None = None  # absoluta (F-041)
    notify: NotifyConfig = NotifyConfig()
    s3: S3Config | None = None
    options: dict[str, dict[str, Any]] = field(default_factory=dict)
    path: Path | None = None  # fichero leído; None si no había

    def argv(self, source: str) -> list[str]:
        """Opciones de la sección ``[source]`` como argumentos de su ``sync``."""
        return options_to_argv(self.options.get(source, {}))


def options_to_argv(options: dict[str, Any]) -> list[str]:
    argv: list[str] = []
    for key, value in options.items():
        flag = "--" + key.replace("_", "-")
        if value is True:
            argv.append(flag)
        elif value is False:
            continue
        elif isinstance(value, list):
            argv += [flag, *(str(v) for v in value)]
        else:
            argv += [flag, str(value)]
    return argv


def load_config(path: Path | None = None) -> Config:
    """Lee y valida el fichero. Sin ``path``, el de por defecto si existe."""
    explicit = path is not None
    path = (path or DEFAULT_CONFIG_FILE).expanduser()
    if not path.exists():
        if explicit:
            raise ConfigError(f"no existe el fichero de configuración {path}")
        return Config()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path}: {e}") from e
    return parse_config(data, path)


def _section(data: dict[str, Any], name: str, keys: tuple[str, ...], where: str) -> dict[str, Any]:
    section = data.pop(name, {})
    if not isinstance(section, dict):
        raise ConfigError(f"{where}[{name}] debe ser una sección")
    for key in section:
        if key not in keys:
            raise ConfigError(f"{where}[{name}] clave desconocida {key!r} (válidas: {', '.join(keys)})")
    return section


def _parse_notify(data: dict[str, Any], where: str) -> NotifyConfig:
    section = _section(data, "notify", ("when", "channels", "ignore_new", "summary", "verify_days", "s3_verify_days"), where)
    when = section.get("when", "changes")
    if when not in NOTIFY_WHEN:
        raise ConfigError(f"{where}[notify] when debe ser uno de: {', '.join(NOTIFY_WHEN)}")
    lists: dict[str, tuple[str, ...]] = {}
    for key, valid in (("channels", NOTIFY_CHANNELS), ("ignore_new", KNOWN_SOURCES)):
        if key in section:
            value = section[key]
            if not isinstance(value, list) or any(v not in valid for v in value):
                raise ConfigError(f"{where}[notify] {key} debe ser una lista con: {', '.join(valid)}")
            lists[key] = tuple(dict.fromkeys(value))
    summary = section.get("summary", False)
    if not isinstance(summary, bool):
        raise ConfigError(f"{where}[notify] summary debe ser true o false")
    days = {"verify_days": 30, "s3_verify_days": 180}
    for key in days:
        value = section.get(key, days[key])
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ConfigError(f"{where}[notify] {key} debe ser un número de días (0: no recordarlo)")
        days[key] = value
    return NotifyConfig(when, lists.get("channels"), lists.get("ignore_new", ()), summary, **days)


def _parse_s3(data: dict[str, Any], where: str) -> S3Config | None:
    if "s3" not in data:
        return None
    section = _section(data, "s3", ("bucket", "prefix", "profile", "region"), where)
    for key, value in section.items():
        if not isinstance(value, str) or (not value.strip() and key != "prefix"):
            raise ConfigError(f"{where}[s3] {key} debe ser un texto")
    if "bucket" not in section:
        raise ConfigError(f"{where}[s3] falta bucket")
    if "/" in section["bucket"]:
        raise ConfigError(f"{where}[s3] bucket es solo el nombre, sin s3:// ni carpetas (van en prefix)")
    return S3Config(
        section["bucket"], section.get("prefix", "").strip("/"), section.get("profile"), section.get("region")
    )


def parse_config(data: dict[str, Any], path: Path | None = None) -> Config:
    where = f"{path}: " if path else ""
    data = dict(data)

    data_dir = data.pop("data_dir", None)
    if data_dir is not None and (not isinstance(data_dir, str) or not data_dir.strip()):
        raise ConfigError(f"{where}data_dir debe ser una ruta (texto)")

    consolidate_dir = data.pop("consolidate_dir", None)
    if consolidate_dir is not None and (not isinstance(consolidate_dir, str) or not consolidate_dir.strip()):
        raise ConfigError(f"{where}consolidate_dir debe ser una ruta (texto)")

    backup_dir = data.pop("backup_dir", None)
    if backup_dir is not None:
        if not isinstance(backup_dir, str) or not backup_dir.strip():
            raise ConfigError(f"{where}backup_dir debe ser una ruta (texto)")
        if not Path(backup_dir).expanduser().is_absolute():
            raise ConfigError(f"{where}backup_dir debe ser una ruta absoluta (mejor en otro disco)")

    sources = data.pop("sources", list(KNOWN_SOURCES))
    if not isinstance(sources, list) or not all(isinstance(s, str) for s in sources):
        raise ConfigError(f"{where}sources debe ser una lista de nombres")
    for s in sources:
        if s not in KNOWN_SOURCES:
            raise ConfigError(f"{where}fuente desconocida en sources: {s!r} (válidas: {', '.join(KNOWN_SOURCES)})")
    if len(set(sources)) != len(sources):
        raise ConfigError(f"{where}sources repite alguna fuente")

    notify = _parse_notify(data, where)
    s3 = _parse_s3(data, where)

    options: dict[str, dict[str, Any]] = {}
    for key, value in data.items():
        if key not in KNOWN_SOURCES:
            raise ConfigError(f"{where}clave desconocida {key!r}")
        if not isinstance(value, dict):
            raise ConfigError(f"{where}[{key}] debe ser una sección")
        for opt, v in value.items():
            if opt in RESERVED_OPTIONS:
                raise ConfigError(f"{where}[{key}] {opt}: {RESERVED_OPTIONS[opt]}")
            if isinstance(v, dict) or (isinstance(v, list) and any(isinstance(x, (dict, list)) for x in v)):
                raise ConfigError(f"{where}[{key}] {opt}: valor no admitido")
        options[key] = dict(value)

    return Config(
        data_dir=Path(data_dir).expanduser() if data_dir else None,
        sources=tuple(sources),
        consolidate_dir=Path(consolidate_dir) if consolidate_dir else None,
        backup_dir=Path(backup_dir).expanduser() if backup_dir else None,
        notify=notify,
        s3=s3,
        options=options,
        path=path,
    )
