"""Explicit initial Slack route using current OS ownership and saved provider auth."""
from .agent_dispatch import AgentUnavailable
from .storage import FileLock


def provider_context(runtime,channel,*,api=None,require_private=False):
    from .messaging_setup import prepare_launch
    from .notifications import NotificationConfig,_default_slack_api_post
    from .slack_mapping import valid_slack_channel_id
    from .slack_poll import SlackPollingThreadStore
    from .session_routes import SessionRoutes
    if not valid_slack_channel_id(channel):raise AgentUnavailable('headless_slack_channel_invalid')
    config=NotificationConfig.from_environment(prepare_launch(runtime,allow_auto=False,output=lambda text:None))
    if (not config.slack_relay_configured or config.slack_reply_mode!='poll'
            or 'slack' not in config.interactive_providers):
        raise AgentUnavailable('headless_requires_existing_slack_poll_configuration')
    from .slack_route_commands import slack_conversations_get
    def existing_api(token,method,payload,timeout):
        return (slack_conversations_get(token,method,payload) if method=='conversations.info'
                else _default_slack_api_post(token,method,payload,timeout))
    client=api or existing_api
    auth=client(config.slack_bot_token,'auth.test',{},config.timeout_seconds)
    info=client(config.slack_bot_token,'conversations.info',dict(channel=channel),config.timeout_seconds)
    destination=info.get('channel',{})
    if (auth.get('ok') is not True or info.get('ok') is not True
            or not isinstance(auth.get('team_id'),str) or not auth.get('user_id')
            or destination.get('id')!=channel or destination.get('is_archived') is not False
            or destination.get('is_member') is not True):
        raise AgentUnavailable('headless_slack_existing_membership_unverified')
    if require_private and destination.get('is_private') is not True:
        raise AgentUnavailable('headless_slack_private_destination_required')
    return dict(team_id=auth['team_id'],bot_user_id=auth['user_id'],scope=config.slack_channel_id,
        channel=channel,human_ids=list(config.slack_allowed_user_ids))


def bind(backend,channel,instruction_reference,request_id,*,api=None,expected_provider=None,require_private=False):
    from .agy_workspace import require_native_acceptance
    from .slack_poll import SlackPollingThreadStore
    from .session_routes import SessionRoutes
    backend._check_paths();backend.native.preflight()
    if backend.binding.get('tool_tier') is not None:require_native_acceptance(backend)
    context=provider_context(backend.runtime,channel,api=api,require_private=require_private)
    if expected_provider is not None and context!=expected_provider:
        raise AgentUnavailable('headless_slack_workspace_authorized_provider_changed')
    with FileLock(backend.directory/'worker.lock'),FileLock(backend.directory/'admission.lock'):
        backend._check_paths()
        # Initial routing cannot replace any live/stopped worker's operational
        # route. Later changes use the existing authorized human bind command.
        if (backend.directory/'owner.json').exists():
            raise AgentUnavailable('headless_slack_initial_route_requires_never_started_owner')
        return SessionRoutes(SlackPollingThreadStore(backend.runtime),scope=context['scope']).bind_local_owner(
            backend.target,channel,request_id=request_id,instruction_reference=instruction_reference,
            team_id=context['team_id'],bot_user_id=context['bot_user_id'])
