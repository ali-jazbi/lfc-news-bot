"""Render an admin-requested card from the news already stored by the bot."""

from datetime import datetime
from io import BytesIO
from pathlib import Path
import re
from zoneinfo import ZoneInfo

import arabic_reshaper
from bidi.algorithm import get_display
from persiantools.jdatetime import JalaliDate
from PIL import Image, ImageDraw, ImageFont, ImageOps, features

import formatter
import card_copy
import news_policy


SIZE = (1080, 1350)
STORY_SIZE = (1080, 1920)
THEMES = {'black': 'مشکی', 'red': 'قرمز', 'cream': 'کرم'}
ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / 'assets' / 'news-cards'
FONTS = {
    'cardv': ASSETS / 'Vazirmatn.ttf',
    'cardy': ASSETS / 'YekanBakh.ttf',
}
RTL_LAYOUT = {'direction': 'rtl', 'language': 'fa'} if features.check('raqm') else {}
FA_DIGITS = str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹')
TEHRAN = ZoneInfo('Asia/Tehran')


class CardError(Exception):
    pass


def theme_keyboard(key, font_action):
    return {'inline_keyboard': [[
        {'text': label, 'callback_data': f'{font_action}_{name}:{key}'}
        for name, label in THEMES.items()
    ]]}


def _clean(text):
    text = formatter.plain(text)
    text = re.sub(r'[\U0001F000-\U0001FAFF\u2600-\u27BF\ufe0f◎◉▪●□]', '', text)
    return ' '.join(text.split()).translate(FA_DIGITS)


def format_jalali(date, fmt='%d %B %Y'):
    return JalaliDate(date, locale='fa').strftime(fmt).translate(FA_DIGITS)


def publication_date(item):
    stamp = news_policy.publication_time(item)
    return format_jalali(datetime.fromtimestamp(stamp, TEHRAN).date()) if stamp is not None else ''


def _shaped(text):
    if RTL_LAYOUT:
        return text
    return get_display(arabic_reshaper.reshape(text), base_dir='R')


def _font(path, size, weight):
    font = ImageFont.truetype(str(path), size)
    axes = font.get_variation_axes()
    requested = {b'Weight': weight, b'Width': 100}
    positions = [max(axis['minimum'], min(requested.get(axis['name'], axis['default']), axis['maximum']))
                 for axis in axes]
    font.set_variation_by_axes(positions)
    return font


def _title_lines(text, font, width):
    def measure(line):
        return font.getlength(_shaped(line), **RTL_LAYOUT)

    if measure(text) <= width:
        return [text]
    words = text.split()
    pairs = [(' '.join(words[:split]), ' '.join(words[split:])) for split in range(1, len(words))]
    best = min(pairs, key=lambda pair: max(map(measure, pair)), default=(text, ''))
    return [line for line in best if line] if all(measure(line) <= width for line in best) else []


def _without_ellipsis(text):
    return ' '.join(re.sub(r'\.{2,}|…+', ' ', text).split())


def _layout_parts(parts, fonts, width, prefer_single_line):
    if prefer_single_line:
        text = ' '.join(parts)
        for font in fonts:
            if font.getlength(_shaped(text), **RTL_LAYOUT) <= width:
                return font, [text]
    for font in fonts:
        if len(parts) == 1:
            lines = _title_lines(parts[0], font, width)
            if lines:
                return font, lines
        elif all(font.getlength(_shaped(part), **RTL_LAYOUT) <= width for part in parts):
            return font, list(parts)
    return fonts[-1], []


def headline_layout(title, font_path, width, sizes, weight, *, prefer_single_line=False):
    title = _without_ellipsis(_clean(title))
    words = title.split()
    candidates = [title] if len(title) <= 240 else []
    candidates.extend(part.strip() for part in re.split(r'[؛:!?؟]|[،.]\s', title[:1200])
                      if 8 <= len(part.strip()) <= 150)
    fonts = [_font(font_path, size, weight) for size in sizes]
    for candidate in candidates:
        if not candidate:
            continue
        font, lines = _layout_parts((candidate,), fonts, width, prefer_single_line)
        if lines:
            return font, lines
    font = fonts[-1]
    # A legacy headline can be a whole paragraph. Keep a contiguous excerpt.
    lines = []
    for word in words[:40]:
        current = (lines[-1] + ' ' + word) if lines else word
        if font.getlength(_shaped(current), **RTL_LAYOUT) <= width:
            if lines:
                lines[-1] = current
            else:
                lines.append(current)
        elif len(lines) == 1 and font.getlength(_shaped(word), **RTL_LAYOUT) <= width:
            lines.append(word)
        else:
            break
    return font, lines


