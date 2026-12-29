"""Guided sports input. Each step is a versioned draft shared within the admin chat."""

import re
import time
from datetime import datetime, timedelta

from persiantools.jdatetime import JalaliDate

import formatter
import matchday
import sports_cards as cards
from news_cards import FA_DIGITS, TEHRAN
from persian_commands import LETTERS

MATCH = {
    'start': 'شروع پوشش',
    'predicted': 'ترکیب احتمالی',
    'lineup': 'ترکیب رسمی',
    **matchday.LABELS,
    'reactions': 'جمع‌بندی واکنش‌ها',
    'off': 'پایان پوشش',
}
GRAPHICS = {**cards.TEMPLATES, 'compare': 'مقایسه', 'fixture': 'پوستر بازی'}
EXAMPLES = {
    'fixture': (
        'میزبان و مهمان را بنویس. ساعت به وقت تهران است. نام لیگ و ورزشگاه اختیاری‌اند.',
        'لیورپول، آرسنال\nفردا ۲۰:۰۰\nلیگ برتر\nآنفیلد',
    ),
    'quote': (
        'نام گوینده و متن دقیق حرفش را بفرست. می‌توانی متن را زیر عکسش بنویسی.',
        'نام گوینده\nمتن نقل‌قول',
    ),
    'xi': (
        'بازیکن‌ها را از دروازه‌بان تا مهاجم بنویس. آرایش پیش‌فرض ۴-۳-۳ است.',
        '۴-۳-۳\nآلیسون، بردلی، کوناته، فن‌دایک، رابرتسون\nگراونبرخ، مک‌آلیستر، سوبوسلای\nصلاح، ایساک، گاکپو',
    ),
    'compare': ('نام دو بازیکن و آمارشان را به همان ترتیب بنویس.', 'صلاح، ساکا\nگل، ۲۱، ۱۵\nپاس گل، ۱۲، ۸'),
    'injuries': (
        'برای هر بازیکن یک خط بنویس. زمان بازگشت اختیاری است.',
        'نام بازیکن، تمرین انفرادی، هفته بعد\nنام بازیکن دوم، در حال درمان',
    ),
    'scorers': (
        'میزبان و مهمان، نتیجه و گل‌زن‌ها را بنویس. عدد اول برای میزبان است.',
        'لیورپول، آرسنال\n۲-۰\nصلاح، ۱۵\nگاکپو، ۹۰+۲',
    ),
    'transfer': (
        'نام بازیکن، تیم قبلی و تیم جدید را از اطلاعیهٔ رسمی بفرست.',
        'نام بازیکن\nتیم قبلی\nلیورپول',
    ),
    'next': (
        'پنج حریف و زمان بازی‌ها را به وقت تهران بنویس. تاریخ شمسی هم می‌شود.',
        'آرسنال، فردا ۲۰:۰۰\nچلسی، +۵ ۱۸:۳۰\nاورتون، +۹ ۲۱:۰۰\nپورتو، +۱۲ ۲۲:۳۰\nفولام، +۱۶ ۱۹:۰۰',
    ),
    'goal': ('دقیقه و نام گل‌زن را بنویس.', '۳۱، صلاح'),
    'change': ('دقیقه و تعویض را بنویس.', '۶۵، گاکپو به جای دیاز'),
    'event': ('دقیقه و اتفاق بازی را بنویس.', '۸۲، پنالتی برای لیورپول'),
    'half': ('نتیجه و حداقل یک آمار را بنویس. عدد اول برای میزبان است.', '۱-۰\nشوت، ۵، ۲'),
    'final': ('نتیجه را بنویس. اگر خواستی، گل‌زن‌ها و دقیقه‌ها را هم اضافه کن.', '۱-۰\nصلاح، ۳۱'),
}
SAME_INPUT = {
    'start': 'fixture',
    'predicted': 'xi',
    'lineup': 'xi',
    'reaction': 'quote',
    'homegoal': 'goal',
    'awaygoal': 'goal',
}
DIGITS = str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')
STALE = 'وضعیت مسابقه تغییر کرده. دوباره «روز بازی» را بفرست.'


def when(value):
    now = datetime.now(TEHRAN)
    value = value.translate(DIGITS)
    if value == 'الان':
        return now.isoformat()
    day, _, clock = value.rpartition(' ')
    try:
        if day in ('', 'امروز', 'فردا') or re.fullmatch(r'\+\d{1,3}', day):
            offset = int(day) if day.startswith('+') else int(day == 'فردا')
            date = now.date() + timedelta(days=offset)
        else:
            year, month, number = map(int, re.split('[-/]', day))
            date = (
                JalaliDate(year, month, number).to_gregorian()
                if year < 1700
                else datetime(year, month, number).date()
            )
        return datetime.combine(date, datetime.strptime(clock, '%H:%M').time(), TEHRAN).isoformat()
    except (ValueError, OverflowError):
        raise ValueError('زمان را مثل «فردا ۲۰:۰۰»، «۱۴۰۵/۱۰/۱۲ ۱۹:۳۰» یا «الان» بنویس.') from None


