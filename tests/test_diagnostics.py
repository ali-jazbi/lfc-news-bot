from unittest.mock import Mock
from threading import Event

import diagnostics
import health
import translate


def test_probe_reports_validation_without_mutating_provider_gate(monkeypatch):
    router = Mock()
    monkeypatch.setattr(translate, '_get_router', lambda: (router,['test']))
    monkeypatch.setattr(translate,'_msg_text',lambda response: '{"title":"خبر","body":"بازیکنان لیورپول امروز تمرین می‌کنند."}')
    monkeypatch.setattr(diagnostics.translation_quality, 'check', lambda *a: [])
    report = diagnostics.diagnose()
    assert 'test' in report and 'معتبر' in report and 'قبول' in report and 'میلی‌ثانیه' in report
    assert router.completion.call_args.kwargs['disable_fallbacks']
    assert not health._state['providers'] and diagnostics.streak()==0
    router.completion.side_effect = ValueError('test-secret-token')
    assert 'test-secret-token' not in diagnostics.diagnose()


def test_probe_times_out_without_spawning_another(monkeypatch):
    gate = Event()
    router = Mock()
    router.completion.side_effect = lambda **kw: gate.wait(2)
    monkeypatch.setattr(translate, '_get_router', lambda: (router,['slow']))
    try:
        assert 'مهلت' in diagnostics.diagnose(timeout=.05)
        assert 'اجراست' in diagnostics.diagnose(timeout=.05)
    finally:
        gate.set()
        assert diagnostics._probe_lock.acquire(timeout=3)
        diagnostics._probe_lock.release()


def test_alert_once_then_recover(patched_main, monkeypatch):
    notify = Mock()
    health.set_notifier(notify)
    for _ in range(4):
        diagnostics.record({},None)
    diagnostics.record({'translation_failure_kind':'provider_unavailable'},None)
    diagnostics.record({'translation_failure_kind':'provider_unavailable',
                        'translation_attempts':[{'outcome':'error'}]},None)
    diagnostics.record({'_translation_chunks':{'parts':{'0':{}}}},None)
    diagnostics.record({'translation_attempts':[{'outcome':'waiting'}]},None)
    assert not notify.called
    for i in range(3):
        diagnostics.record({'translation_attempts':[{'outcome':'error','error':'secret'}]},None)
    notify.assert_called_once()
    assert 'secret' not in notify.call_args.args[0]
    diagnostics.record({}, {'body':'موفق'})
    assert diagnostics.streak()==0
    for i in range(5):
        diagnostics.record({},None)
    assert notify.call_count==2


def test_google_alone_uses_bounded_probe_without_health_changes(monkeypatch):
    monkeypatch.setattr(translate, '_get_router', lambda: (None, []))
    monkeypatch.setattr(translate, '_deployments', lambda: ([], [], True))
    probe = Mock(return_value={'title':'تمرین', 'body':'بازیکنان لیورپول امروز تمرین می‌کنند.'})
    monkeypatch.setattr(translate, '_machine_response', probe)
    report = diagnostics.diagnose()
    assert 'گوگل' in report and 'معتبر' in report and 'قبول' in report
    assert not health._state['providers'] and not health._state['counters'] and diagnostics.streak() == 0
    probe.assert_called_once()
