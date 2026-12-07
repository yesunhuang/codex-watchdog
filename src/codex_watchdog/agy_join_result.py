"""Qualified native peer capabilities and bounded current-turn tool evidence.

Capabilities describe a reviewed native policy, not replacement command/path
grants. The official CLI still enforces that literal policy and project scope.
No native invocation, host callback or credential/transport code lives here.
"""
import copy
import json
import re

from .agent_dispatch import AgentUnavailable
from .agy_native import MAX_NATIVE_EVENTS, parse_capture, recoverable_output, sha
from .antigravity_hook import decode


def capabilities(value):
    if (not isinstance(value, dict) or not {'git_wake', 'native_tools'} <= set(value)
            or not set(value) <= {'git_wake', 'native_tools', 'turn_budget'}
            or type(value.get('git_wake')) is not bool
            or not isinstance(value.get('native_tools'), list)
            or not 1 <= len(value['native_tools']) <= 64
            or any(not isinstance(name, str) or re.fullmatch(r'[A-Za-z][A-Za-z0-9_.:/-]{0,127}', name) is None
                   for name in value['native_tools'])
            or len(set(value['native_tools'])) != len(value['native_tools'])):
        raise AgentUnavailable('headless_join_capabilities_invalid')
    if 'turn_budget' in value:
        budget = value['turn_budget']
        if (value['git_wake'] is not True or not isinstance(budget, dict)
                or not {'schema_version', 'timeout_seconds'} <= set(budget)
                or not set(budget) <= {'schema_version', 'timeout_seconds', 'stdout_bytes'}
                or type(budget.get('schema_version')) is not int or budget['schema_version'] != 1
                or type(budget.get('timeout_seconds')) is not int
                or not 300 <= budget['timeout_seconds'] <= 7200):
            raise AgentUnavailable('headless_join_turn_budget_invalid')
        if ('stdout_bytes' in budget and (type(budget['stdout_bytes']) is not int
                or not 262144 <= budget['stdout_bytes'] <= 1048576)):
            raise AgentUnavailable('headless_join_turn_budget_invalid')
    return copy.deepcopy(value)


def native_turn_timeout(native_policy):
    """Only a pinned qualified peer may opt into a longer bounded turn."""
    if native_policy.get('schema_version') not in (2, 3):
        return 120
    cap = capabilities(native_policy['capabilities'])
    if not cap['git_wake']:
        return 120
    return cap.get('turn_budget', {}).get('timeout_seconds', 300)


def native_stdout_limit(native_policy):
    if native_policy.get('schema_version') not in (2, 3):
        return 262144
    return capabilities(native_policy['capabilities']).get('turn_budget', {}).get('stdout_bytes', 262144)


def git_tool_guidance(native_policy, *, platform):
    """Describe a supported execution route without changing native authority.

    Actual tool declarations and the pinned literal policy decide whether the
    optional argument exists and the command is permitted. Other platforms keep
    their existing prompt and tool schema.
    """
    if native_policy.get('schema_version') not in (2, 3):
        return ''
    cap = capabilities(native_policy['capabilities'])
    if platform != 'nt' or not cap['git_wake'] or 'run_command' not in cap['native_tools']:
        return ''
    return (
        'For Windows native run_command, if its current declared schema exposes '
        'BypassSandbox, select BypassSandbox: true for an already-approved Git '
        'command requiring Git metadata writes or network when the pinned command/unsandboxed '
        'rule covers that literal command. Select the permitted execution route before '
        'the first command; do not probe a known-denied sandbox route. This changes no '
        'permissions: preserve all native ask/deny rules and exact repository scope. '
        'If the field is absent, never send it; use only the runtime-supported qualified '
        'route or report the capability gap. Never copy this Windows argument to another '
        'runtime whose tool declaration does not support it. '
    )


def parse_join_capture(stdout, stderr, returncode, *, native_policy, expected_session,
                       cwd, expected_model, expected_effort):
    result = _parse_join_verified(stdout, stderr, returncode, native_policy=native_policy,
        expected_session=expected_session, cwd=cwd, expected_model=expected_model, expected_effort=expected_effort)
    try:
        output_limit = native_stdout_limit(native_policy)
    except (AgentUnavailable, KeyError, TypeError):
        output_limit = 262144
    result.update(recoverable_output(stdout, stderr, returncode, expected_session=expected_session,
        expected_model=expected_model, expected_effort=expected_effort,
        stdout_limit=output_limit))
    if result['outcome'] != 'completed' and not result['verification_warnings']:
        result['verification_warnings'].append('parse_uncertain')
    return result


