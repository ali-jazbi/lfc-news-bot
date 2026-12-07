"""Select saved stories and render the admin digest card."""

from datetime import datetime
from io import BytesIO
import json
import re

from PIL import Image, ImageDraw

import db
import card_copy
import digest_topics
import news_cards
from news_cards import TEHRAN
import news_policy
import source_policy


FONT_ACTIONS = {'digestv': ('cardv', 'وزیرمتن'), 'digesty': ('cardy', 'یکان‌بخ')}
THEMES = {'photo': 'عکس خبر اول', 'cream': 'گرافیکی کرم', 'maroon': 'گرافیکی زرشکی'}


class EmptyDigest(news_cards.CardError):
    pass


def recent_keyboard(cutoff):
    return {'inline_keyboard': [[{'text': 'بله، از ۱۰ خبر اخیر', 'callback_data': f'digest_recent:r{cutoff}'}]]}


def font_keyboard(cutoff, *, recent=False):
    key = f'r{cutoff}' if recent else cutoff
    return {'inline_keyboard': [[
        {'text': label, 'callback_data': f'{action}:{key}'}
        for action, (_, label) in FONT_ACTIONS.items()
    ]]}


def theme_keyboard(action, cutoff, *, recent=False):
    key = f'r{cutoff}' if recent else cutoff
    return {'inline_keyboard': [[
        {'text': label, 'callback_data': f'{action}_{theme}:{key}'}
        for theme, label in THEMES.items()
    ]]}


def local_time(cutoff):
    return datetime.fromtimestamp(cutoff / 1000, TEHRAN)


def select_stories(cutoff, *, recent=False):
    local = local_time(cutoff)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    end = cutoff / 1000
    stories = []
    for row in db.digest_rows(0 if recent else start, end):
        item = json.loads(row['payload'])
        published = news_policy.publication_time(item)
        if published is None or published > end or (not recent and published < start) or item.get('source') == 'sample':
            continue
        if source_policy.disabled_reason(item):
            continue
        translation = item.get('translated') or {}
        title, subtitle = news_cards.translated_text(item)
        if not re.search(r'[آ-غف-ی]', title) or translation.get('provider') == 'raw':
            continue
        try:
            analysis = json.loads(row['analysis'] or '{}')
        except ValueError:
            analysis = {}
        if not isinstance(analysis, dict):
            analysis = {}
        if (item.get('admin_relevance') == 'unrelated' or (item.get('admin_relevance') != 'related' and
                (analysis.get('relevance') is False or analysis.get('category') == 'irrelevant'
                 or analysis.get('decision') == 'reject' or item.get('editorial_decision') in ('hold', 'reject')))):
            continue
        score = analysis.get('importance')
        if not isinstance(score, (int, float)) or not 1 <= score <= 10:
            score = 8 if translation.get('importance') == 'high' else 5
        category = analysis.get('category')
        if not isinstance(category, str):
            category = None
        stories.append({'item': item, 'title': title, 'subtitle': subtitle, 'preview_photo_id': row['preview_photo_id'],
                        'published': published, 'rank': (score, row['status'] == db.STATUS_PUBLISHED, published),
                        'category': category, 'url': row['canonical_url'], 'story_key': row['story_key']})

    groups = []
    limit = 10 if recent else 4
    for story in sorted(stories, key=lambda entry: entry['published' if recent else 'rank'], reverse=True):
        story['topics'] = digest_topics.fingerprint(story['item'], story['title'], story['subtitle'],
                                                  story['category'], story['url'], story['story_key'])
        for i, (anchor, best) in enumerate(groups):
            if digest_topics.same_topic(anchor, story) or (best is not anchor and digest_topics.same_topic(best, story)):
                if story['rank'] > best['rank']:
                    groups[i] = (anchor, story)
                break
        else:
            if len(groups) == limit:
                break
            groups.append((story, story))
    return sorted((best for _, best in groups), key=lambda story: story['rank'], reverse=True)[:4]