def _summary_layout(body, title, font_path, width, sizes=(34, 32, 30), *, prefer_single_line=False):
    body = re.sub(r'<br\s*/?>|</(?:p|li|blockquote)>', '\n', body or '', flags=re.I)
    paragraphs = [_clean(line) for line in body.splitlines()]
    paragraphs = [line for line in paragraphs if line]

    stats = []
    for index, line in enumerate(paragraphs):
        match = re.fullmatch(r'[^\w]*([\d]+(?:[٫.,،][\d]+)?[%٪]?)\s*[-–—:]\s*(.+)', line)
        if match and not re.search(r'\.{2,}|…', line):
            stats.append((index, match[1], match[2]))

    candidates = []
    if len(stats) == len(paragraphs) == 1:
        candidates.append((paragraphs[0],))
    if len(stats) >= 2 and stats[1][0] == stats[0][0] + 1:
        start, value, first = stats[0]
        _, second_value, second = stats[1]
        if start and paragraphs[start - 1].endswith(':'):
            label = _without_ellipsis(paragraphs[start - 1])
            details = (f'{first} و {second}، هرکدام {value}' if value == second_value
                       else f'{first} {value}، {second} {second_value}')
            candidates.append((label, details))

    stat_indices = {entry[0] for entry in stats}
    sentences = [line for i, paragraph in enumerate(paragraphs) if i not in stat_indices
                 for line in re.split(r'(?<=[.!؟؛…])\s+', paragraph)
                 if line.strip(' .!؟؛:') != title.strip(' .!؟؛:') and not line.endswith(':')
                 and not re.search(r'\.{2,}|…', line)]
    if len(sentences) >= 2:
        candidates.append((' '.join(sentences[:2]),))
    candidates.extend((sentence,) for sentence in sentences[:6])
    for sentence in sentences[:6]:
        clauses = re.split(r'؛\s*|[،,]\s+(?=اما |ولی |با این حال )', sentence)
        if len(clauses) > 1:
            candidates.extend((clause.strip(),) for clause in clauses if len(clause.split()) >= 4)

    fonts = [_font(font_path, size, 500) for size in sizes]
    for candidate in candidates:
        if sum(map(len, candidate)) > 250:
            continue
        font, lines = _layout_parts(candidate, fonts, width, prefer_single_line)
        if lines:
            return font, lines
    return fonts[0], []


def _picture(photo, size, color, fade_start, opacity, *, centering=(0.60, 0.50)):
    photo = ImageOps.fit(photo, size, centering=centering)
    height = size[1]
    fade = Image.new('L', (1, height))
    fade.putdata([round(opacity * max(0, (y / (height - 1) - fade_start) / (1 - fade_start)) ** 1.7)
                  for y in range(height)])
    return Image.composite(Image.new('RGB', size, color), photo, fade.resize(size))


def graphic_backdrop(theme, size=SIZE):
    asset = 'cream' if theme == 'cream' else 'maroon'
    with Image.open(ASSETS / f'digest-{asset}.jpg') as image:
        image = ImageOps.fit(image, size)
        if theme == 'black':
            return ImageOps.colorize(image.convert('L'), '#101014', '#786368')
        return image.convert('RGB')


def check_edits(edits, headings, details):
    for field, lines in (('title', headings), ('subtitle', details)):
        if edits and edits.get('custom_' + field) and edits[field]:
            if not lines or _clean(edits[field]) != ' '.join(lines):
                raise CardError('متن کامل روی کارت جا نمی‌شود. متن کوتاه‌تر یا قلم دیگری را امتحان کن.')


