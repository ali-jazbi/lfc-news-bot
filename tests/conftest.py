"""فیکسچرهای مشترک تست — کاملاً بدون شبکه (همه چیز mock می‌شود)."""
import json
import os
import sys
import time
from unittest.mock import patch

import pytest

# پروژه root را به sys.path اضافه کن (اجرای pytest از tests/)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Never load the developer's real secrets/admin permissions into unit tests.
with patch('dotenv.load_dotenv', return_value=False):
    import config


@pytest.fixture(autouse=True)
def isolated_provider_health(monkeypatch, tmp_path):
    import health
    monkeypatch.setattr(health, 'STATE_PATH', str(tmp_path / 'health.json'))
    monkeypatch.setattr(health, '_state', {'providers': {}, 'sources': {}, 'counters': {}, 'provider_gate_version': 2})
    monkeypatch.setattr(health, '_inflight', set())
    monkeypatch.setattr(health, '_notifier', None)
    monkeypatch.setattr(health, '_alerted', set())


@pytest.fixture(autouse=True)
def isolated_key_rotation(monkeypatch):
    import config
    import translate
    monkeypatch.setattr(config, 'LLM_KEY_ROTATION', 'fallback')
    monkeypatch.setattr(translate, '_key_cursors', {})


# --------------------------------------------------------------- DB ایزوله
@pytest.fixture(autouse=True)
def multi_source_test_mode(monkeypatch):
    """Legacy tests exercise optional sources; production defaults are tested separately."""
    import config
    monkeypatch.setattr(config, 'CORE_SOURCES_ONLY', False)
    monkeypatch.setattr(config, 'ENABLE_OUTLET_RSS', True)
    monkeypatch.setattr(config, 'ENABLE_NEWS_SEARCH', True)
    monkeypatch.setattr(config, 'OUTLET_RSS_SOURCES', ['all'])


@pytest.fixture(autouse=True)
def isolated_media_previews(monkeypatch):
    from sources import media_preview
    monkeypatch.setattr(media_preview, '_cache', {})
    monkeypatch.setattr(media_preview, 'http_get', lambda *a, **k: None)


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    """DB جدا روی دیسک موقت + reset اتصال جهانی."""
    import db
    import config
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(config, "HERMES_ENABLED", False)
    monkeypatch.setattr(config, "ENABLE_USERBOT_VIDEOS", False)
    db._conn = None
    db.init()
    yield db
    try:
        db._conn.close()
    except Exception:
        pass
    db._conn = None


@pytest.fixture()
def news_db(tmp_db):
    return tmp_db


@pytest.fixture()
def offline_card_copy(monkeypatch):
    import card_copy
    monkeypatch.setattr(card_copy.translate, '_get_router', lambda: (None, []))
    card_copy._generate.cache_clear()
    yield
    card_copy._generate.cache_clear()


@pytest.fixture(autouse=True)
def isolated_pipeline_storage(tmp_db):
    """Polling/checkpoint/name tests must never open the local production database."""
    yield


# ------------------------------------------------------------- آیتم نمونه
@pytest.fixture()
def sample_item():
    return {
        "source": "Fabrizio Romano",
        "source_tag": "Fabrizio Romano",
        "url": "https://x.com/FabrizioRomano/status/111",
        "title": "Liverpool are working on Bradley Barcola deal",
        "body": ("To be clear: Liverpool are working on Bradley Barcola deal but "
                 "don't expect anything to be agreed in the next hours. Talks are "
                 "ongoing and will take time. Barcola is keen on the move."),
        "image": None,
        "priority": True,
    }


@pytest.fixture()
def official_item():
    return {
        "source": "LFC Official",
        "source_tag": "Liverpool FC",
        "url": "https://www.liverpoolfc.com/news/statement-123",
        "title": "Liverpool FC confirm new contract for Mohamed Salah",
        "body": ("Liverpool Football Club is delighted to confirm that Mohamed "
                 "Salah has signed a new contract extension. The forward has "
                 "committed his future to the club."),
        "image": None,
    }


@pytest.fixture()
def irrelevant_item():
    return {
        "source": "Twitter",
        "source_tag": "Unknown Account",
        "handle": "@random123",
        "url": "https://x.com/random123/status/999",
        "title": "My weekend trip to Italy was amazing",
        "body": ("Spent the weekend hiking through the Italian countryside, the "
                 "food was incredible and the views were stunning."),
        "image": None,
    }


