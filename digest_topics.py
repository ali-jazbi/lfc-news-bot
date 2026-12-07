"""Read-only grouping for a digest, where one match should have one slot."""

from dataclasses import dataclass
import re
import unicodedata

from rapidfuzz.fuzz import ratio

import db
import discovery


_FOLD = str.maketrans('يىكۀة۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', 'ییکهه01234567890123456789')
_STOP = set(('liverpool reds match game goal goals scored scores winner winning penalty league team '
             'against first final today season minute half anfield brilliant late after with for from '
             'video footage highlights watch opener equaliser opening second reaction mohamed '
             'لیورپول قرمزها بازی مسابقه دیدار گل گلزنی پنالتی دقیقه فصل نیمه لیگ برتر امروز امشب '
             'پیروزی شکست تساوی برد ورزشگاه مقابل برابر بازیکن هواداران نخست اولین دوم زننده '
             'بهترین برای درباره ضربه بازگشت آمار درخشش واکنش گزارش پایان لحظه این همان '
             'ویدیو ویدئو ویدیوی ویدئوی کلیپ تصاویر ثبت محمد حریف').split())
_MATCH = re.compile(
    r'\b(?:scored|scores|equalis\w+|equaliz\w+|brace|hat trick|match winner|goal for|'
    r'full time|half time|kick off|line up|lineup|starting xi|penalty shootout)\b'
    r'|گل (?:زد|اول|دوم|برتری|پیروزی|تساوی)|گلزنی|زننده گل|هت تریک|دبل|پایان (?:مسابقه|بازی)'
    r'|گل (?:در|به)|ترکیب (?:اصلی|لیورپول)|ضربات پنالتی')
_OTHER_SUBJECT = re.compile(
    r'\b(?:transfer|contract|injury|injured|annual|per season|season tally|this season)\b'
    r'|قرارداد|مصدومیت|نقل و انتقال|در این فصل|آمار فصل')
_GOAL_CONTEXT = re.compile(r'\b(?:goal|goals|گل)\b.*\b(?:minute|against|vs|برد|برابر|مقابل|دقیقه)\b'
                           r'|\b(?:minute|دقیقه|مقابل|برابر)\b.*\b(?:goal|goals|گل)\b')
_SQUAD = re.compile(r'\b(women|ladies|academy|u ?(?:18|19|20|21|23)|under ?\d+)\b|زنان|بانوان|آکادمی|زیر \d+')
_QUALIFIERS = (re.compile(r'\b(?:not|denied|denies|ruled out|نشد|نیست|تکذیب|منتفی)\b'),
               re.compile(r'\b(?:rumou?r|reportedly|may|شایعه|احتمال|احتمالا)\b'))
_OPPONENTS = {
    'arsenal': ('arsenal', 'آرسنال'), 'chelsea': ('chelsea', 'چلسی'),
    'everton': ('everton', 'اورتون'), 'tottenham': ('tottenham', 'spurs', 'تاتنهام'),
    'man city': ('manchester city', 'man city', 'منچستر سیتی', 'منچسترسیتی'),
    'man united': ('manchester united', 'man utd', 'منچستر یونایتد', 'منچستریونایتد'),
    'newcastle': ('newcastle', 'نیوکاسل'), 'brighton': ('brighton', 'برایتون'),
    'aston villa': ('aston villa', 'استون ویلا'), 'west ham': ('west ham', 'وستهام', 'وست هام'),
    'bournemouth': ('bournemouth', 'بورنموث'), 'wolves': ('wolves', 'wolverhampton', 'ولورهمپتون'),
    'fulham': ('fulham', 'فولام'), 'nottingham forest': ('nottingham forest', 'ناتینگهام فارست'),
    'brentford': ('brentford', 'برنتفورد'), 'crystal palace': ('crystal palace', 'کریستال پالاس'),
    'leeds': ('leeds', 'لیدز'), 'sunderland': ('sunderland', 'ساندرلند'),
    'burnley': ('burnley', 'برنلی'), 'southampton': ('southampton', 'ساوتهمپتون'),
    'real madrid': ('real madrid', 'رئال مادرید'), 'barcelona': ('barcelona', 'بارسلونا'),
    'psg': ('psg', 'paris saint germain', 'پاری سن ژرمن'),
}


def normalize(value):
    value = unicodedata.normalize('NFKC', value or '').casefold().translate(_FOLD)
    value = re.sub(r'https?://\S+|[@#]\S+|[\u064b-\u065f]', '', value)
    return ' '.join(re.findall(r'[^\W_]+', value))


def _terms(text):
    return {word for word in text.split() if len(word) >= 3 and not word.isdigit() and word not in _STOP}


def _opponents(text):
    padded = f' {text} '
    return {team for team, aliases in _OPPONENTS.items() if any(f' {alias} ' in padded for alias in aliases)}


@dataclass(frozen=True)
class Topics:
    references: set
    headlines: tuple
    match: bool
    opponents: set
    squad: str
    subjects: set


def fingerprint(item, title, subtitle, category, canonical_url, story_key):
    urls = [canonical_url, item.get('url')]
    urls.extend(source.get('url') for source in (item.get('story_sources') or []))
    references = {db.normalize_url(url) for url in urls if url}
    if story_key:
        references.add('story:' + story_key)
    headlines = (normalize(title), normalize(item.get('title')))
    heading = ' '.join(headlines)
    article = f"{heading} {normalize(subtitle[:350])} {normalize((item.get('body') or '')[:400])}"
    match = (category in ('match', 'result', 'lineup') or bool(_MATCH.search(heading) or _GOAL_CONTEXT.search(heading)))
    match = match and not _OTHER_SUBJECT.search(heading)
    squad = _SQUAD.search(heading)
    squad_name = squad[0] if squad else ''
    if squad_name in ('women', 'ladies', 'زنان', 'بانوان'):
        squad_name = 'women'
    elif squad_name:
        age = re.search(r'\d+', squad_name)
        squad_name = 'u' + age[0] if age else 'youth'
    return Topics(references, headlines, match, _opponents(heading) or _opponents(article),
                  squad_name, _terms(heading))


def same_topic(a, b):
    left, right = a['topics'], b['topics']
    if left.references & right.references:
        return True
    if left.match and right.match and (left.squad != right.squad or
            (left.opponents and right.opponents and not left.opponents & right.opponents)):
        return False
    elapsed = abs(a['published'] - b['published'])
    if elapsed <= 36 * 3600:
        for h1, h2 in zip(left.headlines, right.headlines):
            if not h1 or not h2:
                continue
            if h1 == h2:
                return True
            t1, t2 = _terms(h1), _terms(h2)
            if (len(t1 & t2) >= 3 and len(t1 & t2) / len(t1 | t2) >= .65
                    and ratio(h1, h2) >= 82 and re.findall(r'\d+', h1) == re.findall(r'\d+', h2)
                    and all(bool(pattern.search(h1)) == bool(pattern.search(h2)) for pattern in _QUALIFIERS)):
                return True
        body = a['item'].get('body')
        if body and body == b['item'].get('body') and discovery.same_story(a['item'], b['item']):
            return True
    if elapsed > 12 * 3600 or not (left.match and right.match) or left.squad != right.squad:
        return False
    if left.opponents and right.opponents:
        return bool(left.opponents & right.opponents)
    return bool(left.subjects & right.subjects)
