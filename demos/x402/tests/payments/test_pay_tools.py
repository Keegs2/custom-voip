"""tools/new_wallet.py: the key goes to the named file only."""
from __future__ import annotations

import importlib.util
import stat
from pathlib import Path

from eth_account import Account

TOOLS = Path(__file__).resolve().parents[2] / "tools"


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"x402_tool_{name}", TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_new_wallet_writes_the_key_to_the_file_only(tmp_path: Path, capsys):
    key_file = tmp_path / "agent.key"
    tool = load("new_wallet")
    assert tool.main(["--key-file", str(key_file)]) == 0
    key = key_file.read_text().strip()
    out = capsys.readouterr()
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    assert len(key) == 64 and key not in out.out + out.err
    assert Account.from_key(key).address in out.out

    assert tool.main(["--key-file", str(key_file)]) == 1          # never overwritten
    assert key_file.read_text().strip() == key
    assert key not in capsys.readouterr().err


def test_approval_tool_refuses_a_key_file_others_can_read(tmp_path: Path, monkeypatch):
    import pytest

    monkeypatch.syspath_prepend(str(TOOLS))
    tool = load("permit2_allowance")
    key_file = tmp_path / "loose.key"
    key_file.write_text(Account.create().key.hex())
    key_file.chmod(0o644)
    with pytest.raises(SystemExit, match="readable by others"):
        tool.load_key(key_file)
    key_file.chmod(0o600)
    assert tool.load_key(key_file).address.startswith("0x")
