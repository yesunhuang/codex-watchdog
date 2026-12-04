"""Local commands for explicit trusted-workspace automatic CLI management."""
from .agy_headless import HeadlessBackend
from .agy_queue import encoded
from .antigravity_hook import read_json


def run(args):
    from .agy_workspace_authority import enable,disable,consent
    from .agy_automanage import WorkspaceObserver,database
    try:
        if args.command=='agy-workspace-enable':
            result=enable(args.runtime,HeadlessBackend(args.qualification_runtime),
                read_json(args.workspace_grant,16384),args.channel,args.authorization_reference)
        elif args.command=='agy-workspace-disable':result=disable(args.runtime)
        elif args.command=='agy-workspace-status':
            value=consent(args.runtime,enabled=False)
            enabled=read_json(args.runtime/'enabled.json',4096)
            with database(args.runtime) as db:
                counts=dict(db.execute('SELECT state,count(*) FROM sessions GROUP BY state').fetchall())
            result=dict(status='workspace_auto_status',workspace=value['root'],enabled=enabled['enabled'],
                counts=counts,qualification_session=value['qualification']['qualified_conversation_id'])
        else:
            WorkspaceObserver(args.runtime).run(once=args.once,poll_seconds=args.poll_seconds)
            result=dict(status='workspace_observer_stopped')
        print(encoded(result));return 0
    except KeyboardInterrupt:return 0
    except Exception as error:
        from .agy_catalog import reason
        print(encoded(dict(status='refused',reason=reason(error),error_type=type(error).__name__,automatic_retry=False)))
        return 1
