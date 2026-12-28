"""Telegram editorial desk. Public sends only run from a versioned approval button."""

import json
import re
import time

import bot_update
import card_copy
import config
import cover_editor
import db
import diagnostics
import editorial_copy as copy
import editorial_reports as reports
import formatter
import matchday
import sports_flow
import news_cards
import source_policy
import sports_cards
from telegram_api import REJECTED, preview_photo_id


STALE = 'این نسخه دیگر فعال نیست. آخرین پیش‌نمایش را بررسی کن.'
DENIED = 'فقط مدیر مجاز در گفت‌وگوی مدیریت می‌تواند این کار را انجام دهد.'
VISUAL = ('cover', 'digest', 'graphic')
COMMANDS = {'/press', '/archive', '/tier', '/suggestions', '/graphic', '/matchday', '/diagnose',
            '/cover', '/desk', '/title', '/subtitle', '/photo', '/digeststory'}


def authorized(user, chat):
    return (bool(config.ADMIN_CHAT_ID) and str(chat) == str(config.ADMIN_CHAT_ID)
            and type(user) is int and user > 0
            and user in config.ADMIN_USER_IDS)


def source(key):
    row = db.get(key)
    if not row or row['status'] not in ('sent_admin', 'pending_admin', 'approved', 'published'):
        raise ValueError('این خبر دیگر برای بازبینی در دسترس نیست.')
    item = row['payload']
    tr = item.get('translated') or {}
    if (item.get('admin_relevance') == 'unrelated' or source_policy.disabled_reason(item)
            or not reports.link(item) or tr.get('provider') == 'raw'
            or not re.search(r'[آ-غف-ی]', ' '.join(card_copy.source(item)))):
        raise ValueError('خبر باید متن فارسی و پیوند معتبر از منبع فعال داشته باشد.')
    return row


def validate(payload):
    items = [source(key)['payload'] for key in payload['keys']]
    if payload.setdefault('target', config.channel_target()) != config.channel_target():
        raise ValueError('کانال مقصد تغییر کرده است. پیش‌نمایش تازه بساز.')
    stamp = db.editorial_snapshot(items)
    if payload.setdefault('snapshot', stamp) != stamp:
        raise ValueError('متن یا منبع خبر تغییر کرده است. پیش‌نمایش تازه بساز.')
    if payload['kind'] in ('match', 'graphic'):
        data = payload['data']
        sports_cards.verify(data, predicted=payload.get('template') == 'xi' and data.get('predicted') is True)
    return items


def attach_editor(tg, owner, chat, payload, sent):
    """Keep the original image-only response. Review the caption before enabling publication."""
    if not preview_photo_id(sent) or not authorized(owner, chat) or bot_update.paused():
        return
    try:
        validate(payload)
    except ValueError:
        return  # A standalone card from an unavailable source is still usable offline.
    payload['image_only'] = True
    token = db.create_draft(owner, chat, payload)
    row = db.draft(owner, chat, token=token)
    if row and db.revise_draft(row, payload, sent['message_id']):
        tg.edit_markup(chat, sent['message_id'], keyboard(row, payload))


def keyboard(row, payload):
    prefix = f"ed:{row['id']}:{row['version']+1}:"

    def buttons(options):
        return [{'text': label, 'callback_data': prefix+value} for value, label in options]

    kind = payload['kind']
    rows = []
    if kind == 'sports_form':
        options = [('sport_' + key, label) for key, label in payload['options'].items()]
        rows = [buttons(options[i:i+2]) for i in range(0, len(options), 2)]
        if payload.get('action'):
            rows.append(buttons([('sport_back', 'بازگشت به فهرست')]))
    elif kind == 'press':
        chosen = payload['sections']
        rows = [buttons([(sec, ('✓ ' if sec in chosen else '')+title)]) for sec,title in copy.SECTIONS.items()]
        rows.append(buttons([('build', 'ساخت پیش‌نویس')]))
    elif kind == 'proposal':
        rows = [buttons([('accept', 'تأیید این اصلاح')])]
    else:
        if kind in VISUAL:
            rows.append(buttons([('cardv', 'وزیرمتن'), ('cardy', 'یکان‌بخ'),
                                 ('ratio', 'پست ۴:۵' if payload.get('story') else 'استوری ۹:۱۶')]))
            rows.append(buttons(cover_editor.themes(payload).items()))
            if kind != 'graphic':
                rows.append(buttons([('title', 'تغییر تیتر'), ('subtitle', 'زیرتیتر'), ('photo', 'تغییر عکس')]))
            elif payload['template'] == 'quote':
                rows.append(buttons([('photo', 'عکس گوینده')]))
        if kind in ('rewrite', 'desk'):
            styles = list(copy.STYLES.items())
            rows.extend([buttons(styles[:3]), buttons(styles[3:])])
            if kind == 'desk' and payload.get('parent'):
                rows.append(buttons([('update', 'پیش‌نمایش خبر تکمیلی')]))
        if payload.get('image_only'):
            rows.append(buttons([('review', 'پیش‌نمایش انتشار همراه خبر')]))
        elif kind != 'desk':
            rows.append(buttons([('publish', 'انتشار در کانال')]))
            if payload.get('parent'):
                rows.append(buttons([('reply', 'انتشار در پاسخ به پست قبلی')]))
        if 'fixture' in payload and kind in ('graphic', 'match'):
            rows.append(buttons([('next_event', 'گزارش بعدی بازی')]))
    return {'inline_keyboard': rows}


