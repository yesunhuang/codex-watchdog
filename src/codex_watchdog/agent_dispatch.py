"""Explicit adapter boundary. Legacy Codex dispatch is never a fallback."""


class AgentUnavailable(ValueError):
    """No admission occurred; leave the provider parent unread."""


class AgentDispatcher:
    def __init__(self, codex, headless):
        self.codex = codex
        self.headless = headless
        self.codex_home = getattr(codex, "codex_home", None)

    def admission_guard(self, target):
        if target.agent_kind != "agy-headless":
            raise AgentUnavailable("unsupported_agent_kind")
        return self.headless.admission_guard(target)

    def accepts_target(self, target):
        if target.agent_kind == 'codex':
            return self.codex is not None
        return target.agent_kind == 'agy-headless' and target == self.headless.target

    def dispatch_target(self, target, instruction_id, prompt, source):
        if target.agent_kind != "agy-headless":
            raise AgentUnavailable("unsupported_agent_kind")
        return self.headless.dispatch_target(target, instruction_id, prompt, source)

    def dispatch(self, *args, **kwargs):
        if self.codex is None:
            raise AgentUnavailable("codex_not_configured_in_headless_runtime")
        return self.codex.dispatch(*args, **kwargs)
