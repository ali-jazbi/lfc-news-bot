"""Structured, admin-verified match graphics using the bot's existing type and artwork."""

from datetime import datetime
from io import BytesIO
import re

from PIL import Image, ImageDraw, ImageOps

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
    source = {'url': data.get('source')}
    if isinstance(source['url'], str):
        source['source_id'] = source_policy.core_url(source['url'])
    if not isinstance(source['url'], str) or not editorial_reports.link(source) or source_policy.disabled_reason(source):
        raise ValueError('پیوند منبع معتبر و فعال را وارد کن.')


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
            raise ValueError('برای اعلام انتقال، پیوند اطلاعیهٔ رسمی و تأیید آن لازم است.')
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
    path = cards.font_for_card(font)
    size = cards.STORY_SIZE if story else cards.SIZE
    canvas = cards.graphic_backdrop(theme, size)
    draw = ImageDraw.Draw(canvas)
    ink, accent, field, logo = {
        'black': ('#fffafa', '#ffc0b6', '#181720', 'cream'),
        'cream': ('#24191b', '#a3132b', '#f8efe5', 'red'),
        'red': ('#fffafa', '#ffc6b3', '#401526', 'cream'),
    }[theme]
    top, end = (245, 1590) if story else (104, 1130)

    def text(x, y, value, width, color, maximum, *, wrap=False):
        value = cards._clean(value)
        for size in range(maximum, 21, -3):
            f = cards._font(path, size, 820 if maximum > 50 else 640)
            parts = cards._title_lines(value, f, width) if wrap else [value]
            if parts and all(f.getlength(cards._shaped(p), **cards.RTL_LAYOUT) <= width for p in parts):
                for i, p in enumerate(parts):
                    draw.text((x, y + round((i-(len(parts)-1)/2)*size*1.45)), cards._shaped(p),
                              font=f, fill=color, anchor='mm', **cards.RTL_LAYOUT)
                return
        raise ValueError('این متن روی کارت جا نمی‌شود. متن کوتاه‌تری وارد کن.')

    text(540, top, title, 935, ink, 77)
    draw.line((72, top+94, 1008, top+94), fill=accent, width=3)
    start = top + 140
    middle = (start+end)//2
    if kind == 'quote' and photo is not None:
        h = (end-start)//2
        canvas.paste(cards._picture(photo, (936,h), field, .65, 180, centering=(.5,0)), (72,start))
        text(540, middle+155, rows[0], 920, ink, 56, wrap=True)
        text(540, end-65, rows[1], 900, accent, 43)
    elif kind == 'xi':
        draw.rectangle((60, start, 1020, end), fill=field, outline=accent, width=3)
        draw.line((60, middle, 1020, middle), fill=accent, width=2)
        draw.ellipse((455, middle-85, 625, middle+85), outline=accent, width=2)
        for edge, direction in ((start,1),(end,-1)):
            draw.rectangle((342, min(edge, edge+direction*108), 738, max(edge, edge+direction*108)),
                           outline=accent, width=2)
        bands = [1, *data['formation']]
        index = 0
        for i, count in enumerate(bands):
            y = end - round((i+.5)*(end-start)/len(bands))
            for j in range(count):
                x = round(60 + (j+.5)*960/count)
                draw.ellipse((x-13,y-32,x+13,y-6),fill=accent)
                draw.rectangle((x-91,y+3,x+91,y+54), fill=field)
                text(x, y+28, rows[index], 178, ink, 35)
                index += 1
    elif kind == 'fixture':
        for i, x in enumerate((790,290)):
            if badges:
                badge = ImageOps.contain(badges[i], (230,230))
                canvas.paste(badge,(x-badge.width//2,middle-130-badge.height//2))
            else:
                draw.polygon([(x-102,middle-235),(x+102,middle-235),(x+92,middle-75),
                              (x,middle-8),(x-92,middle-75)], fill=field, outline=accent, width=5)
                text(x, middle-137, ''.join(w[0] for w in rows[i].split()[:3]), 172, ink, 86)
            text(x, middle+65, rows[i], 430, ink, 61, wrap=True)
        text(540, middle-128, 'مقابل', 180, accent, 39)
        text(540, middle+235, rows[2], 920, ink, 48)
        if len(rows) > 3:
            text(540, middle+350, '  |  '.join(rows[3:]), 920, accent, 42, wrap=True)
    else:
        step = (end-start)/len(rows)
        for i, line in enumerate(rows):
            y = int(start+(i+.5)*step)
            if i:
                draw.line((125, int(y-step/2), 955, int(y-step/2)), fill=accent)
            text(540, y, line, 900, ink if not i or kind in ('next','injuries') else accent,
                 72 if len(rows) <= 3 else min(52, int(step*.5)), wrap=len(rows) <= 3)
    with Image.open(cards.ASSETS / f'logo-{logo}.png') as mark:
        mark.thumbnail((242,95))
        canvas.paste(mark, (1000-mark.width, end+105-mark.height//2), mark)
    date = cards.format_jalali(datetime.now(cards.TEHRAN).date())
    text(230, end+105, date, 330, ink, 32)
    output = BytesIO()
    canvas.save(output, format='JPEG', quality=94, subsampling=0)
    return output.getvalue()
