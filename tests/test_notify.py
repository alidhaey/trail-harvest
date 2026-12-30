"""Notificaciones de ``sync`` por Telegram y correo (F-050)."""

from __future__ import annotations

import logging
import smtplib
import ssl
from pathlib import Path
from typing import Any

import pytest
import requests

from trail_harvest import cli, notify
from trail_harvest.common.logging_setup import redact
from trail_harvest.config import Config, ConfigError, NotifyConfig, parse_config
from trail_harvest.notify import NotifyError, SourceOutcome

from .test_sync_all import FakeCollectors, _run

TOKEN = "123456789:" + "A" * 35
TELEGRAM = {"token": TOKEN, "chat_id": "42"}
EMAIL = {
    "host": "smtp.example.com",
    "port": 465,
    "security": "ssl",
    "user": "yo@example.com",
    "password": "secreta",
    "from": "yo@example.com",
    "to": "yo@example.com",
}


class FakeTelegram:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.results: dict[str, Any] = {"getMe": {"username": "mi_bot"}, "sendMessage": {}}
        self.error: Exception | None = None
        self.refuse: str | None = None
        monkeypatch.setattr(requests, "post", self.post)

    def post(self, url: str, json: dict[str, Any], timeout: float) -> Any:
        method = url.rsplit("/", 1)[1]
        assert url == f"https://api.telegram.org/bot{TOKEN}/{method}"
        self.calls.append((method, json))
        if self.error:
            raise self.error
        body = {"ok": False, "description": self.refuse} if self.refuse else {"ok": True, "result": self.results[method]}

        class Response:
            status_code = 400 if self.refuse else 200

            def json(self) -> Any:
                return body

        return Response()

    @property
    def sent(self) -> list[str]:
        return [p["text"] for m, p in self.calls if m == "sendMessage"]


@pytest.fixture
def telegram(monkeypatch: pytest.MonkeyPatch) -> FakeTelegram:
    return FakeTelegram(monkeypatch)


class FakeSMTP:
    log: list[Any] = []
    login_error: Exception | None = None

    def __init__(self, host: str, port: int, timeout: float, context: ssl.SSLContext | None = None) -> None:
        FakeSMTP.log.append((type(self).__name__, host, port))

    def __enter__(self) -> FakeSMTP:
        return self

    def __exit__(self, *a: object) -> None:
        pass

    def starttls(self, context: ssl.SSLContext) -> None:
        assert context.verify_mode is ssl.CERT_REQUIRED and context.check_hostname
        FakeSMTP.log.append("starttls")

    def login(self, user: str, password: str) -> None:
        FakeSMTP.log.append(("login", user, password))
        if FakeSMTP.login_error:
            raise FakeSMTP.login_error

    def send_message(self, msg: Any) -> None:
        FakeSMTP.log.append(msg)


class FakeSMTPSSL(FakeSMTP):
    pass


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> type[FakeSMTP]:
    FakeSMTP.log, FakeSMTP.login_error = [], None
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPSSL)
    return FakeSMTP


def out(source: str = "garmin", code: int = 0, downloaded: int = 0) -> SourceOutcome:
    return SourceOutcome(source, code, downloaded, "ok")


# ---- cuándo avisar ------------------------------------------------------------ #


@pytest.mark.parametrize(
    ("when", "outcomes", "expected"),
    [
        ("changes", [out()], False),
        ("changes", [out(), out("strava", downloaded=1)], True),
        ("changes", [out(code=75)], True),
        ("changes", [out(code=4)], False),  # otra sync en marcha no es un fallo
        ("failures", [out(downloaded=3)], False),
        ("failures", [out(code=3)], True),
        ("always", [out()], True),
        ("always", [out(downloaded=1), out("strava", code=130)], False),  # Ctrl+C
    ],
)
def test_when(when: str, outcomes: list[SourceOutcome], expected: bool) -> None:
    assert notify.should_notify(NotifyConfig(when=when), outcomes) is expected


def test_ignore_new_only_silences_news() -> None:
    config = NotifyConfig(ignore_new=("garmin-health",))
    assert not notify.should_notify(config, [out("garmin-health", downloaded=2)])
    assert notify.should_notify(config, [out("garmin-health", code=1)])
    assert notify.should_notify(config, [out("garmin-health", downloaded=2), out(downloaded=1)])


def test_message() -> None:
    subject, body = notify.build_message([out(downloaded=2), out("strava", code=75), out("fics", code=4)])
    assert subject == "trail-harvest: 2 descargadas, fallos en strava"
    assert body.splitlines() == ["✓ garmin: ok", "✗ strava: ok", "✓ fics: ok"]


# ---- sync ---------------------------------------------------------------------- #


