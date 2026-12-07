from dataclasses import replace
from types import SimpleNamespace

import pytest

from codex_watchdog.agy_headless import redacted_output
from codex_watchdog.notifications import NotificationEvent
from codex_watchdog.session_routes import SessionRoutes
from test_agy_headless import backend, synthetic_native_platform_boundary
from test_agy_presentation import bind, notifier


def test_unverified_output_stays_terminal_but_delivers_actual_text_once(backend):
    calls=[];events=[]
    def run(*a,**k):
        calls.append(1)
        return dict(outcome='uncertain',reason='native_error_or_diagnostic',returncode=0,stderr_bytes=12,
                    delivery_text='Actual partial scientific result: epsilon=0.0123.',delivery_kind='assistant_text',
                    verification_warnings=['stderr_present','missing_final_response'])
    backend.native.run=run
    sink=SimpleNamespace(notify=lambda e:events.append(e) or SimpleNamespace(to_dict=lambda:dict(status='sent')))
    with backend.own_worker():
        backend.queue.enqueue('new-partial','one useful task','bootstrap')
        res=backend.work_once(sink)
        assert res['outcome']=='uncertain' and res['notification']['status']=='sent'
        assert backend.work_once(sink)==dict(status='idle')
    assert len(calls)==len(events)==1
    assert 'UNVERIFIED / PARTIAL' in events[0].subject
    assert 'Actual partial scientific result: epsilon=0.0123.' in events[0].message
    assert 'delivery_text' not in res


def test_no_text_gets_truthful_warning_and_sender_failure_is_separate(backend):
    backend.native.run=lambda *a,**k:dict(outcome='uncertain',reason='native_timeout')
    events=[]
    def fail(e):events.append(e);raise RuntimeError('private provider diagnostic')
    with backend.own_worker():
        backend.queue.enqueue('empty','one useful task','bootstrap')
        res=backend.work_once(SimpleNamespace(notify=fail))
        assert backend.work_once(SimpleNamespace())==dict(status='idle')
    assert res['outcome']=='uncertain' and res['notification']['status']=='delivery_failed'
    assert 'No readable native output retained.' in events[0].message
    assert 'private provider diagnostic' not in str(res['notification'])


def test_missing_exact_route_never_uses_default_channel(backend,monkeypatch):
    receiver,_=bind(backend)
    event=NotificationEvent(backend.target.workspace_id,'agy_headless_result','a'*64,'Warning','partial',relay_target=backend.target)
    monkeypatch.setattr(SessionRoutes,'destination',lambda *a:None)
    with pytest.raises(ValueError,match='authorized_destination_required'):
        notifier(backend,receiver.thread_store)._slack_message(event)


def test_route_validation_error_never_falls_back(backend,monkeypatch):
    receiver,_=bind(backend)
    event=NotificationEvent(backend.target.workspace_id,'agy_headless_result','a'*64,'Warning','partial',relay_target=backend.target)
    def refuse(*a):raise ValueError('session_route_target_mismatch')
    monkeypatch.setattr(SessionRoutes,'destination',refuse)
    with pytest.raises(ValueError,match='target_mismatch'):
        notifier(backend,receiver.thread_store)._slack_message(event)


def test_common_sanitizer_masks_credentials_labels_truncation_and_retains_science(backend):
    text=('epsilon=0.0123; API_KEY="dummy-api-key"; password="dummy multi word"; '
          'https://user:dummy-password@example.test/path; Bearer dummy-token; '
          'SERVICE_API_KEY=dummy-service; AWS_SECRET_ACCESS_KEY=dummy-aws; '
          'postgresql://alice:dummy-database@host/db; https://dummy-userinfo-token@host/path; '
          'github_pat_dummy_long_token_12345678901234567890; xapp-1-dummy-app-token; '+ 'x'*9000)
    clean=redacted_output(text,backend.binding)
    assert 'epsilon=0.0123' in clean
    assert all(s not in clean for s in ('dummy-api-key','dummy multi word','dummy-password','dummy-token','dummy-service','dummy-aws','dummy-database','dummy-userinfo-token','dummy_long_token','dummy-app-token'))
    assert len(clean)<=8192 and clean.endswith('[Excerpt truncated to the bounded Slack message limit.]')


def test_missing_slack_route_never_uses_email_or_desktop_fallback(backend,monkeypatch):
    from codex_watchdog.notifications import _DeliveryResult
    out=notifier(backend)
    event=NotificationEvent(backend.target.workspace_id,'agy_headless_result','a'*64,'Warning','partial',relay_target=backend.target)
    failure=_DeliveryResult('delivery_failed','local_audit',(),None,{'slack':'failed'})
    monkeypatch.setattr(out,'_deliver_both',lambda e:failure)
    monkeypatch.setattr(out,'_attempt_fallback',lambda *a:pytest.fail('managed output cannot use unrelated recipients'))
    assert out._deliver(event)==failure
