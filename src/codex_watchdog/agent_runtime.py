"""An opt-in adapter owns a separate runtime, not a shared Codex authority."""
from pathlib import Path

from .agent_dispatch import AgentUnavailable

MARKER = 'agent-runtime.json'


def require_runtime_kind(runtime, expected):
    path = Path(runtime) / MARKER
    if not path.exists():
        if expected != 'codex':
            raise AgentUnavailable('headless_runtime_marker_required')
        return None
    from .antigravity_hook import read_json
    value = read_json(path, 8192)
    if (type(value.get('schema_version')) is not int or value['schema_version'] != 1 or value.get('agent_kind') != expected
            or expected != 'agy-headless'):
        raise AgentUnavailable('runtime_owned_by_another_agent_kind')
    return value
