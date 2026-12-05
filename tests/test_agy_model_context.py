"""Model provenance/custody races cannot turn into defaults or permissions."""
from copy import deepcopy

import pytest

from codex_watchdog import agy_model_context as module
from codex_watchdog.agent_dispatch import AgentUnavailable

CATALOG = [dict(modelId='gemini-4-neon-high',name='Gemini 4 Neon (High)'),
    dict(modelId='gemini-4-carbon-medium',name='Gemini 4 Carbon (Medium)'),
    dict(modelId='gemini-4-carbon-low',name='Gemini 4 Carbon (Low)')]


@pytest.fixture
def context():
    identity=dict(agent_kind='agy-cli-observer',conversation_id='11111111-2222-4333-8444-555555555555',
        generation='aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee',
        workspace=dict(path='fixture-root',device=1,inode=2,identity='d'*64),owner=dict(host='fixture-host',user='fixture'))
    writer=dict(pid=123,birth='fixture-birth',image='approved-native')
    cursor=dict(conversation_id=identity['conversation_id'],step_count=3,last_user_step_index=1)
    metadata=dict(identity=identity,native_writer=writer,native_cursor=cursor,observed_at=100,
        cli_version='fixture-version',provenance='authenticated-native-statusline-v1',
        executable_sha256='a'*64,policy_sha256='b'*64,
        model=dict(id='Gemini 4 Carbon (Low)',effort='low'))
    args=dict(current_writer=writer,current_cursor=cursor,expected_cli_version='fixture-version',
        executable_sha256='a'*64,policy_sha256='b'*64,now=101)
    return identity,metadata,args


def test_exact_native_display_label_maps_to_vendor_machine_id_without_a_default(context):
    identity,metadata,args=context
    value=module.candidate(identity,metadata,CATALOG,**args)
    assert value['selection']==dict(model='gemini-4-carbon-low',effort='low')
    assert value['execution_authorized'] is False
    assert 'model' not in value['identity']
    assert module.require_same_candidate(value,deepcopy(value),now=101)==value


def test_exact_native_machine_id_is_also_supported(context):
    identity,metadata,args=context
    metadata['model']['id']='gemini-4-carbon-low'
    assert module.candidate(identity,metadata,CATALOG,**args)['selection']['model']=='gemini-4-carbon-low'


@pytest.mark.parametrize('fault',['stale','future','missing_model','missing_effort','different_effort',
    'unknown_model','wrong_version','wrong_writer','wrong_cursor','wrong_uuid','wrong_generation','untrusted_source'])
def test_missing_stale_or_changed_context_refuses_only_the_execution_candidate(context,fault):
    identity,metadata,args=context
    if fault=='stale':metadata['observed_at']=89
    elif fault=='future':metadata['observed_at']=102
    elif fault=='missing_model':metadata['model']=None
    elif fault=='missing_effort':metadata['model'].pop('effort')
    elif fault=='different_effort':metadata['model']['effort']='high'
    elif fault=='unknown_model':metadata['model']['id']='Gemini 4 Carbon (Unknown)'
    elif fault=='wrong_version':metadata['cli_version']='changed-version'
    elif fault=='wrong_writer':args['current_writer']=dict(args['current_writer'],birth='different')
    elif fault=='wrong_cursor':args['current_cursor']=dict(args['current_cursor'],step_count=4)
    elif fault in ('wrong_uuid','wrong_generation'):
        metadata['identity']=dict(identity,**{'conversation_id' if fault=='wrong_uuid' else 'generation':'00000000-0000-4000-8000-000000000000'})
    else:metadata['provenance']='unverified-local-file'
    with pytest.raises(AgentUnavailable,match='current_model_context_unavailable'):
        module.candidate(identity,metadata,CATALOG,**args)
    assert 'model' not in identity  # Permanent observation identity stays useful.


@pytest.mark.parametrize('field',['policy_sha256','executable_sha256'])
def test_changed_policy_or_executable_cannot_reuse_model_provenance(context,field):
    identity,metadata,args=context
    args[field]='c'*64
    with pytest.raises(AgentUnavailable):module.candidate(identity,metadata,CATALOG,**args)


@pytest.mark.parametrize('fault',['duplicate_name','duplicate_id','empty','oversized','alias','malformed'])
def test_bounded_unambiguous_catalog_mapping_is_mandatory(context,fault):
    identity,metadata,args=context
    models=deepcopy(CATALOG)
    if fault=='duplicate_name':models.append(dict(modelId='other-low',name='Gemini 4 Carbon (Low)'))
    elif fault=='duplicate_id':models.append(dict(models[-1]))
    elif fault=='empty':models=[]
    elif fault=='oversized':models*=129
    elif fault=='alias':models[-1]['modelId']='gemini-auto'
    else:models[-1]=None
    with pytest.raises(AgentUnavailable):module.candidate(identity,metadata,models,**args)


