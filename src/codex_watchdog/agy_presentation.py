"""Bounded, read-only Antigravity Slack presentation. Never routing authority.

Private labels are available only after an exact, access-controlled Slack bind.
No history, cached Git topology, remote lookup or native invocation is used.
"""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import socket
import subprocess
from typing import Optional
import unicodedata

from .models import sha256_text

_SECRET = re.compile(r'(?i)(?:xox[baprs]-|sk-[\w-]{16,}|bearer\s|://[^/\s]*@)')
_MARKUP = frozenset('<>&`*~|[]')
_VALID_EFFORTS = frozenset(('low', 'medium', 'high', 'extra', 'xhigh', 'max'))
OUTBOUND_ONLY_NOTICE = 'Output notification only - Slack replies not routed'
MANAGED_REPLY_NOTICE = (
    '_Reply in this Slack thread to send text to this exact '
    'existing Antigravity headless conversation._'
)


@dataclass(frozen=True)
class GeminiPresentation:
    """Typed non-authoritative presentation descriptor for Gemini CLI results.

    Carries only verified kind, exact session UUID, and optional authenticated
    model/effort. Never grants routing authority or replaces binding/consent
    re-verification at render time.
    """

    agent_kind: str
    conversation_id: str
    model: Optional[str] = None
    effort: Optional[str] = None

    def __post_init__(self) -> None:
        from .agy_catalog import exact_uuid
        from .agy_native import exact_attempt_model

        if self.agent_kind not in ('agy-headless', 'agy-external-output'):
            raise ValueError('gemini_presentation_agent_kind_unsupported')
        exact_uuid(self.conversation_id)
        if self.model is not None:
            exact_attempt_model(self.model)
            if display_text(self.model, None, limit=160) is None:
                raise ValueError('gemini_presentation_model_unsafe')
        if self.effort is not None:
            if self.model is None or self.effort not in _VALID_EFFORTS:
                raise ValueError('gemini_presentation_effort_invalid')


def managed_presentation(conversation_id, *, model=None, effort=None):
    """Build a verified presentation descriptor for a managed agy-headless result."""
    from .agy_native import exact_attempt_model
    from .agy_session_selection import infer_effort_from_model

    verified_model, verified_effort = None, None
    if isinstance(model, str):
        try:
            exact_attempt_model(model)
            if display_text(model, None, limit=160) is not None:
                verified_model = model
        except Exception:
            verified_model = None
    if verified_model is not None:
        candidate = effort if effort in _VALID_EFFORTS else infer_effort_from_model(verified_model)
        if candidate in _VALID_EFFORTS:
            verified_effort = candidate
    return GeminiPresentation(
        agent_kind='agy-headless',
        conversation_id=conversation_id,
        model=verified_model,
        effort=verified_effort,
    )


def _machine_label():
    try:
        return display_text(socket.gethostname(), 'unknown', limit=100)
    except OSError:
        return 'unknown'


def _model_label(model, effort=None):
    if model is None:
        return None
    from .agy_native import exact_attempt_model

    try:
        exact_attempt_model(model)
    except Exception:
        return None
    safe_model = display_text(model, None, limit=160)
    if safe_model is None:
        return None
    if effort in _VALID_EFFORTS:
        return f'{safe_model} (effort: {effort})'
    return safe_model


def format_identity_header(
    *,
    machine,
    workspace_label,
    git_repo,
    root_label,
    session_id,
    agent_kind,
    native_cwd=None,
    model_label=None,
):
    """Render the single shared ordered identity header for all Gemini CLI outputs."""
    lines = [
        f'Machine: {machine}',
        f'Workspace: {workspace_label}',
        f'Git repo: {git_repo}',
        f'Root: {root_label}',
    ]
    if native_cwd is not None:
        lines.append(f'Native cwd (separate): {native_cwd}')
    lines.append(f'Session: {session_id} ({agent_kind})')
    if model_label is not None:
        lines.append(f'Model: {model_label}')
    return '\n'.join(lines)


def format_gemini_slack_text(subject, header, body, *, reply_routed, show_outbound_notice=False):
    """Single shared Slack text layout for managed and outbound-only Gemini results."""
    text = f'{subject.strip()}\n{header}\n{body}'
    if reply_routed:
        return f'{text}\n\n{MANAGED_REPLY_NOTICE}'
    if show_outbound_notice:
        return f'{text}\n\n{OUTBOUND_ONLY_NOTICE}'
    return text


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


def identity_header(runtime, target, *, mapped=False, model=None, effort=None):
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
    return format_identity_header(
        machine=_machine_label(),
        workspace_label=label,
        git_repo=repo,
        root_label=root,
        session_id=target.thread_id,
        agent_kind='agy-headless',
        native_cwd=native,
        model_label=_model_label(model, effort),
    )


def external_identity_header(
    runtime,
    workspace_id,
    conversation_id,
    *,
    model=None,
    effort=None,
    expected_channel=None,
    mapped=True,
):
    """Re-read exact saved external-output consent; failure withholds private fields.

    OS-neutral shared presentation contract for Windows and Mac external-output
    launches. Never grants routing or reply authority.
    """
    from .agy_catalog import exact_uuid

    exact_uuid(conversation_id)
    fallback = 'agy-external-output:' + sha256_text(str(workspace_id))[:12]
    label = fallback
    repo = 'not a verified Git repository'
    root = 'withheld (no verified channel consent)'
    if mapped:
        try:
            from .agy_external_output import KIND, load_consent

            consent = load_consent(runtime, enabled=True)
            expected_ws_id = KIND + ':' + sha256_text(
                consent['workspace']['identity'] + '\0' + conversation_id
            )[:24]
            if (
                workspace_id != expected_ws_id
                or expected_channel is None
                or consent['provider']['channel'] != expected_channel
            ):
                raise ValueError('presentation_external_consent_mismatch')
            workspace = Path(consent['workspace']['path'])
            label = display_text(workspace.name, fallback)
            root = compact_root(workspace, runtime)
            repo = git_label(workspace)
            if load_consent(runtime, enabled=True) != consent:
                raise ValueError('presentation_external_consent_changed')
        except Exception:
            label = fallback
            repo = 'not a verified Git repository'
            root = 'withheld (consent unavailable)'
    return format_identity_header(
        machine=_machine_label(),
        workspace_label=label,
        git_repo=repo,
        root_label=root,
        session_id=conversation_id,
        agent_kind='agy-external-output',
        model_label=_model_label(model, effort),
    )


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
