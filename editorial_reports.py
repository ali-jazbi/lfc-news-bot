"""Read-only evidence comparisons. Topic matches never change the ingestion queue."""

import html
import re
import time
from datetime import datetime
from urllib.parse import urlsplit

import card_copy
import config
import db
import digest_topics
import formatter
import news_cards
import news_digest
import news_policy


def author(item):
    handle = item.get('original_source') or next(iter(item.get('original_sources') or []), '')
    if not handle:
        match = re.search(r'(?:x|twitter)\.com/(\w+)/status/', item.get('url') or '', re.I)
        handle = item.get('handle') or (match[1] if match else '')
    name = item.get('original_source_tag') or item.get('source_tag') or item.get('source')
    if handle:
        display = config.display_name(handle)
        if not item.get('original_source_tag') and (
                display != handle.lstrip('@') or item.get('original_source') or name in (None, '', 'Twitter')):
            name = display
    return (handle or name or '').lstrip('@').casefold(), name or 'منبع نامشخص'


def link(item, label=None):
    url = item.get('url') or ''
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ('https', 'http') or not parsed.hostname or parsed.username:
            return ''
    except ValueError:
        return ''
    if re.search(r'[\s<>"]', url):
        return ''
    if not label:
        primary, name = author(item)
        labels = [name]
        seen = {primary}
        for handle in item.get('original_sources') or []:
            identity = handle.lstrip('@').casefold()
            if identity and identity not in seen:
                seen.add(identity)
                labels.append(config.display_name(handle))
        label = '، '.join(dict.fromkeys(labels))
    return f'<a href="{html.escape(url)}">{formatter.esc(label)}</a>'


def ratings(args=''):
    parts = args.split()
    with db._lock, db._c() as c:
        if parts:
            if len(parts) != 2 or not re.fullmatch(r'@?\w{1,40}', parts[0]) or parts[1] not in ('1','2','3','4','?'):
                raise ValueError('برای ثبت رتبه از /tier @handle 1 و برای حذف از /tier @handle ? استفاده کن.')
            handle = parts[0].lstrip('@').casefold()
            if parts[1] == '?':
                c.execute('DELETE FROM reporter_ratings WHERE handle=?', (handle,))
            else:
                c.execute('INSERT OR REPLACE INTO reporter_ratings VALUES (?,?)', (handle, int(parts[1])))
        return dict(c.execute('SELECT * FROM reporter_ratings ORDER BY tier,handle'))


def archive(start=0):
    now = time.time()
    stories = news_digest.saved_stories(start, now, allow_saved_date=True)
    rows = []
    profiles = news_policy.entity_profiles()
    for s in stories:
        item = s['item']
        if not link(item) or not any(card_copy.source(item)):
            continue
        if item.get('admin_relevance') != 'related':
            action, reason = news_policy.decision(item, profiles=profiles, discovered_at=s['published'])
            if action == 'reject' or (action == 'hold' and not reason.startswith('old source')
                                      and not re.search('لیورپول|آنفیلد', s['title']+' '+s['subtitle'])):
                continue
        s['topics'] = digest_topics.fingerprint(item, s['title'], s['subtitle'], s['category'],
                                               s['url'], s['story_key'])
        rows.append(s)
    return sorted(rows, key=lambda s: s['published'], reverse=True)


def stage(s):
    item = s['item']
    text = digest_topics.normalize(' '.join([*card_copy.source(item), item.get('title') or '',
                                             item.get('body') or '']))
    if re.search(r"\b(no|not|never|denied|denies|false|ruled out|تکذیب|منتفی|نیست|نشد|ندارد|نداده|نشده|نداشته|نگرفته)\b", text):
        return 'رد یا عدم تأیید'
    if re.search(r'\b(might|may|could|rumou?r|possibly|شایعه|احتمال|شاید)\b', text):
        return 'گمانه‌زنی'
    for pattern, label in [
        ('signed|پیوست|امضا کرد', 'گزارش امضا'),
        ('agreed|agreement|توافق', 'توافق گزارش‌شده'),
        ('talks|negotiations|مذاکره|مذاکرات', 'مذاکره'),
        ('bid|offer|پیشنهاد', 'پیشنهاد'),
        ('interested|interest|علاقه', 'علاقه'),
    ]:
        if re.search(r'\b(' + pattern + r')\b', text):
            return label
    return 'گزارش'


