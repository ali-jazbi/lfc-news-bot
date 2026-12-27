from io import BytesIO
from types import SimpleNamespace
from unittest.mock import ANY, Mock

from PIL import Image
import pytest

import db
import formatter
import news_cards
from telegram_api import Telegram, preview_photo_id

pytestmark = pytest.mark.usefixtures('offline_card_copy')


def test_media_ids_survive_album_and_separate_caption(monkeypatch):
    photo = {'photo': [{'file_id': 'small', 'width': 90, 'height': 90},
                       {'file_id': 'large', 'width': 900, 'height': 700}]}
    assert preview_photo_id([photo, {'photo': []}]) == 'large'
    assert preview_photo_id({'video': {'thumbnail': {'file_id': 'poster'}}}) == 'poster'
    tg = Telegram(token='test')
    monkeypatch.setattr(tg, 'send_photo', Mock(return_value=photo))
    monkeypatch.setattr(tg, 'send_message', Mock(return_value={'message_id': 20}))
    sent = tg.send_post(10, 'الف ' * 400, image='https://example.test/pic.jpg')
    assert sent['message_id'] == 20
    assert preview_photo_id(sent) == 'large'


@pytest.mark.parametrize('font_action', ['cardv', 'cardy'])
def test_each_font_opens_its_own_theme_menu_and_can_render_twice(
        patched_main, monkeypatch, sample_item, font_action):
    main = patched_main
    tg = main.tg
    chat = -100123
    monkeypatch.setattr(main.config, 'ADMIN_CHAT_ID', str(chat))
    monkeypatch.setattr(main.config, 'ADMIN_USER_IDS', [17])
    monkeypatch.setattr(main, 'threading', SimpleNamespace(
        Thread=lambda target, args, daemon: SimpleNamespace(start=lambda: target(*args))))
    send = Mock(return_value={'message_id': 19})
    upload = Mock(return_value={'message_id': 20})
    fetch = Mock()
    build = Mock(return_value=b'card')
    monkeypatch.setattr(tg, 'send_message', send)
    monkeypatch.setattr(tg, 'upload_photo', upload, raising=False)
    monkeypatch.setattr(tg, 'fetch_image', fetch, raising=False)
    monkeypatch.setattr(news_cards, 'build_card', build)

    key = db.save(dict(sample_item, translated={'title': 'پیروزی لیورپول'}), status='sent_admin')
    before = db.get(key)

    def callback(action, chat_id=chat):
        main.handle_callback({'id': 'callback', 'data': f'{action}:{key}', 'from': {'id': 17},
                              'message': {'message_id': 12, 'chat': {'id': chat_id}}})

    font_buttons = formatter.keyboard(key)['inline_keyboard'][-1]
    assert [b['callback_data'] for b in font_buttons] == [f'cardv:{key}', f'cardy:{key}']
    callback(font_action)
    menu = send.call_args.kwargs['reply_markup']['inline_keyboard'][0]
    assert [b['callback_data'] for b in menu] == [f'{font_action}_{theme}:{key}' for theme in news_cards.THEMES]
    callback(f'{font_action}_red')
    callback(f'{font_action}_red')
    callback(f'{font_action}_cream', chat_id=-100456)
    assert upload.call_count == 2
    upload.assert_called_with(chat, b'card', caption=None, filename='news-card.jpg', silent=True, reply_to=12)
    build.assert_called_with(before['payload'], font_action, 'red', fetch, preview=None, draft=ANY)
    assert db.get(key) == before

    db.set_admin_msg(key, 12, status='sent_admin')
    download = Mock(return_value=b'cached photo')
    monkeypatch.setattr(tg, 'download_preview_photo', download, raising=False)
    main.handle_callback({'id': 'callback', 'data': f'{font_action}_black:{key}', 'from': {'id': 17},
                          'message': {'message_id': 19, 'chat': {'id': chat}, 'reply_to_message': {
                              'message_id': 12, 'photo': [
                                  {'file_id': 'small', 'width': 90, 'height': 90},
                                  {'file_id': 'large', 'width': 1080, 'height': 900}]}}})
    download.assert_called_once_with('large')
    assert db.get(key)['preview_photo_id'] == 'large'
    build.assert_called_with(before['payload'], font_action, 'black', fetch, preview=b'cached photo', draft=ANY)


