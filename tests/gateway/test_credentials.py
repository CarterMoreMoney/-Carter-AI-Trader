"""DPAPI storage. Platform behaviour is checked everywhere; encryption itself on Windows CI."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from carter.gateway import __main__ as gateway_main
from carter.gateway.credentials import (
    CredentialsError,
    UnsupportedPlatform,
    ensure_gateway_key,
    load_credentials,
    load_gateway_key,
    protect,
    save_credentials,
)
from carter.gateway.mt5_adapter import Credentials

CREDS = Credentials(31234567, "Demo-Pa55word:with\\odd'chars", "Deriv-Demo")


def test_platform_behaviour(tmp_path: Path) -> None:
    if sys.platform == "win32":
        save_credentials(CREDS, tmp_path)
        assert load_credentials(tmp_path) == CREDS
    else:
        with pytest.raises(UnsupportedPlatform):
            save_credentials(CREDS, tmp_path)
        with pytest.raises(UnsupportedPlatform):
            protect(b"x")


def test_gateway_commands_refuse_to_run_off_windows(capsys: pytest.CaptureFixture[str]) -> None:
    if sys.platform == "win32":
        return  # the Windows job covers the real commands' setup paths
    assert gateway_main.main(["serve"]) == 2
    assert "only on the Windows VPS" in capsys.readouterr().err


def test_config_file_tolerates_powershell_byte_order_mark(tmp_path: Path) -> None:
    (tmp_path / "gateway.json").write_bytes(b'\xef\xbb\xbf{"terminal_path": "C:\\\\Carter\\\\mt5"}')
    gateway_main.write_config(tmp_path, server_offset_seconds=7200)
    config = gateway_main.read_config(tmp_path)
    assert config == {"terminal_path": "C:\\Carter\\mt5", "server_offset_seconds": 7200}


def test_missing_files_give_clear_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CARTER_GATEWAY_KEY", raising=False)
    with pytest.raises(CredentialsError, match="does not exist"):
        load_credentials(tmp_path)
    with pytest.raises(CredentialsError, match="does not exist"):
        load_gateway_key(tmp_path)
    monkeypatch.setenv("CARTER_GATEWAY_KEY", "k" * 40)
    assert load_gateway_key(tmp_path) == "k" * 40


@pytest.mark.windows
def test_dpapi_round_trip_and_tamper_detection(tmp_path: Path) -> None:
    path = save_credentials(CREDS, tmp_path)
    stored = path.read_text()
    assert "Pa55word" not in stored and "31234567" not in stored  # nothing readable on disk
    assert load_credentials(tmp_path) == CREDS
    key = ensure_gateway_key(tmp_path)
    assert ensure_gateway_key(tmp_path) == key and len(key) >= 32  # stable once created
    path.write_text(stored[:-8] + "AAAAAAA=")
    with pytest.raises(CredentialsError, match="cannot decrypt"):
        load_credentials(tmp_path)


@pytest.mark.windows
def test_dpapi_rejects_incomplete_credentials(tmp_path: Path) -> None:
    with pytest.raises(CredentialsError, match="required"):
        save_credentials(Credentials(0, "", "Deriv-Demo"), tmp_path)
