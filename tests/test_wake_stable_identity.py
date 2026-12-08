"""Legacy content metadata never restores or vetoes a stable effect's eligibility."""
import json
import uuid

import pytest

from codex_watchdog import control_state as cs
from codex_watchdog.git_wake_queue import pending_git_wake
from codex_watchdog.models import Instruction
from codex_watchdog.storage import InstructionStore
from test_git_wake_queue import make_db, insert, payload, item, THREAD, OTHER

GIT_ID = 'git:0123456789abcdef:abcdef0'


@pytest.mark.parametrize('suffix', ['', ' sha256='+'f'*64, ' sha256=legacy-stale'])
def test_pending_git_uses_same_session_and_git_scope_not_body_hash(tmp_path, suffix):
    db = make_db(tmp_path)
    insert(db, (item(1), OTHER, payload('[CODEX_WATCHDOG_WAKE id='+GIT_ID+suffix+']\nforeign')),
        (item(2), THREAD, payload('[CODEX_WATCHDOG_WAKE id='+GIT_ID+suffix+']\nchanged native text')))
    assert pending_git_wake(db, THREAD, 'git:0123456789abcdef:1234567') == item(2)
    assert pending_git_wake(db, THREAD, 'git:ffffffffffffffff:1234567') is None


def test_existing_instruction_hash_is_inert_and_same_id_does_not_requeue(tmp_path):
    old = Instruction.create('git:one', 'remote_git', 'old text', target_session_id=THREAD).to_dict()
    old['prompt_sha256'] = 'obsolete-content-pin'
    assert Instruction.from_dict(old).prompt == 'old text'
    assert 'prompt_sha256' not in Instruction.create('git:new', 'remote_git', 'new').to_dict()
    store = InstructionStore(tmp_path)
    first = store.submit('git:one', 'remote_git', 'old text', target_session_id=THREAD)
    first.path.write_text(json.dumps(old), encoding='utf-8')
    again = store.submit('git:one', 'remote_git', 'changed text', target_session_id=THREAD)
    assert again.status == 'queued' and again.instruction.prompt == 'old text'
    assert len(list(store.list_state('inbox'))) == 1


def test_claim_id_remains_terminal_across_digest_changes_and_namespace_reload(tmp_path):
    instruction = 'git:already-attempted'
    with cs.control_wake_attempt_lock(tmp_path, instruction):
        first = cs.control_wake_attempt_claim(tmp_path, instruction, THREAD)
    assert first['duplicate'] is False and 'prompt_sha256' not in first
    path = cs.control_wake_attempt_path(tmp_path, instruction)
    legacy = json.loads(path.read_text())
    legacy['prompt_sha256'] = 'stale-and-not-a-valid-digest'
    path.write_text(json.dumps(legacy), encoding='utf-8')
    namespace = {}
    exec(compile(cs.CONTROL_SOURCE, '<embedded-upgrade>', 'exec'), namespace)
    with namespace['control_wake_attempt_lock'](tmp_path, instruction):
        assert namespace['control_wake_attempt_claim'](tmp_path, instruction, THREAD, 'changed')['duplicate']
    with cs.control_wake_attempt_lock(tmp_path, instruction):
        with pytest.raises(cs.ControlError, match='collision'):
            cs.control_wake_attempt_claim(tmp_path, instruction, str(uuid.uuid4()))
