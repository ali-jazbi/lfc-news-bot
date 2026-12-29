from io import BytesIO
import time
from unittest.mock import Mock

import pytest
from PIL import Image

import config
import admin_news
import cover_editor
import db
import editorial
import editorial_copy
import editorial_reports
import news_cards
import news_digest
from telegram_api import Telegram, UnconfirmedDelivery


def save(number, title='لیورپول برای انتقال بارکولا پیشنهاد داد', **kwargs):
    item = {'url': f'https://x.com/Writer{number}/status/{number}', 'title': 'Liverpool bid for Barcola',
            'source': 'Twitter', 'published_at': time.time() - 100 + number,
            'translated': {'title': title, 'body': 'مبلغ پیشنهادی ۴۰ میلیون یورو است. توافق هنوز قطعی نیست.'}}
    return db.save(dict(item, **kwargs), status='sent_admin', admin_msg=100+number)


@pytest.fixture()
def desk(patched_main, monkeypatch, offline_card_copy):
    monkeypatch.setattr(config, 'ADMIN_USER_IDS', [1, 2])
    monkeypatch.setattr(config, 'CHANNEL_ID', '-10012345')
    bot = patched_main.tg
    bot.send_message = Mock(wraps=bot.send_message)
    bot.send_post = Mock(wraps=bot.send_post)
    bot.fetch_image = Mock(return_value=None)
    bot.upload_photo = Mock(side_effect=lambda *a, **k: {
        'message_id': 500+bot.upload_photo.call_count, 'preview_photo_id': 'rendered'})
    return patched_main


def command(desk, text, reply=None, user=1, **kwargs):
    desk.handle_message(dict({'chat': {'id': -100}, 'from': {'id': user}, 'text': text,
                              'reply_to_message': {'message_id': reply}}, **kwargs))


def click(desk, mid, choice, *, owner=1, chat=-100, token=None):
    if not token:
        row = db.draft(-100, preview=mid)
        token = f"ed:{row['id']}:{row['version']}:{choice}"
    desk.handle_callback({'message': {'message_id': mid, 'chat': {'id': chat}},
                          'from': {'id': owner}, 'data': token, 'id': 'cq'})


def test_shared_cover_versions_and_channel_receipt(desk):
    key = save(1)
    original = db.get(key)
    command(desk, '/cover', 101)
    first = db.draft(-100,preview=501)
    assert first
    action = f"ed:{first['id']}:2:publish"
    click(desk, 501, 'publish', chat=-200, token=action)
    click(desk, 500, 'publish', owner=3, token=action)
    command(desk, '/title تیتر تازه', 501, user=2)
    command(desk, '/title تیتر قدیمی', 501, user=3)
    click(desk, 502, 'publish', owner=3, token=action)
    command(desk, '/subtitle گزارش تازه از مذاکرات', 502)
    photo = BytesIO()
    Image.new('RGB', (180,320), 'green').save(photo, 'JPEG')
    desk.tg.download_preview_photo = Mock(return_value=photo.getvalue())
    command(desk, '', 503, caption='/photo', photo=[dict(width=180,height=320,file_id='uploaded')])
    click(desk, 504, 'ratio')
    click(desk, 505, 'cream', owner=3)
    click(desk, 506, 'cardy')
    click(desk, 501, 'publish', token=action)
    assert db.get(key) == original
    current = db.draft(-100,preview=507)
    data = current['payload']
    assert (data['title'], data['subtitle'], data['photo']) == ('تیتر تازه', 'گزارش تازه از مذاکرات', 'uploaded')
    assert data['story'] and data['theme']=='cream' and data['font']=='cardy'
    assert Image.open(BytesIO(desk.tg.upload_photo.call_args.args[1])).size == (1080,1920)
    assert not desk.tg.send_post.called
    action = f"ed:{current['id']}:{current['version']}:publish"
    click(desk, 507, '', owner=3, token=action)
    desk.tg.send_post.assert_called_once()
    click(desk, 507, '', token=action)
    desk.tg.send_post.assert_called_once()
    assert desk.tg.send_post.call_args.kwargs['image'] == 'rendered'
    assert db.publication(key, config.CHANNEL_ID)
    assert not desk.send_to_channel(key)[0]