def test_sync_without_channels_sends_nothing(data_dir: Path, telegram: FakeTelegram) -> None:
    assert _run(["sync", "--all", "--data-dir", str(data_dir)], Config(), FakeCollectors({"garmin": 1})) == 1
    assert telegram.calls == []


def test_sync_notifies_failure(data_dir: Path, telegram: FakeTelegram) -> None:
    notify.save_credentials("telegram", TELEGRAM)
    assert _run(["sync", "--all", "--data-dir", str(data_dir)], Config(), FakeCollectors({"strava": 3})) == 3
    assert len(telegram.sent) == 1
    assert "fallos en strava" in telegram.sent[0] and "✗ strava: falta autenticarse" in telegram.sent[0]
    assert telegram.calls[0][1]["chat_id"] == "42"


def test_sync_dry_run_never_notifies(data_dir: Path, telegram: FakeTelegram) -> None:
    notify.save_credentials("telegram", TELEGRAM)
    _run(["sync", "--all", "--dry-run", "--data-dir", str(data_dir)], Config(), FakeCollectors({"garmin": 1}))
    assert telegram.calls == []


@pytest.mark.parametrize("error", [requests.ConnectionError(f"/bot{TOKEN}/sendMessage"), RuntimeError(TOKEN)])
def test_failed_notification_keeps_exit_code_and_token_secret(
    data_dir: Path, telegram: FakeTelegram, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    notify.save_credentials("telegram", TELEGRAM)
    telegram.error = error
    config = Config(notify=NotifyConfig(when="always"))
    assert _run(["sync", "--all", "--data-dir", str(data_dir)], config, FakeCollectors()) == 0
    logged = capsys.readouterr().out + next((data_dir / "logs").glob("all-*.log")).read_text()
    assert "No se ha podido notificar" in logged
    assert TOKEN not in logged


def test_one_channel_failing_does_not_stop_the_other(telegram: FakeTelegram, smtp: type[FakeSMTP]) -> None:
    notify.save_credentials("telegram", TELEGRAM)
    notify.save_credentials("email", EMAIL)
    telegram.refuse = "chat not found"
    assert notify.active_channels(NotifyConfig()) == ("telegram", "email")
    assert notify.send_all(("telegram", "email"), "a", "b") == ["telegram"]
    assert smtp.log[-1]["Subject"] == "a"


# ---- correo -------------------------------------------------------------------- #


def test_email_ssl(smtp: type[FakeSMTP]) -> None:
    notify.send_email(EMAIL, "asunto", "✓ cuerpo")
    assert smtp.log[0] == ("FakeSMTPSSL", "smtp.example.com", 465) and "starttls" not in smtp.log
    assert smtp.log[-1].get_content().strip() == "✓ cuerpo" and smtp.log[-1]["Date"]


def test_email_starttls_before_login(smtp: type[FakeSMTP]) -> None:
    notify.send_email({**EMAIL, "port": 587, "security": "starttls"}, "a", "b")
    assert smtp.log[:3] == [("FakeSMTP", "smtp.example.com", 587), "starttls", ("login", "yo@example.com", "secreta")]


def test_email_bad_password(smtp: type[FakeSMTP]) -> None:
    smtp.login_error = smtplib.SMTPAuthenticationError(535, b"secreta")
    with pytest.raises(NotifyError, match="rechazados") as e:
        notify.send_email(EMAIL, "a", "b")
    assert "secreta" not in str(e.value)


# ---- credenciales y subcomandos ------------------------------------------------ #


def test_credentials_are_private() -> None:
    path = notify.save_credentials("telegram", TELEGRAM)
    assert path.stat().st_mode & 0o777 == 0o600
    assert notify.load_credentials("telegram") == TELEGRAM


@pytest.mark.parametrize("content", ["{", "[]", '{"token": "x"}'])
def test_bad_credentials(content: str) -> None:
    notify.save_credentials("telegram", TELEGRAM).write_text(content)
    with pytest.raises(NotifyError):
        notify.load_credentials("telegram")


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    def _answers(secret: str, *answers: str) -> None:
        pending = iter(answers)
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("getpass.getpass", lambda prompt: secret)
        monkeypatch.setattr("builtins.input", lambda prompt: next(pending))

    return _answers


def test_setup_telegram_confirms_chat(telegram: FakeTelegram, terminal: Any) -> None:
    telegram.results["getUpdates"] = [
        {"message": {"chat": {"id": 42, "username": "yo"}}},
        {"message": {"chat": {"id": 66, "username": "intruso"}}},
        {"edited_message": {}},
    ]
    terminal(TOKEN, "", "n", "s")
    assert cli.main(["notify", "telegram"]) == 0
    assert notify.load_credentials("telegram") == TELEGRAM
    assert len(telegram.sent) == 1


def test_setup_saves_nothing_if_test_fails(telegram: FakeTelegram, terminal: Any) -> None:
    telegram.refuse = "Unauthorized"
    terminal(TOKEN)
    assert cli.main(["notify", "telegram", "--chat-id", "42"]) == 1
    assert not notify.credentials_path("telegram").exists()


def test_setup_email(smtp: type[FakeSMTP], terminal: Any) -> None:
    terminal("secreta", "smtp.example.com", "", "yo@example.com", "", "")
    assert cli.main(["notify", "email"]) == 0
    assert notify.load_credentials("email") == EMAIL


def test_setup_needs_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert cli.main(["notify", "email"]) == 2


def test_notify_test_command(telegram: FakeTelegram) -> None:
    assert cli.main(["notify", "test"]) == 2
    notify.save_credentials("telegram", TELEGRAM)
    assert cli.main(["notify", "test"]) == 0
    telegram.refuse = "Unauthorized"
    assert cli.main(["notify", "test"]) == 1


def test_redact_bot_token() -> None:
    assert TOKEN not in redact(f"https://api.telegram.org/bot{TOKEN}/sendMessage")
    logging.getLogger().handlers.clear()


# ---- configuración -------------------------------------------------------------- #


def test_config() -> None:
    assert parse_config({}).notify == NotifyConfig()
    c = parse_config({"notify": {"when": "always", "channels": ["email"], "ignore_new": ["garmin-health"]}})
    assert c.notify == NotifyConfig("always", ("email",), ("garmin-health",)) and c.options == {}


@pytest.mark.parametrize(
    "section",
    ["x", {"when": "nunca"}, {"channels": "email"}, {"channels": ["sms"]}, {"ignore_new": ["polar"]}, {"token": "x"}],
)
def test_bad_config(section: Any) -> None:
    with pytest.raises(ConfigError, match="notify"):
        parse_config({"notify": section})


# ---- fallos de la réplica en S3 (F-053) ------------------------------------------ #


def _s3(data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result: Any, *argv: str) -> int:
    """``s3`` con una réplica falsa: devuelve ``result`` o lo lanza, tras anotar un error si falla."""

    def fake(*args: Any, **kw: Any) -> int:
        if isinstance(result, BaseException):
            raise result
        if result:
            logging.getLogger("trail_harvest.s3").error("La réplica no se ha completado: token=abc %s", "sin red")
        return int(result)

    monkeypatch.setattr("trail_harvest.s3.run_s3", fake)
    config = tmp_path / "config.toml"
    config.write_text(f'data_dir = "{data_dir}"\n[notify]\nwhen = "always"\n[s3]\nbucket = "cubo"\n')
    return cli.main(["s3", "--config", str(config), *argv])


def test_s3_failure_is_notified_with_its_reason(
    data_dir: Path, tmp_path: Path, telegram: FakeTelegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    notify.save_credentials("telegram", TELEGRAM)
    assert _s3(data_dir, tmp_path, monkeypatch, 1) == 1
    [text] = telegram.sent
    assert text.startswith("trail-harvest: fallos en la copia en S3\n\nLa réplica no se ha completado")
    assert "sin red" in text and "abc" not in text
    assert not any(isinstance(h, notify.ErrorCollector) for h in logging.getLogger().handlers)


def test_s3_unexpected_error_is_notified(
    data_dir: Path, tmp_path: Path, telegram: FakeTelegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    notify.save_credentials("telegram", TELEGRAM)
    assert _s3(data_dir, tmp_path, monkeypatch, RuntimeError("vaya")) == 1
    assert "RuntimeError: vaya" in telegram.sent[0]


@pytest.mark.parametrize(("code", "argv"), [(0, []), (4, []), (130, []), (1, ["--dry-run"])])
def test_s3_not_notified(
    data_dir: Path, tmp_path: Path, telegram: FakeTelegram, monkeypatch: pytest.MonkeyPatch, code: int, argv: list[str]
) -> None:
    notify.save_credentials("telegram", TELEGRAM)
    assert _s3(data_dir, tmp_path, monkeypatch, code, *argv) == code
    assert telegram.calls == []


def test_s3_failed_notification_keeps_exit_code(
    data_dir: Path, tmp_path: Path, telegram: FakeTelegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    notify.save_credentials("telegram", TELEGRAM)
    telegram.error = requests.ConnectionError(TOKEN)
    assert _s3(data_dir, tmp_path, monkeypatch, 1) == 1


def test_s3_message_is_short() -> None:
    _, body = notify.build_s3_message([*(f"✗ {i} " + "x" * 5000 for i in range(20)), "20 problemas"])
    assert "… y 16 más" in body and "20 problemas" in body and len(body) < 4000
