"""Archive safety failures must precede running any downloaded executable."""
import hashlib
import importlib.util
from pathlib import Path
import stat
import zipfile

import pytest

spec = importlib.util.spec_from_file_location("previous_upgrade", Path(__file__).resolve().parents[1] /
                                            "scripts/test_previous_package_upgrade.py")
upgrade = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upgrade)


def archive(tmp_path, members):
    path = tmp_path / "codex-watchdog-v2.3.14-linux-x64.zip"
    with zipfile.ZipFile(path, "w") as zipped:
        for name, mode in members:
            item = zipfile.ZipInfo(name)
            # ZipInfo normalizes backslashes on Windows when constructed; retain
            # the deliberately unsafe raw member name for the Unix reader test.
            item.filename = name
            item.external_attr = mode << 16
            zipped.writestr(item, b"fixture")
    checksum = tmp_path / "SHA256SUMS.txt"
    checksum.write_text(hashlib.sha256(path.read_bytes()).hexdigest() + "  " + path.name + "\n")
    return path, checksum


@pytest.mark.parametrize("name,mode", [
    ("codex-watchdog-v2.3.14-linux-x64/../../escape", stat.S_IFREG | 0o700),
    ("/absolute/escape", stat.S_IFREG | 0o700),
    ("other-root/codex-watchdog", stat.S_IFREG | 0o700),
    ("codex-watchdog-v2.3.14-linux-x64/link", stat.S_IFLNK | 0o777),
    ("codex-watchdog-v2.3.14-linux-x64\\escape", stat.S_IFREG | 0o700),
])
def test_unsafe_member_refused_without_extraction(tmp_path, name, mode):
    path, checksums = archive(tmp_path, [(name, mode)])
    with pytest.raises(ValueError, match="member refused"):
        upgrade.extract_verified(path, checksums, tmp_path / "extracted")
    assert not (tmp_path / "extracted").exists()


@pytest.mark.parametrize("change", ["wrong", "duplicate"])
def test_bad_checksum_refused_before_extraction(tmp_path, change):
    path, checksums = archive(tmp_path, [("codex-watchdog-v2.3.14-linux-x64/codex-watchdog", stat.S_IFREG | 0o700)])
    original = checksums.read_text()
    checksums.write_text("0" * 64 + "  " + path.name + "\n" if change == "wrong" else original * 2)
    with pytest.raises(ValueError, match="checksum"):
        upgrade.extract_verified(path, checksums, tmp_path / "extracted")
    assert not (tmp_path / "extracted").exists()


def test_verified_archive_extracts_exact_bytes_and_preserves_executable(tmp_path):
    path, checksums = archive(tmp_path, [("codex-watchdog-v2.3.14-linux-x64/codex-watchdog", stat.S_IFREG | 0o700)])
    package = upgrade.extract_verified(path, checksums, tmp_path / "extracted")
    assert (package / "codex-watchdog").read_bytes() == b"fixture"
    if upgrade.os.name != "nt":
        assert (package / "codex-watchdog").stat().st_mode & 0o111
