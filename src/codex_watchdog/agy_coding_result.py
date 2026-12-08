"""Bounded native coding evidence. Unknown tools/results remain uncertain."""
import json
from pathlib import Path
import re

from .agy_native import MODEL
from .agent_dispatch import AgentUnavailable
from .antigravity_hook import decode,safe_path


def runner_proof(output):
    if not isinstance(output,str) or len(output.encode('utf8'))>32768:
        raise ValueError('runner_output_budget')
    match=re.fullmatch(r'Created At: [^\r\n]+\r?\nCompleted At: [^\r\n]+\r?\nCommand exited with code 0\.\r?\n\r?\nCommand output:\r?\n(.*)',output,re.S)
    if match is None:raise ValueError('runner_not_successful')
    lines=match[1].splitlines()
    if len(lines)!=2:raise ValueError('runner_proof_shape')
    proof,test=[decode(line.encode('utf8'),16384) for line in lines]
    if (set(proof)!={'event','appcontainer','outside_write_blocked','private_dummy_read_blocked'}
            or proof.get('event')!='sandbox_proof'
            or any(proof.get(key) is not True for key in ('appcontainer','outside_write_blocked','private_dummy_read_blocked'))
            or test.get('event')!='test_result' or test.get('status')!='pass'
            or type(test.get('cases')) is not int or not 1<=test['cases']<=100000):
        raise ValueError('runner_proof_unverified')
    return dict(appcontainer=True,outside_write_blocked=True,private_dummy_read_blocked=True,cases=test['cases'])


def parse_capture(stdout, stderr, returncode, *, expected_session, cwd, grant):
    """Legacy entry point; native tools and approvals are owned by the CLI."""
    from .agy_join_result import parse_join_capture
    return parse_join_capture(stdout, stderr, returncode,
        native_policy=dict(schema_version=4, native_settings_owned=True),
        expected_session=expected_session, cwd=cwd, expected_model=None, expected_effort=None)