def test_guard_expiry_and_changed_source(desk, monkeypatch):
    key = save(1)
    command(desk, '/desk', 101)
    click(desk, 2, 'formal')
    old = db.draft(-100, preview=3)
    assert old
    monkeypatch.setattr(config, 'ENABLE_TWITTER', False)
    click(desk, 3, 'publish')
    monkeypatch.setattr(config, 'ENABLE_TWITTER', True)
    db.update_payload(key, dict(db.get(key)['payload'], body='changed'))
    click(desk, 3, 'publish')
    db._c().execute('UPDATE editorial_drafts SET expires=0')
    click(desk, 3, '', token=f"ed:{old['id']}:{old['version']}:publish")
    assert not desk.tg.send_post.called
    monkeypatch.setattr(desk, 'DRY_RUN', True)
    assert not desk.send_to_channel(key)[0]
    monkeypatch.setattr(desk, 'DRY_RUN', False)
    monkeypatch.setattr(desk.bot_update, 'paused', lambda: True)
    assert not desk.send_to_channel(key)[0]


def test_reports_attribution_and_reply(desk):
    first = save(1, 'مذاکرات لیورپول با بارکولا', body='talks',
                 translated={'title': 'مذاکرات لیورپول با بارکولا', 'body': 'مذاکرات ادامه دارد.'})
    assert desk.approve(first, -100)[0]
    assert not db.publication(first, config.CHANNEL_ID)
    assert desk.send_to_channel(first)[0]
    parent = db.publication(first, config.CHANNEL_ID)
    save(2, 'لیورپول هنوز به بارکولا پیشنهاد نداده است', original_source='@Writer1')
    key = save(3, translated={'title': 'پیشنهاد لیورپول برای بارکولا', 'body':'رقم پیشنهاد ۴۰ میلیون یورو است.'})
    editorial_reports.ratings('@Writer1 2')
    text, previous = editorial_reports.compare(key)
    assert previous == first and 'رتبه 2' in text and 'نامشخص' in text and 'متناقض' in text
    assert f'https://t.me/c/12345/{parent}' in text
    command(desk, '/desk', 103)
    mid = db._c().execute('SELECT preview FROM editorial_drafts').fetchone()[0]
    click(desk, mid, 'analysis')
    click(desk, mid+1, 'reply')
    assert desk.tg.send_post.call_args.kwargs['reply_to'] == parent
    assert db.get(key)['status'] == 'published'


def test_stale_missing_and_ambiguous_parent(desk):
    first = save(1, 'مذاکرات بارکولا')
    db.set_status(first, 'published')
    second = save(2, 'پیشنهاد لیورپول برای بارکولا')
    assert editorial_reports.compare(second)[1] is None
    assert desk.send_to_channel(second)[0]
    latest = save(3, 'توافق تازه لیورپول و بارکولا')
    assert editorial_reports.compare(latest)[1] is None


def test_failed_send_cannot_replay_or_supply_reply(desk):
    key = save(1)
    desk.tg.fail_send = True
    assert not desk.send_to_channel(key)[0]
    desk.tg.fail_send = False
    assert not desk.send_to_channel(key)[0]
    assert not db.publication(key, config.CHANNEL_ID)
    desk.tg.send_post.assert_called_once()


@pytest.mark.parametrize('admins', [[], [7]])
def test_group_member_can_publish_without_update_permission(desk, monkeypatch, admins):
    key = save(1)
    monkeypatch.setattr(config, 'ADMIN_USER_IDS', admins)
    click(desk, 101, '', token=f's2c:{key}')
    desk.tg.send_post.assert_called_once()
    save(2)
    command(desk, '/cover', 102)
    click(desk, 501, 'publish')
    assert desk.tg.send_post.call_count == 2


