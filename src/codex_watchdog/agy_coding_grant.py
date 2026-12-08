"""Compatibility commands for historical WatchDog tool grants.

Native Gemini owns permissions. These entrypoints keep old callers readable,
but neither requalify a permission policy nor copy rules into a session.
"""
from .agent_dispatch import AgentUnavailable
from .antigravity_hook import read_json, safe_path


def basis(backend, grant=None):
    return dict(target=backend.target.to_dict(), owner=backend.binding['owner'],
                workspace=backend.binding['workspace_identity'],
                permission_owner='native')


def accepted(backend):
    """Historical coding receipts no longer gate native session admission."""
    return dict(status='native_permissions_owned_by_cli', **basis(backend),
                no_new_model_or_provider_call=True)


def capture(descriptor):
    """Read an optional legacy capture without making its content authoritative."""
    if not isinstance(descriptor, dict) or not isinstance(descriptor.get('path'), str):
        raise AgentUnavailable('headless_workspace_capture_descriptor_invalid')
    return read_json(safe_path(descriptor['path']), 300000)


def project_positive(result):
    """Legacy evidence is historical; it does not grant or deny native tools."""
    return result


def negative(value, backend, expected):
    return dict(status='historical_native_evidence', permission_owner='native')


def verify(backend, grant=None, evidence=None):
    return accepted(backend)


def accept_initial(backend, evidence=None):
    backend._check_paths()
    return accepted(backend)


def update(backend, grant=None, evidence=None):
    """Do not impersonate the native CLI's approval or rewrite its settings."""
    backend._check_paths()
    return dict(status='native_permission_update_required', **basis(backend),
                native_permissions_changed=False, legacy_grants_preserved=True,
                no_new_model_or_provider_call=True)
