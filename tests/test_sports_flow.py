from unittest.mock import Mock

import pytest

import config
import db
import matchday
import persian_commands
import sports_cards
import sports_flow as flow

URL = 'https://www.liverpoolfc.com/news/test'


@pytest.mark.parametrize(
    'text, expected',
    [
        ('گرافيك', '/graphic'),
        ('/روز‌بازی', '/matchday'),
        ('مچ دی', '/matchday'),
        ('استوری اخیر', '/digeststory recent'),
        ('وضعیت', '/status'),
        ('تیتر یک تیتر تازه', '/title یک تیتر تازه'),
        ('صف بررسی', '/queue review'),
        ('گرافیک نقل‌قول\nنام\nیک متن', '/graphic نقل‌قول\nنام\nیک متن'),
        ('/matchday off', '/matchday off'),
        ('وضعیت تیم', 'وضعیت تیم'),
        ('به روزرسانی بات فردا', 'به روزرسانی بات فردا'),
    ],
)
def test_alias(text, expected):
    assert persian_commands.resolve(text) == expected


@pytest.fixture
def bot(patched_main, monkeypatch):
    monkeypatch.setattr(config, 'ADMIN_USER_IDS', [1, 2])
    monkeypatch.setattr(config, 'ADMIN_CHAT_ID', '-100')
    tg = patched_main.tg
    tg.send_message = Mock(wraps=tg.send_message)
    tg.upload_photo = Mock(return_value={'message_id': 900, 'preview_photo_id': 'rendered'})

    def send(text, reply=None, user=1):
        patched_main.handle_message(
            {'text': text, 'chat': {'id': -100}, 'from': {'id': user}, 'reply_to_message': reply}
        )

    def message():
        return {
            'chat': {'id': -100},
            'message_id': len(tg.sent_messages) + 1,
            'reply_markup': tg.send_message.call_args.kwargs['reply_markup'],
        }

    def tap(choice, msg=None, user=1):
        msg = msg or message()
        key = next(
            b['callback_data']
            for line in msg['reply_markup']['inline_keyboard']
            for b in line
            if b['callback_data'].endswith(':sport_' + choice)
        )
        patched_main.handle_callback({'message': msg, 'data': key, 'from': {'id': user}, 'id': 'test'})

    return tg, send, message, tap


@pytest.mark.parametrize('kind', sports_cards.TEMPLATES)
@pytest.mark.parametrize('source', ['', URL])
def test_each_graphic_from_menu(bot, kind, source):
    tg, send, message, tap = bot
    send('گرافیک')
    tap(kind)
    prompt = message()
    example = flow.EXAMPLES[kind][1]
    send(example + '\n' + source, prompt)
    assert not tg.upload_photo.called
    tap('confirm')
    assert tg.upload_photo.call_count == 1, tg.sent_messages[-1]
    assert str(tg.upload_photo.call_args.args[0]) == '-100'
    caption = tg.upload_photo.call_args.kwargs['caption']
    assert (URL in caption) == bool(source)
    assert ('منبع' in caption) == bool(source)
    assert caption == caption.rstrip()
    assert not any(c[0] == 'send_post' for c in tg.calls)


def test_form_is_bound_to_owner_and_step(bot):
    tg, send, message, tap = bot
    send('/graphic')
    menu = message()
    tap('quote')
    prompt = message()
    tap('xi', menu)
    assert 'فعال نیست' in tg.sent_messages[-1]
    send(URL, prompt, user=2)
    assert 'فعال نیست' in tg.sent_messages[-1]
    send('نام\nمتن\nhttps://bad url', prompt)
    assert 'معتبر' in tg.sent_messages[-1]
    send('نام\nمتن\n' + URL, prompt)
    confirm = message()
    tap('confirm', confirm, user=2)
    assert not tg.upload_photo.called
    tap('confirm', confirm)
    tap('confirm', confirm)
    assert tg.upload_photo.call_count == 1


def test_match_actions_and_stale_match(bot):
    tg, send, message, tap = bot
    send('روز بازی')
    tap('start')
    send('لیورپول، آرسنال\nالان', message())
    assert not matchday.state()
    tap('confirm')
    assert matchday.state()['phase'] == 0
    send('/matchday')
    tap('goal')
    tap('awaygoal')
    send('۳۱، مهاجم', message())
    assert 'score' not in matchday.state()
    tap('confirm')
    assert matchday.state()['score'] == [0, 1]
    assert 'منبع' not in tg.sent_messages[-1]
    send('روز بازی نیمه\n۰-۱\nشوت، ۲، ۵\n' + URL)
    tap('confirm')
    assert matchday.state()['phase'] == 4
    send('روز بازی نتیجه\n۰-۱')
    tap('confirm')
    assert matchday.state()['phase'] == 6
    send('مچ‌دی')
    tap('off')
    assert matchday.state()
    pending = message()
    matchday.save(dict(matchday.state(), id='different'))
    tap('stop', pending)
    assert matchday.state()['id'] == 'different'
    send('روز بازی پایان')
    tap('stop')
    assert not matchday.state()


def test_shortcut_and_back(bot):
    tg, send, message, tap = bot
    send('گرافیک مقایسه\nصلاح، ساکا\nشوت، ۵، ۴\n' + URL)
    assert 'تأیید' in tg.sent_messages[-1]
    tap('back')
    tap('xi')
    send('یک، دو، سه', message())
    assert '۱۱' in tg.sent_messages[-1]
    assert not tg.upload_photo.called


def test_inherit_source_correct_and_confirm(bot):
    tg, send, message, tap = bot
    db.save(
        {
            'url': URL,
            'title': 'Match preview',
            'source': 'LFC',
            'translated': {'title': 'صحبت‌های سرمربی', 'body': 'بازی امشب در آنفیلد برگزار می‌شود.'},
        },
        status='sent_admin',
        admin_msg=99,
    )
    send('گرافیک', {'message_id': 99})
    tap('quote')
    send('سرمربی\nمتن اول', message())
    assert URL in tg.sent_messages[-1]
    tap('correct')
    send('سرمربی\nمتن دوم', message())
    tap('confirm')
    caption = tg.upload_photo.call_args.kwargs['caption']
    assert URL in caption and 'متن دوم' in caption and 'متن اول' not in caption


def test_failed_preview_cannot_start_match(bot):
    tg, send, _message, tap = bot
    send('روز بازی شروع\nلیورپول، آرسنال\nالان\n' + URL)
    tg.upload_photo.return_value = None
    tap('confirm')
    assert not matchday.state()


def test_unlisted_member_can_open_menu_but_invalid_source_is_rejected(bot):
    tg, send, _message, _tap = bot
    send('گرافیک', user=77)
    assert 'کدام کارت' in tg.sent_messages[-1]
    send('گرافیک نقل قول\nنام\nمتن\nhttps://bad url')
    assert 'معتبر' in tg.sent_messages[-1]
    assert not tg.upload_photo.called


def test_tehran_time():
    assert flow.when('۱۴۰۳/۰۱/۰۱ ۱۹:۳۰') == '2024-03-20T19:30:00+03:30'
    with pytest.raises(ValueError):
        flow.when('فردا ۲۶:۳۰')