def preview(tg, owner, chat, payload, row=None):
    items = validate(payload)
    payload.pop('image_only', None)
    kind = payload['kind']
    blob = cover_editor.render(payload, items, tg) if kind in VISUAL else None
    if row is None:
        token = db.create_draft(owner, chat, payload)
        row = db.draft(owner, chat, token=token)
    if not row or bot_update.paused():
        raise ValueError(STALE)
    kb = keyboard(row, payload)
    text = payload['text']
    if blob:
        sent = tg.upload_photo(chat, blob, caption=text if len(text) <= 950 else None,
                               silent=True, reply_markup=kb if len(text) <= 950 else None)
        if not sent or not preview_photo_id(sent):
            tg.send_message(chat, text, silent=True)
            raise ValueError('عکس ارسال نشد. متن را برای بررسی فرستادم.')
        payload['file'] = preview_photo_id(sent)
        if len(text) > 950:
            sent = tg.send_message(chat, text, silent=True, reply_to=sent['message_id'], reply_markup=kb)
    else:
        sent = tg.send_message(chat, text, silent=True, reply_markup=kb)
    if not sent:
        raise ValueError('ارسال پیش‌نمایش ناموفق بود. نسخهٔ قبلی تغییر نکرد.')
    if not db.revise_draft(row, payload, sent['message_id']):
        raise ValueError(STALE)


def _open(kind, key):
    row = source(key)
    if kind == 'cover':
        return cover_editor.cover(row)
    comparison, parent = reports.compare(key)
    return {'kind': 'desk', 'keys': [key], 'text': comparison, 'parent': parent,
            'snapshot': db.editorial_snapshot([row['payload']])}


def publish(tg, row, reply, send):
    payload = row['payload']
    if payload.get('image_only') or payload['kind'] not in (*VISUAL, 'roundup', 'rewrite', 'match'):
        raise ValueError(STALE)
    target = config.channel_target()
    if not target or str(target) == str(config.ADMIN_CHAT_ID) or bot_update.paused():
        raise ValueError('ارسال به کانال در دسترس نیست.')
    items = validate(payload)
    key = payload['keys'][0] if payload['kind'] in ('cover', 'rewrite') else None
    parent_id = None
    if reply:
        parent = payload.get('parent')
        if not key or not parent or reports.compare(key)[1] != parent:
            raise ValueError('پست مرجع دیگر مشخص نیست.')
        parent_id = db.publication(parent, target)
        if not parent_id:
            raise ValueError('شناسهٔ پست قبلی در دسترس نیست.')
    if payload['kind'] in VISUAL:
        if not payload.get('file'):
            raise ValueError('عکس پیش‌نمایش موجود نیست.')
        media = {'image': payload['file'], 'require_photo': True}
    else:
        media = items[0] if key else {}
    if 'fixture' in payload and payload['fixture'] != matchday.identity(matchday.state()):
        raise ValueError('بازی یا وضعیت آن تغییر کرده است. آخرین گزارش را بررسی کن.')
    if not db.claim_publication(key, target, row):
        raise ValueError(STALE)
    result = None
    try:
        result = send(target, payload['text'], media, reply_to=parent_id)
    except Exception:
        pass
    confirmed = db.finish_publication(key, result, row, rejected=result is REJECTED)
    if result is REJECTED:
        raise ValueError('تلگرام ارسال را رد کرد. پیش‌نویس را بررسی و دوباره تأیید کن.')
    if not confirmed:
        raise ValueError('ارسال تأیید نشد. پیش از هر اقدام، کانال را بررسی کن.')
    tg.edit_markup(row['chat'], row['preview'], {'inline_keyboard': []})


