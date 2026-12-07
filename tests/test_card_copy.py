from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

import card_copy
import news_cards
import news_digest


pytestmark = pytest.mark.usefixtures('offline_card_copy')
STORY = {'translated': {'title': 'رابرتسون به رکورد پاس گل رسید',
                        'body': 'اندی رابرتسون و ترنت هر کدام ۶۴ پاس گل در لیگ برتر ثبت کردند.'}}
COPY = {'title': 'رابرتسون به رکورد ترنت رسید', 'tag': 'رکورد',
        'subtitle': 'هر دو مدافع در لیگ برتر ۶۴ پاس گل ثبت کردند.'}


def response(data):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
        content=json.dumps(data, ensure_ascii=False)))])


def use_router(monkeypatch, router, names=('first',)):
    monkeypatch.setattr(card_copy.translate, '_get_router', lambda: (router, list(names)))


def test_card_variants_share_copy_and_edits_invalidate_it(monkeypatch):
    router = Mock()
    router.completion.return_value = response(COPY)
    use_router(monkeypatch, router)
    with ThreadPoolExecutor(3) as pool:
        values = list(pool.map(card_copy.for_item, [STORY] * 3))
    assert values == [(COPY['title'], COPY['subtitle'], COPY['tag'])] * 3
    render = Mock(return_value=b'jpeg')
    monkeypatch.setattr(news_cards, 'render', render)
    news_cards.build_card(STORY, 'cardv', 'black', Mock())
    assert render.call_args.args[1:3] == (COPY['title'], COPY['subtitle'])
    monkeypatch.setattr(news_digest, 'select_stories', lambda _: [{'item': STORY}])
    monkeypatch.setattr(news_digest, 'render', render)
    news_digest.build_digest(1796625000000, 'digestv', 'maroon', Mock())
    assert render.call_args.args[0] == [COPY]
    assert router.completion.call_count == 1

    edited = {'translated': dict(STORY['translated'], edited_title_html='<b>رکورد مشترک</b>',
                                 edited_body_html='ترنت و رابرتسون<br>۶۴ پاس گل در لیگ برتر ثبت کردند.')}
    card_copy.for_item(edited)
    sent = json.loads(router.completion.call_args.kwargs['messages'][1]['content'])
    assert sent == {'title': 'رکورد مشترک', 'body': 'ترنت و رابرتسون\n۶۴ پاس گل در لیگ برتر ثبت کردند.'}
    assert router.completion.call_count == 2


@pytest.mark.parametrize('bad', [dict(tag='خبر'), dict(tag='خبر اول'), dict(tag='-'),
                                 dict(subtitle='رابرتسون ۹۹ پاس گل ثبت کرد.'),
                                 dict(title='رابرتسون به رکورد...'), dict(subtitle='متن ناقص…'),
                                 dict(subtitle=''), dict(subtitle='x' * 110), dict(subtitle=123),
                                 dict(subtitle=COPY['title']), dict(title='Completely unrelated')])
def test_bad_copy_uses_next_configured_model(monkeypatch, bad):
    router = Mock()
    router.completion.side_effect = [response(dict(COPY, **bad)), response(COPY)]
    use_router(monkeypatch, router, ('bad', 'good'))
    assert card_copy.for_item(STORY) == (COPY['title'], COPY['subtitle'], COPY['tag'])
    assert [call.kwargs['model'] for call in router.completion.call_args_list] == ['bad', 'good']


def test_failure_is_retryable_and_uses_grounded_fallback(monkeypatch):
    router = Mock()
    router.completion.side_effect = [response({'unexpected': []}), response(COPY)]
    use_router(monkeypatch, router)
    assert card_copy.for_item(STORY) == (*card_copy.source(STORY), 'رکورد')
    assert card_copy.for_item(STORY)[1] == COPY['subtitle']


def test_percentage_and_transfer_certainty_survive_condensation():
    title = 'آلیسون در صدر آمار مهار'
    body = '۶۱٫۵ درصد از مهارهای آلیسون بدون ریباند بود. میانگین لیگ ۳۴٫۹۲ درصد است.'
    assert not card_copy._valid(dict(title=title, subtitle='میانگین لیگ ۳۴٫۹۲ درصد است.', tag='مهار'), title, body)
    assert card_copy._valid(dict(title=title, subtitle='۶۱٫۵٪ از مهارهای آلیسون بدون ریباند بود.',
                                 tag='مهار'), title, body)
    assert not card_copy._valid(dict(title='بازیکن به لیورپول پیوست', subtitle='باشگاه قرارداد بست.',
                                     tag='انتقال'), 'احتمال انتقال بازیکن به لیورپول', 'قرارداد هنوز قطعی نیست.')