_GENERIC = set('transfer deal talks bid agreed interest offer close contract signed signing negotiations '
               'working move confirmed reports news wants agreement لیورپول انتقال توافق مذاکره قرارداد '
               'پیشنهاد علاقه مذاکرات بازیکن باشگاه امضا هنوز خبر شده است کرد برای تیم دارد '
               'joined offer reportedly interested personal terms wants signing striker defender close move '
               'نهایی پیوست طرفین اعلام مهاجم مدافع انتقالش جدید'.split())


_CLUB_WORDS = {word for aliases in digest_topics._OPPONENTS.values() for alias in aliases for word in alias.split()}
_CLUB_WORDS |= {word for phrase in news_policy._GENERIC_TERMS for word in phrase.split()}
_CLUB_WORDS.update('liverpool lfc anfield premier league reds summer winter midfielder update exclusive breaking'.split())
_CLUB_WORDS.update('player latest target manager agent club proposed season million euros pounds transfer fee'.split())
_PLAYER_NAMES = set(news_policy._UNIQUE_PLAYER_TERMS)
_PLAYER_NAMES.update(value.split()[-1] for key, value in config.GLOSSARY.items()
                     if key.casefold() not in news_policy._GENERIC_TERMS | news_policy._EXPLICIT_CLUB_TERMS
                     and key.istitle() and len(key.split()) > 1 and value)


def _subjects(story):
    # Only a named subject can connect transfer reports. A shared club or deal term cannot.
    title = story['item'].get('title') or ''
    names = {w.casefold() for w in re.findall(r'\b[A-ZÀ-Ž][a-zà-ž]{3,}\b', title)}
    names.update(_PLAYER_NAMES)
    return (story['topics'].subjects & names) - _GENERIC - _CLUB_WORDS


def quantities(text):
    text = text.translate(card_copy._NUMBERS).casefold()
    return re.findall(r'\d+(?:[.,]\d+)*|[£€$%٪]|\b(?:یورو|پوند|دلار|میلیون|میلیارد|هزار|درصد|دقیقه|'
                      r'کیلومتر|متر|ساعت|روز|هفته|ماه|سال|gbp|eur|usd|pounds?|euros?|dollars?|'
                      r'million|billion|percent)\b|(?<=\d)(?:m|bn)\b', text)


def _amounts(story):
    item = story['item']
    return quantities(' '.join([*card_copy.source(item), item.get('title') or '', item.get('body') or '']))


def related(a, b):
    if a['topics'].squad != b['topics'].squad:
        return False
    if a['topics'].references & b['topics'].references:
        return True
    if a['topics'].match or b['topics'].match:
        return bool(a['topics'].opponents & b['topics'].opponents) and digest_topics.same_topic(a, b)
    return bool(_subjects(a) & _subjects(b)) and (
        digest_topics.same_topic(a, b) or (stage(a) != 'گزارش' and stage(b) != 'گزارش'))


def channel_link(target, mid):
    target = str(target)
    if re.fullmatch(r'-100\d+', target):
        target = 'c/' + target[4:]
    elif re.fullmatch(r'@\w+', target):
        target = target[1:]
    else:
        return ''
    return f'https://t.me/{target}/{mid}'


