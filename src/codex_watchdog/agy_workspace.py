"""Explicit, experimental repository tier; no implicit Codex tool grant.

Native acceptance must prove the sandbox and actual command/tool behavior.
This module never changes vendor global settings or silently approves a tool.
"""
import json
import os
from pathlib import Path
import subprocess

from .agent_dispatch import AgentUnavailable
from .agy_native import AgyNative, MODEL, executable_hash
from .agy_catalog import directory_identity
from .antigravity_hook import decode,safe_path
from .antigravity_windows import private_path

TIER = 'workspace-code-experimental-v1'
CONTEXT_FILES = ('AGENTS.md','GEMINI.md','.agents','.gemini','.vscode/settings.json')


def require_native_acceptance(backend=None):
    """Compatibility: validate the exact enrolled owner, never a tool grant."""
    if backend is None:
        raise AgentUnavailable('headless_existing_session_required')
    backend._check_paths()
    return dict(status='native_settings_owned', target=backend.target.to_dict())


def quote(text):
    if any(char in text for char in ('\n','\r','(',')','*')):
        raise AgentUnavailable('headless_workspace_policy_path_unsupported')
    return "'"+text.replace("'","''")+"'"


def command(grant):
    # One explicitly reviewed, pinned test runner. No free-form shell template,
    # regex/wildcard allow, inline code, privilege change or argument expansion.
    runner=grant['test_runner']
    return ('& '+quote(runner['python'])+' -I -B '+quote(runner['script'])
            +' '+quote(grant['workspace']['path']))


def context_snapshot(workspace):
    return None


def shared_rules(home=None):
    """Native shared permissions are read and enforced only by the CLI."""
    return None


def validate_grant(grant, workspace):
    # Old grant bytes are retained as history; only their session owner/root is relevant.
    from .agy_headless import owner_identity
    if (not isinstance(grant, dict) or grant.get('owner') != owner_identity()
            or grant.get('workspace') != directory_identity(workspace)):
        raise AgentUnavailable('headless_workspace_identity_invalid')
    return grant


def grant_context(grant, workspace):
    return None


def policy(grant):
    return None


class WorkspaceNative(AgyNative):
    def __init__(self,executable,executable_sha256,configuration_sha256,workspace,grant,*,timeout=None):
        limit=grant.get('native_timeout_seconds',300) if grant.get('policy_version')==3 else 300
        if type(limit) is not int or not 1<=limit<=300:
            raise AgentUnavailable('headless_project_native_deadline_invalid')
        if timeout is None:
            timeout=limit if grant.get('policy_version')==3 else 120
        if type(timeout) is not int or not 1<=timeout<=300:
            raise AgentUnavailable('headless_project_native_deadline_invalid')
        timeout=min(timeout,limit)
        super().__init__(executable,executable_sha256,configuration_sha256,workspace,
                         timeout=timeout,configuration_version=2)
        self.grant=grant
        self.terminate_owned_child=False

    def context_preflight(self):
        validate_grant(self.grant, self.cwd)

    def session_policy(self):
        return None

    def extra_cli_args(self):
        return []

    def environment(self):
        value=super().environment()
        if self.grant.get('policy_version')==3:
            # Reuse existing Git authentication; never open a login/terminal UI
            # from a detached native turn. Missing access is a visible failure.
            value.update(GIT_TERMINAL_PROMPT='0',GCM_INTERACTIVE='Never')
        return value

    def attempt_preflight(self, expected_model, *, allow_vendor_default=False):
        super().attempt_preflight(expected_model, allow_vendor_default=allow_vendor_default)

    def parse_result(self, stdout, stderr, returncode, session, *, expected_model=MODEL, allow_vendor_default=False):
        from .agy_join_result import parse_join_capture
        return parse_join_capture(stdout, stderr, returncode,
            native_policy=dict(schema_version=4, native_settings_owned=True),
            expected_session=session, cwd=self.cwd, expected_model=expected_model,
            expected_effort=None)
