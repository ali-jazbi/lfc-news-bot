"""A bounded live translation check, independent of news retries and health counters."""

import re
import threading
import time

import db
import health
import translate
import translation_quality


_probe_lock = threading.Lock()
_ALERT = 'translation_streak'


def streak():
    with db._lock:
        row = db._c().execute("SELECT value FROM pipeline_meta WHERE key=?", (_ALERT,)).fetchone()
        return int(row[0]) if row else 0


def record(item, result):
    if not result:
        if (item.get('_translation_chunks') or {}).get('parts'):
            return
        attempts = item.get('translation_attempts') or []
        if attempts and all(a.get('outcome') == 'waiting' for a in attempts):
            return
        if item.get('translation_failure_kind') == 'provider_unavailable':
            return
    with db._lock, db._c() as c:
        count = 0 if result else streak() + 1
        c.execute("INSERT OR REPLACE INTO pipeline_meta VALUES (?,?)", (_ALERT, count))
    if result:
        health.clear_alert(_ALERT)
    elif count == 5:
        health.alert('ترجمهٔ پنج خبر پیاپی شکست خورد. مسیر ترجمه را با /diagnose بررسی کن.', key=_ALERT)


def _probe(timeout, report):
    try:
        router, models = translate._get_router()
        item = {'title': 'Liverpool training', 'body': 'Liverpool players are training today.'}
        if router and models:
            model = next((name for name in models if health.is_available(name)), models[0])
            label = translate._attempt_error(model)
            report['provider'] = label if re.fullmatch(r'[\w .()#-]{1,36}', label) else 'مدل پیکربندی‌شده'
            options = dict(model=model, messages=translate._build_messages(item), temperature=0,
                           max_tokens=300, timeout=timeout, num_retries=0, disable_fallbacks=True)
            if translate.JSON_MODE:
                options['response_format'] = {'type': 'json_object'}
            response = router.completion(**options)
            data = translate._extract_json(translate._msg_text(response))
        elif translate._deployments()[2]:
            report['provider'] = 'مترجم گوگل'
            data = translate._machine_response(item)
        else:
            report['response'] = 'مدل فعالی پیدا نشد'
            return
        report['response'] = 'دریافت شد'
        if not translate._valid_result(data):
            report['persian'] = 'نامعتبر'
            return
        report['persian'] = 'معتبر'
        issues = translation_quality.check(item, data, translate.person_names.glossary())
        report['qc'] = f'{len(issues)} ایراد' if issues else 'قبول'
    except Exception:
        report['response'] = 'خطا در آزمون'
    finally:
        _probe_lock.release()


def diagnose(timeout=12):
    if not _probe_lock.acquire(blocking=False):
        return 'آزمون ترجمه در حال اجراست.'
    started = time.monotonic()
    report = dict(provider='نامشخص', response='مهلت تمام شد', persian='بررسی نشد', qc='بررسی نشد')
    worker = threading.Thread(target=_probe, args=(timeout, report), daemon=True)
    worker.start()
    worker.join(timeout)
    elapsed = round((time.monotonic() - started) * 1000)
    return (f"سرویس {report['provider']}\nپاسخ {report['response']}\nفارسی {report['persian']}\n"
            f"کنترل کیفیت {report['qc']}\nزمان {elapsed} میلی‌ثانیه\nشکست پیاپی {streak()}")