def test_model_switch_keeps_identity_but_invalidates_the_previous_attempt(context):
    identity,metadata,args=context
    before=module.candidate(identity,metadata,CATALOG,**args)
    metadata['model']=dict(id='Gemini 4 Neon (High)',effort='high')
    after=module.candidate(identity,metadata,CATALOG,**args)
    assert before['identity']==after['identity']
    with pytest.raises(AgentUnavailable):module.require_same_candidate(before,after,now=101)


def test_later_input_mutation_cannot_change_an_existing_attempt_fingerprint(context):
    identity,metadata,args=context
    value=module.candidate(identity,metadata,CATALOG,**args)
    fingerprint=value['context_sha256']
    metadata['model']['id']='changed';identity['owner']['user']='changed'
    assert value['context_sha256']==fingerprint and value['identity']['owner']['user']=='fixture'


def test_native_default_model_does_not_override_the_observed_selection(context):
    identity,metadata,args=context
    # A fresh ACP server's currentModelId is deliberately not input to mapping.
    # D640 observes it resetting to Neon after real Carbon turns.
    default='gemini-4-neon-high'
    value=module.candidate(identity,metadata,CATALOG,**args)
    assert value['selection']['model']!=default


@pytest.mark.parametrize('now',[float('nan'),float('inf'),True])
def test_nonfinite_or_boolean_time_is_not_fresh_evidence(context,now):
    identity,metadata,args=context;args['now']=now
    with pytest.raises(AgentUnavailable):module.candidate(identity,metadata,CATALOG,**args)


@pytest.mark.parametrize('fault',['missing_hash','tampered_same_payload','extra_authority'])
def test_equal_unverified_context_objects_do_not_bypass_fingerprint_validation(context,fault):
    identity,metadata,args=context
    value=module.candidate(identity,metadata,CATALOG,**args)
    if fault=='missing_hash':value.pop('context_sha256')
    elif fault=='tampered_same_payload':value['selection']['model']='gemini-4-neon-high'
    else:value['additional_authority']=True
    with pytest.raises(AgentUnavailable):module.require_same_candidate(value,deepcopy(value),now=101)


def test_fresh_unchanged_heartbeat_keeps_fingerprint_and_can_refresh_old_observation(context):
    identity,metadata,args=context
    before=module.candidate(identity,metadata,CATALOG,**args)
    metadata['observed_at']=200;args['now']=201
    after=module.candidate(identity,metadata,CATALOG,**args)
    assert before['context_sha256']==after['context_sha256']
    assert before!=after
    assert module.require_same_candidate(before,after,now=201)==after


@pytest.mark.parametrize('fault',['stale','future','backward','boolean_time','negative_time'])
def test_equal_payloads_or_valid_hash_do_not_bypass_current_freshness(context,fault):
    identity,metadata,args=context
    before=module.candidate(identity,metadata,CATALOG,**args);after=deepcopy(before)
    now=101
    if fault=='stale':now=111
    elif fault=='future':now=99
    elif fault=='backward':after['observed_at']=99
    elif fault=='boolean_time':after['observed_at']=True
    else:after['observed_at']=-1
    with pytest.raises(AgentUnavailable):module.require_same_candidate(before,after,now=now)


@pytest.mark.parametrize('path,value',[
    (('agent_kind',),''),(('agent_kind',),' '),(('owner','host'),'\n'),
    (('owner','user'),None),(('workspace','path'),''),(('workspace','identity'),'not-a-hash'),
    (('workspace','device'),True),(('workspace','inode'),-1)])
def test_malformed_identity_cannot_enter_or_be_rehashed_into_a_candidate(context,path,value):
    identity,metadata,args=context
    valid=module.candidate(identity,metadata,CATALOG,**args)
    target=identity
    for key in path[:-1]:target=target[key]
    target[path[-1]]=value
    with pytest.raises(AgentUnavailable):module.candidate(identity,metadata,CATALOG,**args)
    valid['identity']=identity;valid['context_sha256']=module.fingerprint(valid)
    with pytest.raises(AgentUnavailable):module.require_same_candidate(valid,deepcopy(valid),now=101)


@pytest.mark.parametrize('field,value',[('step_count',True),('step_count',-1),('step_count','3'),
    ('last_user_step_index',3),('last_user_step_index',-2),('last_user_step_index',True)])
def test_invalid_native_cursor_refuses(context,field,value):
    identity,metadata,args=context;args['current_cursor'][field]=value
    with pytest.raises(AgentUnavailable):module.candidate(identity,metadata,CATALOG,**args)


def test_zero_step_passive_session_is_valid_candidate_data_but_no_authority(context):
    identity,metadata,args=context
    args['current_cursor'].update(step_count=0,last_user_step_index=-1)
    assert module.candidate(identity,metadata,CATALOG,**args)['execution_authorized'] is False


@pytest.mark.parametrize('alias',['auto','latest','default'])
@pytest.mark.parametrize('separator',['-','_',':','.'])
def test_alias_segments_never_become_exact_models(alias,separator):
    model='gemini'+separator+alias+'-low'
    with pytest.raises(AgentUnavailable):
        module.resolve_selection(dict(id=model,effort='low'),[dict(modelId=model,name=model)])
