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


def digest(path,limit=262144):
    path=safe_path(path);before=path.stat()
    if not path.is_file() or before.st_size>limit:
        raise AgentUnavailable('headless_project_context_budget')
    with path.open('rb') as stream:raw=stream.read(limit+1)
    after=path.stat()
    identity=lambda value:(value.st_dev,value.st_ino,value.st_size,value.st_mtime_ns,value.st_ctime_ns,value.st_mode,value.st_nlink)
    if len(raw)>limit or len(raw)!=before.st_size or identity(after)!=identity(before):
        raise AgentUnavailable('headless_project_context_changed')
    return sha(raw),len(raw)


def context_snapshot(workspace):
    """A finite reviewed manifest, including directory contents, never history."""
    workspace=safe_path(workspace);rows=[];budget=[0,0]
    def visit(path):
        budget[0]+=1
        if budget[0]>256:raise AgentUnavailable('headless_project_context_budget')
        safe_path(path)
        relative=path.relative_to(workspace).as_posix()
        if not path.exists():rows.append([relative,'absent']);return
        # Pin project configuration just like instructions. Snapshotting its
        # content grants no permission to execute hooks, plugins or MCP tools.
        if path.is_dir():
            rows.append([relative,'directory']);entries=[]
            # Bound enumeration before sorting; do not materialize huge trees.
            for entry in path.iterdir():
                if len(entries)+budget[0]>=256:raise AgentUnavailable('headless_project_context_budget')
                entries.append(entry)
            for entry in sorted(entries,key=lambda item:item.name):visit(entry)
        else:
            value,size=digest(path);budget[1]+=size
            if budget[1]>1048576:raise AgentUnavailable('headless_project_context_budget')
            rows.append([relative,'file',value])
    for name in CONTEXT:visit(workspace/name)
    return sha(json.dumps(dict(schema_version=1,rows=rows),sort_keys=True).encode())


def advisory_context_snapshot(workspace):
    """Keep legacy provenance fields without making evolving inputs a gate."""
    try:
        return context_snapshot(workspace)
    except Exception:
        return sha(b'project-context-unavailable-advisory-v1')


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
    """Pin reviewed repository Git settings/hooks, never refs/index/credentials."""
    root=workspace/'.git'
    if not root.is_dir():raise AgentUnavailable('headless_project_git_directory_required')
    rows=[]
    for name in ('config','hooks'):
        path=safe_path(root/name)
        if not path.exists():rows.append([name,'absent']);continue
        paths=[]
        if path.is_dir():
            for entry in path.iterdir():
                if len(paths)>=64:raise AgentUnavailable('headless_project_git_metadata_budget')
                paths.append(entry)
        else:paths=[path]
        for entry in sorted(paths):rows.append([entry.relative_to(root).as_posix(),digest(entry)[0]])
    return sha(json.dumps(rows,sort_keys=True).encode())


def git_commands(grant):
    """Render a small fixed vocabulary; values cannot introduce shell syntax."""
    from .agy_workspace import quote
    git=grant.get('developer_git')
    if not isinstance(git,dict) or set(git)!={'executable','sha256','origin','metadata_sha256','files','author_name','author_email','commit_message'}:
        raise AgentUnavailable('headless_project_git_grant_invalid')
    if any(not isinstance(git.get(key),str) for key in ('executable','sha256','metadata_sha256','origin')):
        raise AgentUnavailable('headless_project_git_grant_invalid')
    if any(re.fullmatch(r'[0-9a-f]{64}',git[key]) is None for key in ('sha256','metadata_sha256')):
        raise AgentUnavailable('headless_project_git_grant_invalid')
    executable=safe_path(git['executable']);quote(str(executable))
    if executable.name.casefold() not in ('git.exe','git'):
        raise AgentUnavailable('headless_project_git_executable_invalid')
    files=git['files']
    if (not isinstance(files,list) or not 1<=len(files)<=16 or any(not isinstance(item,str) for item in files)
            or len(set(files))!=len(files)
            or any(relative_file(item)!=item for item in files)
            or not set(files)<=set(grant.get('write_paths',[]))):
        raise AgentUnavailable('headless_project_git_file_scope_invalid')
    for key in ('author_name','author_email','commit_message'):
        value=git[key]
        if not isinstance(value,str) or not 1<=len(value)<=160 or re.fullmatch(r'[A-Za-z0-9 @+_.:/-]+',value) is None:
            raise AgentUnavailable('headless_project_git_literal_invalid')
    if re.fullmatch(r'https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?',git['origin']) is None:
        raise AgentUnavailable('headless_project_git_origin_invalid')
    prefix='& '+quote(str(executable))+' ';paths=' '.join(files)
    result=dict(status=prefix+'--no-optional-locks status --short --branch',
        diff_check=prefix+'diff --check',staged_check=prefix+'diff --cached --check',
        diff_stat=prefix+'diff --stat',fetch=prefix+'fetch origin',
        fast_forward=prefix+'merge --ff-only origin/main',stage=prefix+'add -- '+paths,
        commit=prefix+'-c '+quote('user.name='+git['author_name'])+' -c '+quote('user.email='+git['author_email'])
            +' commit -m '+quote(git['commit_message'])+' --only -- '+paths,
        push=prefix+'push origin main',last_commit=prefix+'log -1 --format=fuller --stat')
    if any(len(item)>MAX_NATIVE_COMMAND_CHARS for item in result.values()):raise AgentUnavailable('headless_project_command_budget')
    return result


def validate(grant,workspace):
    from .antigravity_windows import trusted_tool_path,private_path
    from .agy_native import child_environment
    for relative in write_paths(grant):
        path=safe_path(workspace/relative)
        if path.exists() and (not path.is_file() or path.stat().st_nlink!=1 or not private_path(path)):
            raise AgentUnavailable('headless_project_write_path_untrusted')
    git_commands(grant);git=grant['developer_git'];executable=safe_path(git['executable'])
    if (not trusted_tool_path(executable) or workspace in executable.parents
            or executable_hash(executable)!=git['sha256']
            or git_snapshot(workspace)!=git['metadata_sha256']):
        raise AgentUnavailable('headless_project_git_pin_changed')
    import os
    environment=child_environment();environment.update(GIT_TERMINAL_PROMPT='0',GCM_INTERACTIVE='Never')
    for args,expected in ((['rev-parse','--show-toplevel'],str(workspace)),
                         (['remote','get-url','origin'],git['origin']),(['symbolic-ref','--short','HEAD'],'main')):
        try:
            result=subprocess.run([str(executable),'-C',str(workspace),*args],stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=5,env=environment,
                **({'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {}))
            text=result.stdout.decode('utf8').strip()
            matches=bool(text) and Path(text).is_absolute() and safe_path(text)==workspace if args[0]=='rev-parse' else text==expected
            if result.returncode or result.stderr or len(result.stdout)>8192 or not matches:
                raise AgentUnavailable('headless_project_git_root_or_origin_changed')
        except (subprocess.TimeoutExpired,ValueError,OSError):
            raise AgentUnavailable('headless_project_git_inspection_unavailable') from None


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