def _parse_join_verified(stdout, stderr, returncode, *, native_policy, expected_session,
                         cwd, expected_model, expected_effort):
    """Retain exact turn/model checks while allowing qualified completed tools."""
    base = dict(outcome='uncertain', stdout_sha256=sha(stdout), stderr_sha256=sha(stderr),
                stdout_bytes=len(stdout), stderr_bytes=len(stderr), returncode=returncode)
    if returncode != 0 or stderr or not 0 < len(stdout):
        return dict(base, reason='native_error_or_diagnostic')
    try:
        cap = capabilities(native_policy['capabilities'])
        if len(stdout) > native_stdout_limit(native_policy):
            return dict(base, reason='native_error_or_diagnostic')
        override = native_policy.get('schema_version') == 3
        if override and (native_policy.get('expected_permission_mode') != 'always-proceed'
                or native_policy['policy'].get('toolPermission') != 'always-proceed'
                or type(native_policy.get('sandbox')) is not bool
                or native_policy['sandbox'] != native_policy['policy'].get('enableTerminalSandbox')
                or native_policy['policy'].get('agentMode') not in ('', 'accept-edits')
                or cap['git_wake'] is not True):
            raise ValueError('native_session_override_unverified')
        lines = stdout.splitlines()
        if not 3 <= len(lines) <= MAX_NATIVE_EVENTS or any(len(line) > 65536 for line in lines):
            raise ValueError('event_budget')
        rows = [decode(line, 65536) for line in lines]
        if rows[0].get('event') != 'init' or rows[-1].get('event') != 'result':
            raise ValueError('event_shape')
        init = rows[0]['init']
        mode = native_policy['policy']['agentMode']
        for key in ('agent_mode', 'agentMode'):
            if key in init and init[key] != mode:
                raise ValueError('native_approval_mode_changed')
        groups, inputs, responses, tools = {}, [], [], []
        for row in rows[1:-1]:
            if row.get('event') != 'step_update':
                raise ValueError('event_shape')
            step = row['step_update']; index = step.get('step_index')
            if (step.get('conversation_id') != expected_session or type(index) is not int or index < 0
                    or step.get('state') not in ('ACTIVE', 'DONE') or step.get('error')
                    or step.get('subagent_info')):
                raise ValueError('native_step_unverified')
            if step.get('step_type') == 'tool':
                name = step.get('tool_name'); info = step.get('tool_info')
                if (name not in cap['native_tools'] or not isinstance(info, dict)
                        or info.get('name') != name or not isinstance(info.get('parameters'), dict)
                        or info.get('error') or info.get('denied')
                        or str(info.get('status', '')).upper() in ('ERROR', 'FAILED', 'DENIED', 'CANCELLED')):
                    raise ValueError('native_tool_unverified')
                params = info['parameters']
                fingerprint = sha(json.dumps(params, sort_keys=True, allow_nan=False).encode())
                old = groups.setdefault(index, dict(name=name, parameters_sha256=fingerprint, done=False))
                if old['name'] != name or old['parameters_sha256'] != fingerprint or old['done']:
                    raise ValueError('native_tool_completion_changed')
                if step['state'] == 'DONE':
                    output = info.get('output', '')
                    if output is None:
                        output = ''
                    if not isinstance(output, str) or len(output.encode()) > 65536:
                        raise ValueError('native_tool_output_shape')
                    if re.search(r'permission[_ ]denied|denied by policy|tool call (?:was )?denied|user denied', output, re.I):
                        raise ValueError('native_tool_denied')
                    if name == 'call_mcp_tool' and output.lstrip().startswith('{'):
                        try:
                            envelope = json.loads(output)
                        except ValueError:
                            envelope = None
                        if isinstance(envelope, dict) and envelope.get('isError') is True:
                            raise ValueError('native_MCP_tool_error')
                    exit_codes = []
                    if name == 'run_command':
                        exit_codes = [int(value) for value in re.findall(
                            r'(?:^|\r?\n)Command exited with code (-?\d+)\.?(?=\r?\n|$)', output)]
                        if len(exit_codes) != 1 or exit_codes[0] != 0:
                            raise ValueError('native_command_not_successful')
                    if name == 'run_command' and output.startswith('Created At: ') and re.fullmatch(
                            r'Created At: [^\r\n]+\r?\nCompleted At: [^\r\n]+\r?\nCommand exited with code 0\.\r?\n\r?\n(?:Command output:\r?\n.*|No output from the command\.)',
                            output, re.S) is None:
                        raise ValueError('native_command_not_successful')
                    old['done'] = True
                    tools.append(dict(step_index=index, name=name, parameters_sha256=fingerprint,
                                      output_sha256=sha(output.encode()),
                                      command_exit_codes=exit_codes))
            elif step.get('step_type') in ('user_input', 'agent_response', 'system_message', 'checkpoint'):
                if step.get('tool_info'):
                    raise ValueError('hidden_tool')
                if step['state'] == 'DONE':
                    if step['step_type'] == 'user_input':
                        inputs.append(index)
                    elif step['step_type'] == 'agent_response':
                        responses.append(index)
            else:
                raise ValueError('native_step_type')
        if (len(inputs) != 1 or not responses or len(set(responses)) != len(responses)
                or any(not item['done'] for item in groups.values())
                or not inputs[0] < max(responses)
                or any(not inputs[0] < index < max(responses) for index in groups)):
            raise ValueError('native_current_turn_unverified')
        # Reuse the canonical exact-model/cwd/result/effort verifier. Tool frames
        # and interim completed prose were independently checked above.
        filtered = [rows[0]]
        for row in rows[1:-1]:
            step = row['step_update']
            if step['step_type'] == 'tool':
                continue
            if step['step_type'] == 'agent_response' and step['state'] == 'DONE' and step['step_index'] != max(responses):
                continue
            filtered.append(row)
        filtered.append(rows[-1])
        data = ('\n'.join(json.dumps(row) for row in filtered) + '\n').encode()
        result = parse_capture(data, stderr, returncode, expected_session=expected_session, cwd=cwd,
            expected_permission_mode=native_policy['expected_permission_mode'], expected_model=expected_model,
            expected_effort=expected_effort, qualified_join_override=override)
        result.update({key: value for key, value in base.items() if key != 'outcome'})
        if result.get('outcome') == 'completed':
            result.update(coding_tools=tools, native_capabilities=cap,
                native_policy_sha256=native_policy['policy_sha256'],
                requested_agent_mode=mode, agent_mode_evidence='qualified-session-settings',
                native_user_step_index=inputs[0], native_response_step_index=max(responses))
            if override:
                result.update(native_policy_schema_version=3,
                    requested_terminal_sandbox=native_policy['sandbox'])
        return result
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, AgentUnavailable):
        return dict(base, reason='native_join_stream_unverified')
