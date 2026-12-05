"""Canonical no-UUID launcher must refuse OS proof before durable input claim."""
from types import SimpleNamespace
import uuid

import pytest

from codex_watchdog import agy_automanage as auto, agy_local_route
from codex_watchdog.agent_dispatch import AgentUnavailable


def test_owned_launcher_platform_refusal_precedes_input_claim(tmp_path, monkeypatch):
    control=tmp_path/'control';control.mkdir()
    workspace=tmp_path/'work';workspace.mkdir()
    provider=dict(channel='C0PRIVATE01')
    value=dict(schema_version=2,mode='text-only',root=dict(path=str(workspace)),provider=provider)
    monkeypatch.setattr(auto,'consent',lambda control:value)
    monkeypatch.setattr(auto,'private_path',lambda path:True)
    monkeypatch.setattr(agy_local_route,'provider_context',lambda *a,**kw:provider)
    calls=[]
    def refuse(native,**kw):
        calls.append('OS-proof')
        raise AgentUnavailable('headless_macos_google_signature_unverified')
    monkeypatch.setattr(auto,'qualify_owned_native',refuse)
    native=SimpleNamespace(preflight=lambda:None)
    with pytest.raises(AgentUnavailable,match='google_signature_unverified'):
        auto.launch_managed_session(control,request_id=str(uuid.uuid4()),prompt='Owner text-only test',
            model='gemini-4-neon-high',effort='high',native_factory=lambda *a,**kw:native)
    assert calls==['OS-proof']
    assert not list((control/'requests').glob('*.claim.json'))
    assert not list((control/'targets').iterdir())
