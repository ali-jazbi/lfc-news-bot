"""Structured, admin-verified match graphics using the bot's existing type and artwork."""

from datetime import datetime
import re

from sports_art import draw_poster

import editorial_reports
import news_cards as cards
import source_policy


TEMPLATES = {
    'quote': 'نقل‌قول', 'fixture': 'روز مسابقه', 'xi': 'ترکیب',
    'scorers': 'گل‌زنان', 'compare': 'مقایسهٔ بازیکنان', 'injuries': 'مصدومان',
    'transfer': 'انتقال رسمی', 'next': 'پنج بازی بعدی',
}


def kickoff(value):
    try:
        date = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise ValueError('تاریخ و ساعت بازی را با منطقهٔ زمانی وارد کن.') from None
    if not date.tzinfo:
        raise ValueError('منطقهٔ زمانی بازی را وارد کن.')
    return date.astimezone(cards.TEHRAN)


def local(value):
    date = kickoff(value)
    return cards.format_jalali(date.date()) + '  |  ' + date.strftime('%H:%M').translate(cards.FA_DIGITS) + ' تهران'


def require(data, *keys):
    for key in keys:
        value = data.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 240:
            raise ValueError(f'مقدار {key} را بررسی و تکمیل کن.')
    return [data[k].strip() for k in keys]


def records(data, key, count=None):
    rows = data.get(key)
    if not isinstance(rows, list) or not 1 <= len(rows) <= 9 or not all(isinstance(r, dict) for r in rows):
        raise ValueError(f'فهرست {key} را کامل کن.')
    if count and len(rows) != count:
        raise ValueError(f'تعداد ردیف‌های {key} باید {count} باشد.')
    return rows


def verify(data, *, predicted=False):
    if not isinstance(data, dict):
        raise ValueError('داده‌ها را به شکل یک شیء JSON بفرست.')
    if not predicted and data.get('verified') is not True:
        raise ValueError('ابتدا داده‌ها را بررسی و تأیید کن.')
    verify_source(data)


def verify_source(data):
    if data.get('source') in (None, ''):
        return
    source = {'url': data.get('source')}
    if isinstance(source['url'], str):
        source['source_id'] = source_policy.core_url(source['url'])
    if not isinstance(source['url'], str) or not editorial_reports.link(source) or source_policy.disabled_reason(source):
        raise ValueError('پیوند منبع معتبر و فعال را وارد کن.')


def source_suffix(data):
    if not data.get('source'):
        return ''
    return '\n\n' + editorial_reports.link({'url': data['source']}, 'منبع')


def score(value):
    match = re.fullmatch(r'(\d{1,2})\s*[-:]\s*(\d{1,2})', str(value))
    if not match:
        raise ValueError('نتیجهٔ تأییدشده را وارد کن.')
    return tuple(map(int, match.groups()))


def lineup(data):
    players = data.get('players')
    formation = data.get('formation')
    if (not isinstance(players, list) or len(players) != 11
            or not all(isinstance(p, str) and p.strip() for p in players)
            or len({p.strip().casefold() for p in players}) != 11
            or not isinstance(formation, list) or not 3 <= len(formation) <= 5
            or not all(type(n) is int and 1 <= n <= 5 for n in formation) or sum(formation) != 10):
        raise ValueError('نام ۱۱ بازیکن متفاوت و آرایش ۱۰ بازیکن زمین را وارد کن.')
    return players


def lines(kind, data):
    if kind not in (*TEMPLATES, 'half', 'final'):
        raise ValueError('الگوهای موجود\n' + '، '.join(TEMPLATES))
    predicted = kind == 'xi' and data.get('predicted') is True
    verify(data, predicted=predicted)
    title = TEMPLATES.get(kind)
    if kind in ('half', 'final'):
        home, away, result = require(data, 'home', 'away', 'score')
        score(result)
        rows = [f'{home}  {result}  {away}']
        if kind == 'half' or data.get('stats'):
            rows.extend('  |  '.join(require(row, 'home', 'stat', 'away')) for row in records(data, 'stats'))
        if data.get('goals'):
            rows.extend(lines('scorers', data)[1][1:])
        if len(rows) > 10:
            raise ValueError('تعداد ردیف‌های کارت زیاد است. آمار کمتری انتخاب کن.')
        return ('پایان نیمهٔ اول' if kind == 'half' else 'نتیجهٔ نهایی'), rows
    if kind == 'quote':
        speaker, quote = require(data, 'speaker', 'quote')
        return title, [f'«{quote}»', speaker]
    if kind == 'fixture':
        home, away, date = require(data, 'home', 'away', 'kickoff')
        details = [require(data, field)[0] for field in ('competition', 'venue') if data.get(field)]
        return title, [home, away, local(date), *details]
    if kind == 'xi':
        return ('ترکیب احتمالی' if predicted else 'ترکیب تأییدشده'), lineup(data)
    if kind == 'scorers':
        home, away, result = require(data, 'home', 'away', 'score')
        goals = []
        for g in ([] if score(result) == (0, 0) and not data.get('goals') else records(data, 'goals')):
            name, minute = require(g, 'player', 'minute')
            if not re.fullmatch(r'\d{1,3}(?:\+\d{1,2})?', minute):
                raise ValueError('دقیقهٔ هر گل را ثبت کن.')
            if '+' in minute:
                base, extra = minute.split('+')
                minute = f'{base} به‌علاوهٔ {extra}'
            goals.append(name + '  |  دقیقهٔ ' + minute)
        if sum(score(result)) != len(goals):
            raise ValueError('تعداد گل‌ها و نتیجه هم‌خوانی ندارند.')
        return title, [f'{home}  {result}  {away}', *goals]
    if kind == 'compare':
        first, second = require(data, 'first', 'second')
        return title, [first+'  |  '+second] + ['  |  '.join(require(row, 'first', 'stat', 'second'))
                                               for row in records(data, 'stats')]
    if kind == 'injuries':
        return title, ['  |  '.join(require(row, 'player', 'status') +
                                    (require(row, 'return') if row.get('return') else []))
                       for row in records(data, 'injuries')]
    if kind == 'transfer':
        if data.get('official') is not True:
            raise ValueError('برای اعلام انتقال، اطلاعیهٔ رسمی را تأیید کن.')
        if data.get('action') == 'renew':
            return 'تمدید قرارداد', require(data, 'player', 'club', 'until')
        name, origin, club = require(data, 'player', 'from', 'to')
        return {'buy':'خرید رسمی', 'sell':'فروش رسمی'}.get(data.get('action'), title), [name, 'از ' + origin, 'به ' + club]
    fixtures = sorted(records(data, 'fixtures', 5), key=lambda row: kickoff(row.get('kickoff')))
    if any(kickoff(row['kickoff']) <= datetime.now(cards.TEHRAN) for row in fixtures):
        raise ValueError('تاریخ پنج دیدار آینده را بررسی کن.')
    return title, ['  |  '.join(require(row, 'opponent')+[local(row['kickoff'])]) for row in fixtures]


def render(kind, data, font='cardv', theme='red', *, story=False, badges=None, photo=None):
    title, rows = lines(kind, data)
    date = cards.format_jalali(datetime.now(cards.TEHRAN).date())
    return draw_poster(kind, title, rows, data, font, theme, story, badges, photo, date)
