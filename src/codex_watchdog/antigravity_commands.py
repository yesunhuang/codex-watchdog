"""Explicit opt-in CLI integration; separate from Codex hooks and owner stores."""
import json
from pathlib import Path
import sys
import time

from .antigravity_hook import (capabilities, install, load_binding, observe, notify_once,
    cursor_path, read_json, MAX_STATE_BYTES)
from .antigravity_windows import WindowsCallbackReader, require


def _error(error):
    from .antigravity_windows import CallbackRefused
    from .antigravity_transcript import NativeSpanRefused
    return dict(status='refused', reason=str(error) if isinstance(error, (CallbackRefused, NativeSpanRefused))
        else type(error).__name__, reply_enabled=False)


def run(args):
    if args.command == 'antigravity-hook':
        # Bounded failure is invisible to native execution; no continuation emitted.
        try:
            data = sys.stdin.buffer.read(65537)
            require(len(data) <= 65536, 'hook_byte_budget')
            binding = load_binding(args.binding)
            require(Path(binding['runtime']) == args.runtime, 'hook_runtime_mismatch')
            observe(args.binding, data)
        except Exception as error:
            print(json.dumps(_error(error), sort_keys=True), file=sys.stderr)
        print('{}')
        return 0
    try:
        if args.command == 'antigravity-observe-bind':
            result = install(args.runtime, args.workspace, args.conversation, hwnd=args.window,
                renderer_pid=args.renderer_pid, host_pid=args.extension_host_pid, backend_pid=args.backend_pid)
        elif args.command == 'antigravity-observer-status':
            result = dict(status='capabilities', capabilities=capabilities())
            if args.binding:
                binding = load_binding(args.binding)
                WindowsCallbackReader().current(binding['native'])
                state = read_json(cursor_path(binding), MAX_STATE_BYTES) if cursor_path(binding).exists() else {}
                result.update(status='bound', generation=binding['generation'],
                    completion_count=len(state.get('completions', [])),
                    pending=state.get('cursor', {}).get('pending') is True)
        else:
            binding = load_binding(args.binding)
            require(Path(binding['runtime']) == args.runtime, 'notification_runtime_mismatch')
            if args.command == 'antigravity-observer-run':
                require(0.25 <= args.poll_seconds <= 60, 'observer_poll_interval')
            # Reuse saved current-user settings; no new pairing or provider grant.
            from .messaging_setup import prepare_launch
            import os
            environment = prepare_launch(args.runtime, allow_auto=False,
                output=lambda text: print(text, file=sys.stderr))
            os.environ.update(environment)
            while True:
                try:
                    result = notify_once(args.binding)
                except Exception as error:
                    result = _error(error)
                if args.command != 'antigravity-observer-run':
                    break
                print(json.dumps(result, sort_keys=True), flush=True)
                time.sleep(args.poll_seconds)
        print(json.dumps(result, sort_keys=True))
        return 1 if result['status'] == 'refused' else 0
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        print(json.dumps(_error(error), sort_keys=True))
        return 1