def sports_reply(m):
    reply = m.get('reply_to_message') or {}
    if not reply.get('message_id'):
        return False
    markup = reply.get('reply_markup') or {}
    if any(':sport_' in button.get('callback_data', '') for line in markup.get('inline_keyboard', [])
           for button in line):
        return True
    owner, chat = m.get('from', {}).get('id'), m.get('chat', {}).get('id')
    if authorized(owner, chat):
        row = db.draft(owner, chat, preview=reply['message_id'])
        return row and row['payload']['kind'] == 'sports_form'
    return False


def sports_step(tg, row, choice):
    payload = row['payload']
    owner, chat = row['owner'], row['chat']
    validate(payload)
    sports_flow.check(payload)
    if choice != 'back' and choice not in payload['options']:
        raise ValueError(STALE)
    current = None
    if choice == 'stop':
        if not db.revise_draft(row, dict(kind='closed', keys=[]), row['preview']):
            raise ValueError(STALE)
        matchday.save({})
        tg.send_message(chat, 'پوشش بازی تمام شد.')
        return
    if choice == 'reactions':
        current_match = matchday.state()
        payload = copy.roundup('', match=current_match)
        payload['fixture'] = matchday.identity(current_match)
    elif choice == 'confirm':
        action = payload['action']
        data = dict(payload['data'], verified=True)
        if action == 'transfer':
            data['official'] = True
        if payload['mode'] == 'matchday':
            if action in ('homegoal', 'awaygoal'):
                action = 'goal'
            current, result = matchday.advance(action, data)
        else:
            result = dict(kind='graphic', template=action, keys=[], data=data)
        if payload.get('photo'):
            result['photo'] = payload['photo']
        for key in ('keys', 'snapshot', 'target'):
            result[key] = payload[key]
        payload = result
    else:
        payload = sports_flow.select(payload, choice)
    preview(tg, owner, chat, payload, row)
    if current:
        matchday.save(current)


def callback(tg, cq, action, args, send):
    chat = cq['message']['chat']['id']
    owner = cq['from']['id']
    mid = cq['message']['message_id']
    if action != 'ed':
        preview(tg, owner, chat, _open(action, args))
        return
    token, _, rest = args.partition(':')
    version, _, choice = rest.partition(':')
    row = db.draft(owner, chat, token=token)
    if not row or str(row['version']) != version or mid != row['preview']:
        raise ValueError(STALE)
    payload = row['payload']
    kind = payload['kind']
    if kind == 'sports_form':
        if not choice.startswith('sport_'):
            raise ValueError(STALE)
        return sports_step(tg, row, choice[6:])
    if choice == 'next_event' and 'fixture' in payload and kind in ('graphic', 'match'):
        return preview(tg, owner, chat, sports_flow.menu('matchday'))
    if choice in ('publish', 'reply'):
        publish(tg, row, choice == 'reply', send)
        return
    if kind == 'press':
        selected = payload['sections']
        if choice in copy.SECTIONS:
            if choice in selected:
                selected.remove(choice)
            else:
                selected.append(choice)
        elif choice == 'build' and selected:
            payload = copy.roundup(payload['query'], selected)
        else:
            raise ValueError('دست‌کم یک بخش را انتخاب کن.')
    elif kind == 'proposal' and choice == 'accept':
        copy.accept(payload['id'])
        tg.edit_markup(chat, mid, {'inline_keyboard': []})
        tg.send_message(chat, 'این اصلاح در بازنویسی‌های بعدی اعمال می‌شود.')
        return
    elif kind == 'desk' and choice == 'update' and payload.get('parent'):
        item = validate(payload)[0]
        parent = payload['parent']
        target = config.channel_target()
        mid = db.publication(parent, target)
        if not mid or reports.compare(payload['keys'][0])[1] != parent:
            raise ValueError(STALE)
        link = reports.channel_link(target, mid)
        caption = formatter.build_caption(item, item['translated'])
        payload.update(kind='rewrite', text=f'<b>خبر تکمیلی</b>\n{caption}\n\n<a href="{link}">گزارش قبلی کانال</a>')
    elif kind in ('desk', 'rewrite') and choice in copy.STYLES:
        item = validate(payload)[0]
        payload.update(kind='rewrite', text=copy.rewrite(item, choice))
    elif kind in VISUAL:
        if choice in ('title', 'subtitle', 'photo'):
            what = {'title': 'تیتر جدید', 'subtitle': 'زیرتیتر جدید', 'photo': 'عکس جدید'}[choice]
            tg.send_message(chat, f'{what} را در پاسخ به همین کاور با /{choice} بفرست.',
                            reply_to=mid, silent=True)
            return
        if choice == 'review' and payload.get('image_only'):
            preview(tg, owner, chat, payload, row)
            return
        field = 'ratio' if choice == 'ratio' else 'font' if choice in news_cards.FONTS else 'theme'
        cover_editor.edit(payload, field, choice)
    else:
        raise ValueError(STALE)
    preview(tg, owner, chat, payload, row)


