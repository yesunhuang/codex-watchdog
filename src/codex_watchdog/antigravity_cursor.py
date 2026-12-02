"""Bounded forward-only original-extension spans, with no native ID invention."""
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import stat
import time

from .antigravity_transcript import correlate_span, row, NativeSpanRefused
from .antigravity_windows import CallbackRefused, require

MAX_BYTES = 65536


def sha(data):
    return hashlib.sha256(data).hexdigest()


def last_complete_record(read_range, size, limit=MAX_BYTES):
    """One fixed tail read, independent of historical file length."""
    require(type(size) is int and size > 0 and type(limit) is int and 1 <= limit <= MAX_BYTES,
            'tail_budget')
    start = max(0, size - limit)
    data = read_range(start, size - start)
    require(type(data) is bytes and len(data) == size - start, 'short_tail_read')
    require(data.endswith(b'\n'), 'partial_tail_record')
    previous = data.rfind(b'\n', 0, len(data) - 1)
    require(previous >= 0 or start == 0, 'oversized_tail_record')
    line = data[previous + 1:-1]
    require(bool(line.strip()) and b'\r' not in line, 'blank_or_crlf_record')
    return start + previous + 1, line


def file_identity(value):
    return [value.st_dev, value.st_ino]


class TranscriptFile:
    """Stable, non-reparse exact file; callers additionally enforce private ACLs."""
    def __init__(self, path, *, max_read=MAX_BYTES):
        self.path = Path(path)
        require(type(max_read) is int and 0 < max_read <= 300000, 'file_read_budget')
        self.max_read = max_read

    def __enter__(self):
        before = self.path.lstat()
        require(self.path.resolve() == self.path.absolute() and
            not self.path.is_symlink() and stat.S_ISREG(before.st_mode) and
            before.st_nlink == 1 and not getattr(before, 'st_file_attributes', 0) & 1024,
            'unsafe_transcript_file')
        self.stream = self.path.open('rb')
        self.before = os.fstat(self.stream.fileno())
        if file_identity(self.before) != file_identity(before):
            self.stream.close()
            raise CallbackRefused('transcript_replaced_on_open')
        return self

    @property
    def size(self):
        return self.before.st_size

    @property
    def identity(self):
        return file_identity(self.before)

    def read(self, offset, count):
        require(type(offset) is int and offset >= 0 and type(count) is int and
                0 <= count <= self.max_read and offset + count <= self.size, 'span_read_budget')
        self.stream.seek(offset)
        data = self.stream.read(count)
        require(len(data) == count, 'short_span_read')
        return data

    def stable(self):
        current, opened = self.path.lstat(), os.fstat(self.stream.fileno())
        identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        require(not self.path.is_symlink() and self.path.resolve() == self.path.absolute() and
            identity(current) == identity(opened) == identity(self.before), 'transcript_changed_during_read')

    def __exit__(self, *args):
        self.stream.close()


def source_time(value):
    try:
        require(isinstance(value, str) and len(value) <= 64, 'native_time_invalid')
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        require(parsed.tzinfo is not None, 'native_time_without_zone')
        result = parsed.astimezone(timezone.utc).timestamp()
        require(result >= 0, 'native_time_invalid')
        return result
    except (TypeError, ValueError, OverflowError):
        raise CallbackRefused('native_time_invalid') from None


def begin_span(file, payload, previous):
    require(type(payload.get('invocationNum')) is int and payload['invocationNum'] == 0 and
        type(payload.get('initialNumSteps')) is int and payload['initialNumSteps'] > 0,
        'unsupported_invocation')
    offset, raw = last_complete_record(file.read, file.size)
    user = row(raw)
    index = payload['initialNumSteps'] - 1
    require(type(user.get('step_index')) is int and user['step_index'] == index and
        user.get('source') == 'USER_EXPLICIT' and user.get('type') == 'USER_INPUT' and
        user.get('status') == 'DONE', 'latest_user_step_unproven')
    prompt = payload['lastUserInput']
    prefix = '<USER_REQUEST>\n' + prompt + '\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n'
    require(isinstance(user.get('content'), str) and user['content'].startswith(prefix),
            'hook_user_step_mismatch')
    born = source_time(user.get('created_at'))
    # A repeated callback after a completed span cannot re-arm its old user row.
    if previous.get('file_identity') == file.identity:
        require(offset >= previous.get('offset', 0), 'native_cursor_regressed')
        if index <= previous.get('last_user_index', -1):
            return None
    file.stable()
    return dict(file_identity=file.identity, offset=offset, last_user_index=index,
        user_content_sha256=sha(user['content'].encode('utf8')),
        prompt_sha256=sha(prompt.encode('utf8')), source_born=born, pending=True)


def finish_span(file, payload, pending, *, now=None):
    now = time.time() if now is None else now
    require(pending.get('pending') is True, 'missing_live_preinvocation')
    require(file.identity == pending.get('file_identity'), 'native_file_generation_changed')
    require(sha(payload['lastUserInput'].encode('utf8')) == pending.get('prompt_sha256'),
            'stop_user_input_changed')
    offset = pending['offset']
    data = file.read(offset, file.size - offset)
    span = correlate_span(data, payload, conversation_id=payload['conversationId'],
        model=payload['modelName'], first_step_index=pending['last_user_index'],
        user_content_sha256=pending['user_content_sha256'])
    file.stable()
    require(0 <= now - pending['source_born'] <= 72 * 3600, 'native_source_expired_or_future')
    # This is a WatchDog logical span fingerprint, never a Google turn/event ID.
    effect = sha((payload['conversationId'] + '\n' + span['span_sha256']).encode())
    completion = dict(schema_version=1, agent_kind='google_antigravity_vscode',
        correlation_kind='authenticated_callback_transcript_span',
        conversation_id=payload['conversationId'], effect_fingerprint=effect,
        source_born=pending['source_born'], observed_at=now,
        response=span['response'], response_sha256=span['response_sha256'],
        response_bytes=span['response_bytes'], span_sha256=span['span_sha256'],
        native_turn_id=None, native_event_id=None, executable_reply_ticket=False,
        native_control=False, native_writer_exclusive=False)
    return dict(pending, offset=file.size, pending=False), completion
