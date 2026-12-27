from datetime import datetime
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import ANY, Mock

from PIL import Image
import pytest

import db
import news_cards
import news_digest

pytestmark = pytest.mark.usefixtures('offline_card_copy')


def test_digest_filters_by_tehran_day_and_ranks_saved_news(monkeypatch):
    now = datetime(2026, 12, 7, 10, 30, tzinfo=news_digest.TEHRAN)
    cutoff = int(now.timestamp() * 1000)
    midnight = now.replace(hour=0, minute=0).timestamp()
    monkeypatch.setattr(news_digest.source_policy, 'disabled_reason', lambda item: None)

    def save(id_, title, stamp, score=None, status='pending_admin', *, discovered=None, provider='test'):
        item = {'url': f'https://example.org/{id_}', 'title': id_, 'source': 'fixture',
                'published_at': stamp, 'translated': {'title': title, 'provider': provider}}
        key = db.save(item, status=status)
        db._c().execute('UPDATE items SET created_at=? WHERE key=?', (discovered or midnight + 120, key))
        db._c().commit()
        if score is not None:
            db.record_analysis(key, {'importance': score})

    save('overnight-utc', 'خبر اصلی', midnight + 65, 9)
    save('duplicate', 'خبر اصلی', midnight + 100, 8)
    save('second', 'خبر دوم', midnight + 190, 7)
    save('third', 'خبر سوم', midnight + 200)
    save('fourth', 'خبر چهارم', midnight + 195)
    save('limited', 'خارج از ظرفیت', midnight + 180)
    save('yesterday', 'دیروز', midnight - 1, 10)
    save('unknown', 'زمان نامشخص', None, 10)
    save('after-cutoff', 'هنوز منتشر نشده', now.timestamp() + 1, 10)
    save('late-ingest', 'دریافت بعد از درخواست', midnight + 140, 10, discovered=now.timestamp() + 1)
    save('skipped', 'ردشده', midnight + 135, 10, status=db.STATUS_REJECTED)
    save('raw', 'بدون ترجمه', midnight + 137, 10, provider='raw')

    assert [entry['item']['title'] for entry in news_digest.select_stories(cutoff)] == [
        'overnight-utc', 'second', 'third', 'fourth',
    ]


@pytest.mark.parametrize('font_action', list(news_digest.FONT_ACTIONS))
def test_command_keeps_cutoff_through_font_and_repeatable_theme_selection(patched_main, monkeypatch, font_action):
    main = patched_main
    tg = main.tg
    chat = -100123
    timestamp = int(datetime(2026, 12, 7, 10, 30, tzinfo=news_digest.TEHRAN).timestamp() * 1000)
    current = SimpleNamespace(time_ns=lambda: timestamp * 1_000_000)
    monkeypatch.setattr(main.config, 'ADMIN_CHAT_ID', str(chat))
    monkeypatch.setattr(main.config, 'ADMIN_USER_IDS', [17])
    monkeypatch.setattr(main, 'time', current)
    monkeypatch.setattr(main, 'threading', SimpleNamespace(
        Thread=lambda target, args, daemon: SimpleNamespace(start=lambda: target(*args))))
    send = Mock(return_value={'message_id': 19})
    upload = Mock(return_value={'message_id': 20})
    build = Mock(return_value=b'digest')
    fetch = Mock()
    monkeypatch.setattr(tg, 'send_message', send)
    monkeypatch.setattr(tg, 'upload_photo', upload, raising=False)
    monkeypatch.setattr(tg, 'fetch_image', fetch, raising=False)
    monkeypatch.setattr(news_digest, 'build_digest', build)
    monkeypatch.setattr(news_digest, 'select_stories', lambda _: [{'title': 'خبر امروز'}])

    def callback(action, key=timestamp, chat_id=chat):
        main.handle_callback({'id': 'callback', 'data': f'{action}:{key}', 'from': {'id': 17},
                              'message': {'message_id': 19, 'chat': {'id': chat_id}}})

    main.handle_message({'text': '/digest@TestBot', 'message_id': 12,
                         'from': {'id': 17}, 'chat': {'id': chat}})
    assert send.call_args.kwargs['reply_markup'] == news_digest.font_keyboard(timestamp)
    callback(font_action)
    assert send.call_args.kwargs['reply_markup'] == news_digest.theme_keyboard(font_action, timestamp)
    for theme in news_digest.THEMES:
        callback(f'{font_action}_{theme}')
        build.assert_called_with(timestamp, font_action, theme, fetch, recent=False, download_preview=tg.download_preview_photo, draft=ANY)
    callback(f'{font_action}_cream')
    callback(f'{font_action}_photo', chat_id=-100456)
    callback(f'{font_action}_photo', key=timestamp - 86_400_000)
    assert upload.call_count == 4
    upload.assert_called_with(chat, b'digest', caption=None, filename='news-digest.jpg', silent=True, reply_to=19)


