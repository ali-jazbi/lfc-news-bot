"""Opt-in match state. Only explicit, sourced admin input can change a score."""

import json
import re
import secrets
import time

import db
import digest_topics
import editorial_reports
import formatter
import sports_cards as cards


LABELS = {'goal': 'گل', 'change': 'تعویض', 'event': 'اتفاق مهم', 'half': 'پایان نیمهٔ اول',
          'final': 'نتیجهٔ نهایی', 'reaction': 'واکنش پس از مسابقه'}
PHASES = {'start': 0, 'predicted': 1, 'lineup': 2, 'half': 4, 'final': 6, 'reaction': 7}


def state():
    with db._lock:
        row = db._c().execute("SELECT value FROM pipeline_meta WHERE key='matchday'").fetchone()
    if row:
        current = json.loads(row[0])
        if current and current['kickoff'] + 12*3600 > time.time():
            return current
    return {}


def identity(current):
    return [current['id'], current['phase'], list(current.get('score', []))] if current.get('id') else None


def save(current):
    with db._lock, db._c() as c:
        c.execute("INSERT OR REPLACE INTO pipeline_meta VALUES ('matchday',?)",
                  (json.dumps(current, ensure_ascii=False),))


def priority():
    current = state()
    if not current or current['phase'] >= 6 or time.time() < current['kickoff']-7200:
        return None
    teams = [digest_topics.normalize(t) for t in current['teams']]
    teams = [t for t in teams if t not in ('liverpool', 'لیورپول', 'liverpool fc')]
    opponents = digest_topics._opponents(' '.join(teams))

    def rank(item):
        text = digest_topics.normalize((item.get('title') or '')+' '+(item.get('body') or '')[:450])
        if not any(team and team in text for team in teams) and not opponents & digest_topics._opponents(text):
            return 0
        if re.search(r'\b(goal|scores|equaliser|گل|گلزنی)\b', text):
            return 3
        if re.search(r'\b(lineup|line up|starting xi|substitution|red card|penalty|تعویض|ترکیب|اخراج|پنالتی)\b', text):
            return 2
        return 1
    return rank


def remind(tg, chat):
    current = state()
    if (current and current['phase'] < 2 and not current.get('reminded')
            and 0 <= current['kickoff']-time.time() <= 3600):
        sent = tg.send_message(chat, 'زمان بررسی ترکیب است. یازده بازیکن را با منبع تأییدشده در /matchday lineup بفرست.')
        if sent and state() == current:
            save(dict(current, reminded=True))


def status():
    current = state()
    if not current:
        return 'برای شروع، /matchday start و اطلاعات بازی را بفرست.'
    return (' مقابل '.join(map(formatter.esc, current['teams'])) + '\n' + cards.local(current['date']) +
            '\nآخرین مرحله ' + current['last'] + '\n/matchday predicted · lineup · goal · change · event · half · final · reaction · reactions · off')


def advance(action, data):
    if action not in (*PHASES, 'goal', 'change', 'event'):
        raise ValueError(status())
    current = state()
    if action == 'start':
        if current:
            raise ValueError('پوشش بازی فعال است. ابتدا /matchday off را بزن.')
        _, rows = cards.lines('fixture', data)
        date = cards.kickoff(data['kickoff'])
        if date.timestamp() < time.time() - 3*3600:
            raise ValueError('زمان بازی گذشته است. تاریخ و ساعت را بررسی کن.')
        current = {'id': secrets.token_hex(8), 'teams': rows[:2], 'date': data['kickoff'],
                   'kickoff': date.timestamp(), 'events': []}
        kind = 'fixture'
    else:
        if not current:
            raise ValueError(status())
        if 'id' not in current:
            current['id'] = secrets.token_hex(8)
        phase = current['phase']
        if action not in ('lineup', 'predicted') and time.time() < current['kickoff']:
            raise ValueError('مسابقه هنوز آغاز نشده است.')
        if action == 'reaction' and phase < 6:
            raise ValueError('ابتدا نتیجهٔ نهایی را تأیید کن.')
        if action == 'lineup' and time.time() < current['kickoff'] - 75*60:
            raise ValueError('ترکیب تأییدشده را حدود یک ساعت پیش از بازی بفرست.')
        if action in ('goal', 'change', 'event') and phase >= 6:
            raise ValueError('بازی پایان یافته است.')
        if action in PHASES and action != 'reaction' and PHASES[action] <= phase:
            raise ValueError('این مرحله تکراری است یا زمان آن گذشته است.')
        kind = 'xi' if action in ('predicted', 'lineup') else None
        if kind:
            data = dict(data, predicted=action == 'predicted')
            cards.lines(kind, data)
    if kind:
        payload = {'kind': 'graphic', 'template': kind, 'data': data, 'keys': []}
    else:
        cards.verify(data)
        parts = [' مقابل '.join(current['teams'])]
        if action in ('goal', 'change', 'event'):
            minute, event = cards.require(data, 'minute', 'text')
            if not re.fullmatch(r'\d{1,3}(?:\+\d{1,2})?', minute):
                raise ValueError('دقیقهٔ رویداد را وارد کن.')
            parts.append(f'دقیقهٔ {minute} | {event}')
        if action in ('goal', 'half', 'final') or 'score' in data:
            result = cards.score(data.get('score'))
            previous = current.get('score', (0, 0) if action in ('goal', 'event', 'change') else None)
            if previous and (any(n < p for n,p in zip(result, previous))
                             or action == 'goal' and sum(result)-sum(previous) != 1
                             or action != 'goal' and tuple(previous) != result):
                raise ValueError('نتیجه با گزارش قبلی سازگار نیست. گل‌های ثبت‌نشده را بررسی کن.')
            current['score'] = result
            parts.append('نتیجه ' + data['score'])
        if action == 'half':
            for row in cards.records(data, 'stats'):
                parts.append(' | '.join(cards.require(row, 'home', 'stat', 'away')))
        if action == 'reaction':
            speaker, quote = cards.require(data, 'speaker', 'quote')
            parts.extend([speaker, '«'+quote+'»'])
        signature = LABELS[action] + '\n' + '\n'.join(parts)
        if signature in current['events']:
            raise ValueError('این گزارش قبلاً ثبت شده است.')
        current['events'] = (current['events']+[signature])[-80:]
        if action in ('half', 'final', 'reaction'):
            data = dict(data, home=current['teams'][0], away=current['teams'][1])
            template = 'quote' if action == 'reaction' else action
            cards.lines(template, data)
            payload = dict(kind='graphic', template=template, data=data, keys=[])
        else:
            payload = {'kind': 'match', 'text': formatter.esc(signature)+'\n\n'+editorial_reports.link({'url': data['source']}, 'منبع'),
                       'data': data, 'keys': []}
    current['phase'] = PHASES.get(action, 5 if current.get('phase', 0) >= 4 else 3)
    current['last'] = action
    if action == 'final':
        current['final_at'] = time.time()
    payload['fixture'] = identity(current)
    return current, payload
