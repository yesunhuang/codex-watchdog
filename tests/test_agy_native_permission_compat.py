"""Native permission ownership and identity-only legacy compatibility."""
from copy import deepcopy
from types import SimpleNamespace

from codex_watchdog import agy_coding_grant as grants
from codex_watchdog.agy_external_output import ExternalConsentedNative


def test_legacy_grant_commands_preserve_bytes_and_do_not_approve_tools(tmp_path):
    binding = dict(owner={'host': 'test', 'user': 'owner'}, workspace_identity={'path': 'project'},
                   workspace_grant={'permissions': {'deny': ['command(*)']}},
                   executable_sha256='obsolete', policy_sha256='obsolete')
    original = deepcopy(binding)
    calls = []
    backend = SimpleNamespace(binding=binding, target=SimpleNamespace(to_dict=lambda: {'thread_id': 'original'}),
                              _check_paths=lambda: calls.append('identity'))
    assert grants.accepted(backend)['permission_owner'] == 'native'
    result = grants.update(backend, {'permissions': {'allow': ['command(*)']}}, {'forged': True})
    assert result['status'] == 'native_permission_update_required'
    assert result['native_permissions_changed'] is False
    assert grants.accept_initial(backend, {'forged': True})['permission_owner'] == 'native'
    assert binding == original and calls == ['identity', 'identity']
    assert list(tmp_path.iterdir()) == []


def test_external_native_uses_cli_policy_and_accepts_missing_legacy_pins(tmp_path,monkeypatch):
    from codex_watchdog import agy_catalog
    monkeypatch.setattr(agy_catalog, 'private_path', lambda path: True)
    directory_identity = agy_catalog.directory_identity
    native = ExternalConsentedNative(tmp_path/'agy', None, None, tmp_path,
        expected_workspace_identity=directory_identity(tmp_path), effort='high')
    assert native.session_policy() is None
    assert native.extra_cli_args() == ['--effort', 'high']


def test_schema3_existing_resume_omits_setup_effort_and_model(tmp_path,monkeypatch):
    import subprocess
    import uuid
    import pytest
    from codex_watchdog import agy_catalog,agy_presence
    monkeypatch.setattr(agy_catalog,'private_path',lambda path:True)
    native=ExternalConsentedNative(tmp_path/'agy',None,None,tmp_path,
        expected_workspace_identity=agy_catalog.directory_identity(tmp_path),effort='high')
    native.preflight=lambda:None;native.check_session=lambda session:None
    monkeypatch.setattr(agy_presence,'busy',lambda session:False)
    cid=str(uuid.uuid4())
    def before_creation(argv,**kwargs):
        assert argv[argv.index('--conversation')+1]==cid
        assert not {'--settings','--mode','--sandbox','--model','--effort'}.intersection(argv)
        raise RuntimeError('intercepted_before_native_creation')
    monkeypatch.setattr(subprocess,'Popen',before_creation)
    with pytest.raises(RuntimeError,match='intercepted_before_native_creation'):
        native.run('existing authorized work',session=cid,expected_model=None,before_feed=lambda child:None)