def command(tg, m, cmd, args):
    chat, owner = m['chat']['id'], m['from']['id']
    reply = (m.get('reply_to_message') or {}).get('message_id')
    row = None
    current = None
    if cmd == '/diagnose':
        tg.send_message(chat, diagnostics.diagnose())
        return
    if cmd == '/tier':
        tiers = reports.ratings(args)
        tg.send_message(chat, '\n'.join(f'@{k} · {v}' for k,v in list(tiers.items())[:50])
                        or 'رتبه‌ای ثبت نشده است. /tier @handle 1')
        return
    if cmd == '/suggestions':
        suggestions = copy.suggestions()
        if not suggestions:
            tg.send_message(chat, 'هنوز اصلاح تکرارشده‌ای در دو خبر متفاوت پیدا نشد.')
        for s in suggestions:
            preview(tg, owner, chat, dict(kind='proposal', keys=[], id=s['id'],
                                          text=f"جایگزینی «{s['original']}» با «{s['replacement']}»"))
        return
    if cmd == 'sports_reply':
        row = db.draft(owner, chat, preview=reply)
        if not row or row['payload']['kind'] != 'sports_form':
            raise ValueError(STALE)
        payload = sports_flow.receive(row['payload'], args, preview_photo_id(m))
    elif cmd == '/matchday' and args in ('reactions', 'جمع‌بندی واکنش‌ها', 'واکنش‌ها'):
        current_match = matchday.state()
        if not current_match or current_match['phase'] < 6:
            raise ValueError('ابتدا نتیجهٔ نهایی را ثبت کن.')
        payload = copy.roundup('', match=current_match)
        payload['fixture'] = matchday.identity(current_match)
    elif cmd == '/press':
        payload = dict(kind='press', keys=[], query=args, sections=[], text='بخش‌های مرور مطبوعات را انتخاب کن.')
    elif cmd == '/archive':
        payload = copy.roundup(args)
    elif cmd in ('/desk','/cover'):
        key = args or (db.get_by_admin_msg(reply) or {}).get('key')
        payload = _open(cmd[1:], key)
    elif cmd == '/digeststory':
        payload = cover_editor.digest(time.time_ns()//1_000_000, recent=args == 'recent')
    elif cmd in ('/photo', '/title', '/subtitle'):
        row = db.draft(owner, chat, preview=reply)
        if not row:
            raise ValueError(STALE)
        payload = row['payload']
        cover_editor.edit(payload, cmd[1:], preview_photo_id(m) if cmd == '/photo' else args)
    elif cmd in ('/graphic', '/matchday'):
        parts = args.split(maxsplit=1)
        if cmd == '/matchday' and args == 'off':
            matchday.save({})
            tg.send_message(chat, matchday.status())
            return
        if len(parts) != 2 or not parts[1].startswith('{'):
            item = db.get_by_admin_msg(reply)
            if item:
                key = item['key']
                payload = sports_flow.menu(cmd[1:], source(key)['payload']['url'], [key])
            else:
                payload = sports_flow.menu(cmd[1:])
            if args:
                payload = sports_flow.shortcut(payload, args, preview_photo_id(m))
            return preview(tg, owner, chat, payload)
        try:
            data = json.loads(parts[1])
        except (ValueError, RecursionError):
            raise ValueError('ساختار JSON را بررسی کن.') from None
        if not isinstance(data, dict):
            raise ValueError('اطلاعات را به شکل یک شیء JSON بفرست.')
        if cmd == '/matchday':
            current, payload = matchday.advance(parts[0], data)
        else:
            payload = dict(kind='graphic', template=parts[0], keys=[], data=data)
        if payload.get('template') == 'quote' and m.get('photo'):
            payload['photo'] = preview_photo_id(m)
    else:
        return
    preview(tg, owner, chat, payload, row)
    if current:
        matchday.save(current)
