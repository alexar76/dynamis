import pytest

from dynamis_server import checks, hybrid


@pytest.fixture(autouse=True)
def _spot_check_record(tmp_path, monkeypatch):
    """Every test starts with an empty check record in its own folder and no background check rounds."""
    monkeypatch.setenv("DYNAMIS_CHECKS", "off")
    monkeypatch.setenv("DYNAMIS_CHECKS_FILE", str(tmp_path / "checks.json"))
    checks.record.data, checks.record.loaded = {}, False
    monkeypatch.setenv("DYNAMIS_RELAY_KEY_FILE", str(tmp_path / "relay-key.json"))
    # Operator decisions (admin networks, audit, model policy, licence settings) in the test's own folder.
    monkeypatch.setenv("DYNAMIS_OPERATOR_DIR", str(tmp_path / "operator"))
    hybrid._keys = None
    yield
    hybrid._keys = None
    checks.record.data, checks.record.loaded = {}, False


def gguf(template: str = "{{ messages[0]['content'] }}", tensor_floats: int = 65536, version: int = 3,
         tensors: int = 1) -> bytes:
    """A minimal, well-formed GGUF file: two metadata keys and one f32 tensor."""
    import struct

    def s(text: str) -> bytes:
        b = text.encode()
        return struct.pack("<Q", len(b)) + b

    out = b"GGUF" + struct.pack("<IQQ", version, tensors, 2)
    out += s("general.architecture") + struct.pack("<I", 8) + s("llama")
    out += s("tokenizer.chat_template") + struct.pack("<I", 8) + s(template)
    out += s("w") + struct.pack("<I", 1) + struct.pack("<Q", tensor_floats) + struct.pack("<I", 0) + struct.pack("<Q", 0)
    out += b"\0" * ((32 - len(out) % 32) % 32)
    return out + bytes(range(256)) * (tensor_floats * 4 // 256)