def test_telegram_preview_renders_with_unreachable_source(monkeypatch):
    preview = BytesIO()
    Image.new('RGB', (450, 600), 'green').save(preview, 'JPEG')
    fetch = Mock()
    render = Mock(return_value=b'card')
    monkeypatch.setattr(news_cards, 'render', render)
    news_cards.build_card({'translated': {'title': 'تمرین لیورپول'}, 'image': 'https://example.test/photo'},
                          'cardv', 'red', fetch, preview=preview.getvalue())
    assert render.call_args.args[0].size == (450, 600)
    fetch.assert_not_called()


@pytest.mark.parametrize('theme', list(news_cards.THEMES))
def test_renders_portrait_jpeg_and_falls_back_to_album_photo(theme):
    photo = BytesIO()
    Image.new('RGB', (450, 300), '#44763e').save(photo, 'JPEG')
    fetch = Mock(side_effect=[b'not an image', photo.getvalue()])
    item = {'image': 'https://example.test/missing.jpg', 'images': ['https://example.test/photo.jpg'],
            'translated': {'title': 'لیورپول در سوپرجام اروپا قهرمان شد', 'body': 'پیروزی در ضربات پنالتی'},
            'published_at': '2019-08-14T12:00:00Z'}
    with Image.open(BytesIO(news_cards.build_card(item, 'cardv', theme, fetch))) as output:
        assert (output.format, output.size) == ('JPEG', (1080, 1350))
    assert fetch.call_count == 2


@pytest.mark.parametrize(('theme', 'top'), [('black', 0), ('red', 0), ('cream', 27)])
def test_portrait_crop_preserves_the_top_edge(theme, top):
    portrait = Image.new('RGB', (450, 1050), '#252956')
    portrait.paste('#00b747', (0, 0, portrait.width, 40))
    jpeg = news_cards.render(portrait, 'پیروزی لیورپول', '', '', news_cards.FONTS['cardv'], theme)
    with Image.open(BytesIO(jpeg)) as rendered:
        red, green, blue = rendered.getpixel((540, top + 6))
    assert green > 120 and green > max(red, blue) + 70


@pytest.mark.parametrize('font_action', ['cardv', 'cardy'])
@pytest.mark.parametrize('theme', news_cards.THEMES)
@pytest.mark.parametrize('summary', ['هر دو مدافع ۶۴ پاس گل دارند.',
    'اندی رابرتسون و ترنت الکساندر-آرنولد هرکدام با ۶۴ پاس گل، رکورد تاریخ لیگ برتر را دارند.'])
def test_single_detail_spacing(monkeypatch, font_action, theme, summary):
    font = news_cards.FONTS[font_action]
    if not font.is_file():
        pytest.skip('optional licensed Yekan Bakh font')
    draw_text = news_cards.ImageDraw.ImageDraw.text
    boxes = []
    def record(self, xy, value, **kwargs):
        bounds = self.textbbox(xy, value, font=kwargs['font'], anchor=kwargs['anchor'], **news_cards.RTL_LAYOUT)
        boxes.append((kwargs['font'].size, bounds))
        return draw_text(self, xy, value, **kwargs)
    monkeypatch.setattr(news_cards.ImageDraw.ImageDraw, 'text', record)
    news_cards.render(Image.new('RGB', (450, 600)), 'رابرتسون با رکورد پاس گل مدافعان برابری کرد',
                      summary, '', font, theme)
    title_bottom = max(box[3] for size, box in boxes if size >= 54)
    detail = [box for size, box in boxes if size <= 34]
    assert detail[0][1] - title_bottom >= 44
    assert detail[-1][3] <= 1210


