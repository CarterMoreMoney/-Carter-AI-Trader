"""The MT5 password can be piped in (03-carter-user.ps1 asks for it with PowerShell's prompt)."""

import io

import pytest

from carter.gateway import __main__ as cli
from carter.gateway.credentials import CredentialsError


def test_password_line_strips_line_ending_and_bom() -> None:
    assert cli.read_password_line(io.BytesIO("\ufeffS3cret:pässword\r\n".encode())) == "S3cret:pässword"


def test_password_line_keeps_inner_and_trailing_spaces() -> None:
    assert cli.read_password_line(io.BytesIO(b"a b  \n")) == "a b  "


def test_empty_password_is_refused() -> None:
    with pytest.raises(CredentialsError):
        cli.read_password_line(io.BytesIO(b"\r\n"))


def test_store_credentials_from_pipe(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    saved = {}

    def fake_save(creds, home):
        saved["creds"] = creds
        return home / "mt5.cred"

    class FakeStdin:
        buffer = io.BytesIO(b"pw-from-powershell\r\n")

    monkeypatch.setattr(cli, "save_credentials", fake_save)
    monkeypatch.setattr(cli, "ensure_gateway_key", lambda home: b"k")
    monkeypatch.setattr(cli.sys, "stdin", FakeStdin())
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("must not prompt"))
    assert cli.store_credentials(tmp_path, 32521051, "Deriv-Demo", password_stdin=True) == 0
    creds = saved["creds"]
    assert (creds.login, creds.server, creds.password) == (32521051, "Deriv-Demo", "pw-from-powershell")


def test_cli_parses_new_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}
    monkeypatch.setattr(cli, "_require_windows", lambda: None)
    monkeypatch.setattr(cli, "carter_home", lambda: "home")
    monkeypatch.setattr(cli, "store_credentials", lambda *a: seen.setdefault("args", a) and 0)
    cli.main(["store-credentials", "--login", "123", "--server", "Deriv-Demo", "--password-stdin"])
    assert seen["args"] == ("home", 123, "Deriv-Demo", True)