def fields(line, names, optional=False):
    values = [s.strip() for s in re.split('[،,|]', line)]
    keys = names.split()
    if not all(values) or not len(keys) - int(optional) <= len(values) <= len(keys):
        raise ValueError('این ردیف را مثل نمونه با ویرگول جدا کن\n' + line[:120])
    return dict(zip(keys, values))


def parse(action, lines, current):
    kind = SAME_INPUT.get(action, action)
    first, *rest = lines
    if kind == 'fixture' and 1 <= len(rest) <= 3:
        return dict(
            fields(first, 'home away'), kickoff=when(rest[0]), **dict(zip(['competition', 'venue'], rest[1:]))
        )
    if kind == 'quote' and rest:
        return {'speaker': first, 'quote': ' '.join(rest)}
    if kind == 'transfer' and len(lines) == 3:
        return dict(zip(['player', 'from', 'to'], lines))
    if kind == 'xi':
        formation = [4, 3, 3]
        if re.fullmatch(r'\d(?:\s*-\s*\d){2,4}', first):
            formation = list(map(int, first.split('-')))
            lines = rest
        data = {'formation': formation, 'players': [p.strip() for p in re.split('[،,]', ','.join(lines))]}
        cards.lineup(data)
        return data
    if kind == 'next' and len(lines) == 5:
        games = [fields(line, 'opponent kickoff') for line in lines]
        for game in games:
            game['kickoff'] = when(game['kickoff'])
        return {'fixtures': games}
    if kind == 'injuries':
        return {'injuries': [fields(line, 'player status return', True) for line in lines]}
    if kind == 'compare' and rest:
        return dict(fields(first, 'first second'), stats=[fields(s, 'stat first second') for s in rest])
    if kind in ('goal', 'change', 'event') and not rest:
        parts = re.fullmatch(r'(\d{1,3}(?:\+\d{1,2})?)[،,\s]+(.+)', first)
        if not parts:
            raise ValueError('اول دقیقه را بنویس و بعد متن را، مثل «۳۱، صلاح».')
        data = {'minute': parts[1], 'text': parts[2]}
        if kind == 'goal':
            team = int(action == 'awaygoal')
            score = list(current.get('score', [0, 0]))
            score[team] += 1
            data.update(score='-'.join(map(str, score)), text=current['teams'][team] + '، ' + parts[2])
        return data
    if kind in ('scorers', 'half', 'final'):
        data = {}
        if kind == 'scorers':
            if not rest:
                raise ValueError('نتیجه را زیر نام تیم‌ها بنویس.')
            data = fields(first, 'home away')
            first, *rest = rest
        data['score'] = '-'.join(map(str, cards.score(first)))
        if kind == 'half':
            if not rest:
                raise ValueError('یک آمار مثل «شوت، ۵، ۲» را زیر نتیجه بنویس.')
            data['stats'] = [fields(s, 'stat home away') for s in rest]
        elif rest:
            data['goals'] = [fields(s, 'player minute') for s in rest]
        return data
    raise ValueError('تعداد خط‌ها را بررسی کن و مثل نمونه بفرست.\n' + EXAMPLES[kind][1])


def choices(current):
    if not current:
        return ['start']
    if current['phase'] >= 6:
        return ['reaction', 'reactions', 'off']
    phase = current['phase']
    remaining = current['kickoff'] - time.time()
    result = ['predicted'] if phase == 0 else []
    if phase < 2 and remaining <= 75 * 60:
        result.append('lineup')
    if remaining <= 0:
        result += ['goal', 'change', 'event']
        if phase < 4:
            result.append('half')
        result.append('final')
    return result + ['off']


def menu(mode, source='', keys=None):
    payload = {'kind': 'sports_form', 'mode': mode, 'keys': keys or [], 'source': source}
    if mode == 'graphic':
        return dict(payload, options=GRAPHICS, text='<b>کدام کارت را می‌سازی؟</b>')
    current = matchday.state()
    text = 'برای کدام بازی می‌خواهی گزارش بفرستی؟'
    if current:
        text = (
            '<b>'
            + formatter.esc(' مقابل '.join(current['teams']))
            + '</b>\n'
            + cards.local(current['date'])
            + '\n'
            + MATCH[current['last']]
        )
        if 'score' in current:
            text += ' · ' + ' - '.join(map(str, current['score'])).translate(FA_DIGITS)
        if time.time() < current['kickoff'] - 75 * 60 and current['phase'] < 2:
            text += '\nترکیب رسمی از ۷۵ دقیقه قبل از بازی در دسترس است.'
    return dict(
        payload,
        fixture=matchday.identity(current),
        text=text,
        options={key: MATCH[key] for key in choices(current)},
    )