# ---------------------------------------------------------------- فیک تلگرام
class FakeTelegram:
    """شبیه‌ساز telegram_api.Telegram — همه متدها record می‌شوند."""

    def download_preview_photo(self, file_id):
        self.calls.append(("download_preview_photo", file_id))
        return None

    def __init__(self):
        self.calls = []
        self.last_error = ""
        self.fail_send = False
        self.sent_messages = []
        self.edits = []

    def _maybe_fail(self):
        if self.fail_send:
            self.last_error = "test failure"
            return None
        return {"message_id": len(self.sent_messages) + 1}

    def send_message(self, chat_id, text, reply_markup=None, disable_preview=True,
                     silent=False, reply_to=None):
        self.calls.append(("send_message", chat_id, text, reply_to))
        self.sent_messages.append(text)
        r = self._maybe_fail()
        if r:
            r["text"] = text
        return r

    def send_post(self, chat_id, text, image=None, images=None, video=None,
                  thumb=None, reply_markup=None, silent=False, reply_to=None, require_photo=False):
        self.calls.append(("send_post", chat_id, text, video))
        self.sent_messages.append(text)
        r = self._maybe_fail()
        if r:
            r["text"] = text
        return r

    def send_video(self, chat_id, video_url, caption=None, reply_markup=None,
                   silent=False, thumb=None, reply_to=None):
        self.calls.append(("send_video", chat_id, video_url))
        return self._maybe_fail()

    def upload_video(self, chat_id, video_bytes, caption=None, reply_markup=None,
                     silent=False, filename="video.mp4"):
        self.calls.append(("upload_video", chat_id, filename))
        return self._maybe_fail()

    def send_media_group(self, chat_id, image_urls, caption=None, silent=False,
                        media_type="photo", reply_to=None):
        self.calls.append(("send_media_group", chat_id, len(image_urls), media_type, caption))
        return self._maybe_fail()

    def get_updates(self, offset=None, timeout=30):
        return []

    def get_me(self):
        return {"username": "testbot"}

    def answer_callback(self, cid, text="", alert=False):
        self.calls.append(("answer_callback", cid, text))
        return True

    def edit_markup(self, chat_id, msg_id, markup):
        self.calls.append(("edit_markup", chat_id, msg_id))
        self.edits.append({'kind': 'markup', 'message_id': msg_id, 'markup': markup})
        return True

    def edit_caption(self, chat_id, msg_id, caption, kb=None):
        self.calls.append(("edit_caption", chat_id, msg_id))
        self.edits.append({'kind': 'caption', 'message_id': msg_id, 'text': caption, 'markup': kb})
        return True

    def edit_text(self, chat_id, msg_id, text, kb=None):
        self.calls.append(("edit_text", chat_id, msg_id))
        self.edits.append({'kind': 'text', 'message_id': msg_id, 'text': text, 'markup': kb})
        return True

    def delete_message(self, chat_id, msg_id):
        self.calls.append(("delete_message", chat_id, msg_id))
        return True


@pytest.fixture()
def fake_tg():
    return FakeTelegram()


@pytest.fixture()
def patched_main(monkeypatch, tmp_db, fake_tg):
    """main را با فیک تلگرام و ترجمه فیک آماده می‌کند (بدون شبکه)."""
    import main
    monkeypatch.setattr(main, "tg", fake_tg)
    if not config.ADMIN_CHAT_ID:
        monkeypatch.setattr(config, "ADMIN_CHAT_ID", "-100")
    if not config.ADMIN_USER_IDS:
        monkeypatch.setattr(config, "ADMIN_USER_IDS", [1])

    def _fake_translate(item):
        return {
            "title": "عنوان فارسی",
            "body": ("متن کامل فارسی درباره لیورپول که برای تست به اندازه کافی "
                     "طولانی است تا از حداقل طول مورد نیاز عبور کند و شامل "
                     "اطلاعات اصلی خبر باشد. مذاکرات ادامه دارد و هر لحظه ممکن "
                     "است جزئیات تازه‌ای درباره رقم نهایی و ساختار پرداخت "
                     "منتشر شود. منابع نزدیک به باشگاه تأکید کرده‌اند که توافق "
                     "هنوز قطعی نشده و روزهای آینده تعیین‌کننده است."),
            "importance": "normal",
            "tags": [],
            "provider": "test",
        }

    monkeypatch.setattr(main.translate, "translate", _fake_translate)
    monkeypatch.setattr(main.translate, "providers_available", lambda: True)
    monkeypatch.setattr(main.channel_guard, "check", lambda tr, item=None: None)
    monkeypatch.setattr(main, "DRY_RUN", False)
    return main


# ----------------------------------------------------------------- فیک هرمس
class FakeHermesClient:
    """شبیه‌ساز HermesClient — تست‌ها رفتار را ست می‌کنند."""

    def __init__(self, analysis=None, verification=None, review=None,
                 image=None, fail=False):
        self.analysis = analysis
        self.verification = verification
        self.review = review
        self.image = image
        self.fail = fail
        self.calls = []

    def analyze(self, item, tier="medium"):
        self.calls.append(("analyze", tier))
        if self.fail:
            raise Exception("AI provider down")
        return self.analysis

    def verify(self, item, claim, evidence):
        self.calls.append(("verify", len(evidence)))
        if self.verification:
            return self.verification
        from ai.schemas import VerificationResult
        return VerificationResult(confidence=0.5, verified=bool(evidence),
                                  evidence=evidence, claim=claim, checked_at=0)

    def review_translation(self, item, tr, examples):
        self.calls.append(("review_translation", len(examples)))
        if self.review:
            return self.review
        from ai.schemas import TranslationReview
        return TranslationReview(ok=True, score=0.95, issues=[])

    def select_image(self, item, candidates):
        self.calls.append(("select_image", len(candidates)))
        if self.image:
            return self.image
        from ai.schemas import ImageSelection
        return ImageSelection(image_url=None, confidence=0.0, reason="none")


@pytest.fixture()
def fake_hermes():
    return FakeHermesClient()
