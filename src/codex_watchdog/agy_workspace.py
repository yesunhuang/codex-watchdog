"""Explicit, experimental repository tier; no implicit Codex tool grant.

Native acceptance must prove the sandbox and actual command/tool behavior.
This module never changes vendor global settings or silently approves a tool.
"""
import json
import os
from pathlib import Path
import subprocess

from .agent_dispatch import AgentUnavailable
from .agy_native import AgyNative, MODEL, POLICY, executable_hash
from .agy_catalog import directory_identity
from .antigravity_hook import decode,safe_path
from .antigravity_windows import private_path

TIER = 'workspace-code-experimental-v1'
CONTEXT_FILES = ('AGENTS.md','GEMINI.md','.agents','.gemini','.vscode/settings.json')


def require_native_acceptance(backend=None):
    if backend is not None and backend.binding.get('workspace_auto_acceptance') is not None:
        from .agy_workspace_authority import require
        return require(backend)
    if backend is None or not backend.binding.get('coding_acceptance_sha256'):
        raise AgentUnavailable('headless_workspace_native_acceptance_incomplete')
    from .agy_coding_grant import accepted
    return accepted(backend)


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
    from .agy_native import sha
    rows=[]
    for name in CONTEXT_FILES:
        path=workspace/name
        row=[name,path.exists()]
        if path.exists():
            safe_path(path)
            if path.is_dir():
                # Loading an arbitrary agent/MCP/hooks tree is not this tier.
                raise AgentUnavailable('headless_workspace_customizations_require_review')
            if not path.is_file() or path.stat().st_size>262144:
                raise AgentUnavailable('headless_workspace_context_budget')
            row.append(sha(path.read_bytes()))
        rows.append(row)
    return sha(json.dumps(rows,sort_keys=True).encode())


def shared_rules(home=None):
    """Read only the documented shared rule object, not account/credential data.

    Session CLI settings are combined with Shared scope. An inherited allow
    must never silently expand an explicit project tool grant.
    """
    home=Path.home() if home is None else Path(home)
    path=safe_path(home/'.gemini/config/config.json')
    empty=dict(allow=[],ask=[],deny=[])
    if not path.exists():return empty
    if not private_path(path) or not path.is_file() or path.stat().st_size>262144:
        raise AgentUnavailable('headless_shared_permissions_untrusted')
    config=decode(path.read_bytes(),262144)
    settings=config.get('userSettings',{})
    if not isinstance(settings,dict):
        raise AgentUnavailable('headless_shared_permissions_schema_unsupported')
    rules=settings.get('globalPermissionGrants',{})
    if not isinstance(rules,dict) or set(rules)-{'allow','ask','deny'}:
        raise AgentUnavailable('headless_shared_permissions_schema_unsupported')
    import re
    total=0
    for key in empty:
        values=rules.get(key,[])
        if not isinstance(values,list) or len(values)>128:
            raise AgentUnavailable('headless_shared_permissions_budget')
        for rule in values:
            if (not isinstance(rule,str) or not 1<=len(rule)<=4096
                    or '\n' in rule or '\r' in rule
                    or not re.fullmatch(r'(read_file|write_file|read_url|execute_url|download_url|command|unsandboxed|mcp)\(.+\)',rule)):
                raise AgentUnavailable('headless_shared_permissions_rule_unsupported')
            total+=len(rule)
            if total>16384:raise AgentUnavailable('headless_shared_permissions_budget')
        empty[key]=list(values)
    return empty


