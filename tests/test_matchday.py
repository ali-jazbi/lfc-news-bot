from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from unittest.mock import Mock

from PIL import Image
import pytest

import config
import db
import matchday
import sports_cards


def sample(kind):
    now = datetime.now(timezone.utc)
    teams = dict(home='لیورپول', away='آرسنال')
    fields = {
        'fixture': dict(**teams, kickoff=(now + timedelta(minutes=55)).isoformat()),
        'quote': dict(speaker='سرمربی', quote='برای دیدار بعدی آماده می‌شویم.'),
        'xi': dict(players=['دروازه‌بان','مدافع راست','مدافع میانی','مدافع دوم','مدافع چپ',
                            'هافبک دفاعی','هافبک میانی','هافبک چپ','بال راست','مهاجم','بال چپ'],
                   formation=[4,3,3]),
        'scorers': dict(**teams, score='2-0', goals=[dict(player='مهاجم',minute='15'),
                                                    dict(player='هافبک',minute='90+2')]),
        'compare': dict(first='بازیکن اول', second='بازیکن دوم', stats=[dict(first='۳',stat='شوت',second='۴')]),
        'injuries': dict(injuries=[dict(player='مدافع',status='در حال درمان')]),
        'transfer': {'player':'بازیکن', 'from':'باشگاه مبدأ', 'to':'لیورپول','official': True},
        'next': dict(fixtures=[dict(opponent='حریف '+str(i), kickoff=(now+timedelta(days=i)).isoformat())
                               for i in range(1,6)]),
    }
    return dict(verified=True, source='https://www.liverpoolfc.com/news/test', **fields[kind])


@pytest.mark.parametrize('kind', sports_cards.TEMPLATES)
@pytest.mark.parametrize('font,theme,story', [('cardv','red',False), ('cardy','cream',True), ('cardv','black',True)])
def test_verified_graphics(kind,font,theme,story):
    image = sports_cards.render(kind,sample(kind),font,theme,story=story)
    assert Image.open(BytesIO(image)).size == (1080,1920 if story else 1350)


def test_unverified_and_missing_fields():
    for kind in sports_cards.TEMPLATES:
        with pytest.raises(ValueError):
            sports_cards.lines(kind, dict(sample(kind), verified=False))
    assert 'احتمالی' in sports_cards.lines('xi',dict(sample('xi'),predicted=True,verified=False))[0]
    with pytest.raises(ValueError):
        sports_cards.lines('xi', dict(sample('xi'), players=['الف']*11))
    with pytest.raises(ValueError):
        sports_cards.lines('compare',dict(sample('compare'),stats=[dict(stat='گل',first='1')]))
    with pytest.raises(ValueError):
        sports_cards.lines('scorers',dict(sample('scorers'),score='4-1'))
    with pytest.raises(ValueError):
        sports_cards.lines('transfer', dict(sample('transfer'),official=False))


def test_matchday_from_poster_to_reactions(patched_main, monkeypatch):
    monkeypatch.setattr(config, 'ADMIN_USER_IDS', [1])
    tg = patched_main.tg
    tg.upload_photo = Mock(return_value={'message_id':900, 'preview_photo_id':'id'})

    def run(action, data):
        text = f'/matchday {action} '+json.dumps(data,ensure_ascii=False)
        patched_main.handle_message({'from':{'id':1},'chat':{'id':-100},'text':text})

    assert matchday.priority() is None
    run('start', sample('fixture'))
    assert matchday.state()['phase'] == 0
    run('predicted', dict(sample('xi'),verified=False))
    assert 'احتمالی' in tg.upload_photo.call_args.kwargs['caption']
    matchday.remind(tg,-100)
    matchday.remind(tg,-100)
    assert len(tg.sent_messages) == 1
    run('lineup', dict(sample('xi'),verified=False))
    assert matchday.state()['phase'] == 1
    run('lineup', sample('xi'))
    assert matchday.state()['phase'] == 2
    key = db.save(dict(source='Twitter', title='Unrelated',url='https://x.com/S/status/1'))
    goal = db.save(dict(source='Twitter',title='Liverpool goal against Arsenal', url='https://x.com/S/status/2'))
    assert db.queue_items(limit=1,priority=matchday.priority())[0]['key'] == goal
    assert db.get(key)['status'] == 'new'
    event = dict(source=sample('fixture')['source'],verified=True,score='1-0',minute='20',text='گل لیورپول')
    run('goal', event)
    assert 'score' not in matchday.state()
    kickoff = matchday.state()['kickoff']
    monkeypatch.setattr(matchday.time, 'time', lambda: kickoff + 1200)
    run('goal', dict(event, score='3-1'))
    assert 'score' not in matchday.state()
    run('goal',event)
    run('change',dict(event,text='تعویض',minute='30'))
    run('event',dict(event,text='اخراج',minute='32'))
    assert matchday.state()['score'] == [1,0]
    run('half',event)
    assert matchday.state()['phase'] == 3
    run('half',dict(event,stats=[dict(home='۵',stat='شوت',away='۲')]))
    assert matchday.state()['phase'] == 4
    assert 'نیمه' in tg.upload_photo.call_args.kwargs['caption']
    run('final',dict(event,score='0-1'))
    assert matchday.state()['phase'] == 4
    run('final',event)
    assert matchday.state()['final_at'] == kickoff + 1200
    assert 'نتیجهٔ نهایی' in tg.upload_photo.call_args.kwargs['caption']
    run('reaction',sample('quote'))
    assert matchday.state()['phase'] == 7
    assert matchday.priority() is None
    assert not any(call[0]=='send_post' for call in tg.calls)


def test_scoreless_half_and_final():
    data = dict(sample('fixture'), score='0-0', stats=[dict(stat='شوت', home='۲', away='۳')])
    for kind in ('half', 'final', 'scorers'):
        assert Image.open(BytesIO(sports_cards.render(kind, data))).size == (1080,1350)


@pytest.mark.parametrize('change', ['off', 'expired', 'replacement', 'phase', 'score'])
def test_matchday_draft_must_still_describe_the_active_match(change, patched_main, monkeypatch):
    import editorial

    current, payload = matchday.advance('start', sample('fixture'))
    matchday.save(current)
    monkeypatch.setattr(config, 'CHANNEL_ID', '-100888')
    monkeypatch.setattr(matchday.time, 'time', lambda: current['kickoff'] + 100)
    event = dict(source=sample('fixture')['source'],verified=True,score='1-0',minute='2',text='گل لیورپول')
    current, payload = matchday.advance('goal', event)
    matchday.save(current)
    editorial.preview(patched_main.tg, 1, -100, payload)
    row = db.draft(1,-100,preview=2)
    if change == 'off':
        matchday.save({})
    elif change == 'expired':
        monkeypatch.setattr(matchday.time, 'time', lambda: current['kickoff']+13*3600)
    elif change == 'replacement':
        matchday.save(dict(current, id='new'))
    elif change == 'phase':
        matchday.save(dict(current, phase=4))
    else:
        matchday.save(dict(current, score=[2,0]))
    send = Mock()
    with pytest.raises(ValueError, match='بازی'):
        editorial.publish(patched_main.tg,row,False,send)
    send.assert_not_called()


def test_reactions_start_at_final_whistle(monkeypatch):
    import editorial_copy
    archive = Mock(return_value=[])
    monkeypatch.setattr(editorial_copy.reports, 'archive', archive)
    with pytest.raises(ValueError, match='پیدا نشد'):
        editorial_copy.roundup('', match={'teams':['لیورپول','آرسنال'], 'kickoff':10, 'final_at':50})
    archive.assert_called_once_with(50)