def test_missing_identity_denies_new_and_legacy_publication(desk, monkeypatch):
    key = save(1)
    assert not editorial.authorized(None, -100)
    assert not editorial.authorized(0, -100)
    click(desk, 101, '', chat=-200, token=f's2c:{key}')
    assert not desk.tg.send_post.called
    monkeypatch.setattr(config, 'ADMIN_CHAT_ID', '')
    command(desk, '/cover', 101)
    click(desk, 101, '', token=f's2c:{key}')
    assert not desk.tg.send_post.called
    assert not desk.tg.upload_photo.called


def test_drafts_are_bounded_and_chat_specific():
    first = db.create_draft(1,-100,{})
    for _ in range(100):
        token = db.create_draft(1,-100,{})
    assert not db.draft(-100,token=first)
    assert db.draft(-100,token=token)['owner'] == 1
    assert not db.draft(-99,token=token)


def test_competing_edits_and_sends_use_one_shared_version():
    token = db.create_draft(1, -100, {})
    first = db.draft(-100, token=token)
    other = db.draft(-100, token=token)
    assert db.revise_draft(first, {'text': 'تازه'}, 101)
    assert not db.revise_draft(other, {'text': 'قدیمی'}, 102)
    assert not db.claim_publication(None, -200, other)
    current = db.draft(-100, preview=101)
    competing = db.draft(-100, token=token)
    assert db.claim_publication(None, -200, current)
    assert not db.claim_publication(None, -200, competing)
    assert not db.revise_draft(competing, {}, 103)


def test_channel_timeouts_do_not_retry_or_fallback(monkeypatch):
    monkeypatch.setattr(config, 'CHANNEL_ID', '-100777')
    client = Telegram(token='test')
    client.s.post = Mock(side_effect=TimeoutError)
    with pytest.raises(UnconfirmedDelivery):
        client.send_post('-100777', 'متن', image='photo-id')
    client.s.post.assert_called_once()


def test_archive_press_and_distinct_corrections(desk):
    a = save(1)
    b = save(2)
    save(3, admin_relevance='unrelated')
    save(4, translated={})
    assert len(editorial_copy.search('بارکولا 24h')) == 1
    assert editorial_copy.search('بارکولا @Writer1 unpublished')[0]['key'] == a
    assert editorial_copy.search('اخبار بارکولا از @Writer1')[0]['key'] == a
    assert not editorial_copy.search('مصدومیت')
    command(desk, 'اخبار بارکولا از Writer1')
    assert 'https://x.com/Writer1/status/1' in desk.tg.sent_messages[-1]
    assert not editorial_copy.search('24h', ['transfers'])
    save(5, 'سرمربی لیورپول در کنفرانس درباره پیشنهاد بارکولا گفت')
    command(desk, '/press 24h')
    click(desk, 3, 'transfers')
    click(desk, 4, 'build')
    assert 'مرور مطبوعات' in desk.tg.sent_messages[-1]
    for key in (a,a):
        editorial_copy.learn(key, ['بارکولا'], ['بارکلا'])
    assert not editorial_copy.suggestions()
    editorial_copy.learn(b, ['بارکولا'], ['بارکلا'])
    assert editorial_copy.preferred('بارکولا') == 'بارکولا'
    command(desk, '/suggestions')
    click(desk, 6, 'accept')
    for style in editorial_copy.STYLES:
        draft = editorial_copy.rewrite(db.get(a)['payload'], style)
        assert 'بارکلا' in draft and '۴۰ میلیون' in draft and 'قطعی نیست' in draft
    assert 'بارکولا' in db.get(a)['payload']['translated']['title']


@pytest.mark.parametrize('theme', ['photo','cream','maroon'])
def test_story_layout_and_top_edge(theme):
    photo = Image.new('RGB', (400,1600), 'green')
    photo.paste('red', (0,0,400,20))
    rows = [dict(title='تمرین لیورپول',subtitle='گزارش تمرین امروز',tag='تمرین')]*4
    image = news_digest.render(rows, 'امروز', news_cards.FONTS['cardv'], theme, photo, story=True)
    out = Image.open(BytesIO(image))
    assert out.size == (1080,1920)
    if theme == 'photo':
        assert out.getpixel((500,5))[0] > 200


