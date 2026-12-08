"""Reviewed project context and literal native Git grants for policy v3.

The daemon only inspects Git metadata. Commands below are native-agent grants,
never daemon operations, shell templates or inherited blanket permissions.
"""
import json
import re
import subprocess
from pathlib import Path

from .agent_dispatch import AgentUnavailable
from .agy_native import executable_hash,sha
from .antigravity_hook import safe_path

CONTEXT = ('AGENTS.md','GEMINI.md','CLAUDE.md','.agents','.gemini','.claude',
           '.vscode/settings.json','.mcp.json','.gitattributes','.gitmodules')
PROTECTED_PARTS = frozenset(('.git','.codex-watchdog','.netrc','.git-credentials','.agents','.gemini',
    '.claude','agents.md','gemini.md','claude.md','.gitattributes','.gitmodules','.mcp.json','.vscode'))
# Native stream-json CommandLine evidence clips commands longer than 512 chars.
MAX_NATIVE_COMMAND_CHARS = 512


def unambiguous_parts(parts):
    """Reject Win32 aliases/devices even when a path does not exist yet."""
    reserved={'con','prn','aux','nul',*('com'+str(n) for n in range(1,10)),*('lpt'+str(n) for n in range(1,10))}
    return all(part and not part.endswith(('.',' ')) and part.split('.')[0].casefold() not in reserved for part in parts)


def digest(path, limit=262144):
    """Legacy content attestation is retired."""
    return None, 0


def context_snapshot(workspace):
    return None


def advisory_context_snapshot(workspace):
    return None


def context_artifact(path, workspace):
    """Recognize instruction artifacts without reading or resolving their content."""
    path = Path(path)
    if not path.is_absolute():
        return False
    try:
        relative = path.relative_to(workspace).as_posix().casefold()
    except ValueError:
        # Legacy host receipts may also list user-level instruction/skill files.
        home = Path.home()
        files = ('.agents/AGENTS.md', '.agents/GEMINI.md', '.gemini/AGENTS.md',
                 '.gemini/GEMINI.md', '.gemini/config/AGENTS.md', '.gemini/config/GEMINI.md')
        if path in (home / name for name in files):
            return True
        return any(home / name in path.parents for name in
                   ('.gemini/config/rules', '.gemini/config/skills', '.gemini/skills',
                    '.gemini/antigravity-cli/skills'))
    return any(relative == name.casefold() or
               name in ('.agents', '.gemini', '.claude') and relative.startswith(name + '/')
               for name in CONTEXT)


def relative_file(value):
    if (not isinstance(value,str) or not 1<=len(value)<=256
            or re.fullmatch(r'[A-Za-z0-9_./-]+',value) is None
            or any(part in ('','..','.') for part in value.split('/'))
            or not unambiguous_parts(value.split('/'))
            or value.startswith(('/','-'))):
        raise AgentUnavailable('headless_project_file_scope_invalid')
    parts=value.casefold().split('/')
    protected={item.casefold() for item in CONTEXT}
    if (any(part in PROTECTED_PARTS
            or part.startswith('.env') for part in parts)
            or value.casefold() in protected):
        raise AgentUnavailable('headless_project_protected_file')
    return value


def git_snapshot(workspace):
    return None


def git_commands(grant):
    """WatchDog no longer generates native command allowlists."""
    return {}


def validate(grant, workspace):
    from .agy_workspace import validate_grant
    return validate_grant(grant, workspace)


def protected_relative(relative,*,writing):
    value=relative.as_posix().casefold();first=relative.parts[0].casefold()
    if not unambiguous_parts(relative.parts):return True
    if any(part.casefold() in ('.git','.codex-watchdog') or part.casefold().startswith('.env')
           or part.casefold() in ('.netrc','.git-credentials') for part in relative.parts):return True
    if not writing:return False
    try:relative_file(relative.as_posix())
    except AgentUnavailable:return True
    return False


def write_paths(grant):
    paths=grant.get('write_paths')
    if (not isinstance(paths,list) or not 1<=len(paths)<=32 or any(not isinstance(item,str) for item in paths)
            or len(set(paths))!=len(paths) or any(relative_file(item)!=item for item in paths)):
        raise AgentUnavailable('headless_project_write_scope_invalid')
    return paths