def render(photo, title, subtitle, date, font_path, theme, *, story=False, edits=None):
    size = STORY_SIZE if story else SIZE
    shift = size[1] - SIZE[1] - (160 if story else 0)
    dark = '#0e0e10'
    background, accent, ink, muted, rule, logo = {
        'black': (dark, '#d90b16', '#fffaf4', '#e6deda', '#514746', 'cream'),
        'red': ('#960e21', '#710b1c', '#fffaf4', '#fff0e8', '#d56d79', 'block'),
        'cream': ('#f3eee4', '#c71621', '#181415', '#514444', '#bcada3', 'red'),
    }[theme]
    text_rise = 56 if theme == 'black' else 0
    if photo is None:
        text_rise = 375
    text_rise -= shift if photo is not None else shift // 2
    title_font, lines = headline_layout(title, font_path, 936, (80, 72, 64, 54), 860, prefer_single_line=True)
    summary_font, summary_lines = _summary_layout(subtitle, title, font_path, 936, prefer_single_line=True)
    check_edits(edits, lines, summary_lines)
    title_line_height, summary_line_height = 106, 51
    summary_top = 1166 - summary_line_height * max(0, len(summary_lines) - 1) - text_rise
    last_line_y = summary_top - 44 if summary_lines else 1170 - text_rise
    title_rows = [(_shaped(line), last_line_y - title_line_height * (len(lines) - 1 - i))
                  for i, line in enumerate(lines)]
    title_top = min((y + title_font.getbbox(line, anchor='rb', **RTL_LAYOUT)[1]
                     for line, y in title_rows), default=last_line_y)

    canvas = Image.new('RGB', size, background) if photo is not None else graphic_backdrop(theme, size)
    fade_start, opacity = {'black': (0.30, 255), 'red': (0.47, 192), 'cream': (0.72, 118)}[theme]
    panel_top = title_top - 74
    if photo is not None:
        inset = 27 if theme == 'cream' else 0
        photo_bottom = {'black': title_top + 233, 'red': panel_top + 91, 'cream': title_top - 64}[theme]
        photo_size = (SIZE[0] - inset * 2, photo_bottom - inset)
        canvas.paste(_picture(photo, photo_size, dark, fade_start, opacity, centering=(0.60, 0)), (inset, inset))
    draw = ImageDraw.Draw(canvas)
    if theme == 'black':
        draw.rectangle((0, size[1]-13, 1080, size[1]), fill=accent)
    elif theme == 'red' and photo is not None:
        panel_size = (1080, size[1] - panel_top)
        gradient = Image.linear_gradient('L').transpose(Image.Transpose.ROTATE_90).resize(panel_size)
        panel = ImageOps.colorize(gradient, accent, '#a50b21')
        mask = Image.new('L', panel_size)
        ImageDraw.Draw(mask).polygon([(0, 57), (1079, 0), (1079, panel.height), (0, panel.height)], fill=255)
        canvas.paste(panel, (0, panel_top), mask)
    elif theme == 'cream' and photo is not None:
        edge = photo_bottom - 1
        draw.rectangle((27, edge - 6, 1052, edge), fill=accent)

    for line, y in title_rows:
        draw.text((1008, y), line, font=title_font, fill=ink, anchor='rb', **RTL_LAYOUT)
    for i, line in enumerate(summary_lines):
        draw.text((1008, summary_top + summary_line_height * i), _shaped(line), font=summary_font,
                  fill=muted, anchor='rt', **RTL_LAYOUT)

    draw.line((72, 1222+shift, 1008, 1222+shift), fill=rule, width=1)
    with Image.open(ASSETS / f'logo-{logo}.png') as mark:
        width = 214 if theme == 'red' else 205
        mark = mark.resize((width, round(mark.height * width / mark.width)), Image.Resampling.LANCZOS)
        canvas.paste(mark, (1008 - width, 1271 + shift - mark.height // 2), mark)
    if date:
        draw.text((72, 1271+shift), _shaped(date), fill=muted, font=_font(font_path, 27, 580),
                  anchor='lm', **RTL_LAYOUT)
    output = BytesIO()
    canvas.save(output, format='JPEG', quality=94, subsampling=0)
    return output.getvalue()


def font_for_card(font_action):
    font_path = FONTS[font_action]
    if not font_path.is_file():
        raise CardError('فونت یکان‌بخ روی این بات نصب نشده است.')
    return font_path


def translated_text(item):
    title, body = map(_clean, card_copy.source(item))
    lead = re.split(r'(?<=[.!؟])\s+', body, maxsplit=1)[0]
    return (title, lead) if title and lead != title else (title or lead, '')


def _decode_photo(data):
    if data and len(data) <= 15 * 1024 * 1024:
        try:
            with Image.open(BytesIO(data)) as photo:
                if photo.width * photo.height <= 24_000_000:
                    return ImageOps.exif_transpose(photo).convert('RGB')
        except (OSError, ValueError, Image.DecompressionBombError):
            pass
    return None


def load_photo(item, fetch_image):
    images = [item.get('image'), *(item.get('images') or []), item.get('video_thumb')]
    for url in dict.fromkeys(value for value in images if isinstance(value, str)):
        if not url.startswith(('https://', 'http://')):
            continue
        try:
            data = fetch_image(url)
        except OSError:
            continue
        photo = _decode_photo(data)
        if photo is not None:
            return photo
    return None


def build_card(item, font_action, theme, fetch_image, *, preview=None, draft=None):
    font_path = font_for_card(font_action)
    title, body, _ = card_copy.for_item(item)
    title = title or translated_text(item)[0]
    if not title or not re.search(r'[آ-غف-ی]', title):
        raise CardError('برای این خبر هنوز متن فارسی ذخیره نشده است.')
    photo = _decode_photo(preview) or load_photo(item, fetch_image)
    if draft is not None:
        draft.update(kind='cover', title=title, subtitle=body, theme=theme, font=font_action)
    return render(photo, title, body, publication_date(item), font_path, theme)
