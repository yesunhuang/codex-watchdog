import json
import os
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

from codex_watchdog import agy_enrollment as enrollment,agy_catalog as catalog,agy_headless as headless
from codex_watchdog.agent_dispatch import AgentUnavailable
from codex_watchdog.storage import StoreBusyError
from test_agy_headless import backend
from test_agy_workspace import grant
from test_agy_developer_policy import developer


@pytest.fixture
def existing(backend,monkeypatch,tmp_path):
    monkeypatch.setattr(enrollment,'owner_identity',headless.owner_identity)
    monkeypatch.setattr(enrollment,'private_path',lambda path:True)
    monkeypatch.setattr(enrollment,'busy',lambda session:False)
    session=str(uuid.uuid4())
    native=backend.native
    native.configuration_version=2
    native.run=lambda *a,**k:pytest.fail('enrollment must not invoke Gemini')
    vendor=dict(conversation_id=session,native_cwd=str(native.cwd),idle=True,
                step_count=7,last_user_step_index=4)
    def lookup(cid,cwd):
        assert cid==session and cwd==native.cwd
        return vendor
    monkeypatch.setattr(enrollment,'vendor_session',lookup)
    return SimpleNamespace(runtime=tmp_path/'existing-runtime',workspace=Path(backend.binding['workspace']),
                           native=native,session=session,vendor=vendor)


def enroll(existing,**kwargs):
    return enrollment.enroll_existing(existing.runtime,existing.workspace,existing.native,
                                      existing.session,version='fixture',**kwargs)


def test_legacy_project_metadata_enrolls_same_uuid_without_permission_attestation(existing,developer):
    from codex_watchdog.agy_workspace import policy
    from codex_watchdog.agy_commands import services
    existing.native.cwd=existing.workspace
    existing.vendor['native_cwd']=str(existing.workspace)
    existing.native.session_policy=lambda:policy(developer)
    value=enroll(existing,grant=developer)
    assert value['conversation_id']==existing.session
    assert value['inline_cwd']==value['workspace']==str(existing.workspace)
    managed=headless.HeadlessBackend(existing.runtime)
    assert managed.native.grant['policy_version']==3 and managed.native.terminate_owned_child is False
    # Removing permission attestation does not manufacture a provider grant.
    with pytest.raises(AgentUnavailable,match='existing_slack_poll_configuration'):
        services(managed)
    assert managed.native.session_policy() is None and managed.native.extra_cli_args()==[]
    assert managed.queue.summary()=={}


def test_initial_acceptance_is_an_explicit_cli_operation_without_worker_arguments(tmp_path):
    from codex_watchdog.cli import build_parser
    args=build_parser().parse_args(['--runtime',str(tmp_path),'agy-headless-accept','--acceptance',str(tmp_path/'proof.json')])
    assert args.command=='agy-headless-accept' and args.registry is None


def test_existing_uuid_enrollment_and_identical_retry_make_no_model_turn(existing):
    first=enroll(existing)
    before={p.name:p.read_bytes() for p in (existing.runtime/headless.KIND).iterdir() if p.is_file()}
    assert first['conversation_id']==existing.session and first['schema_version']==2
    assert first['enrollment']=='existing-exact-cli'
    assert enroll(existing)==first
    after={p.name:p.read_bytes() for p in (existing.runtime/headless.KIND).iterdir() if p.is_file()}
    assert before==after


@pytest.mark.parametrize('fault',['prefix','missing','wrong_workspace','foreign','not_idle'])
def test_bad_existing_identity_refuses_before_runtime_or_native_call(existing,monkeypatch,fault):
    if fault=='prefix':existing.session=existing.session[:8]
    elif fault=='not_idle':existing.vendor['idle']=False
    elif fault=='old_snapshot':existing.native.configuration_version=1
    else:
        def refuse(*args):raise AgentUnavailable('headless_vendor_'+fault)
        monkeypatch.setattr(enrollment,'vendor_session',refuse)
    with pytest.raises(AgentUnavailable):enroll(existing)
    assert not existing.runtime.exists()


def test_second_runtime_cannot_enroll_the_same_vendor_uuid(existing,tmp_path):
    enroll(existing)
    existing.runtime=tmp_path/'second-runtime'
    with pytest.raises(AgentUnavailable,match='already_bound'):enroll(existing)
    assert not (existing.runtime/headless.KIND/'binding.json').exists()


