"""Actual Darwin file/signature guards; no model or provider calls."""
import hashlib
import os
from pathlib import Path
import sys

import pytest

from codex_watchdog import agy_macos as mac
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.antigravity_windows import CallbackRefused

pytestmark = pytest.mark.skipif(sys.platform != 'darwin', reason='real Darwin only')


def signed_cli():
    path = Path.home()/'.local/bin/agy'
    if not path.is_file():
        pytest.skip('official locally installed CLI unavailable')
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_real_google_signed_file_and_private_workspace(tmp_path):
    path, digest = signed_cli()
    result = mac.qualify_owned_launch(path, tmp_path.resolve(), digest)
    assert result['uid'] == os.getuid()
    assert result['google_signature_verified'] and not result['owned_child']
    assert result['executable_identity'][1] == path.stat().st_ino


def test_real_changed_pin_and_nonchild_refused(tmp_path):
    path, digest = signed_cli()
    with pytest.raises(AgentUnavailable, match='executable_changed'):
        mac.qualify_owned_launch(path, tmp_path.resolve(), '0'*64)
    with pytest.raises(AgentUnavailable):
        mac.qualify_owned_launch(path, tmp_path.resolve(), digest,
            child=dict(pid=os.getpid(), birth='darwin:0:0'))


def test_real_unsafe_or_symlink_image_refused(tmp_path):
    path = tmp_path/'untrusted';path.write_bytes(b'not an executable');path.chmod(0o777)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(AgentUnavailable, match='path_untrusted'):
        mac.qualify_owned_launch(path, tmp_path.resolve(), digest)
    link=tmp_path/'link';link.symlink_to(path)
    with pytest.raises((AgentUnavailable, CallbackRefused)):
        mac.qualify_owned_launch(link, tmp_path.resolve(), digest)
