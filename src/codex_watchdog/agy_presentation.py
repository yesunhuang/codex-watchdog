"""Bounded, read-only Antigravity Slack presentation. Never routing authority.

Private labels are available only after an exact, access-controlled Slack bind.
No history, cached Git topology, remote lookup or native invocation is used.
"""
import os
from pathlib import Path
import re
import socket
import subprocess
import unicodedata

from .models import sha256_text

_SECRET = re.compile(r'(?i)(?:xox[baprs]-|sk-[\w-]{16,}|bearer\s|://[^/\s]*@)')
_MARKUP = frozenset('<>&`*~|[]')


def display_text(value, fallback, limit=200):
    """Reject unsafe display input; Slack has no general mrkdwn escape syntax."""
    if (not isinstance(value, str) or not value or len(value) > limit
            or any(unicodedata.category(c).startswith('C') or c in _MARKUP for c in value)
            or _SECRET.search(value)):
        return fallback
    # Underscores are common in real directory/repository names. Inline code
    # preserves their literal spelling without turning them into emphasis.
    return '`' + value + '`' if '_' in value else value


def compact_root(path, runtime):
    from .antigravity_hook import safe_path
    path, runtime = safe_path(path), safe_path(runtime)
    home = Path.home().resolve()
    if (path == runtime or runtime in path.parents
            or any(part.casefold() in ('.ssh', '.aws', '.codex', '.gemini') for part in path.parts)):
        return 'private directory (withheld)'
    local = os.environ.get('LOCALAPPDATA') if os.name == 'nt' else None
    if local:
        local = Path(local).resolve()
        if home in local.parents and (path == local or local in path.parents):
            return display_text('%LOCALAPPDATA%' + os.sep + str(path.relative_to(local)), 'private directory (withheld)')
    if path == home or home in path.parents:
        # '~' is our own fixed prefix, not untrusted mrkdwn input.
        suffix = display_text(str(path.relative_to(home)), None)
        return '~' + os.sep + suffix if suffix is not None else 'private directory (withheld)'
    return display_text(str(path), 'private directory (withheld)')


def git_label(root):
    """Only the bound root itself; never adopt a discovered parent repository."""
    from .git_adapter import LocalGitAdapter
    adapter = LocalGitAdapter(timeout_seconds=1)
    if not (root / '.git').exists() or adapter._unsafe_git_environment():
        return 'not a verified Git repository'
    try:
        def read(*args):
            result = adapter._run(root, *args)
            if result.returncode or result.stderr or len(result.stdout) > 4096:
                return None
            return result.stdout.rstrip('\r\n')
        top = read('rev-parse', '--show-toplevel')
        if top is None or Path(top).resolve() != root:
            return 'not a verified Git repository'
        # No includes, credential helper, transport or network access.
        remote = read('config', '--local', '--no-includes', '--get', 'remote.origin.url')
        # Verify the root again rather than borrowing a cached topology/branch.
        if read('rev-parse', '--show-toplevel') != top:
            return 'not a verified Git repository'
        if not remote:
            return 'local test repository / no verified remote'
        match = re.fullmatch(r'(?:https://|git@)(github\.com|gitlab\.com|bitbucket\.org)[:/]'
                             r'([A-Za-z0-9.-]{1,100})/([A-Za-z0-9._-]{1,100}?)(?:\.git)?', remote)
        if not match or _SECRET.search(remote):
            return 'local Git repository / remote withheld'
        return display_text(root.name, 'repository') + ' (' + display_text('/'.join(match.groups()), 'verified remote') + ')'
    except (OSError, ValueError, subprocess.SubprocessError):
        return 'not a verified Git repository'


def identity_header(runtime, target, *, mapped=False):
    """Re-read the exact current binding; failure withholds all private fields."""
    if target is None or target.agent_kind != 'agy-headless':
        return ''
    label = 'agy-headless:' + sha256_text(target.workspace_id)[:12]
    repo, root, native = 'not a verified Git repository', 'withheld (no verified mapped binding)', None
    if mapped:
        try:
            from .agy_headless import HeadlessBackend
            backend = HeadlessBackend(runtime)
            if backend.target != target:
                raise ValueError('presentation_target_mismatch')
            backend._check_paths()
            workspace = Path(backend.binding['workspace'])
            label = display_text(workspace.name, label)
            root = compact_root(workspace, runtime)
            repo = git_label(workspace)
            cwd = Path(backend.binding['inline_cwd'])
            if cwd != workspace:
                native = compact_root(cwd, runtime)
            backend._check_paths()
        except Exception:
            # Presentation must not break independent delivery or disclose
            # metadata from a foreign kind/generation/damaged binding.
            label = 'agy-headless:' + sha256_text(target.workspace_id)[:12]
            repo, root, native = 'not a verified Git repository', 'withheld (binding unavailable)', None
    try:
        machine = display_text(socket.gethostname(), 'unknown', limit=100)
    except OSError:
        machine = 'unknown'
    lines = [f'Machine: {machine}', f'Workspace: {label}', f'Git repo: {repo}', f'Root: {root}']
    if native is not None:
        lines.append(f'Native cwd (separate): {native}')
    lines.append(f'Session: {target.thread_id} (agy-headless)')
    return '\n'.join(lines)


def plain_file_links(text):
    """Local files cannot be opened remotely; retain only a harmless label."""
    def label(value):
        value = value.replace('\\', '/').rsplit('/', 1)[-1]
        return display_text(value, 'local file', limit=100) or 'local file'
    text = re.sub(r'!?\[([^\]\r\n]{1,160})\]\(\s*<?file://(?:[^()\r\n]|\([^()\r\n]*\)){1,2048}\)',
                  lambda m: label(m[1]), text, flags=re.I)
    text = re.sub(r'<file://[^>\r\n|]{1,2048}\|([^>\r\n]{1,160})>',
                  lambda m: label(m[1]), text, flags=re.I)
    return re.sub(r'(?i)file://(?:\[local path\]|[^\s<>\[\]]){0,2048}', '[local file]', text)