def test_live_interactive_owner_enrollment_starts_paused_without_consuming_fifo(existing,monkeypatch):
    process=dict(pid=34567,birth='native-birth',image=str(existing.native.executable))
    monkeypatch.setattr(enrollment,'interactive_owner',lambda *args:process)
    first=enroll(existing,expected_native=process)
    value=headless.HeadlessBackend(existing.runtime)
    value.native=existing.native
    value.queue.enqueue('pending','new work','slack_reply')
    with value.own_worker():
        state=json.loads((value.directory/'handoff.json').read_text('utf8'))
        assert state['phase']=='enrolled_interactive' and state['interactive_process']==process
        assert state['request_id']==first['enrollment_request_id']
        assert value.work_once(SimpleNamespace())==dict(status='handoff_paused')
        assert value.queue.summary()=={'queued':1}


def test_shared_custody_prevents_second_worker_instance_and_preserves_generation(existing):
    first=enroll(existing)
    one=headless.HeadlessBackend(existing.runtime);two=headless.HeadlessBackend(existing.runtime)
    with one.own_worker():
        assert one._owns_lifetime(one.worker)
        assert not two._owns_lifetime(one.worker)
        with pytest.raises(StoreBusyError):
            with two.own_worker():pytest.fail('duplicate native writer')
    with two.own_worker():
        assert two.target.thread_id==existing.session
        assert two.target.owner_generation==first['generation']


def test_crash_left_reservation_is_terminal_and_not_rebound(existing,monkeypatch):
    original=enrollment.write_new
    def fail(path,value):
        if path.name=='binding.json':raise OSError('crash after claim')
        return original(path,value)
    monkeypatch.setattr(enrollment,'write_new',fail)
    with pytest.raises(OSError):enroll(existing)
    claim=(existing.runtime/headless.KIND/'enrollment.claim.json').read_bytes()
    monkeypatch.setattr(enrollment,'write_new',original)
    with pytest.raises(AgentUnavailable,match='new_private_runtime'):enroll(existing)
    assert (existing.runtime/headless.KIND/'enrollment.claim.json').read_bytes()==claim


def test_idle_presence_does_not_substitute_for_known_interactive_process_exit(existing,monkeypatch):
    process=dict(pid=22,birth='live')
    monkeypatch.setattr(enrollment,'process_identity',lambda pid:process)
    with pytest.raises(AgentUnavailable,match='exit_not_verified'):
        enrollment.interactive_owner(existing.session,existing.native,process)


@pytest.mark.parametrize('fault',[None,'missing_expected','wrong_birth','wrong_image','foreign_holder','foreign_user'])
def test_live_native_custody_requires_exact_current_user_resource_holder(existing,monkeypatch,fault):
    from codex_watchdog import writer_process,observed_writer
    monkeypatch.setattr(enrollment,'os',SimpleNamespace(name='nt',path=os.path))
    monkeypatch.setattr(enrollment,'busy',lambda session:True)
    expected=dict(pid=1234,birth='5678',image=str(existing.native.executable))
    actual=dict(expected)
    if fault=='wrong_birth':actual['birth']='5679'
    elif fault=='wrong_image':actual['image']='other executable'
    monkeypatch.setattr(enrollment,'process_identity',lambda pid:actual)
    monkeypatch.setattr(writer_process,'windows_resource_identity',lambda path:
        (4321,5678) if fault=='foreign_holder' else (1234,5678))
    monkeypatch.setattr(observed_writer,'_windows_same_user',lambda *args:fault!='foreign_user')
    if fault is None:
        assert enrollment.interactive_owner(existing.session,existing.native,expected)==expected
    else:
        with pytest.raises(AgentUnavailable):
            enrollment.interactive_owner(existing.session,existing.native,None if fault=='missing_expected' else expected)


def test_cli_enrollment_is_explicit_and_has_no_latest_fallback():
    from codex_watchdog.cli import build_parser
    parser=build_parser()
    with pytest.raises(SystemExit):parser.parse_args(['agy-headless-enroll'])
    args=parser.parse_args(['agy-headless-enroll','--workspace','project','--native-cwd','project',
        '--conversation',str(uuid.uuid4()),'--executable','agy','--sha256','a'*64,
        '--configuration-sha256','b'*64])
    assert args.command=='agy-headless-enroll' and args.workspace_grant is None


def test_old_snapshot_version_is_inert_and_keeps_original_session(existing):
    existing.native.configuration_version=1
    result=enroll(existing)
    assert result['conversation_id']==existing.session
    assert result['target']['thread_id']==existing.session
    assert headless.HeadlessBackend(existing.runtime).queue.summary()=={}
