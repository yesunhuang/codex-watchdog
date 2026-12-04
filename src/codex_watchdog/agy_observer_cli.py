"""Passive CLI observation commands. Never invokes the native agent."""
import time

from .agy_queue import encoded


def run(args):
    from .agy_observation import enable, disable, load_consent, PassiveObserver
    try:
        if args.command == 'agy-observe-enable':
            result = enable(args.runtime, args.workspace, args.authorization_reference)
        elif args.command == 'agy-observe-disable':
            result = disable(args.runtime)
        elif args.command == 'agy-observe-status':
            result = dict(status='passive_consent', consent=load_consent(args.runtime),
                          selection_policy='latest-only-soft-default',
                          gui_scope='out-of-scope-cli-first', execution_authorized=False)
        elif args.command == 'agy-observe-include':
            result = PassiveObserver(args.runtime).include(args.conversation)
        else:
            if not .5 <= args.poll_seconds <= 60:
                raise ValueError('observer_poll_interval')
            observer = PassiveObserver(args.runtime)
            notices = None
            if args.notify:
                from dataclasses import replace
                from .agy_passive_notifications import ActivityNotices
                from .notifications import EnvironmentNotifier, NotificationConfig
                config=NotificationConfig.from_environment()
                # Per-attempt observer timeout only; saved settings stay intact.
                notifier=EnvironmentNotifier(args.runtime,replace(config,timeout_seconds=min(config.timeout_seconds,5)))
                notices=ActivityNotices(args.runtime,notifier)
            while True:
                result=observer.tick()
                if notices is not None:
                    try:
                        result['notifications']=notices.tick(result['outcomes'])
                    except Exception as error:
                        from .agy_catalog import reason
                        result['notifications']=dict(status='refused',reason=reason(error),reply_enabled=False)
                print(encoded(result), flush=True)
                if args.once:
                    return 0
                time.sleep(args.poll_seconds)
        print(encoded(result))
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        from .agy_catalog import reason
        print(encoded(dict(status='refused', reason=reason(error), automatic_retry=False)))
        return 1
