"""Editable covers retain plain text and Telegram file IDs, never the image bytes."""

from datetime import datetime

import card_copy
import db
import editorial_reports
import formatter
import news_cards as cards
import news_digest
import sports_cards


def cover(row):
    item = row['payload']
    stamp = db.editorial_snapshot([item])
    title, detail, _ = card_copy.for_item(item)
    title = title or cards.translated_text(item)[0]
    return {'kind': 'cover', 'keys': [row['key']], 'title': title, 'subtitle': detail,
            'photo': row.get('preview_photo_id'), 'theme': 'red', 'font': 'cardv', 'snapshot': stamp}


def digest(cutoff, *, recent=False, theme='cream', font='cardv', story=True):
    rows = news_digest.select_stories(cutoff, recent=recent)
    if not rows:
        raise ValueError('خلاصه‌ای برای این بازه پیدا نشد.')
    date = cards.format_jalali(news_digest.local_time(cutoff).date())
    if recent:
        dates = [datetime.fromtimestamp(s['published'], cards.TEHRAN).date() for s in rows]
        date = ' تا '.join(cards.format_jalali(d) for d in sorted({min(dates), max(dates)}))
    stamp = db.editorial_snapshot([s['item'] for s in rows])
    entries = []
    for s in rows:
        title, detail, tag = card_copy.for_item(s['item'], s['category'])
        entries.append({'title': title or s['title'], 'subtitle': detail, 'tag': tag})
    return {'kind': 'digest', 'keys': [s['key'] for s in rows], 'entries': entries,
            'date': date, 'recent': recent, 'photo': rows[0]['preview_photo_id'],
            'theme': theme, 'font': font, 'story': story, 'snapshot': stamp}


def themes(payload):
    return news_digest.THEMES if payload['kind'] == 'digest' else cards.THEMES


def edit(payload, field, value):
    kind = payload['kind']
    if field == 'theme' and value in themes(payload):
        payload[field] = value
    elif field == 'font' and value in cards.FONTS:
        payload[field] = value
    elif field == 'ratio':
        payload['story'] = not payload.get('story')
    elif field == 'photo' and (kind in ('cover', 'digest') or payload.get('template') == 'quote') and value:
        payload['photo'] = value
        payload['uploaded'] = True
        if kind == 'digest':
            payload['theme'] = 'photo'
    elif field in ('title', 'subtitle') and kind in ('cover', 'digest'):
        if not value or len(value) > (70 if field == 'title' else 95):
            raise ValueError('تیتر را تا ۷۰ و زیرتیتر را تا ۹۵ نویسه بنویس.')
        entry = payload if kind == 'cover' else payload['entries'][0]
        entry[field] = '' if field == 'subtitle' and value == '-' else value
        entry['custom_' + field] = True
    else:
        raise ValueError('این تغییر برای کاور در دسترس نیست.')


def render(payload, items, tg):
    kind = payload['kind']
    theme = payload.setdefault('theme', 'red')
    font = payload.setdefault('font', 'cardv')
    story = payload.get('story', False)
    if kind == 'graphic':
        data = payload['data']
        badges = None
        if data.get('badges'):
            if not isinstance(data['badges'], list) or len(data['badges']) != 2:
                raise ValueError('دو نشان تیم را وارد کن.')
            badges = [cards._decode_photo(tg.download_preview_photo(b)) for b in data['badges']]
            if not all(badges):
                raise ValueError('نشان‌های تیم در دسترس نیستند.')
        title, rows = sports_cards.lines(payload['template'], data)
        payload['text'] = (f'<b>{formatter.esc(title)}</b>\n' + formatter.esc('\n'.join(rows))
                           + '\n\n' + editorial_reports.link({'url': data['source']}, 'منبع'))
        photo = None
        if payload.get('photo'):
            photo = cards._decode_photo(tg.download_preview_photo(payload['photo']))
            if photo is None:
                raise ValueError('عکس گوینده دریافت نشد. لطفاً دوباره بفرست.')
        return sports_cards.render(payload['template'], data, font, theme, story=story, badges=badges, photo=photo)
    item = items[0]
    photo = None
    if kind == 'cover' or theme == 'photo':
        if payload.get('photo'):
            photo = cards._decode_photo(tg.download_preview_photo(payload['photo']))
            if photo is None and payload.get('uploaded'):
                raise ValueError('عکس دریافت نشد. یک عکس دیگر بفرست.')
        if photo is None:
            photo = cards.load_photo(item, tg.fetch_image)
    if kind == 'digest':
        if theme == 'photo' and not photo:
            raise ValueError('عکس در دسترس نیست. طرح دیگری را انتخاب کن.')
        payload['text'] = '\n\n'.join(formatter.esc(row['title']) + '\n' + editorial_reports.link(source)
                                     for row, source in zip(payload['entries'], items))
        return news_digest.render(payload['entries'], payload['date'], cards.font_for_card(font),
                                  theme, photo, recent=payload['recent'], story=story)
    payload['text'] = formatter.build_caption(item, item['translated']) + '\n' + editorial_reports.link(item)
    return cards.render(photo, payload['title'], payload['subtitle'], cards.publication_date(item),
                        cards.font_for_card(font), theme, story=story, edits=payload)