def test_defenders_record_cannot_become_the_whole_leagues_record():
    title = 'رابرتسون به رکورد پاس گل‌های مدافعان رسید'
    body = 'بیشترین پاس گل یک مدافع در تاریخ لیگ برتر: ترنت و رابرتسون هر کدام ۶۴ پاس گل.'
    draft = dict(title='رابرتسون و ترنت هم‌سطح شدند', tag='رکورد',
                 subtitle='هر دو مدافع با ثبت ۶۴ پاس گل به رکورد بیشترین پاس گل در تاریخ لیگ برتر رسیدند.')
    assert not card_copy._valid(draft, title, body)
    draft['subtitle'] = 'رابرتسون و ترنت با ۶۴ پاس گل رکورد مشترک مدافعان لیگ برتر را در اختیار دارند.'
    assert card_copy._valid(draft, title, body)


@pytest.mark.parametrize('case', ['no_photo', 'video', 'video_thumb', 'album', 'invalid_album', 'network_error'])
def test_single_media_paths_build_graphic_or_use_the_correct_image(monkeypatch, case):
    url = 'https://example.test'
    media = dict(no_photo={}, video={'video_urls': [url + '/match.mp4']},
                 video_thumb={'video_urls': [url + '/match.mp4'], 'video_thumb': url + '/ok'},
                 album={'images': [url + '/bad', url + '/ok']},
                 invalid_album={'image': url + '/bad', 'images': [url + '/bad']},
                 network_error={'image': url + '/timeout', 'video_thumb': url + '/ok'})[case]
    buf = BytesIO()
    Image.new('RGB', (32, 50), 'green').save(buf, 'JPEG')
    def media_bytes(location):
        if location.endswith('/timeout'):
            raise TimeoutError
        return buf.getvalue() if location.endswith('/ok') else b'corrupted'
    fetch = Mock(side_effect=media_bytes)
    render = Mock(wraps=news_cards.render)
    monkeypatch.setattr(news_cards, 'render', render)
    jpeg = news_cards.build_card(dict(STORY, **media), 'cardv', 'cream', fetch)
    assert Image.open(BytesIO(jpeg)).size == (1080, 1350)
    assert (render.call_args.args[0] is not None) == (case in ('album', 'video_thumb', 'network_error'))
    assert all(not c.args[0].endswith('.mp4') for c in fetch.call_args_list)
    if case == 'invalid_album':
        fetch.assert_called_once()


def test_missing_persian_stops_before_media_or_provider(monkeypatch):
    router, fetch = Mock(), Mock()
    use_router(monkeypatch, router)
    with pytest.raises(news_cards.CardError, match='متن فارسی'):
        news_cards.build_card({'translated': {'title': 'English only'}}, 'cardv', 'red', fetch)
    fetch.assert_not_called()
    router.completion.assert_not_called()


def test_title_only_and_weak_relationship_do_not_gain_details():
    title = 'مربی درباره بازی فردا صحبت کرد'
    assert card_copy._valid(dict(title=title, subtitle='', tag='مصاحبه'), title, '')
    assert not card_copy._valid(dict(title=title, subtitle='مربی فردا به تمرین بازمی‌گردد.',
                                     tag='مصاحبه'), title, '')
    assert not card_copy._valid(dict(title='مربی لیورپول درباره بازی فردا صحبت کرد', subtitle='',
                                     tag='مصاحبه'), title, '')


def test_long_article_preserves_complete_detail_with_provider_offline():
    heading = 'باشگاه زمان بازگشت به تمرین را اعلام کرد'
    long_sentence = 'در گزارش مفصل برنامه آماده‌سازی بازیکنان برای هفته آینده ' * 80
    detail = 'مربی گفت دروازه‌بان پنجشنبه در تمرین گروهی شرکت می‌کند.'
    item = {'translated': {'title': heading, 'body': long_sentence + '؛ ' + detail}}
    title, body, tag = card_copy.for_item(item)
    font, lines = news_cards._summary_layout(body, title, news_cards.FONTS['cardv'], 735)
    assert tag == 'تمرین'
    assert ' '.join(lines) == detail
    assert all(font.getlength(news_cards._shaped(line), **news_cards.RTL_LAYOUT) <= 735 for line in lines)


def test_long_unpunctuated_heading_preserves_consecutive_words():
    title = ' '.join(f'بازیکن{n}' for n in range(120))
    _, lines = news_cards.headline_layout(title, news_cards.FONTS['cardv'], 680, (42, 36), 800)
    assert len(lines) == 2
    assert news_cards._clean(title).startswith(' '.join(lines) + ' ')


def test_transport_failure_uses_saved_copy(monkeypatch):
    router = Mock()
    router.completion.side_effect = TimeoutError()
    use_router(monkeypatch, router)
    assert card_copy.for_item(STORY) == (*card_copy.source(STORY), 'رکورد')


def test_legacy_foreign_title_uses_the_persian_body(monkeypatch):
    item = {'translated': {'title': 'Training update',
                           'body': 'دروازه‌بان به تمرین برگشت. مربی حضور او در دیدار بعد را تأیید کرد.'}}
    render = Mock(return_value=b'jpeg')
    monkeypatch.setattr(news_cards, 'render', render)
    news_cards.build_card(item, 'cardv', 'red', Mock())
    assert news_cards.translated_text(item)[0] == render.call_args.args[1] == 'دروازه‌بان به تمرین برگشت.'