@pytest.mark.parametrize('kind', ['photo','video'])
def test_album_reply_uses_both_delivery_paths(kind):
    tg = Telegram(token='test')
    tg.call = Mock(return_value=None)
    tg.fetch_image = tg.fetch_video = Mock(return_value=b'test')
    tg.s.post = Mock()
    tg.s.post.return_value.json.return_value = {'ok':True, 'result':[{'message_id':45}]}
    result = tg.send_media_group('-10', ['a','b'], media_type=kind, reply_to=4)
    assert result[0]['message_id'] == 45
    assert tg.call.call_args.kwargs['reply_to_message_id'] == 4
    assert tg.s.post.call_args.kwargs['data']['reply_to_message_id'] == '4'


def test_original_card_and_digest_offer_editor_before_publication(desk, monkeypatch):
    key = save(1)
    item = db.get(key)['payload']
    desk.tg.edit_markup = Mock()
    generate = Mock(return_value=('تیتر دلخواه', 'زیرتیتر دلخواه', 'انتقال'))
    monkeypatch.setattr(editorial.card_copy, 'for_item', generate)
    desk._send_news_card(-100, 12, item, 'cardy', 'black', None, key, 1)
    row = db.draft(-100, preview=501)
    assert row['payload']['image_only']
    assert row['payload']['title'] == 'تیتر دلخواه'
    keys = str(desk.tg.edit_markup.call_args.args[2])
    assert ':review' in keys and ':title' in keys and ':publish' not in keys
    click(desk, 501, 'publish')
    assert not desk.tg.send_post.called
    click(desk, 501, 'review')
    click(desk, 502, 'ratio')
    assert db.draft(-100,preview=503)['payload']['story']
    generate.assert_called_once()
    monkeypatch.setattr(news_digest, 'select_stories', lambda *a, **kw: [
        dict(item=item,key=key,title='تیتر',published=time.time())])
    desk._send_digest(-100, 12, int(time.time()*1000), 'digesty', 'maroon', True, 1)
    click(desk, 504, 'ratio')
    assert db.draft(-100,preview=505)['payload']['story']
    assert generate.call_count == 2


def test_required_cover_never_silently_falls_back_to_plain_text():
    tg = Telegram(token='test')
    tg.send_photo = Mock(return_value=None)
    tg.send_message = Mock()
    assert not tg.send_post(-101, 'متن خبر', image='abc', require_photo=True)
    tg.send_message.assert_not_called()


def test_persian_archive_questions_and_generated_text(desk,monkeypatch):
    save(1, original_source='FabrizioRomano', published_at=time.time()-1)
    for question in ('امروز رومانو درباره لیورپول چی گفته؟',
                     'وضعیت نقل‌وانتقالات لیورپول توی ۲۴ ساعت گذشته رو جمع‌بندی کن.',
                     'از آخرین اخبار بارکولا یه پست بساز.',
                     'خبرهای مهمی که هنوز منتشر نکردیم رو بده.'):
        assert editorial_copy.archive_request(question)
        assert editorial_copy.search(question), question
    monkeypatch.setattr(editorial_copy.translate, '_get_router', lambda: (Mock(), ['test']))
    msg = 'توافق هنوز قطعی نیست و پیشنهاد لیورپول ۴۰ میلیون یورو است.'
    monkeypatch.setattr(editorial_copy.translate, '_msg_text', lambda r: '{"texts":["' + msg + '"]}')
    assert msg in editorial_copy.roundup('بارکولا')['text']
    msg = 'توافق قطعی است و پیشنهاد لیورپول ۸۰ میلیون یورو است.'
    assert '۸۰' not in editorial_copy.roundup('بارکولا')['text']