@pytest.mark.parametrize('font_action', ['cardv', 'cardy'])
@pytest.mark.parametrize('theme', news_cards.THEMES)
def test_single_card_wraps_each_field_only_when_needed_and_grows_its_panel(monkeypatch, font_action, theme):
    font = news_cards.FONTS[font_action]
    if not font.is_file():
        pytest.skip('optional licensed Yekan Bakh font')
    titles = ['آلیسون در صدر مهار بدون ریباند', 'آلیسون بهترین درصد مهار بدون ریباند این فصل لیگ برتر را ثبت کرد']
    details = ['۶۱٫۵ درصد از مهارهای آلیسون بدون ریباند بوده که بهترین آمار فصل است.',
               '۶۱٫۵ درصد از مهارهای آلیسون در این فصل لیگ برتر بدون ریباند بوده و میانگین دروازه‌بان‌های لیگ ۳۴٫۹۲ درصد بوده است.']
    photo = Image.new('RGB', (640, 900))
    picture = Mock(wraps=news_cards._picture)
    monkeypatch.setattr(news_cards, '_picture', picture)
    draw_text = news_cards.ImageDraw.ImageDraw.text
    drawn = []

    def record(self, xy, text, **kwargs):
        drawn.append((kwargs['anchor'], text))
        return draw_text(self, xy, text, **kwargs)

    monkeypatch.setattr(news_cards.ImageDraw.ImageDraw, 'text', record)
    heights = {}
    for title_count, title in enumerate(titles, 1):
        for detail_count, detail in enumerate(details, 1):
            drawn.clear()
            news_cards.render(photo, title, detail, '', font, theme)
            assert [anchor for anchor, _ in drawn] == ['rb'] * title_count + ['rt'] * detail_count
            if (title_count, detail_count) == (1, 1):
                assert [text for _, text in drawn] == [news_cards._shaped(title), news_cards._shaped(detail)]
            heights[title_count, detail_count] = picture.call_args.args[1][1]
    assert heights[1, 1] > heights[1, 2] > heights[2, 2]
    assert heights[1, 1] > heights[2, 1] > heights[2, 2]


def test_publication_date_is_jalali_after_converting_to_tehran_time():
    assert news_cards.publication_date({'published_at': '2026-12-06T21:00:00Z'}) == '۱۶ آذر ۱۴۰۵'
    assert news_cards.publication_date({'published_at': 'invalid'}) == ''


def test_single_card_keeps_both_names_and_the_shared_stat_on_two_lines():
    body = ('بیشترین پاس گل یک مدافع در تاریخ لیگ برتر:<br><br>'
            '◎ ۶۴ - ترنت الکساندر-آرنولد<br>◉ ۶۴ - اندی رابرتسون 🆕<br>'
            'رابو در دربی شمال لندن با رکورد برابری کرد.')
    _, lines = news_cards._summary_layout(body, 'رابرتسون به رکورد رسید', news_cards.FONTS['cardv'], 936)
    assert lines == ['بیشترین پاس گل یک مدافع در تاریخ لیگ برتر:',
                     'ترنت الکساندر-آرنولد و اندی رابرتسون، هرکدام ۶۴']


def test_single_card_wraps_complete_sentences_and_skips_clipped_source_text():
    full = ('آرنه اسلوت در نشست خبری پیش از بازی گفت که تیم برای دیدار فردا آماده است. '
            'او بازگشت چند بازیکن به تمرین گروهی را هم تأیید کرد.')
    font, lines = news_cards._summary_layout('خبر مربوط به بازیکنی است...\n' + full,
                                             'آمادگی لیورپول برای بازی', news_cards.FONTS['cardv'], 936)
    assert len(lines) == 2
    assert ' '.join(lines) == full
    assert all(font.getlength(news_cards._shaped(line), **news_cards.RTL_LAYOUT) <= 936 for line in lines)
