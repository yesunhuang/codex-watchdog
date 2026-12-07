"""Local commands for explicit trusted-workspace automatic CLI management."""
from .agy_headless import HeadlessBackend
from .agy_queue import encoded
from .antigravity_hook import read_json


def run(args):
    from .agy_workspace_authority import enable,enable_text_only,disable,consent
    from .agy_automanage import WorkspaceObserver,database,launch_managed_session
    try:
        if args.command=='agy-workspace-enable':
            result=enable(args.runtime,HeadlessBackend(args.qualification_runtime),
                read_json(args.workspace_grant,16384),args.channel,args.authorization_reference)
        elif args.command=='agy-workspace-enable-text':
            result=enable_text_only(args.runtime,args.workspace,channel=args.channel,
                executable=args.executable,expected_sha256=args.sha256,
                configuration_sha256=args.configuration_sha256,
                authorization_reference=args.authorization_reference,
                vendor_database=args.vendor_db,
                migrate_from_external_runtime=args.migrate_from_external_runtime)
        elif args.command=='agy-workspace-launch':
            prompt=args.message if args.message is not None else args.prompt_file.read_text(encoding='utf-8')
            result=launch_managed_session(args.runtime,request_id=args.request_id,prompt=prompt,
                model=args.model,effort=args.effort,conversation=args.conversation,
                timeout=args.timeout,vendor_database=args.vendor_db)
        elif args.command=='agy-workspace-bind-existing':
            from .agy_existing_binding import bind_existing_native
            result=bind_existing_native(args.runtime,args.workspace,conversation=args.conversation,
                model=args.model,effort=args.effort,executable=args.executable,
                qualification_file=args.qualification_file,qualification_sha256=args.qualification_sha256,
                application_file=args.application_file,application_sha256=args.application_sha256,
                channel=args.channel,authorization_reference=args.authorization_reference,request_id=args.request_id,
                cli_version=args.cli_version,vendor_database=args.vendor_db,registry=args.registry)
        elif args.command=='agy-workspace-qualify-existing':
            from .agy_existing_native import (
                activate_existing_native_control,
                qualify_existing_session,
                rollback_existing_qualification,
            )
            if args.rollback_transaction:
                result=rollback_existing_qualification(args.runtime,args.rollback_transaction,registry=args.registry)
            elif args.activate_control:
                result=activate_existing_native_control(args.runtime)
            else:
                if not (args.conversation and args.qualification_file and args.qualification_sha256
                        and args.application_file and args.application_sha256):
                    raise ValueError('headless_existing_native_arguments_required')
                result=qualify_existing_session(args.runtime,conversation=args.conversation,
                    qualification_file=args.qualification_file,qualification_sha256=args.qualification_sha256,
                    application_file=args.application_file,application_sha256=args.application_sha256,
                    executable=args.executable,vendor_database=args.vendor_db,registry=args.registry)
        elif args.command=='agy-workspace-disable':result=disable(args.runtime)
        elif args.command=='agy-workspace-status':
            value=consent(args.runtime,enabled=False)
            enabled=read_json(args.runtime/'enabled.json',4096)
            with database(args.runtime) as db:
                counts=dict(db.execute('SELECT state,count(*) FROM sessions GROUP BY state').fetchall())
            qualification=value.get('qualification')
            result=dict(status='workspace_auto_status',workspace=value['root'],enabled=enabled['enabled'],
                mode=value.get('mode','coding'),schema_version=value.get('schema_version'),counts=counts,
                qualification_session=qualification['qualified_conversation_id'] if isinstance(qualification,dict) else value.get('qualified_conversation_id'))
        else:
            WorkspaceObserver(args.runtime,diagnostic_capture=getattr(args,'diagnostic_capture',False)).run(once=args.once,poll_seconds=args.poll_seconds)
            result=dict(status='workspace_observer_stopped')
        print(encoded(result));return 0
    except KeyboardInterrupt:return 0
    except Exception as error:
        from .agy_catalog import reason
        print(encoded(dict(status='refused',reason=reason(error),error_type=type(error).__name__,automatic_retry=False)))
        return 1
