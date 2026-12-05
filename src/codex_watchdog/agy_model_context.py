"""Bounded per-attempt selection checks, separate from session identity.

The caller must authenticate the callback/native writer and obtain the supported
vendor model metadata. These pure checks confer no execution or tool authority.
"""
import json
import math
import re

from .agent_dispatch import AgentUnavailable
from .agy_catalog import exact_uuid
from .agy_native import sha
from .agy_queue import encoded


def refuse():
    raise AgentUnavailable('headless_current_model_context_unavailable')


def text(value, limit=160):
    if (not isinstance(value, str) or not value.strip() or not 0 < len(value) <= limit
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        refuse()
    return value


def digest(value):
    if not isinstance(value, str) or re.fullmatch(r'[0-9a-f]{64}', value) is None:
        refuse()


def integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        refuse()


def identity_fields(identity):
    if not isinstance(identity, dict) or set(identity) != {
            'agent_kind','conversation_id','workspace','owner','generation'}:
        refuse()
    text(identity['agent_kind'])
    exact_uuid(identity['conversation_id']); exact_uuid(identity['generation'])
    owner, workspace = identity['owner'], identity['workspace']
    if (not isinstance(owner, dict) or set(owner) != {'host','user'}
            or not isinstance(workspace, dict) or set(workspace) != {'path','device','inode','identity'}):
        refuse()
    text(owner['host']); text(owner['user'], 512); text(workspace['path'], 4096)
    integer(workspace['device'], 0, 2**64-1)
    integer(workspace['inode'], 0, 2**128-1)
    digest(workspace['identity'])


def custody_fields(writer, cursor, conversation):
    # OS adapters authenticate these values; this only validates their shape.
    if (not isinstance(writer, dict) or set(writer) not in (
            {'pid','birth'}, {'pid','birth','image'})
            or not isinstance(cursor, dict) or set(cursor) != {
                'conversation_id','step_count','last_user_step_index'}
            or cursor['conversation_id'] != conversation):
        refuse()
    integer(writer['pid'], 1, 2**31-1); text(writer['birth'], 256)
    if 'image' in writer:
        text(writer['image'], 4096)
    integer(cursor['step_count'], 0, 2**31-1)
    integer(cursor['last_user_step_index'], -1, cursor['step_count']-1)


def timestamp(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        refuse()


def fresh(observed, now, max_age):
    timestamp(observed); timestamp(now)
    if (type(max_age) not in (int,float) or not 0 < max_age <= 10
            or not 0 <= now-observed <= max_age):
        refuse()


def fingerprint(value):
    # A refreshed observation is not a different selection or custody context.
    raw = encoded({key: item for key, item in value.items()
        if key not in ('observed_at', 'context_sha256')}).encode()
    if len(raw) > 16384:
        refuse()
    return sha(raw)


def resolve_selection(selection, available_models):
    """Resolve an exact reported ID/name, never currentModelId/default guessing.

    CLI1.5.22's status-line model.id is a display label. The supported ACP
    availableModels provides its exact name -> machine ID mapping. Catalog
    metadata is only an execution dependency, never required for observation.
    """
    if (not isinstance(selection, dict) or not isinstance(available_models, list)
            or not 1 <= len(available_models) <= 128):
        refuse()
    selected = text(selection.get('id'))
    effort = selection.get('effort')
    if effort not in ('low','medium','high','xhigh','max'):
        refuse()
    matches = []
    seen_ids = set()
    for entry in available_models:
        if not isinstance(entry, dict):
            refuse()
        model_id, name = text(entry.get('modelId')), text(entry.get('name'))
        if (re.fullmatch(r'[a-z0-9]+(?:[-_.:][a-z0-9]+)*', model_id) is None
                or any(part in ('auto','default','latest') for part in re.split(r'[-_.:]', model_id))
                or model_id in seen_ids):
            refuse()
        seen_ids.add(model_id)
        if selected in (model_id, name):
            matches.append(model_id)
    if len(matches) != 1 or not matches[0].endswith('-'+effort):
        # No inference from a similar family name, arbitrary alias, missing
        # effort, unsupported custom model or another session's default.
        refuse()
    return dict(model=matches[0], effort=effort)


def candidate(identity, metadata, available_models, *, current_writer,
              current_cursor, expected_cli_version, executable_sha256,
              policy_sha256, now, max_age=10):
    """Validate a freshly correlated selection as candidate attempt data only."""
    try:
        identity_fields(identity)
        if not isinstance(metadata, dict) or metadata.get('identity') != identity:
            refuse()
        custody_fields(current_writer, current_cursor, identity['conversation_id'])
        # UID/root/executable/held-resource sampling is the OS adapter's job.
        # A caller cannot reuse its earlier writer/cursor after either changes.
        if (not isinstance(current_writer, dict) or not current_writer
                or metadata.get('native_writer') != current_writer
                or not isinstance(current_cursor, dict) or not current_cursor
                or metadata.get('native_cursor') != current_cursor
                or current_cursor.get('conversation_id') != identity['conversation_id']
                or metadata.get('cli_version') != text(expected_cli_version, 64)
                or metadata.get('provenance') != 'authenticated-native-statusline-v1'):
            refuse()
        for key,expected in (('executable_sha256',executable_sha256),('policy_sha256',policy_sha256)):
            digest(expected)
            if metadata.get(key)!=expected:
                refuse()
        observed = metadata.get('observed_at')
        fresh(observed, now, max_age)
        selected = resolve_selection(metadata.get('model'), available_models)
        value = dict(schema_version=1, identity=identity, selection=selected,
            native_writer=current_writer, native_cursor=current_cursor,
            cli_version=expected_cli_version, observed_at=observed,
            executable_sha256=executable_sha256,policy_sha256=policy_sha256,
            execution_authorized=False)
        raw = encoded(value).encode()
        if len(raw) > 16384:
            refuse()
        # Encode/decode creates an independent snapshot. Later mutation of the
        # input metadata cannot silently change a stored attempt fingerprint.
        snapshot = json.loads(raw)
        return dict(snapshot, context_sha256=fingerprint(snapshot))
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        refuse()


def require_same_candidate(previous, current, *, now, max_age=10):
    """Revalidate a fresh unchanged context; a heartbeat may move forward.

    This still grants no execution authority and cannot revive a claimed effect.
    The caller must resample real custody/policy and fence the external attempt.
    """
    try:
        expected={'schema_version','identity','selection','native_writer','native_cursor',
            'cli_version','observed_at','executable_sha256','policy_sha256',
            'execution_authorized','context_sha256'}
        for value in (previous, current):
            if (not isinstance(value, dict) or set(value)!=expected
                    or type(value['schema_version']) is not int or value['schema_version']!=1
                    or value['execution_authorized'] is not False):
                refuse()
            identity_fields(value['identity'])
            custody_fields(value['native_writer'],value['native_cursor'],value['identity']['conversation_id'])
            text(value['cli_version'],64); timestamp(value['observed_at'])
            digest(value['executable_sha256']); digest(value['policy_sha256']); digest(value['context_sha256'])
            selection=value['selection']
            if (not isinstance(selection,dict) or set(selection)!={'model','effort'}
                    or resolve_selection(dict(id=selection['model'],effort=selection['effort']),
                        [dict(modelId=selection['model'],name=selection['model'])])!=selection
                    or fingerprint(value)!=value['context_sha256']):
                refuse()
        fresh(current['observed_at'],now,max_age)
        if (current['observed_at']<previous['observed_at']
                or {k:v for k,v in previous.items() if k!='observed_at'} !=
                   {k:v for k,v in current.items() if k!='observed_at'}):
            refuse()
    except (ValueError,TypeError,KeyError,OverflowError,RecursionError):
        refuse()
    return current