@pytest.mark.parametrize('theme', list(news_digest.THEMES))
def test_only_photo_theme_loads_the_leading_photograph(monkeypatch, theme):
    cutoff = 1796625000000
    image = BytesIO()
    Image.new('RGB', (450, 300), '#446644').save(image, 'JPEG')
    fetch = Mock(return_value=image.getvalue())
    stories = [
        {'item': {'image': f'https://example.test/photo/{i}.jpg',
                  'translated': {'title': 'ترکیب لیورپول', 'body': 'لیورپول فردا در لندن بازی خواهد کرد.'}},
         'title': 'خبر لیورپول در لیگ برتر', 'subtitle': 'این یک متن کوتاه برای تست است.', 'tag': 'مسابقه'}
        for i in range(4)
    ]
    monkeypatch.setattr(news_digest, 'select_stories', lambda _: stories)
    result = news_digest.build_digest(cutoff, 'digestv', theme, fetch)
    with Image.open(BytesIO(result)) as rendered:
        assert (rendered.format, rendered.size) == ('JPEG', (1080, 1350))
    if theme == 'photo':
        fetch.assert_called_once_with(stories[0]['item']['image'])
    else:
        fetch.assert_not_called()


def test_unavailable_lead_photo_reports_missing_media(monkeypatch):
    stories = [{'item': {'translated': {'title': 'تمرین لیورپول'}}},
               {'item': {'translated': {'title': 'نتیجه بازی'}, 'image': 'https://example.test/other.jpg'}}]
    monkeypatch.setattr(news_digest, 'select_stories', lambda _: stories)
    fetch = Mock()
    with pytest.raises(news_cards.CardError, match='عکس خبر اول'):
        news_digest.build_digest(1796625000000, 'digestv', 'photo', fetch)
    fetch.assert_not_called()


def test_digest_reuses_persisted_preview_before_source(monkeypatch):
    cutoff = 1796625000000
    monkeypatch.setattr(news_digest.source_policy, 'disabled_reason', lambda _: None)
    key = db.save({'source': 'fixture', 'url': 'https://example.test/training', 'published_at': cutoff / 1000 - 60,
                   'translated': {'title': 'تمرین لیورپول'}})
    db.set_admin_msg(key, 81, preview_photo_id='lead-photo')
    db._c().execute('UPDATE items SET created_at=? WHERE key=?', (cutoff / 1000 - 30, key))
    db._c().commit()
    photo = BytesIO()
    Image.new('RGB', (200, 100), 'green').save(photo, 'JPEG')
    download, fetch = Mock(return_value=photo.getvalue()), Mock()
    jpeg = news_digest.build_digest(cutoff, 'digestv', 'photo', fetch, download_preview=download, recent=True)
    assert Image.open(BytesIO(jpeg)).size == news_cards.SIZE
    download.assert_called_once_with('lead-photo')
    fetch.assert_not_called()


def test_recent_looks_past_repeated_match_news_and_caps_the_distinct_pool(monkeypatch):
    now = datetime(2026, 12, 7, 10, 30, tzinfo=news_digest.TEHRAN).timestamp()
    cutoff = int(now * 1000)
    archived = now - 86_400
    monkeypatch.setattr(news_digest.source_policy, 'disabled_reason', lambda item: None)

    def save(id_, title, age, score, category='player_news'):
        item = {'url': f'https://example.org/{id_}', 'title': title, 'source': 'fixture',
                'published_at': archived - age, 'translated': {'title': title, 'provider': 'test'}}
        key = db.save(item, status=db.STATUS_PENDING_ADMIN)
        db._c().execute('UPDATE items SET created_at=? WHERE key=?', (archived - age + 60, key))
        db._c().commit()
        db.record_analysis(key, {'importance': score, 'category': category})

    match_headlines = ['صلاح گل اول را برابر چلسی زد', 'گزارش گلزنی صلاح در برابر چلسی',
                       'ویدئوی گل پیروزی لیورپول مقابل چلسی', 'مانه در دیدار مقابل چلسی گل زد']
    for n in range(12):
        save(f'chelsea-{n}', match_headlines[n % 4], n * 50, 9 if n == 2 else 7, 'match')
    save('contract', 'خبر تمدید قرارداد صلاح', 700, 8, 'contract')
    save('separate-match', 'صلاح گل تساوی را مقابل آرسنال زد', 710, 7, 'match')
    save('womens', 'تیم زنان لیورپول مقابل چلسی گل زد', 750, 6, 'match')
    for n in range(6):
        save(f'unique-{n}', f'خبر آکادمی شماره {n}', 1100 + n * 120, 4)
    save('old-important', 'باشگاه استادیوم جدیدش را معرفی کرد', 2100, 10)

    assert news_digest.select_stories(cutoff) == []
    chosen = news_digest.select_stories(cutoff, recent=True)
    assert [story['item']['url'].rsplit('/', 1)[-1] for story in chosen] == [
        'chelsea-2', 'contract', 'separate-match', 'womens',
    ]