def check(payload):
    if payload['mode'] == 'matchday' and payload['fixture'] != matchday.identity(matchday.state()):
        raise ValueError(STALE)


def select(payload, action):
    check(payload)
    if action == 'back':
        return menu(payload['mode'], payload['source'], payload['keys'])
    if action not in payload['options']:
        raise ValueError('یکی از دکمه‌های آخرین پیام را بزن.')
    if action == 'correct':
        action = payload['action']
        payload['options'] = {action: payload['label']}
        for key in ('data', 'summary', 'photo'):
            payload.pop(key, None)
    label = payload['options'][action]
    payload.update(action=action, label=label, options={})
    if action == 'goal':
        home, away = matchday.state()['teams']
        payload.update(text='کدام تیم گل زد؟', options={'homegoal': home, 'awaygoal': away})
    elif action == 'off':
        payload.update(text='پوشش این بازی تمام شود؟', options={'stop': 'بله، پایان پوشش'})
    else:
        hint, example = EXAMPLES[SAME_INPUT.get(action, action)]
        source = 'منبع خبر را دارم.' if payload['source'] else 'لینک منبع اختیاری است. اگر خواستی، در خط آخر بگذار.'
        payload['text'] = (
            f'<b>{formatter.esc(label)}</b>\nروی همین پیام ریپلای کن. {hint}\n'
            f'{source}\n\nنمونهٔ تمرینی\n<pre>{example}</pre>'
        )
    return payload


def receive(payload, text, photo=None):
    check(payload)
    if payload['options'] or not payload.get('action'):
        raise ValueError('اول یکی از دکمه‌های پیام را انتخاب کن.')
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines and lines[-1].startswith(('https://', 'http://')):
        payload['source'] = lines.pop()
    action = payload['action']
    if lines:
        if 'data' in payload or any(re.match(r'https?://', s) for s in lines):
            raise ValueError('فقط لینک منبع را در خط آخر بگذار.')
        payload['data'] = parse(action, lines, matchday.state() if payload['mode'] == 'matchday' else {})
        payload['summary'] = '\n'.join(lines)
        if photo and action in ('quote', 'reaction'):
            payload['photo'] = photo
    if 'data' not in payload:
        raise ValueError('متن را مثل نمونه بفرست.')
    data = payload['data']
    if payload['source']:
        data['source'] = payload['source']
    cards.verify_source(data)
    details = payload['summary']
    if 'kickoff' in data:
        details += '\n' + cards.local(data['kickoff'])
    if action in ('homegoal', 'awaygoal'):
        home, away = matchday.state()['teams']
        a, b = data['score'].translate(FA_DIGITS).split('-')
        details += f'\n{home} {a}، {away} {b}'
    if len(details) + len(payload['source']) > 3200:
        raise ValueError('متن طولانی است. اطلاعات را کوتاه‌تر بفرست.')
    hint = (
        'با تأیید، گزارش بازی ثبت می‌شود. برای انتشار، دکمهٔ جداگانه داری.'
        if payload['mode'] == 'matchday'
        else 'با تأیید، پیش‌نمایش را فقط همین‌جا می‌بینی.'
    )
    payload['text'] = (
        f'<b>{formatter.esc(payload["label"])}</b>\n{formatter.esc(details)}\n\n'
        + (formatter.esc(payload['source']) + '\n\n' if payload['source'] else '')
        + hint
    )
    payload['options'] = {'confirm': 'تأیید اطلاعیهٔ رسمی' if action == 'transfer' else 'تأیید اطلاعات'}
    payload['options']['correct'] = 'اصلاح اطلاعات'
    return payload


def shortcut(payload, args, photo):
    name, _, body = args.partition('\n')
    labels = {**(cards.TEMPLATES if payload['mode'] == 'graphic' else MATCH), **payload['options']}
    aliases = {label.translate(LETTERS): key for key, label in labels.items()}
    aliases.update(
        {
            'شروع': 'start',
            'ترکیب': 'lineup' if payload['mode'] == 'matchday' else 'xi',
            'نتیجه': 'final',
            'نیمه': 'half',
            'پایان': 'off',
            'نقل قول': 'quote',
            'انتقال': 'transfer',
            'بازی': 'fixture',
            'گلزنان': 'scorers',
        }
    )
    action = aliases.get(name.strip().translate(LETTERS), name.strip())
    if action not in payload['options'] or action == 'reactions':
        return payload
    select(payload, action)
    return receive(payload, body, photo) if body and not payload['options'] else payload