def validate_grant(grant, workspace):
    from .agy_headless import owner_identity
    if (not isinstance(grant,dict) or grant.get('schema_version')!=1 or grant.get('tier')!=TIER
            or type(grant.get('policy_version',1)) is not int or grant.get('policy_version',1) not in (1,2,3)
            or grant.get('owner')!=owner_identity() or grant.get('model')!=MODEL
            or grant.get('workspace')!=directory_identity(workspace)
            or grant.get('workspace_access')!='read-write'
            or not isinstance(grant.get('instruction_reference'),str)
            or not 1<=len(grant['instruction_reference'])<=1024
            or grant.get('context_sha256')!=grant_context(grant,workspace)):
        raise AgentUnavailable('headless_workspace_explicit_grant_invalid')
    if grant.get('policy_version')==3:
        deadline=grant.get('native_timeout_seconds',300)
        if type(deadline) is not int or not 1<=deadline<=300:
            raise AgentUnavailable('headless_project_native_deadline_invalid')
    if not (workspace/'.git').exists():
        raise AgentUnavailable('headless_workspace_git_root_required')
    # Bound repository-root read only; no fetch, credential helper or Git write.
    if grant.get('policy_version')==3:
        from .agy_developer_policy import validate
        validate(grant,workspace)
    else:
        result=subprocess.run(['git','-C',str(workspace),'rev-parse','--show-toplevel'],
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=5,
            **({'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {}))
        if result.returncode or result.stderr or len(result.stdout)>8192 or Path(result.stdout.decode('utf8').strip()).resolve()!=workspace:
            raise AgentUnavailable('headless_workspace_git_root_mismatch')
    runner=grant.get('test_runner')
    if (not isinstance(runner,dict) or set(runner)!={'python','python_sha256','script','script_sha256','requires_appcontainer'}
            or runner['requires_appcontainer'] is not True):
        raise AgentUnavailable('headless_workspace_reviewed_test_runner_required')
    for field in ('python','script'):
        path=safe_path(runner[field]);quote(str(path))
        if (workspace==path or workspace in path.parents or not private_path(path)
                or not path.is_file() or executable_hash(path)!=runner[field+'_sha256']):
            raise AgentUnavailable('headless_workspace_test_runner_pin_changed')
    command(grant)
    return grant


def grant_context(grant,workspace):
    if grant.get('policy_version')==3:
        from .agy_developer_policy import context_snapshot as reviewed
        return reviewed(workspace)
    return context_snapshot(workspace)


def policy(grant):
    workspace=Path(grant['workspace']['path'])
    version=grant.get('policy_version',1)
    if type(version) is not int or version not in (1,2,3):
        raise AgentUnavailable('headless_workspace_policy_version_unsupported')
    def path_text(path):
        return str(path).replace('\\','/') if version>=2 else str(path)
    value=json.loads(json.dumps(POLICY))
    value.update(agentMode='accept-edits',enableTerminalSandbox=True)
    value['permissions']={
        'allow':['read_file('+path_text(workspace)+')','write_file('+path_text(workspace)+')',
                 'read_file('+path_text(grant['test_runner']['script'])+')',
                 'read_file('+path_text(Path(grant['test_runner']['python']).parent)+')',
                 'command('+command(grant)+')'],
        'ask':[],
        'deny':[name+'(*)' for name in ('read_url','execute_url','download_url','mcp')]
            +['read_file('+path_text(Path.home()/name)+')' for name in ('.ssh','.aws','.codex','.gemini')]
            +['read_file('+path_text(workspace/'.env')+')']
            +['write_file('+path_text(workspace/name)+')' for name in ('.git','.env',*CONTEXT_FILES)]}
    if version>=2:
        # strict prompts on non-read tools. request-review retains manual/denied
        # fallback for unlisted actions; only exact scoped allows may proceed.
        # Do not use auto, proceed-in-sandbox or universal permission skipping.
        value['toolPermission']='request-review'
        inherited=shared_rules()
        # Deliberately deny every inherited allow, even if it overlaps our
        # command. Such overlap may block this tier; it can never broaden it.
        value['permissions']['deny']=list(dict.fromkeys(
            value['permissions']['deny']+inherited['allow']+inherited['deny']))
        value['permissions']['ask']=inherited['ask']
    if version==3:
        from .agy_developer_policy import CONTEXT,git_commands,write_paths
        value['agentMode']=''
        # Scope writable files to this explicitly reviewed assignment. Native Git
        # has its own literal vocabulary and cannot commit unrelated paths.
        value['permissions']['allow']=[rule for rule in value['permissions']['allow'] if not rule.startswith('write_file(')]
        value['permissions']['allow']+=['write_file('+path_text(workspace/item)+')' for item in write_paths(grant)]
        value['permissions']['allow']+=['command('+item+')' for item in git_commands(grant).values()]
        value['permissions']['deny']+=['write_file('+path_text(workspace/name)+')' for name in CONTEXT]
        value['permissions']['deny']+=['read_file('+path_text(workspace/'.codex-watchdog')+')',
            'write_file('+path_text(workspace/'.codex-watchdog')+')']
        value['permissions']['deny']+=['command(Remove-Item*)','command(Write-Output*)']
    # On consumer CLI1.5.22 unsandboxed rules are ignored. Do not present one
    # as a containment guarantee. Exact command allow + actual guarded runner
    # sandbox proof are mandatory; the tier is experimental until accepted.
    return value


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
        self.terminate_owned_child=grant.get('policy_version')!=3

    def context_preflight(self):
        if os.name!='nt':
            raise AgentUnavailable('headless_workspace_native_platform_not_accepted')
        validate_grant(self.grant,self.cwd)

    def session_policy(self):
        return policy(self.grant)

    def extra_cli_args(self):
        return ['--sandbox'] if self.grant.get('policy_version')==3 else ['--sandbox','--mode','accept-edits']

    def environment(self):
        value=super().environment()
        if self.grant.get('policy_version')==3:
            # Reuse existing Git authentication; never open a login/terminal UI
            # from a detached native turn. Missing access is a visible failure.
            value.update(GIT_TERMINAL_PROMPT='0',GCM_INTERACTIVE='Never')
        return value

    def attempt_preflight(self, expected_model, *, allow_vendor_default=False):
        if allow_vendor_default:
            raise AgentUnavailable('headless_coding_attempt_model_not_authorized')
        super().attempt_preflight(expected_model, allow_vendor_default=False)
        # Legacy coding qualification remains exact. A text-only parser change
        # cannot extend an existing model-specific tool grant to another model.
        if expected_model != self.grant['model']:
            raise AgentUnavailable('headless_coding_attempt_model_not_authorized')

    def parse_result(self,stdout,stderr,returncode,session,*,expected_model=MODEL,allow_vendor_default=False):
        if allow_vendor_default:
            raise AgentUnavailable('headless_coding_attempt_model_not_authorized')
        if self.grant.get('policy_version') not in (2,3):
            return super().parse_result(stdout,stderr,returncode,session,expected_model=expected_model)
        from .agy_coding_result import parse_capture
        return parse_capture(stdout,stderr,returncode,expected_session=session,cwd=self.cwd,grant=self.grant)