@pytest.mark.parametrize('phrase', ['خلاصه امروز', 'خلاصهٔ امروز؟', 'خلاصه‌ی خبر‌های امروز'])
def test_persian_digest_offers_recent_before_the_font_and_theme_menus(patched_main, monkeypatch, phrase):
    main = patched_main
    tg = main.tg
    chat = -100123
    cutoff = int(datetime(2026, 12, 7, 10, 30, tzinfo=news_digest.TEHRAN).timestamp() * 1000)
    monkeypatch.setattr(main.config, 'ADMIN_CHAT_ID', str(chat))
    monkeypatch.setattr(main.config, 'ADMIN_USER_IDS', [17])
    monkeypatch.setattr(main, 'time', SimpleNamespace(time_ns=lambda: cutoff * 1_000_000))
    monkeypatch.setattr(main, 'threading', SimpleNamespace(
        Thread=lambda target, args, daemon: SimpleNamespace(start=lambda: target(*args))))
    select = Mock(side_effect=lambda _, recent=False: [{'title': 'خبر قبلی'}] if recent else [])
    build = Mock(return_value=b'digest')
    send, upload, fetch = Mock(), Mock(return_value={'message_id': 18}), Mock()
    monkeypatch.setattr(news_digest, 'select_stories', select)
    monkeypatch.setattr(news_digest, 'build_digest', build)
    monkeypatch.setattr(tg, 'send_message', send)
    monkeypatch.setattr(tg, 'upload_photo', upload, raising=False)
    monkeypatch.setattr(tg, 'fetch_image', fetch, raising=False)

    main.handle_message({'text': phrase, 'message_id': 12, 'from': {'id': 17}, 'chat': {'id': chat}})
    assert send.call_args.kwargs['reply_markup'] == news_digest.recent_keyboard(cutoff)
    build.assert_not_called()

    def callback(data):
        main.handle_callback({'id': 'callback', 'data': data, 'from': {'id': 17},
                              'message': {'message_id': 17, 'chat': {'id': chat}}})

    callback(f'digest_recent:r{cutoff}')
    assert send.call_args.kwargs['reply_markup'] == news_digest.font_keyboard(cutoff, recent=True)
    callback(f'digesty:r{cutoff}')
    assert send.call_args.kwargs['reply_markup'] == news_digest.theme_keyboard('digesty', cutoff, recent=True)
    callback(f'digesty_cream:r{cutoff}')
    build.assert_called_once_with(cutoff, 'digesty', 'cream', fetch, recent=True, download_preview=tg.download_preview_photo, draft=ANY)
    upload.assert_called_once()


def test_recent_card_uses_the_selected_stories_jalali_date_range(monkeypatch):
    def stamp(day):
        return datetime(2026, 12, day, 10, 30, tzinfo=news_digest.TEHRAN).timestamp()

    render = Mock(return_value=b'digest')
    monkeypatch.setattr(news_digest, 'render', render)
    monkeypatch.setattr(news_digest, 'select_stories', lambda _, recent: [
        {'published': stamp(day), 'item': {'translated': {'title': 'مصاحبه با مربی'}}} for day in (5, 6)])
    news_digest.build_digest(int(stamp(7) * 1000), 'digestv', 'cream', Mock(), recent=True)
    assert render.call_args.args[1] == '۱۴ آذر ۱۴۰۵ تا ۱۵ آذر ۱۴۰۵'
    assert render.call_args.kwargs['recent'] is True


@pytest.mark.parametrize('recent', [False, True])
def test_excludes_unrelated_and_unconfirmed_items_before_generating_copy(monkeypatch, recent):
    cutoff = datetime(2026, 12, 7, 11, tzinfo=news_digest.TEHRAN).timestamp()
    monkeypatch.setattr(news_digest.source_policy, 'disabled_reason', lambda _: None)
    examples = [
        ('marked', {'admin_relevance': 'unrelated'}, {}), ('awaiting', {'editorial_decision': 'hold'}, {}),
        ('off-topic', {}, {'category': 'irrelevant'}), ('weak', {}, {'relevance': False}),
        ('direct', {'admin_relevance': 'related'}, {'relevance': False}),
        ('english', {}, {}),
    ]
    for name, meta, analysis in examples:
        item = dict(source='fixture', title=name, url=f'https://example.test/{name}', published_at=cutoff - 80,
                    translated={'title': 'تمرین در ملوود' if name != 'english' else 'Only English'}, **meta)
        key = db.save(item, status=db.STATUS_PENDING_ADMIN)
        db._c().execute('UPDATE items SET created_at=? WHERE key=?', (cutoff - 40, key))
        db.record_analysis(key, analysis)
    assert [s['item']['title'] for s in news_digest.select_stories(int(cutoff * 1000), recent=recent)] == ['direct']


