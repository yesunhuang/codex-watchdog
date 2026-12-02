"""Run an actual published Unix package before upgrading its isolated user state.

This complements the native package harnesses; it does not replace their owner,
provider, keychain, privacy or frozen-image checks. No monitor is started here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile


THREAD = "11111111-2222-4333-8444-555555555555"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def extract_verified(archive, checksums, destination):
    """Reject ambiguous hashes and nonregular/path-escaping ZIP members."""
    lines = [line.split() for line in checksums.read_text(encoding="utf-8").splitlines()]
    matches = [row[0] for row in lines if len(row) == 2 and row[1] == archive.name]
    if len(matches) != 1 or re.fullmatch(r"[0-9a-f]{64}", matches[0]) is None:
        raise ValueError("previous package checksum missing or ambiguous")
    if digest(archive) != matches[0]:
        raise ValueError("previous package checksum mismatch")
    if destination.exists():
        raise ValueError("extraction destination must be new")
    root_name = archive.name.removesuffix(".zip")
    with zipfile.ZipFile(archive) as zipped:
        infos = zipped.infolist()
        if not 1 <= len(infos) <= 4096 or sum(i.file_size for i in infos) > 1024**3:
            raise ValueError("previous package archive exceeds bounds")
        names = set()
        for item in infos:
            raw_name = item.orig_filename
            name = PurePosixPath(raw_name)
            mode = item.external_attr >> 16
            if (raw_name != item.filename or raw_name in names or "\\" in raw_name
                    or "\0" in raw_name or name.is_absolute()
                    or ".." in name.parts or not name.parts or name.parts[0] != root_name
                    or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR))
                    or (item.flag_bits & 1)):
                raise ValueError("previous package ZIP member refused")
            names.add(item.filename)
        destination.mkdir(mode=0o700)
        for item in infos:
            target = destination.joinpath(*PurePosixPath(item.filename).parts)
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zipped.open(item) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
                target.chmod(0o700 if (item.external_attr >> 16) & 0o111 else 0o600)
    return destination / root_name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--previous-archive", type=Path, required=True)
    parser.add_argument("--checksums", type=Path, required=True)
    parser.add_argument("--previous-version", required=True)
    args = parser.parse_args()
    assert sys.platform in ("linux", "darwin"), "native Unix runner required"
    kind = "macos" if sys.platform == "darwin" else "linux"
    package = args.package.resolve(strict=True)
    manifest = json.loads((package / "package-manifest.json").read_text())
    assert manifest["platform"] == kind
    assert manifest["architecture"] == {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64"}[platform.machine()]
    assert len(manifest["source_commit"]) == 40
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.previous_version)
    suffix = "macos-arm64-preview" if kind == "macos" else "linux-" + manifest["architecture"]
    assert args.previous_archive.name == "codex-watchdog-v" + args.previous_version + "-" + suffix + ".zip"
    with tempfile.TemporaryDirectory(prefix="watchdog-actual-upgrade-") as temporary:
        root = Path(temporary).resolve()
        previous = extract_verified(args.previous_archive, args.checksums, root / "previous download")
        home, work, tools = root / "home with spaces", root / "work", root / "path without Python"
        for path in (home, work, tools):
            path.mkdir(mode=0o700)
        codex, config, runtime = home / ".codex", home / "saved profile", home / "existing runtime"
        codex.mkdir(); runtime.mkdir()
        environment = dict(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(codex),
            PATH=str(tools), TMPDIR=str(root), LANG="C.UTF-8", PYTHONUTF8="1",
            XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"))
        environment["CODEX_WATCHDOG_" + kind.upper() + "_CONFIG_DIR"] = str(config)
        if kind == "macos":
            security = root / "empty isolated keychain"
            security.write_text("#!/bin/sh\nexit 44\n")
            security.chmod(0o700)
            environment["CODEX_WATCHDOG_MACOS_SECURITY_BIN"] = str(security)
        assert shutil.which("python", path=str(tools)) is None
        assert shutil.which("python3", path=str(tools)) is None

        def run(executable, *arguments, input_text=None):
            result = subprocess.run([str(executable), *map(str, arguments)], cwd=work, env=environment,
                input=input_text, capture_output=True, text=True, timeout=45, check=False)
            assert result.returncode == 0, (arguments[:1], result.returncode, result.stderr)
            return result.stdout

        old = previous / "codex-watchdog"
        assert run(old, "--version").strip() == "codex-watchdog " + args.previous_version
        # The old executable creates the actual saved profile and stable hooks.
        source_hook = shlex.join([str(home / "old Python"), str(home / "old source/tools/codex_watchdog_hook.py"),
                                  "--runtime", str(runtime), "hook"])
        hooks = {"future_hook_setting": "retain", "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": source_hook, "timeout": 60}]}]}}
        (codex / "hooks.json").write_text(json.dumps(hooks))
        assert json.loads(run(old, kind + "-install"))["runtime_reused"]
        installed = config / "bin/codex-watchdog"
        assert run(installed, "--version").strip() == "codex-watchdog " + args.previous_version
        run(installed, kind + "-hooks", "--install")
        profile_path = config / (kind + "-launcher.json")
        profile = json.loads(profile_path.read_text())
        profile["future_setting"] = {"retain": True}
        profile_path.write_text(json.dumps(profile))
        old_profile = profile_path.read_bytes()
        old_image_hash = digest(installed)
        protected = {codex / "hooks.json": (codex / "hooks.json").read_bytes(),
            codex / "config.toml": b"# retain existing trust\n",
            codex / "opaque-credential-fixture.bin": b"opaque fixture; never a real credential",
            config / "slack-relay.json": b'{"schema_version":1,"channel_id":"G12345678","allowed_user_ids":["U12345678"],"future_key":"retain"}',
            runtime / "retained-journal.json": b'{"schema_version":1,"future_key":"retain"}'}
        for path, contents in protected.items():
            path.write_bytes(contents)
        # Actual old submit/hook consumption; candidate must not revive the UUID.
        instruction_id = "previous-public-consumed"
        submit = ["--runtime", runtime, "submit", "--id", instruction_id,
                  "--thread", THREAD, "--message", "PACKAGE_UPGRADE_FIXTURE"]
        run(installed, *submit)
        payload = json.dumps(dict(hook_event_name="Stop", session_id=THREAD,
            turn_id="previous-public-turn", cwd=str(work), last_assistant_message="FIXTURE"))
        response = json.loads(run(installed, "--runtime", runtime, "hook", "--grace-seconds", "30",
                                  input_text=payload))
        assert response["decision"] == "block"
        pending = list((runtime / "inflight").glob("*.json"))
        assert len(pending) == 1 and json.loads(pending[0].read_text())["state"] == "return_intent"
        assert not list((runtime / "consumed").glob("*.json")), "intent consumed before continuation ACK"
        # A returned intent remains inflight until the native continuation ACK.
        # Supply that receipt only in this explicit package protocol fixture.
        continued = {**json.loads(payload), "stop_hook_active": True}
        assert json.loads(run(installed, "--runtime", runtime, "hook", "--grace-seconds", "30",
                              input_text=json.dumps(continued))) == {}
        consumed = list((runtime / "consumed").glob("*.json"))
        assert len(consumed) == 1
        assert not list((runtime / "inflight").glob("*.json"))
        protected[consumed[0]] = consumed[0].read_bytes()
        before = {str(p.relative_to(root)): digest(p) for p in protected}
        candidate = package / "codex-watchdog"
        result = json.loads(run(candidate, kind + "-install"))
        assert result == {"status": "installed", "runtime_reused": True}
        assert run(installed, "--version").strip() == "codex-watchdog " + manifest["version"]
        updated = json.loads(profile_path.read_text())
        assert updated["runtime"] == str(runtime) and updated["install_dir"] == str(installed.parent)
        assert updated["future_setting"] == {"retain": True}
        assert updated["version"] == manifest["version"]
        assert any(p.read_bytes() == old_profile for p in config.glob(profile_path.name + ".backup-*"))
        assert any(digest(p) == old_image_hash for p in installed.parent.glob("codex-watchdog.backup-*"))
        assert json.loads(run(installed, kind + "-hooks", "--install"))["status"] == "unchanged"
        run(installed, *submit)
        assert len(list((runtime / "consumed").glob("*.json"))) == 1
        assert not list((runtime / "inbox").glob("*.json"))
        assert all(path.read_bytes() == data for path, data in protected.items())
        stable_profile = profile_path.read_bytes()
        assert json.loads(run(candidate, kind + "-install"))["status"] == "unchanged"
        assert profile_path.read_bytes() == stable_profile
        receipt = dict(schema_version=1, status="passed", platform=kind, architecture=manifest["architecture"],
            previous_version=args.previous_version, version=manifest["version"], source_commit=manifest["source_commit"],
            previous_archive_sha256=digest(args.previous_archive), previous_executable_sha256=old_image_hash,
            candidate_executable_sha256=digest(installed), protected_sha256=before,
            saved_runtime_reused=True, unchanged_configuration_reused=True, stable_hooks_preserved=True,
            consumed_uuid_not_replayed=True, rollback_snapshots_verified=True, repeat_upgrade_unchanged=True,
            scope="isolated_actual_public_installer_and_hook_upgrade; not provider delivery or fleet acceptance")
    print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    main()