def render(stories, date, font_path, theme, photo=None, *, recent=False):
    count = len(stories)
    rows_end = 1192
    if theme == 'photo':
        rows_top = {1: 760, 2: 650, 3: 527, 4: 344}[count]
        header_top = rows_top - 180
        canvas = Image.new('RGB', news_cards.SIZE, '#111013')
        cover = news_cards._picture(photo if photo is not None else news_cards.graphic_backdrop('black'),
                                    (1080, rows_top), '#111013', 0.22, 255, centering=(0.6, 0))
        canvas.paste(cover, (0, 0))
        ink, muted, accent, rule, logo = '#fff9f3', '#e1d6d2', '#ffc5c0', '#524344', 'cream'
    else:
        canvas = news_cards.graphic_backdrop(theme)
        ink, muted, accent, rule, logo, panel, lead = {
            'cream': ('#24191b', '#514046', '#a3132b', '#ae9895', 'red', '#f4ebe1', '#fcf3e8'),
            'maroon': ('#fffbf2', '#f0d8d7', '#ffc3ad', '#a86b74', 'cream', '#431728', '#562035'),
        }[theme]
        header_top, rows_top = 110, 343
        if count == 1:
            rows_top, rows_end = 468, 1012

    row_height = (rows_end - rows_top) // count

    draw = ImageDraw.Draw(canvas)
    if theme == 'photo':
        draw.rectangle((0, 1337, 1079, 1349), fill='#db1222')
    else:
        draw.line((72, 85, 1008, 85), fill=rule, width=2)
        draw.line((72, 302, 1008, 302), fill=rule, width=2)
        draw.rectangle((72, rows_top, 1008, rows_top + row_height * len(stories)), fill=panel, outline=rule)
        draw.rectangle((73, rows_top + 1, 1007, rows_top + row_height - 1), fill=lead)
        draw.rectangle((1004, rows_top + 1, 1007, rows_top + row_height - 1), fill=accent)

    def text(x, y, value, font, color):
        draw.text((x, y), news_cards._shaped(value), fill=color, font=font, anchor='rt', **news_cards.RTL_LAYOUT)

    date_font = news_cards._font(font_path, 31, 620)
    header_font = news_cards._font(font_path, 91, 900)
    tag_font = news_cards._font(font_path, 27, 780)
    if recent and theme == 'photo':
        draw.text((72, 1272), news_cards._shaped(date), font=date_font, fill=muted,
                  anchor='lm', **news_cards.RTL_LAYOUT)
    else:
        text(1008, header_top, date, date_font, '#fff4e9' if theme == 'photo' else muted)
    heading = 'خلاصهٔ خبرهای اخیر' if recent else 'خلاصهٔ خبرهای امروز'
    text(1008, header_top + 49, heading, header_font, ink)

    tag_x = 978
    tag_width = max(tag_font.getlength(news_cards._shaped(s['tag']), **news_cards.RTL_LAYOUT) for s in stories)
    title_x = tag_x - int(tag_width + 24) if tag_width else tag_x
    width = title_x - 94
    for index, story in enumerate(stories):
        y = rows_top + index * row_height
        if index or theme == 'photo':
            draw.line((72, y, 1008, y), fill=rule)
        tag = story['tag']
        sizes = (54, 48, 42, 37, 34) if count <= 2 else (42, 38, 34, 32)
        heading_font, headings = news_cards.headline_layout(story['title'], font_path, width, sizes, 800,
                                                           prefer_single_line=True)
        summary_font, details = news_cards._summary_layout(story['subtitle'], story['title'], font_path, width,
                                                          (34, 32, 30, 27) if count <= 2 else (29, 27, 25),
                                                          prefer_single_line=True)
        lines = [(s, heading_font, ink) for s in headings] + [(s, summary_font, muted) for s in details]
        heights = [draw.textbbox((0, 0), news_cards._shaped(s), font=f, anchor='rt',
                                 **news_cards.RTL_LAYOUT)[3] for s, f, _ in lines]
        detail_gap = 28 if count == 4 else 36
        gaps = [detail_gap if i == len(headings) - 1 and details else 5 for i in range(len(lines) - 1)]
        top = y + (row_height - sum(heights) - sum(gaps)) // 2
        if tag:
            draw.rectangle((990, top, 993, top + 25), fill='#db1222' if theme == 'photo' else accent)
            text(tag_x, top, tag, tag_font, accent)
        for i, (line, font, color) in enumerate(lines):
            text(title_x, top, line, font, color)
            top += heights[i] + (gaps[i] if i < len(gaps) else 0)

    draw.line((72, 1212, 1008, 1212), fill=rule, width=2)
    with Image.open(news_cards.ASSETS / f'logo-{logo}.png') as mark:
        mark = mark.resize((216, round(mark.height * 216 / mark.width)), Image.Resampling.LANCZOS)
        canvas.paste(mark, (792, 1235), mark)
    output = BytesIO()
    canvas.save(output, format='JPEG', quality=94, subsampling=0)
    return output.getvalue()


def build_digest(cutoff, action, theme, fetch_image, *, recent=False, download_preview=None):
    stories = select_stories(cutoff, recent=True) if recent else select_stories(cutoff)
    if not stories:
        raise EmptyDigest('خبر فارسی قابل استفاده‌ای در بازهٔ انتخاب‌شده پیدا نشد.')
    font = news_cards.font_for_card(FONT_ACTIONS[action][0])
    photo = None
    if theme == 'photo':
        lead = stories[0]
        if download_preview and lead.get('preview_photo_id'):
            photo = news_cards._decode_photo(download_preview(lead['preview_photo_id']))
        if photo is None:
            photo = news_cards.load_photo(lead['item'], fetch_image)
        if photo is None:
            raise news_cards.CardError('عکس خبر اول در دسترس نیست. دوباره تلاش کن یا یکی از طرح‌های گرافیکی را انتخاب کن.')
    if recent:
        dates = {datetime.fromtimestamp(story['published'], TEHRAN).date() for story in stories}
        date = ' تا '.join(news_cards.format_jalali(day) for day in sorted({min(dates), max(dates)}))
    else:
        date = news_cards.format_jalali(local_time(cutoff).date(), '%A %d %B %Y')
    cards = []
    for story in stories:
        title, detail, tag = card_copy.for_item(story['item'], story.get('category'))
        cards.append({'title': title or story['title'], 'subtitle': detail, 'tag': tag})
    return render(cards, date, font, theme, photo, recent=recent)