@pytest.mark.parametrize('font_action', ['cardv', 'cardy'])
@pytest.mark.parametrize('theme', list(news_digest.THEMES))
@pytest.mark.parametrize('count', [1, 2, 3, 4])
def test_digest_text_stays_inside_card_and_clear_of_other_text(monkeypatch, font_action, theme, count):
    font = news_cards.FONTS[font_action]
    if not font.is_file():
        pytest.skip('optional licensed Yekan Bakh font')
    stories = [
        {'tag': 'رکورد', 'title': 'رابرتسون به رکورد پاس گل‌های مدافعان در تاریخ لیگ برتر رسید',
         'subtitle': 'ترنت و اندی رابرتسون هر کدام ۶۴ پاس گل در لیگ برتر ثبت کرده‌اند.'},
        {'tag': 'گمانه‌زنی', 'title': 'باشگاه درباره احتمال پیوستن بازیکن جوان به لیورپول توضیح داد',
         'subtitle': 'باشگاه هنوز هیچ پیشنهاد رسمی برای خرید این بازیکن دریافت نکرده است.'},
        {'tag': 'تیم‌ملی', 'title': 'دعوت دوباره از بازیکن لیورپول', 'subtitle': ''},
        {'tag': 'مصدومیت', 'title': 'بازگشت دروازه‌بان به تمرین گروهی پس از مصدومیت طولانی',
         'subtitle': 'مربی زمان بازگشت او به ترکیب اصلی را پس از دیدار فردا اعلام می‌کند.'},
    ][:count]
    photo = Image.new('RGB', (360, 720), '#89553f') if theme == 'photo' else None
    drawn = []
    rules = []
    original = news_cards.ImageDraw.ImageDraw.text
    draw_line = news_cards.ImageDraw.ImageDraw.line
    def record_rule(self, xy, **kwargs):
        if xy[1] == xy[3]:
            rules.append(xy[1])
        return draw_line(self, xy, **kwargs)
    def record(self, pos, text, *args, **kwargs):
        bounds = self.textbbox(pos, text, font=kwargs['font'], anchor=kwargs['anchor'], **news_cards.RTL_LAYOUT)
        drawn.append((text, bounds, pos[0]))
        return original(self, pos, text, *args, **kwargs)
    monkeypatch.setattr(news_cards.ImageDraw.ImageDraw, 'text', record)
    monkeypatch.setattr(news_cards.ImageDraw.ImageDraw, 'line', record_rule)
    news_digest.render(stories, '۱۴ مهر ۱۴۰۵ تا ۱۵ آذر ۱۴۰۵', font, theme, photo, recent=True)
    date_text = news_cards._shaped('۱۴ مهر ۱۴۰۵ تا ۱۵ آذر ۱۴۰۵')
    date_boxes = [box for text, box, _ in drawn if text == date_text]
    assert len(date_boxes) == 1
    if theme == 'photo':
        l, t, r, b = date_boxes[0]
        assert 69 <= l <= 75 and r < 792 and 1212 < t < b < 1337
    bounds = [box for text, box, _ in drawn if theme != 'photo' or text != date_text]
    for i, (l, t, r, b) in enumerate(bounds):
        assert 69 <= l < r <= 1012 and 0 <= t < b < 1212
        assert all(b + 3 <= rule or rule + 3 <= t for rule in rules)
        assert all(r <= l2 or r2 <= l or b <= t2 or b2 <= t for l2,t2,r2,b2 in bounds[:i])
    assert all('…' not in line and '...' not in line for line, _, _ in drawn)
    assert [line for line, _, x in drawn if x == 978] == [news_cards._shaped(s['tag']) for s in stories]
    for story in stories:
        if story['subtitle']:
            tag_pos = next(i for i, (text, _, _) in enumerate(drawn) if text == news_cards._shaped(story['tag']))
            group = []
            boxes = []
            for text, box, x in drawn[tag_pos + 1:]:
                if x == 978:
                    break
                group.append(text)
                boxes.append(box)
            # Check the full sentence, including its final word, in either shaping mode.
            words = story['subtitle'].split()
            detail_start = -1 if group[-1] == news_cards._shaped(story['subtitle']) else -2
            assert boxes[detail_start][1] - boxes[detail_start - 1][3] >= (28 if count == 4 else 36)
            assert (news_cards._shaped(story['subtitle']) in group or any(
                group[-2:] == [news_cards._shaped(' '.join(words[:i])), news_cards._shaped(' '.join(words[i:]))]
                for i in range(1, len(words))))