def test_duplicate_reposts_not_counted_as_independent(desk):
    text = dict(title='گزارش پیشنهاد لیورپول برای بارکولا',body='رقم پیشنهاد ۴۰ میلیون یورو است.')
    save(1, original_source='Writer1', translated=text)
    key = save(2, original_source='@writer1', translated=text)
    assert '1 منبع' in editorial_reports.compare(key, summary=True)
    command(desk, '/archive تیم‌خیالی')
    assert 'پیدا نشد' in desk.tg.sent_messages[-1]


def test_queue_approval_stamp_expires_after_an_edit(desk):
    key = save(1)

    def queue_button():
        admin_news.show_item(desk.tg, -100, key, message_id=77)
        rows = desk.tg.edits[-1]['markup']['inline_keyboard']
        return next(b['callback_data'] for row in rows for b in row if b['callback_data'].startswith('s2c:'))

    button = queue_button()
    assert len(button.encode()) <= 64
    command(desk, '/edit\nتیتر جدید\nخبر تازه', 101)
    click(desk, 77, '', token=button)
    click(desk, 101, '', token='s2c:'+key)
    assert not desk.tg.send_post.called
    click(desk, 77, '', token=queue_button())
    desk.tg.send_post.assert_called_once()
    assert 'تیتر جدید' in desk.tg.send_post.call_args.args[1]


@pytest.mark.parametrize('action', ['edit', 'off', 'rtr'])
def test_preview_failure_does_not_replace_saved_copy(desk, action):
    key = save(1)
    if action == 'off':
        command(desk, '/edit\nتیتر جدید\nخبر تازه', 101)
    before = db.get(key)['payload']['translated']
    desk.tg.edit_text = desk.tg.edit_caption = Mock(return_value=None)
    if action == 'rtr':
        click(desk, 101, '', token='rtr:'+key)
    else:
        command(desk, '/edit off' if action == 'off' else '/edit\nتیتر دیگر\nخبر دیگر', 101)
    assert db.get(key)['payload']['translated'] == before


@pytest.mark.parametrize('kind', ['photo', 'video', 'album'])
def test_public_multipart_server_error_is_ambiguous(desk, kind):
    tg = Telegram(token='test')
    tg.s.post = Mock()
    tg.s.post.return_value.json.return_value = {'ok':False,'error_code':502}
    tg.fetch_image = Mock(return_value=b'photo')
    tg.call = Mock(return_value=None)
    with pytest.raises(UnconfirmedDelivery):
        if kind == 'photo':
            tg.upload_photo(config.CHANNEL_ID,b'image','متن')
        elif kind == 'video':
            tg.upload_video(config.CHANNEL_ID,b'video')
        else:
            tg.send_media_group(config.CHANNEL_ID, ['a','b'])
    tg.s.post.assert_called_once()


def test_partial_delivery_cannot_be_retried_after_late_rejection(desk):
    tg = Telegram(token='test')
    tg.s.post = Mock()
    tg.s.post.return_value.json.side_effect = [
        {'ok':True,'result':{'message_id':1}}, {'ok':False,'error_code':400}]
    with pytest.raises(UnconfirmedDelivery):
        tg.send_post(config.CHANNEL_ID, 'خبر ' * 500, image='file_id', require_photo=True)


def test_confirmed_rejection_releases_only_the_current_claim(desk):
    key = save(1)
    command(desk, '/cover', 101)
    row = db.draft(-100,preview=501)
    client = Telegram(token='test')
    client.s.post = Mock()
    client.s.post.return_value.json.return_value = {'ok':False, 'error_code':400}
    desk.tg.send_post = client.send_post
    click(desk, 501, 'publish')
    assert not db.publication(key, config.CHANNEL_ID)
    assert db.draft(-100,preview=501)['version'] == row['version']
    client.s.post.return_value.json.return_value = {'ok':True, 'result':{'message_id':40}}
    click(desk, 501, 'publish')
    assert db.publication(key, config.CHANNEL_ID) == 40


