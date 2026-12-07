"""Build an allowlisted ARM64 CLI preview with the pinned PyInstaller recipe."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile


ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise SystemExit("The package must be built natively on Apple Silicon.")
    import PyInstaller

    if PyInstaller.__version__ != "6.22.2":
        raise SystemExit("The package recipe requires PyInstaller 6.22.2.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        raise SystemExit("A canonical Git source commit is required for package provenance.")
    name = "codex-watchdog-v" + version + "-macos-arm64-preview"
    output = args.output.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    archive = output / (name + ".zip")
    if archive.exists() or (output / name).exists():
        raise SystemExit("Refusing to replace an existing package artifact.")
    build_parent = ROOT / "build"
    build_parent.mkdir(exist_ok=True)
    build = Path(tempfile.mkdtemp(prefix="macos-package-", dir=build_parent))
    # pip's direct_url.json records the private build checkout. Runtime version
    # discovery needs only Name/Version, so supply that metadata explicitly.
    metadata_name = "codex_watchdog-" + version + ".dist-info"
    metadata = build / metadata_name
    metadata.mkdir()
    (metadata / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: codex-watchdog\nVersion: " + version + "\n", encoding="utf-8")
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--console",
        # Terminal already signals the whole foreground process group. Avoid
        # the onefile parent delivering a second interrupt during cleanup.
        "--bootloader-ignore-signals",
        "--target-arch", "arm64", "--name", "codex-watchdog",
        "--paths", str(ROOT / "src"), "--distpath", str(build / "binary"),
        "--workpath", str(build / "work"), "--specpath", str(build / "spec"),
        "--add-data", str(metadata) + os.pathsep + metadata_name,
        "--collect-submodules", "msal_extensions",
        "--collect-submodules", "slack_bolt", "--collect-submodules", "slack_sdk",
        "--collect-submodules", "lark_channel",
        "--collect-data", "codex_watchdog._vendor.napcat_sdk",
        "--collect-data", "certifi", "--exclude-module", "tkinter",
        str(ROOT / "packaging/macos_entry.py"),
    ], cwd=ROOT, check=True)
    executable = build / "binary/codex-watchdog"
    architecture = subprocess.check_output(["/usr/bin/lipo", "-archs", str(executable)], text=True).strip()
    if architecture != "arm64":
        raise SystemExit("The output is not a thin ARM64 executable.")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(executable)], check=True)
    reported = subprocess.check_output([str(executable), "--version"], text=True).strip()
    if reported != "codex-watchdog " + version:
        raise SystemExit("Executable version does not match pyproject.toml.")
    package = output / name
    package.mkdir()
    shutil.copy2(executable, package / "codex-watchdog")
    for filename in ("watchdog-macos.sh", "setup-slack-relay-macos.sh"):
        # Source checkouts on Windows can have CRLF; packaged POSIX scripts must not.
        (package / filename).write_bytes((ROOT / filename).read_bytes().replace(b"\r\n", b"\n"))
        (package / filename).chmod(0o755)
    finder_launcher = "Install and Start Codex WatchDog.command"
    (package / finder_launcher).write_bytes((ROOT / "packaging" / finder_launcher).read_bytes().replace(b"\r\n", b"\n"))
    (package / finder_launcher).chmod(0o755)
    shutil.copy2(ROOT / "LICENSE", package / "LICENSE")
    shutil.copy2(ROOT / "docs/MACOS_PACKAGE.md", package / "MACOS_PACKAGE.md")
    shutil.copy2(ROOT / "docs/antigravity-headless.md", package / "antigravity-headless.md")
    shutil.copy2(ROOT / "docs/antigravity-parity.md", package / "antigravity-parity.md")
    shutil.copy2(ROOT / "docs/antigravity-model-neutral.md", package / "antigravity-model-neutral.md")
    shutil.copy2(ROOT / "docs/antigravity-canonical.md", package / "antigravity-canonical.md")
    shutil.copy2(ROOT / "docs/antigravity-existing-native-schema.md", package / "antigravity-existing-native-schema.md")
    shutil.copy2(ROOT / "docs/antigravity-existing-first-binding.md", package / "antigravity-existing-first-binding.md")
    shutil.copy2(ROOT / "docs/antigravity-join-turn-budget.md", package / "antigravity-join-turn-budget.md")
    shutil.copy2(ROOT / "docs/FEISHU_LARK.md", package / "FEISHU_LARK.md")
    shutil.copy2(ROOT / "docs/MESSAGING_SETUP.md", package / "MESSAGING_SETUP.md")
    shutil.copy2(ROOT / "docs/SETUP.md", package / "SETUP.md")
    shutil.copy2(ROOT / "docs/ONEBOT_QQ.md", package / "ONEBOT_QQ.md")
    shutil.copy2(ROOT / "docs/ONEBOT_REUSE.md", package / "ONEBOT_REUSE.md")
    shutil.copy2(ROOT / "docs/SESSION_BINDING.md", package / "SESSION_BINDING.md")
    shutil.copy2(ROOT / "docs/SESSION_ACCESS.md", package / "SESSION_ACCESS.md")
    shutil.copy2(ROOT / "docs/NOTIFICATION_RECEIPTS.md", package / "NOTIFICATION_RECEIPTS.md")
    shutil.copy2(ROOT / "docs/NOTIFICATION_RETENTION.md", package / "NOTIFICATION_RETENTION.md")
    shutil.copy2(ROOT / "docs/SESSION_ACTIVITY.md", package / "SESSION_ACTIVITY.md")
    shutil.copy2(ROOT / "docs/PLATFORM_SUPPORT.md", package / "PLATFORM_SUPPORT.md")
    shutil.copy2(ROOT / "THIRD_PARTY_NOTICES.md", package / "THIRD_PARTY_NOTICES.md")
    subprocess.run([
        sys.executable, str(ROOT / "tools/generate_dependency_licenses.py"),
        "--output", str(package / "THIRD_PARTY_LICENSES"),
        "--include-distribution", "pyinstaller", "--include-distribution", "macholib",
        "--include-distribution", "importlib-metadata", "--include-distribution", "packaging",
        "--include-distribution", "setuptools", "--include-distribution", "zipp",
    ], check=True)
    subprocess.run([sys.executable, str(ROOT / "scripts/test_lark_package.py"),
                    "--package", str(package), "--expected-version", version], check=True)
    subprocess.run([sys.executable, str(ROOT / "scripts/test_onebot_package.py"),
                    "--package", str(package), "--expected-version", version], check=True)
    files = {p.relative_to(package).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in package.rglob("*") if p.is_file()}
    (package / "package-manifest.json").write_text(json.dumps({
        "schema_version": 1, "version": version, "platform": "macos", "architecture": "arm64",
        "source_commit": commit,
        "signing": "ad_hoc_developer_preview", "files": files,
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as target:
        for path in sorted(p for p in package.rglob("*") if p.is_file()):
            target.write(path, name + "/" + path.relative_to(package).as_posix())
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (output / (archive.name + ".sha256")).write_text(digest + "  " + archive.name + "\n", encoding="utf-8")
    print(json.dumps({"status": "built", "version": version, "architecture": architecture,
                      "archive": archive.name, "sha256": digest}, sort_keys=True))


if __name__ == "__main__":
    main()