def compare(key, *, summary=False):
    stories = archive(time.time()-36*3600 if summary else 0)
    current = next((s for s in stories if s['key'] == key), None)
    if not current:
        raise ValueError('این خبر متن فارسی یا پیوند معتبر ندارد.')
    others = [s for s in stories if s is not current and s['published'] <= current['published']
              and related(current, s)]
    tiers = ratings()
    lines, confirmations = [], set()
    current_claim = stage(current)
    current_numbers = _amounts(current)
    conflict = False
    labels = set()
    for s in [current, *others]:
        item = s['item']
        who, _ = author(item)
        claim = stage(s)
        labels.add(claim)
        evidence_numbers = _amounts(s)
        amounts_differ = evidence_numbers != current_numbers
        if claim == current_claim and amounts_differ and evidence_numbers and current_numbers:
            conflict = True
        if (who and not amounts_differ and claim == current_claim
                and claim not in ('گزارش', 'گمانه‌زنی', 'رد یا عدم تأیید')):
            confirmations.add(who)
        if len(lines) < 6:
            date = datetime.fromtimestamp(s['published'], news_cards.TEHRAN)
            stamp = news_cards.format_jalali(date.date(), '%d %B') + date.strftime(' %H:%M')
            evidence = ' '.join([s['title'], s['subtitle']]).strip()
            lines.append(f"{link(item)} · رتبه {tiers.get(who, 'نامشخص')} · {stamp}\n"
                         f"{claim} | {formatter.esc(evidence[:250])}")
    tension = conflict or ('رد یا عدم تأیید' in labels and len(labels) > 1)
    if summary:
        rating = tiers.get(author(current['item'])[0], '؟')
        progress = any(s['status'] == 'published' and stage(s) != current_claim for s in others)
        alert = '⚠️ تناقض احتمالی' if tension else 'خبر تکمیلی' if progress else current_claim
        return f'{alert} · رتبه {rating} · {len(confirmations)} منبع هم‌نظر'
    header = f'منابع اصلی هم‌نظر در این مرحله {len(confirmations)}'
    if tension:
        header += '\nگزارش‌ها ممکن است متناقض باشند. متن هر منبع را بررسی کن.'
    target = config.channel_target()
    parents = [(s, db.publication(s['key'], target)) for s in others if s['status'] == 'published'
               and s['published'] < current['published'] and
               (s['title'], s['subtitle']) != (current['title'], current['subtitle'])]
    parent = None
    if parents:
        previous, mid = parents[0]
        header += f"\nقبلی {stage(previous)} ← تازه {current_claim}"
        header += '\nپیش‌تر ' + formatter.esc((previous['subtitle'] or previous['title'])[:220])
        header += '\nتازه‌ترین گزارش ' + formatter.esc((current['subtitle'] or current['title'])[:220])
        conflicting_terms = (stage(previous) == current_claim and _amounts(previous) != current_numbers)
        if len(parents) == 1 and not conflicting_terms and mid and channel_link(target, mid):
            parent = previous['key']
            header += f'\n<a href="{channel_link(target, mid)}">پست قبلی کانال</a>'
        else:
            header += '\nپست مرجع قطعی نیست. پاسخ در کانال غیرفعال است.'
    return header + '\n\n' + '\n\n'.join(lines), parent


def flag_preview(tg, item, key, message_id):
    """Annotate the private keyboard only. Failure here must never retry delivery."""
    if not config.ADMIN_USER_IDS or not message_id:
        return
    if not re.search('transfer|deal|bid|offer|talks|agreement|signing|contract|معامله|پیشنهاد|انتقال|قرارداد|مذاکر|توافق',
                     ' '.join(card_copy.source(item)) + ' ' + str(item.get('title') or ''), re.I):
        return
    markup = formatter.keyboard(key, config.PUBLISH_MODE, relevance=item.get('admin_relevance'))
    markup['inline_keyboard'].insert(-2, [{'text':compare(key, summary=True), 'callback_data':'desk:'+key}])
    tg.edit_markup(config.ADMIN_CHAT_ID, message_id, markup)