@pytest.mark.parametrize('kind', ['roundup','cover','digest','digest_menu'])
def test_original_source_snapshot_precedes_composition(desk, monkeypatch, kind):
    key = save(1)
    def change(*args):
        item = db.get(key)['payload']
        item['translated']['title'] = 'متن تغییر کرد'
        db.update_payload(key, item)
        return 'تیتر', 'زیرتیتر', 'گزارش'

    monkeypatch.setattr(editorial.card_copy, 'for_item', change)
    monkeypatch.setattr(news_digest, 'select_stories', lambda *a, **kw: [
        dict(item=db.get(key)['payload'], key=key, category=None, title='خبر', preview_photo_id=None)])
    now = int(time.time()*1000)
    if kind == 'roundup':
        monkeypatch.setattr(editorial_copy, '_compose', lambda *a: change() and {})
        payload = editorial_copy.roundup('بارکولا')
    elif kind == 'cover':
        payload = cover_editor.cover(db.get(key))
    elif kind == 'digest':
        payload = cover_editor.digest(now)
    else:
        payload = {}
        news_digest.build_digest(now,'digestv','cream',desk.tg.fetch_image,draft=payload)
    with pytest.raises(ValueError, match='تغییر'):
        editorial.validate(payload)


@pytest.mark.parametrize('original, changed', [
    ('لیورپول با گل صلاح ۲-۱ پیروز شد.', 'لیورپول با گل صلاح ۱-۲ پیروز شد.'),
    ('لیورپول با گل صلاح ۲-۱ پیروز شد.', 'لیورپول با گل دیاز ۲-۱ پیروز شد.'),
    ('لیورپول ۴۰ میلیون یورو پیشنهاد داد.', 'لیورپول ۴۰ میلیون پوند پیشنهاد داد.'),
])
def test_model_cannot_change_facts(monkeypatch, original, changed):
    monkeypatch.setattr(editorial_copy.translate, '_get_router', lambda: (Mock(), ['test']))
    monkeypatch.setattr(editorial_copy.translate, '_msg_text', lambda r: '{"texts":["' + changed + '"]}')
    assert editorial_copy._compose([original], 'خلاصه') == {}


def test_transfer_comparison_is_entity_and_currency_specific(desk):
    def report(i, player, currency):
        item = dict(source='Twitter',url=f'https://x.com/Writer{i}/status/{i}', published_at=time.time()-30+i,
                    title=f'Liverpool bid for Chelsea player {player}', translated={
                        'title':'پیشنهاد لیورپول به چلسی', 'body':f'خبر تازه. ۴۰ میلیون {currency}'})
        return db.save(item,status='sent_admin')
    a = report(1,'Barcola','پوند')
    assert desk.send_to_channel(a)[0]
    b = report(2,'Salah','پوند')
    assert editorial_reports.compare(b)[1] is None
    c = report(3,'Barcola','یورو')
    text, parent = editorial_reports.compare(c)
    assert parent is None and 'متناقض' in text and 'این مرحله 1' in text


def test_quoted_name_and_unique_originals_do_not_inflate_count(desk):
    key = save(1, original_source='@first', original_source_tag='Full Byline',
               original_sources=['@first', '@second','@SECOND'], translated={
                   'title':'پیشنهاد لیورپول برای بارکولا','body':'پیشنهاد ۴۰ میلیون یورو'})
    text, _ = editorial_reports.compare(key)
    assert 'Full Byline' in text and text.casefold().count('second') == 1 and 'این مرحله 1' in text


def test_edited_stat_is_kept_and_oversize_copy_is_rejected(desk):
    key = save(1)
    stat = '۷۰٪ - مالکیت توپ'
    _, parts = news_cards._summary_layout(stat, 'آمار', news_cards.FONTS['cardv'], 936)
    assert parts == [stat]
    payload = cover_editor.cover(db.get(key))
    cover_editor.edit(payload, 'title', 'م'*70)
    with pytest.raises(news_cards.CardError, match='جا نمی‌شود'):
        cover_editor.render(payload, [db.get(key)['payload']], desk.tg)
