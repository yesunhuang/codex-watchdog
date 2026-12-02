"""Bounded interpretation of the native format observed in the D572 PoC.

This pure parser does not discover/read files, authenticate hooks, select owners,
send notifications or create reply tickets. The caller must supply a current,
independently trusted owner/file/span binding. A step index or content digest is
never presented as a vendor turn/event UUID. Unsupported spans are deferred.
"""
import hashlib
import json
import math
import uuid

MAX_SPAN_BYTES = 65536
_FIELDS = frozenset(('step_index', 'source', 'type', 'status', 'created_at', 'content',
                     'model', 'input_tokens', 'cache_read_tokens', 'output_tokens'))


class NativeSpanRefused(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise NativeSpanRefused(reason)


def digest(value):
    return hashlib.sha256(value).hexdigest()


def row(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, 'duplicate_key')
            result[key] = value
        return result
    def constant(value):
        raise NativeSpanRefused('nonfinite_number')
    def number(value):
        parsed = float(value)
        require(math.isfinite(parsed), 'nonfinite_number')
        return parsed
    try:
        value = json.loads(raw.decode('utf8'), object_pairs_hook=pairs,
                           parse_constant=constant, parse_float=number)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise NativeSpanRefused('invalid_record') from exc
    require(type(value) is dict and set(value) <= _FIELDS, 'unsupported_record_fields')
    return value


def correlate_span(data, stop, *, conversation_id, model, first_step_index,
                   user_content_sha256):
    """Interpret one explicit user/response span, not lifetime conversation history.

    Current support is a normal, first-pass, no-tool Stop and one completed model
    response. Return text only to the authorized caller; persistence should retain
    digests/counts. This result cannot supply the observer's missing native fence.
    """
    try:
        require(isinstance(conversation_id, str) and str(uuid.UUID(conversation_id)) == conversation_id,
                'conversation_uuid')
    except (ValueError, AttributeError) as exc:
        raise NativeSpanRefused('conversation_uuid') from exc
    require(isinstance(model, str) and 0 < len(model) <= 128, 'explicit_model')
    require(type(first_step_index) is int and first_step_index >= 0, 'explicit_span_start')
    require(isinstance(user_content_sha256, str) and len(user_content_sha256) == 64 and
        all(c in '0123456789abcdef' for c in user_content_sha256), 'explicit_user_digest')
    require(type(stop) is dict and stop.get('hookEventName') == 'Stop' and
        stop.get('conversationId') == conversation_id and stop.get('modelName') == model,
        'foreign_stop')
    require(stop.get('terminationReason') == 'NO_TOOL_CALL' and stop.get('fullyIdle') is True and
        stop.get('continuationActive') is False and stop.get('error', '') == '' and
        type(stop.get('executionNum')) is int and stop['executionNum'] == 0, 'nonterminal_or_unsupported_stop')
    require(type(data) is bytes and 0 < len(data) <= MAX_SPAN_BYTES, 'span_byte_budget')
    require(data.endswith(b'\n'), 'partial_final_record')
    lines = data.splitlines()
    require(len(lines) == 2 and all(line.strip() for line in lines), 'explicit_two_record_span')
    user, response = [row(line) for line in lines]
    require(type(user.get('step_index')) is int and user['step_index'] == first_step_index and
        type(response.get('step_index')) is int and response['step_index'] == first_step_index + 1,
        'noncontiguous_span')
    require(user.get('source') == 'USER_EXPLICIT' and user.get('type') == 'USER_INPUT' and
        user.get('status') == 'DONE', 'unsupported_user_step')
    require(response.get('source') == 'MODEL' and response.get('type') == 'PLANNER_RESPONSE' and
        response.get('status') == 'DONE' and response.get('model') == model, 'unsupported_response_step')
    require(all(isinstance(item.get('created_at'), str) and
        0 < len(item['created_at']) <= 64 for item in (user, response)), 'missing_native_step_time')
    require(isinstance(user.get('content'), str) and isinstance(response.get('content'), str), 'content_shape')
    try:
        user_bytes = user['content'].encode('utf8')
        response_bytes = response['content'].encode('utf8')
    except UnicodeError as exc:
        raise NativeSpanRefused('content_unicode') from exc
    require(digest(user_bytes) == user_content_sha256, 'different_user_step')
    require(bool(response['content'].strip()), 'empty_response')
    usage = {}
    for key in ('input_tokens', 'cache_read_tokens', 'output_tokens'):
        if key in response:
            require(type(response[key]) is int and 0 <= response[key] < 2 ** 63, 'usage_count')
            usage[key] = response[key]
    return dict(schema_version=1, correlation_kind='bounded_native_transcript_span',
        conversation_id=conversation_id, model=model,
        user_step_index=first_step_index, response_step_index=first_step_index + 1,
        span_sha256=digest(data), user_content_sha256=user_content_sha256,
        response=response['content'], response_sha256=digest(response_bytes),
        response_bytes=len(response_bytes), usage=usage,
        native_turn_id=None, native_event_id=None, owner_authenticated=False,
        executable_reply_ticket=False)
