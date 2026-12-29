"""LFC News Bot — حلقه اصلی.

حالت پیش‌فرض = manual:
  ربات فقط در گروه تست/ادمین پیش‌نمایش می‌گذارد. با دکمه
  "\U0001F4E4 نسخه آماده انتشار" یک پیام تمیز (بدون دکمه و لینک منبع) در همان
  گروه می‌فرستد تا ادمین خودش فوروارد/کپی کند.
  با دکمه "\U0001F4E5 ارسال به کانال" مستقیم روی کانال عمومی منتشر می‌شود.

دستورات:
  python main.py --sample        → ۲ خبر نمونه (حتی اگر هیچ خبر تازه‌ای نباشد)
  python main.py --test          → یک سیکل واقعی، فیلتر تکراری خاموش
  python main.py --once          → یک سیکل عادی
  python main.py                 → سرویس دائمی
  پرچم --dry-run را به هرکدام اضافه کنی → چیزی به تلگرام نمی‌رود
"""
import argparse
import logging
import os
import re
import sys
import threading
import time
from collections import deque
from logging.handlers import RotatingFileHandler

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import channel_guard
import config
import db
import formatter
import health
import media
import sample_item
import source_health
import source_policy
import translate
import news_policy
import names
import discovery
import admin_news
import bot_update
import diagnostics
import editorial
import editorial_copy
import editorial_reports
import persian_commands
import card_copy
import matchday
from news_cards import CardError
from sources.base import SourceBatch
from concurrent.futures import ThreadPoolExecutor, as_completed
from ai.tracing import news_id_of, trace
from sources import lfc_official, romano, twitter, outlet_rss, bluesky
from telegram_api import REJECTED, Telegram, preview_photo_id


def _setup_logging():
    """دو خروجی: کنسول (خلاصه) و فایل چرخشی (کامل، با تاریخ)."""
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    con = logging.StreamHandler()
    con.setFormatter(logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)-12s | %(message)s", "%H:%M:%S"))
    root.addHandler(con)

    try:
        os.makedirs("logs", exist_ok=True)
        # ۵ فایل ۲ مگابایتی → حداکثر ۱۰ مگابایت، دیسک پر نمی‌شود
        fh = RotatingFileHandler(
            os.path.join("logs", "bot.log"),
            maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8",
        )
        fh.setFormatter(logging.Formatter(
            "%(asctime)s | %(levelname)-7s | %(name)-12s | %(message)s"))
        root.addHandler(fh)

        # خطاها جداگانه هم ثبت می‌شوند تا زیر انبوه لاگ گم نشوند
        eh = RotatingFileHandler(
            os.path.join("logs", "errors.log"),
            maxBytes=1024 * 1024, backupCount=3, encoding="utf-8",
        )
        eh.setLevel(logging.WARNING)
        eh.setFormatter(logging.Formatter(
            "%(asctime)s | %(levelname)-7s | %(name)-12s | %(message)s"))
        root.addHandler(eh)
    except Exception as e:
        con.handle(logging.LogRecord(
            "main", logging.WARNING, "", 0,
            "نوشتن لاگ روی فایل ممکن نشد: %s", (e,), None))


_setup_logging()
log = logging.getLogger("main")

tg = Telegram()
DRY_RUN = False
_stop = threading.Event()
_restart_requested = threading.Event()
_service_mode = False
_check_running = False


# ------------------------------------------------------------------ collect
def _sources():
    """لیست (source_id, label, fn) — با احترام به ENABLE_* فعلی."""
    out = []
    # Normal club summaries are independent of full-article publishing.
    if source_policy.source_enabled('lfc_official'):
        out.append(("lfc_official", "سایت باشگاه", lfc_official.fetch))
    if source_policy.source_enabled('outlet_rss'):
        out.append(("outlet_rss", "خبرگزاری رسمی", outlet_rss.fetch))
    if source_policy.source_enabled('bluesky'):
        out.append(("bluesky", "بلواسکای", bluesky.fetch))
    if source_policy.source_enabled('twitter'):
        out.append(("twitter", "توییتر", twitter.fetch_batch))
    elif source_policy.source_enabled('romano'):
        out.append(("romano", "رومانو", romano.fetch))
    # منابع RSS جدید (اختیاری، OUTLET_RSS_SOURCES) — آخر لیست تا خبر توییتر
    # در سقف آیتم‌های هر سیکل عقب نیفتد؛ سلامت/backoff مستقل از بقیه.
    if source_policy.source_enabled('news_search'):
        out.append(('news_search', 'جست‌وجوی اخبار', discovery.fetch_search))
    if source_policy.source_enabled('rss_extra'):
        out.append(("rss_extra", "منابع RSS جدید", outlet_rss.fetch_extra))
    return out


def _fetch_source(source_id, label, fn):
    """یک منبع را می‌خواند؛ سلامت و backoff (مرحله ۹) را اعمال می‌کند.
    هیچ‌وقت exception به بیرون نمی‌دهد — یک منبع خراب کل چرخه را نمی‌شکند."""
    if not source_health.is_due(source_id):
        log.debug("source %s in backoff — skipped this cycle", source_id)
        return []
    t0 = time.time()
    try:
        got = fn(limit=config.FETCH_ITEMS_PER_SOURCE)
        batch = got if isinstance(got, SourceBatch) else SourceBatch(got or [])
        received = len(batch.items)
        inserted = db.ingest_batch(source_id, batch)
        health.record_counter("received", received)
        health.record_counter("exact_duplicates", received - inserted)
        got = batch.items
        ms = (time.time() - t0) * 1000
        health.record_ok(label, ms=ms, kind="source")
        source_health.mark_ok(source_id, items=len(got or []), latency_ms=ms)
        return got or []
    except Exception as e:
        health.record_fail(label, e, kind="source")
        source_health.mark_fail(source_id, error=str(e))
        log.error("source error %s: %s", label, e)
        return []


def collect():
    """همه منابع به‌صورت هم‌زمان خوانده می‌شوند (timeout isolation):
    یک منبع کند دیگر منبع‌های سالم را block نمی‌کند (مرحله ۱۰)."""
    sources = _sources()
    if not sources:
        return []
    results = {}
    with ThreadPoolExecutor(max_workers=min(len(sources), 5)) as pool:
        futures = {
            pool.submit(_fetch_source, sid, label, fn): sid
            for sid, label, fn in sources
        }
        for fut in as_completed(futures):
            sid = futures[fut]
            try:
                results[sid] = fut.result()
            except Exception as e:
                log.error("collect worker %s crashed: %s", sid, e)
                results[sid] = []
    items = []
    for sid, _, _ in sources:
        items += results.get(sid) or []
    discovery.discover_sources(items)
    return items


def _get_editor():
    """سردبیر AI — هر بار ساخته می‌شود تا state سبک بماند."""
    from ai import create_editor
    return create_editor()


_processing_keys = set()
_processing_lock = threading.Lock()


@bot_update.activity
def process_item(item, force=False, reply_to=None):
    """یک خبر را از مسیر کامل عبور می‌دهد و در گروه ادمین/تست می‌گذارد.

    force → فیلتر تکراری خاموش.
    reply_to → اگر ست شود، پیام پیش‌نمایش به آن message_id ریپلای می‌شود
    (برای وقتی ادمین خودش لینک توییت را فرستاده).
    وقتی HERMES_ENABLED=false رفتار قبلی دقیقاً حفظ می‌شود (فقط ترجمه + ارسال).
    """
    if bot_update.new_job_paused() or not item:
        return False

    reason = source_policy.disabled_reason(item)
    if reason:
        log.info("draft blocked: %s (%s)", reason, item.get('url'))
        return False

    key = db.make_key(item)
    with _processing_lock:
        if key in _processing_keys:
            log.info("Already processing %s — skipping concurrent run", key)
            return False
        if not force and db.is_duplicate(item):
            return False
        _processing_keys.add(key)
        # ثبت فوری با وضعیت processing تا سیکل‌های موازی متوجه شوند
        if not config.HERMES_ENABLED:
            db.save(item, status="processing")

    try:
        return _process_item_internal(item, key, force=force, reply_to=reply_to)
    except Exception as exc:
        log.exception("processing failed for %s", key)
        row = db.get(key)
        stage = "send" if row and row['payload'].get('translated') else "translation"
        db.stage_failed(key, stage, exc)
        return False
    finally:
        with _processing_lock:
            _processing_keys.discard(key)


def _has_translatable_text(text):
    """آیا متن حداقل یک حرف از هر الفبایی دارد؟

    ایموجی/عدد/لینک حرف نیستند — توییت‌های مدیا‌محض (مثل ⏳️ لیورپول)
    باید بدون ورود به موتور ترجمه مدیریه شوند وگرنه آلارم بی‌دلیل می‌دهند.
    """
    return bool(re.search(r"[^\W\d_]", text or "", re.UNICODE))


def _process_item_internal(item, key, force=False, reply_to=None):
    nid = news_id_of(item)
    notes = []
    editor = None

    if not config.HERMES_ENABLED and not force:
        stored = db.get(key)
        action, reason = news_policy.decision(item, discovered_at=stored['created_at'] if stored else None)
        item['editorial_decision'] = action
        item['editorial_reason'] = reason
        db.save(item, status=db.STATUS_DISCOVERED)
        if action == 'reject':
            db.mark_attempt(key, db.STATUS_REJECTED, error=reason)
            health.record_counter('policy_rejected')
            return False
        if action == 'hold':
            db.mark_attempt(key, db.STATUS_AWAITING_RELEVANCE, error=reason)
            return False
        log.debug('editorial review: %s', reason)

    # --------------------------------------------------------- مرحله AI
    if config.HERMES_ENABLED:
        db.save(item, status=db.STATUS_ANALYZING)
        try:
            editor = _get_editor()
            analysis = editor.analyze(item)
            db.record_analysis(key, analysis.to_dict())
            if analysis.decision == "reject":
                db.mark_attempt(key, db.STATUS_REJECTED,
                                error="AI: " + (analysis.reason or "rejected"))
                health.record_counter("ai_rejected")
                trace(nid, "DECISION", decision="reject",
                      reason=(analysis.reason or "")[:90])
                log.info("AI rejected (%s): %s", analysis.category,
                         (item.get("title") or "")[:70])
                return False
            if editor.needs_verification(analysis, item):
                db.mark_attempt(key, db.STATUS_VERIFICATION)
                try:
                    vr = editor.verify(item, analysis)
                    if vr and vr.verified:
                        notes.append(
                            "\u2705 راستی‌آزمایی شد ({:.0%} با {} شواهد)".format(
                                vr.confidence, len(vr.evidence)))
                    elif vr:
                        notes.append(
                            "\U0001F50D شواهد مستقل کافی نیست — لطفاً بازبینی کن")
                        health.record_counter("verification_human")
                except Exception as e:
                    log.warning("verification failed: %s", e)
                    notes.append("\U0001F50D راستی‌آزمایی ناقص بود — بازبینی کن")
                db.mark_attempt(key, db.STATUS_APPROVED_BY_AI)
            else:
                db.mark_attempt(key, db.STATUS_APPROVED_BY_AI)
        except Exception as e:
            log.exception("AI stage crashed for %s — continuing legacy path", nid)
            db.mark_attempt(key, db.STATUS_APPROVED_BY_AI, error=str(e)[:200])
            editor = None
    else:
        db.save(item, status="new")

    log.info("translating: %s", (item.get("title") or "")[:70])
    names.remember_unknowns(item)
    previous = db.get(key)
    tr = (item.get('translated') or {}) if (previous and previous.get('retry_stage') == 'send') else None
    if tr:
        pass
    elif not _has_translatable_text((item.get("title") or "") + " "
                                  + (item.get("body") or "")):
        # متن قابل ترجمه ندارد (فقط ایموجی/مدیا/لینک).
        if force:
            # لینک ادمین — ادمین خودش انتخاب کرده: متن اصلی passthrough می‌شود
            # تا پست مدیا‌محض به پیش‌نمایش برسد؛ بدون آلارم و بدون مصرف ترجمه.
            log.info("no translatable text — passing through untranslated")
            tr = {"title": item.get("title") or "", "body": item.get("body") or "",
                  "importance": "normal", "tags": [], "provider": "raw"}
        else:
            # آیتم ارگانیک بی‌متن — بی‌سروصدا رد می‌شود.
            log.info("skipped (no translatable text): %s",
                     (item.get("title") or "")[:50])
            db.mark_attempt(key, "skipped", error="no translatable text")
            trace(nid, "TRANSLATION", success=False, reason="no_text")
            return False
    else:
        try:
            tr = translate.translate(item)
        except Exception:
            if not DRY_RUN:
                diagnostics.record(item, None)
            raise
        if not DRY_RUN:
            diagnostics.record(item, tr)
    if not tr:
        if force:
            # لینک ادمین: ترجمه شکست خورد ولی آیتم (معمولاً مدیا) نباید گم شود —
            # پیش‌نویس با متن اصلی + نوت هشدار ساخته می‌شود؛ ادمین خودش تصمیم می‌گیرد.
            log.warning("translation failed on admin link — passing through untranslated")
            tr = {"title": item.get("title") or "", "body": item.get("body") or "",
                  "importance": "normal", "tags": [], "provider": "raw"}
        else:
            db.update_payload(key, item)
            if item.get('translation_failure_kind') == 'provider_unavailable':
                db.defer_translation(key, item.get('translation_retry_at') or time.time() + 60)
            else:
                db.stage_failed(key, "translation", "translation chain failed")
            trace(nid, "TRANSLATION", success=False)
            return False

    # QC ترجمه (مرحله ۶) — فقط وقتی HERMES روشن است
    if config.HERMES_ENABLED and editor is not None:
        from ai.quality_control import translate_with_qc
        try:
            tr, review, human_review = translate_with_qc(item, editor, tr=tr)
            if human_review:
                notes.append(
                    "\U0001FA7A ترجمه کیفیت پایینی دارد — قبل از انتشار اصلاح کن")
        except Exception as e:
            log.warning("translation QC failed: %s", e)

    # نگهبان کانال: خبر را نمی‌بلاکد، فقط به ادمین هشدار می‌دهد
    hit = channel_guard.check(tr, item)
    if hit:
        score, sample = hit
        try:
            published_by = db.similar_sources(
                item, hours=168, statuses=("approved", "published"), exclude_self=False
            )
        except Exception:
            published_by = []
        who = (" — منبعش در کانال: " + "، ".join(published_by[:3])) if published_by else ""
        notes.append(
            "\u26A0\uFE0F این خبر قبلاً در کانال منتشر شده (شباهت "
            + str(round(float(score))) + "٪)" + who
        )
        log.info("channel dupe warning (%d%%): %s", score, (tr.get("title") or "")[:50])
        log.debug("similar post in channel: %s", sample)
        health.record_counter("channel_dupe")

    # اگر منبع دیگری هم همین خبر را داده، جلویش را نمی‌گیریم
    # فقط به ادمین خبر می‌دهیم که تأیید دوم هم دارد
    try:
        others = db.similar_sources(item)
    except Exception:
        others = []
    if others:
        notes.append("\U0001F501 این خبر را این‌ها هم داده‌اند: " + "، ".join(others[:4]))
        log.info("shared with: %s", ", ".join(others[:4]))

    if not config.HERMES_ENABLED:
        from sources.media_preview import enrich
        enrich(item)
    item["translated"] = tr
    if config.HERMES_ENABLED:
        db.update_payload(key, item)
    else:
        db.save(item, status="new")
    admin_text = formatter.build_admin_caption(item, tr)
    if notes:
        admin_text += "\n" + "\n".join(notes)
    caption = admin_text

    if DRY_RUN:
        print("\n" + "=" * 60)
        print("IMAGE:", item.get("image"))
        print("IMAGES:", item.get("images"))
        print("VIDEO:", item.get("video_url"))
        print("VIDEO_THUMB:", item.get("video_thumb"))
        print(caption)
        original = formatter.build_original_message(item)
        if original:
            print("-" * 60)
            print(original)
        print("=" * 60 + "\n")
        db.set_status(key, "sent_admin")
        return True

    high = tr.get("importance") == "high"
    images = [u for u in (item.get("images") or []) if u]
    video = item.get("video_url")
    thumb = item.get("video_thumb")
    video_urls = [u for u in (item.get("video_urls") or []) if u]
    video_local = None
    thumb_local = None

    # عکس خودکار: HERMES روشن → انتخاب هوشمند (مرحله ۷)؛ خاموش → رفتار قدیمی
    if config.HERMES_ENABLED and editor is not None:
        if not images and not item.get("image") and not video:
            from ai.image_selector import select_image
            try:
                chosen, _ = select_image(item, editor)
                if chosen:
                    item["image"] = chosen
                    images = [chosen]
            except Exception as e:
                log.warning("image selection failed: %s", e)


    # خط لوله ویدیو ابری یا لوکال
    video_sent_by_userbot = False
    if video and config.ENABLE_USERBOT_VIDEOS and not DRY_RUN:
        try:
            import userbot_downloader
            ub = userbot_downloader.get_downloader()
            if ub.is_configured():
                tweet_url = item.get('video_source_url') or item.get("url") or video
                log.info("Requesting cloud video from @twittervid_bot for: %s", tweet_url)
                video_sent_by_userbot = ub.download_and_forward_sync(
                    tweet_url=tweet_url,
                    target_chat_id=config.ADMIN_CHAT_ID,
                    caption="",
                )
                if video_sent_by_userbot:
                    log.info("Cloud video delivered via UserBot successfully!")
                    msg = tg.send_message(
                        config.ADMIN_CHAT_ID,
                        caption,
                        reply_markup=formatter.keyboard(key, config.PUBLISH_MODE),
                        silent=not high,
                        reply_to=reply_to,
                    )
                    if msg:
                        status = db.STATUS_PENDING_ADMIN if config.HERMES_ENABLED else "sent_admin"
                        db.set_admin_msg(key, msg.get("message_id"), status=status)
                        return True
                    db.stage_failed(key, 'send', 'admin video preview text failed')
                    return False
        except Exception as e:
            log.warning("UserBot cloud download failed, falling back to local: %s", e)

    # خط لوله ویدیو محلی (در صورت عدم استفاده از یوزربات)
    if video and not video_sent_by_userbot and not DRY_RUN:
        try:
            mp = media.process(video, thumb)
            if mp["ok"]:
                video_local = mp["video_path"]
                thumb_local = mp["thumb_path"]
                trace(nid, "VIDEO", state="ready",
                      duration=round(mp.get("duration") or 0, 1))
            else:
                trace(nid, "VIDEO", state=mp.get("state"),
                      error=(mp.get("error") or "")[:90])
                if mp.get("retry"):
                    notes.append("\U0001F3AC ویدیو با URL مستقیم امتحان می‌شود: "
                                 + (mp.get("error") or "")[:60])
                    caption = formatter.build_admin_caption(item, tr)
                    if notes:
                        caption += "\n" + "\n".join(notes)
                else:
                    notes.append("\U0001F3AC ویدیو نامعتبر بود: "
                                 + (mp.get("error") or "")[:60])
                    video = None
                    caption = formatter.build_admin_caption(item, tr)
                    if notes:
                        caption += "\n" + "\n".join(notes)
        except Exception as e:
            log.warning("video pipeline failed: %s", e)

    msg = None
    preview_media = None
    if video and not video_sent_by_userbot and not DRY_RUN:
        # چند ویدیو → آلبوم ویدیویی با یک کپشن مشترک روی مورد اول
        to_send = video_urls if len(video_urls) >= 2 else ([video] if video else [])
        if len(to_send) >= 2:
            res = tg.send_media_group(config.ADMIN_CHAT_ID, to_send,
                                     caption=caption,
                                     silent=not high,
                                     media_type="video")
            if res:
                preview_media = res
                msg = tg.send_message(
                    config.ADMIN_CHAT_ID,
                    "\u200b",
                    reply_markup=formatter.keyboard(key, config.PUBLISH_MODE),
                    silent=not high,
                    reply_to=reply_to,
                )
            else:
                log.warning("video album failed (%s) — falling back to individual videos", tg.last_error)
                for vurl in to_send:
                    sent_video = tg.send_video(config.ADMIN_CHAT_ID, vurl, silent=not high,
                                               thumb=thumb_local or thumb, reply_to=reply_to)
                    if preview_photo_id(sent_video) and not preview_media:
                        preview_media = sent_video
                msg = tg.send_message(
                    config.ADMIN_CHAT_ID,
                    caption,
                    reply_markup=formatter.keyboard(key, config.PUBLISH_MODE),
                    silent=not high,
                    reply_to=reply_to,
                )
        else:
            if video_local:
                try:
                    with open(video_local, "rb") as fh:
                        preview_media = tg.upload_video(config.ADMIN_CHAT_ID, fh.read(),
                                        silent=not high,
                                        filename=os.path.basename(video_local),
                                        reply_to=reply_to)
                except Exception as e:
                    log.error("local video upload failed: %s", e)
                finally:
                    media.cleanup(video_local)
                    media.cleanup(thumb_local)
                    video_local = None
                    thumb_local = None
            else:
                if len(caption.encode('utf-16-le')) // 2 <= 1024:
                    msg = tg.send_video(config.ADMIN_CHAT_ID, video, caption=caption,
                                        reply_markup=formatter.keyboard(key, config.PUBLISH_MODE),
                                        silent=not high, thumb=thumb, reply_to=reply_to)
                else:
                    preview_media = tg.send_video(config.ADMIN_CHAT_ID, video, silent=not high, thumb=thumb, reply_to=reply_to)
            # Local uploads and long captions always receive the complete text separately.
            if not msg or len(caption.encode('utf-16-le')) // 2 > 1024:
                msg = tg.send_message(config.ADMIN_CHAT_ID, caption,
                                      reply_markup=formatter.keyboard(key, config.PUBLISH_MODE),
                                      silent=not high, reply_to=reply_to)
    elif len(images) >= 2:
        # دکمه روی آلبوم کار نمی‌کند — اول آلبوم را جدا می‌فرستیم،
        # بعد کپشن + دکمه‌ها را به صورت پیام متنی جداگانه
        preview_media = tg.send_media_group(config.ADMIN_CHAT_ID, images, silent=not high)
        msg = tg.send_message(
            config.ADMIN_CHAT_ID,
            caption,
            reply_markup=formatter.keyboard(key, config.PUBLISH_MODE),
            silent=not high,
            reply_to=reply_to,
        )
    else:
        msg = tg.send_post(
            config.ADMIN_CHAT_ID,
            caption,
            image=item.get("image"),
            video=video_local or video,
            thumb=thumb_local or thumb,
            reply_markup=formatter.keyboard(key, config.PUBLISH_MODE),
            silent=not high,
            reply_to=reply_to,
        )
    if msg:
        status = db.STATUS_PENDING_ADMIN if config.HERMES_ENABLED else "sent_admin"
        db.set_admin_msg(key, msg.get("message_id"), status=status,
                         preview_photo_id=preview_photo_id(preview_media) or preview_photo_id(msg))
        if not DRY_RUN and not bot_update.paused():
            try:
                editorial_reports.flag_preview(tg, item, key, msg.get('message_id'))
            except Exception as exc:
                log.debug("source comparison unavailable (%s)", type(exc).__name__)
        trace(nid, "TELEGRAM", upload="success")

        # متن  دیگر پیام جدا نمی‌گیرد — دکمه‌ی «📄 متن اصلی» روی همان پیش‌نمایش هست.

        log.info("\u2192 posted to group: %s", (item.get("title") or "")[:70])
        return True

    # شکست ارسال → هیچ‌وقت گم‌شدن ساکت: retry_pending با خطا و شمارنده تلاش
    err = getattr(tg, "last_error", "") or "send failed"
    db.stage_failed(key, "send", err)
    trace(nid, "TELEGRAM", upload="failed", retry_pending=True, error=err[:80])
    health.record_counter("send_failed")
    log.error("sending to group failed (check ADMIN_CHAT_ID): %s", err)
    return False


def _send_final_post(target, text, item, *, reply_to=None):
    """ارسال نسخه نهایی (کانال یا نسخه آماده گروه).

    برای چند ویدیو، آلبوم ویدیویی با یک کپشن مشترک روی مورد اول ارسال می‌شود؛
    برای تک‌ویدیو، رفتار قبلی حفظ می‌شود.
    """
    video = item.get("video_url")
    video_urls = [u for u in (item.get("video_urls") or []) if u]

    if (str(target) != str(config.channel_target()) and not reply_to and video
            and getattr(config, "ENABLE_USERBOT_VIDEOS", False)):
        try:
            import userbot_downloader
            ub = userbot_downloader.get_downloader()
            if ub.is_configured():
                tweet_url = item.get('video_source_url') or item.get("url") or video
                log.info("Final video via UserBot for: %s", tweet_url)
                if ub.download_and_forward_sync(
                    tweet_url=tweet_url,
                    target_chat_id=target,
                    caption=text,
                ):
                    return True
        except Exception as e:
            log.warning("UserBot final video failed, falling back to bot: %s", e)

    if len(video_urls) >= 2:
        res = tg.send_media_group(target, video_urls, caption=text, media_type="video", reply_to=reply_to)
        if res:
            return res
        log.warning("final media-group failed (%s) — falling back to single video", tg.last_error)
        video = video_urls[0]

    return tg.send_post(target, text,
                        **({'require_photo': True} if item.get('require_photo') else {}),
                        image=item.get("image"),
                        images=item.get("images"),
                        video=video,
                        thumb=item.get("video_thumb"), reply_to=reply_to)


def send_to_channel(key):
    """نسخه آماده انتشار را مستقیم روی کانال عمومی می‌فرستد.
    ادمین با این دکمه تصمیم می‌گیرد خبر مستقیم منتشر شود."""
    if DRY_RUN or bot_update.paused():
        return False, 'ارسال به کانال فعلاً متوقف است.'
    row = db.get(key)
    if not row:
        return False, "این خبر در دیتابیس نیست"
    if row['status'] in ('rejected', 'skipped', 'grouped', 'published'):
        return False, 'این خبر رد، تجمیع یا قبلاً منتشر شده؛ وضعیت آن را در /queue بررسی کن.'
    item = row["payload"]
    if source_policy.disabled_reason(item):
        return False, 'این منبع فعلاً غیرفعال است؛ انتشار متوقف شد.'
    tr = item.get("translated")
    if not tr or tr.get('provider') == 'raw' or item.get('admin_relevance') == 'unrelated':
        return False, "ترجمه ذخیره نشده"

    target = config.channel_target()
    if not target or str(target) == str(config.ADMIN_CHAT_ID):
        return False, "CHANNEL_ID یا CHANNEL_USERNAME در .env تنظیم نیست"

    text = formatter.build_caption(item, tr)
    if not db.claim_publication(key, target):
        return False, 'ارسال قبلاً انجام شده یا نتیجه نامشخص است. کانال را بررسی کن.'

    # حلقه بازخورد انسانی: تصمیم AI در برابر اقدام واقعی ادمین
    try:
        analysis = db.get_analysis(key)
        db.record_feedback(
            key,
            ai_decision=(analysis or {}).get("decision") if analysis else None,
            human_action="send_to_channel",
            reason="",
        )
    except Exception as e:
        log.debug("feedback record failed: %s", e)

    try:
        res = _send_final_post(target, text, item)
    except Exception:
        res = None
    if db.finish_publication(key, res, rejected=res is REJECTED):
        return True, "\u2705 روی کانال منتشر شد"
    if res is REJECTED:
        return False, 'تلگرام ارسال را رد کرد. خبر را بررسی و دوباره تأیید کن.'
    return False, "ارسال تأیید نشد. کانال را بررسی کن."


def approve(key, chat_id, from_user_id=None):
    """اگر PUBLISH_MODE == auto باشد مستقیم روی کانال منتشر می‌کند؛
    اگر manual باشد نسخه تمیز را در گروه ادمین می‌گذارد.

    from_user_id → اگر USER_PUBLISH_MODE=user باشد و یوزربات سالم، نسخه آماده
    از طرف اکانت خودِ ادمینِ کلیک‌کننده ارسال می‌شود تا قابل ادیت باشد؛
    در غیر این صورت همان مسیر قبلی (بات)."""
    row = db.get(key)
    if not row:
        return False, "این خبر در دیتابیس نیست"
    if row['status'] in ('rejected', 'skipped', 'grouped', 'published'):
        return False, 'این خبر رد، تجمیع یا قبلاً منتشر شده؛ وضعیت آن را در /queue بررسی کن.'
    item = row["payload"]
    if source_policy.disabled_reason(item):
        return False, 'این منبع فعلاً غیرفعال است؛ انتشار متوقف شد.'
    tr = item.get("translated")
    if not tr:
        return False, "ترجمه ذخیره نشده"

    text = formatter.build_caption(item, tr)
    images = item.get("images")

    # حلقه بازخورد انسانی (مرحله ۱۲): تصمیم AI در برابر اقدام واقعی ادمین
    try:
        analysis = db.get_analysis(key)
        db.record_feedback(
            key,
            ai_decision=(analysis or {}).get("decision") if analysis else None,
            human_action="approve",
            reason="",
        )
    except Exception as e:
        log.debug("feedback record failed: %s", e)

    # ارسال از طرف خود ادمین (قابل ادیت بعداً)
    upm = getattr(config, "USER_PUBLISH_MODE", "bot")
    if upm in ("user", "saved"):
        try:
            import userbot_downloader
            ub = userbot_downloader.get_downloader()
            if ub.is_configured():
                # saved → Saved Messages خود یوزربات (hidden sender، قابل ادیت)
                dest = "me" if upm == "saved" else chat_id
                if ub.send_as_user_sync(
                        text=text, target_chat_id=dest,
                        image=item.get("image"),
                        images=[u for u in (item.get("images") or []) if u],
                        video=item.get("video_url"),
                        thumb=item.get("video_thumb")):
                    db.set_status(key, "approved")
                    where = "Saved Messages" if upm == "saved" else "اکانت شما"
                    return True, f"\U0001F4E4 نسخه آماده در {where} ارسال شد (قابل ادیت)"
            log.warning("userbot user-publish unavailable — falling back to bot")
        except Exception as e:
            log.warning("userbot user-publish failed: %s — falling back to bot", e)

    res = _send_final_post(chat_id, text, item)
    if res:
        db.set_status(key, "approved")
        return True, "\U0001F4E4 نسخه آماده ارسال شد"
    return False, "خطا در ارسال نسخه نهایی"


# ------------------------------------------------------------------ poller
_last_prune = [0.0]


def maybe_prune():
    """هر PRUNE_INTERVAL یک‌بار دیتابیس را پاک‌سازی می‌کند تا حافظه اشتراکی
    پر نشود. فقط ردیف‌های قدیمی/فشرده می‌شوند — ردیف تازهٔ لازم برای دکمه‌ها
    دست نمی‌خورد."""
    interval = int(os.environ.get("DB_PRUNE_INTERVAL_SECONDS", "3600"))
    if interval <= 0:
        return
    now = time.time()
    if now - _last_prune[0] < interval:
        return
    _last_prune[0] = now
    try:
        try:
            import db_prune
        except ImportError:
            from scripts.maintenance import db_prune
        s = db_prune.prune(dry=False)
        log.info("db prune: %d deleted, %d trimmed", s["deleted"], s["trimmed"])
    except Exception as e:
        log.warning("db prune failed: %s", e)

    # سوئپ رسانه: هر فایل ویدیویی عجیب‌مانده (crash وسط کار) پاک می‌شود
    try:
        media.sweep_old(max_age_hours=int(
            os.environ.get("MEDIA_MAX_AGE_HOURS", "24")))
    except Exception as e:
        log.warning("media sweep failed: %s", e)


def retry_pending_sends(limit=5):
    """خبرهایی که ارسال‌شان قبلاً شکست خورده دوباره امتحان می‌شوند — هیچ خبری
    به‌خاطر یک خطای موقت تلگرام گم نمی‌شود (مرحله ۸/۱۱). بعد از سقف تلاش → failed
    با خطای ذخیره‌شده (نه حذف)."""
    if DRY_RUN or bot_update.paused():
        return 0
    db.apply_source_policy()
    retried = 0
    for row in db.retryable_items(limit=limit):
        key = row["key"]
        item = row["payload"]
        tr = item.get("translated")
        if not tr:
            db.mark_attempt(key, db.STATUS_FAILED, error="no translation payload")
            continue
        nid = news_id_of(item)
        trace(nid, "TELEGRAM", step="retry", attempt=(row.get("retry_count") or 0) + 1)
        caption = formatter.build_admin_caption(item, tr)
        try:
            msg = tg.send_post(
                config.ADMIN_CHAT_ID, caption,
                image=item.get("image"),
                images=[u for u in (item.get("images") or []) if u],
                video=item.get("video_url"),
                thumb=item.get("video_thumb"),
                reply_markup=formatter.keyboard(key, config.PUBLISH_MODE),
            )
        except Exception as e:
            msg = None
            tg.last_error = str(e)
        if msg:
            db.set_admin_msg(key, msg.get("message_id"),
                             status=db.STATUS_PENDING_ADMIN, preview_photo_id=preview_photo_id(msg))
            trace(nid, "TELEGRAM", retry="success")
            retried += 1
        else:
            db.stage_failed(key, "send", getattr(tg, "last_error", "retry failed"))
            trace(nid, "TELEGRAM", retry="failed")
    if retried:
        log.info("retried %d pending send(s)", retried)
    return retried


@bot_update.activity
def run_cycle(force=False):
    if bot_update.paused():
        return
    health.record_counter("cycles")
    if not DRY_RUN and config.ADMIN_CHAT_ID:
        matchday.remind(tg, config.ADMIN_CHAT_ID)
    maybe_prune()
    db.apply_source_policy()
    # اول تلاش‌های ناتمام قبلی، بعد خبرها
    retry_attempts = len(db.retryable_items(limit=config.MAX_ITEMS_PER_CYCLE))
    retried = retry_pending_sends(limit=config.MAX_ITEMS_PER_CYCLE)
    collected = collect()
    # Compatibility with callers that replace collect() with an in-memory list.
    db.ingest_batch('collected', SourceBatch(collected))
    if not force:
        news_policy.classify_queued()
    rows = (db.queue_items(limit=max(0, config.MAX_ITEMS_PER_CYCLE - retry_attempts), priority=matchday.priority())
            if force or config.HERMES_ENABLED or translate.providers_available() else [])
    log.info("collected %d items; claimed %d queued items", len(collected), len(rows))
    sent = retried
    for row in rows:
        if process_item(row['payload'], force=force):
            sent += 1
            time.sleep(2)
    log.info("sent %d item(s) this cycle", sent)
    return sent


def drain_pending_updates(timeout=5):
    """آپدیت‌های در انتظار (کلیک دکمه‌ها/دستورات) را یک‌بار می‌گیرد و پردازش می‌کند.

    برای اجراهای کوتاه‌مدت و بدون حلقه‌ی دائمی (مثلاً یک اجرای زمان‌بندی‌شده
    در GitHub Actions) لازم است، وگرنه کلیک روی دکمه‌های «انتشار/رد/ترجمه
    مجدد» هیچ‌وقت پردازش نمی‌شود.
    """
    offset = None
    try:
        updates = tg.get_updates(offset=offset, timeout=timeout)
    except Exception as e:
        log.warning("failed to fetch pending updates: %s", e)
        return
    while updates:
        for u in updates:
            offset = u["update_id"] + 1
            if "callback_query" in u:
                handle_callback(u["callback_query"])
            elif "message" in u:
                handle_message(u["message"])
        try:
            updates = tg.get_updates(offset=offset, timeout=2)
        except Exception as e:
            log.warning("failed to fetch pending updates: %s", e)
            break
        if updates is None:
            break  # خطای تلگرام — همان‌جا رها کن؛ سیکل بعدی دوباره امتحان می‌شود


def poller_loop():
    while not _stop.is_set():
        started = time.time()
        try:
            run_cycle()
            if not DRY_RUN:
                _daily_audit()
        except Exception as e:
            log.exception("poller error: %s", e)

        wait = max(5, config.POLL_INTERVAL - (time.time() - started))
        _stop.wait(wait)


# ------------------------------------------------------------------ bot
@bot_update.activity
def _daily_audit():
    if not bot_update.paused():
        admin_news.maybe_audit(tg)


_MEMBER_CACHE = {}          # (group, user_id) -> (expires_at, allowed)
_MEMBER_CACHE_TTL = 300


def _in_admin_group(user_id, chat_id=None):
    """آیا کاربر به گروه ADMIN_CHAT_ID (env) دسترسی دارد؟
    پیامی که از خود گروه می‌آید یعنی فرستنده به آن دسترسی دارد؛ برای بقیه
    از getChatMember تلگرام استفاده می‌شود (با کش کوتاه تا سهمیه هدر نرود)."""
    group = str(getattr(config, "ADMIN_CHAT_ID", "") or "").strip()
    if not group or not user_id:
        return False
    if chat_id is not None and str(chat_id) == group:
        return True
    key = (group, str(user_id))
    now = time.time()
    cached = _MEMBER_CACHE.get(key)
    if cached and cached[0] > now:
        return cached[1]
    try:
        member = tg.call("getChatMember", chat_id=group, user_id=user_id)
    except Exception as exc:
        log.debug("getChatMember failed: %s", exc)
        return False
    if not isinstance(member, dict):
        return False
    status = member.get("status")
    allowed = status in ("creator", "administrator", "member") or (
        status == "restricted" and bool(member.get("is_member")))
    _MEMBER_CACHE[key] = (now + _MEMBER_CACHE_TTL, allowed)
    return allowed


def _is_admin(user_id, chat_id=None):
    """همه‌ی اعضای گروه ادمین (ADMIN_CHAT_ID) و آیدی‌های ADMIN_USER_IDS مجازند.
    اگر ADMIN_USER_IDS خالی باشد همه اجازه دارند (رفتار قدیم)."""
    if not config.ADMIN_USER_IDS:
        return True
    if user_id in config.ADMIN_USER_IDS:
        return True
    return _in_admin_group(user_id, chat_id)


def _callback_problem(cq, key, action, text):
    row = db.get(key)
    if row:
        item = row['payload']
        item['button_error'] = str(text)
        db.update_payload(key, item)
    msg = cq.get('message') or {}
    markup = msg.get('reply_markup') or formatter.keyboard(key, config.PUBLISH_MODE)
    rows = [[dict(button) for button in buttons if button.get('callback_data') != f'notice:{key}']
            for buttons in markup.get('inline_keyboard', [])]
    for buttons in rows:
        for button in buttons:
            if button.get('callback_data') == cq.get('data'):
                button['text'] = ('⚠️ کانال را بررسی کن' if 'کانال را بررسی' in text
                                  else '⚠️ تلاش ناموفق؛ دوباره امتحان کن')
    rows.append([{'text': '⚠️ جزئیات خطا', 'callback_data': f'notice:{key}'}])
    tg.edit_markup(msg.get('chat', {}).get('id'), msg.get('message_id'), {'inline_keyboard': rows})


_editor_workers = threading.BoundedSemaphore(3)


def _run_editorial(chat_id, job, *, background):
    @bot_update.activity
    def run():
        try:
            if not bot_update.paused() and not DRY_RUN:
                job()
        except (ValueError, CardError) as error:
            tg.send_message(chat_id, formatter.esc(str(error)), silent=True)
        except Exception as error:
            log.warning("editorial action failed (%s)", type(error).__name__)
            tg.send_message(chat_id, 'درخواست کامل نشد. پیش‌نمایش و وضعیت کانال را بررسی کن.')
        finally:
            if background:
                _editor_workers.release()

    background = background and _service_mode
    if not background:
        run()
    elif _editor_workers.acquire(blocking=False):
        threading.Thread(target=run, daemon=True).start()
    else:
        tg.send_message(chat_id, 'سه درخواست در حال پردازش است. کمی بعد دوباره امتحان کن.', silent=True)


@bot_update.activity
def handle_callback(cq):
    if bot_update.paused():
        tg.answer_callback(cq.get("id"), "بات در حال آپدیت است؛ کمی بعد دوباره امتحان کن")
        return
    data = cq.get("data", "")
    cid = cq["id"]
    msg = cq.get("message", {})
    chat_id = msg.get("chat", {}).get("id")
    msg_id = msg.get("message_id")
    from_user = cq.get("from", {})
    user = from_user.get("first_name", "admin")

    if not _is_admin(from_user.get("id"), chat_id):
        tg.answer_callback(cid, "\u26d4 اجازه نداری این دکمه را بزنی.")
        log.warning(
            "\u062aلاش دکمه از کاربر غیرمجاز: %s (%s)",
            from_user.get("id"), user,
        )
        return

    if ":" not in data:
        tg.answer_callback(cid)
        return
    action, key = data.split(":", 1)
    if action in ('s2c', 'pub', 'ed', 'cover', 'desk', 'rtr') or action.startswith(('card', 'digest')):
        if DRY_RUN or not editorial.authorized(from_user.get('id'), chat_id):
            tg.answer_callback(cid, editorial.DENIED)
            return
    if action in ('ed', 'cover', 'desk'):
        tg.answer_callback(cid)
        choice = key.rsplit(':', 1)[-1]
        _run_editorial(chat_id, lambda: editorial.callback(tg, cq, action, key, _send_final_post),
                       background=action == 'cover' or choice in (*editorial_copy.STYLES, 'build'))
        return
    if action.startswith("digest"):
        _handle_digest_callback(cid, chat_id, msg_id, action, key, from_user['id'])
        return
    if admin_news.callback(tg, cq, action, key):
        return
    if action in ('pub', 's2c'):
        key, _, stamp = key.partition(':')
    row = db.get(key)
    if not row:
        tg.answer_callback(cid, "این خبر دیگر در دیتابیس نیست")
        return

    if action in ('pub', 's2c'):
        item = row['payload']
        if not item.get('translated'):
            tg.answer_callback(cid, editorial.STALE)
            return
        if stamp:
            current = stamp == admin_news.caption_stamp(item)
        else:
            # Legacy buttons only belong to the original review message.
            current = not row.get('admin_msg') or str(row['admin_msg']) == str(msg_id)
            visible = msg.get('text') or msg.get('caption')
            if visible:
                expected = formatter.plain(formatter.build_caption(item, item['translated']))
                current = current and (visible == expected or visible.startswith(expected+'\n'))
            elif item.get('preview_revised'):
                current = False
        if not current:
            tg.answer_callback(cid, editorial.STALE)
            return

    font_action, _, theme = action.partition("_")
    if font_action in ("cardv", "cardy"):
        if source_policy.disabled_reason(row['payload']):
            tg.answer_callback(cid, 'این منبع غیرفعال است.')
            return
        if str(chat_id) != str(config.ADMIN_CHAT_ID):
            tg.answer_callback(cid, "ساخت عکس در گروه ادمین در دسترس است.")
            return
        import news_cards
        if not theme:
            if msg_id == row['admin_msg'] and preview_photo_id(msg):
                db.remember_preview_photo(key, preview_photo_id(msg))
            tg.answer_callback(cid)
            tg.send_message(chat_id, "رنگ کارت خبر را انتخاب کن.",
                            reply_markup=news_cards.theme_keyboard(key, font_action),
                            silent=True, reply_to=msg_id)
        elif theme in news_cards.THEMES:
            tg.answer_callback(cid, "در حال ساخت عکس…")
            preview = msg.get('reply_to_message') or {}
            photos = preview.get('photo') if preview.get('message_id') == row['admin_msg'] else None
            photo_id = preview_photo_id(preview) if photos else row.get('preview_photo_id')
            if photos and photo_id != row.get('preview_photo_id'):
                db.remember_preview_photo(key, photo_id)
            threading.Thread(target=_send_news_card,
                             args=(chat_id, msg_id, row['payload'], font_action, theme, photo_id, key, from_user['id']),
                             daemon=True).start()
        else:
            tg.answer_callback(cid, "این رنگ در دسترس نیست.")
    elif action == 'notice':
        admin_news._toast(tg, cid, row['payload'].get('button_error') or 'خطایی ثبت نشده است.')
    elif action == "orig":
        # متن  دست‌نخورده — فقط وقتی ادمین بخواهد ارسال می‌شود
        original = formatter.build_original_message(row["payload"])
        if not original:
            tg.answer_callback(cid, "متن اصلی برای این خبر موجود نیست")
            return
        tg.answer_callback(cid, 'متن اصلی برای دو دقیقه نمایش داده می‌شود.')
        sent = admin_news.temporary_message(tg, chat_id, original, silent=True, reply_to=msg_id)
        if not sent:
            admin_news.temporary_message(tg, chat_id,
                                         formatter.build_original_message(row["payload"], expandable=False),
                                         silent=True, reply_to=msg_id)
    elif action == "pub":
        tg.answer_callback(cid, "در حال انتشار…")
        ok, message = approve(key, chat_id, from_user_id=from_user.get("id"))
        if ok:
            label = f"\u2705 نسخه آماده توسط {user} ارسال شد"
            tg.edit_markup(
                chat_id, msg_id, {"inline_keyboard": [[{"text": label, "callback_data": "noop"}]]}
            )
        else:
            _callback_problem(cq, key, action, message)
    elif action == "s2c":
        tg.answer_callback(cid, "در حال ارسال به کانال…")
        ok, message = send_to_channel(key)
        if ok:
            label = f"\u2705 ارسال شد به کانال توسط {user}"
            tg.edit_markup(
                chat_id, msg_id, {"inline_keyboard": [[{"text": label, "callback_data": "noop"}]]}
            )
        else:
            _callback_problem(cq, key, action, message)
    elif action == "edit":
        # ویرایش دیگر دکمه ندارد — ریپلای + /edit. برای سازگاری با کیبوردهای قدیمی:
        tg.answer_callback(cid, "برای ویرایش: روی همین پیام ریپلای کن و /edit بزن")
    elif action == "rtr":
        if source_policy.disabled_reason(row['payload']):
            tg.answer_callback(cid, 'این منبع فعلاً غیرفعال است؛ ترجمه متوقف شد.')
            return
        tg.answer_callback(cid, "در حال ترجمه مجدد...")
        item = row["payload"]
        tr = translate.translate(item)
        if not tr:
            db.update_payload(key, item)
            _callback_problem(cq, key, action, 'ترجمه مجدد ناموفق بود؛ مسیر ترجمه یا /health را ببین.')
            return
        item.pop('button_error', None)
        item["translated"] = tr
        new_caption = formatter.build_admin_caption(item, tr)
        kb = admin_news.review_keyboard(key, item)
        if msg.get("photo") or msg.get("video") or msg.get("document"):
            updated = tg.edit_caption(chat_id, msg_id, new_caption, kb)
        else:
            updated = tg.edit_text(chat_id, msg_id, new_caption, kb)
        if updated:
            item['preview_revised'] = True
            db.save(item, status=row["status"], admin_msg=row["admin_msg"])
        else:
            _callback_problem(cq, key, action, 'پیش‌نمایش تغییر نکرد. ترجمهٔ قبلی حفظ شد.')
    else:
        tg.answer_callback(cid)


def _offer_recent_digest(chat_id, msg_id, cutoff):
    import news_digest

    tg.send_message(chat_id, "برای امروز خبر فارسی آماده‌ای پیدا نشد. از حداکثر ۱۰ خبر اخیرِ متمایز خلاصه بسازم؟",
                    reply_markup=news_digest.recent_keyboard(cutoff), silent=True, reply_to=msg_id)


def _handle_digest_callback(cid, chat_id, msg_id, action, key, owner):
    if str(chat_id) != str(config.ADMIN_CHAT_ID):
        tg.answer_callback(cid, "خلاصهٔ امروز در گروه ادمین در دسترس است.")
        return
    import news_digest

    font_action, _, theme = action.partition("_")
    recent = key.startswith('r')
    stamp = key.removeprefix('r')
    is_recent_offer = action == 'digest_recent' and recent
    if ((font_action not in news_digest.FONT_ACTIONS and not is_recent_offer)
            or not (len(stamp) == 13 and stamp.isascii() and stamp.isdecimal())):
        tg.answer_callback(cid, "برای شروع دوباره /digest را بزن.")
        return
    cutoff = int(stamp)
    now = time.time_ns() // 1_000_000
    if cutoff > now or news_digest.local_time(cutoff).date() != news_digest.local_time(now).date():
        tg.answer_callback(cid, "این منو برای امروز نیست. دوباره /digest را بزن.")
        return
    if is_recent_offer:
        if not news_digest.select_stories(cutoff, recent=True):
            tg.answer_callback(cid, "در خبرهای قبلی هم خبر فارسی آماده‌ای پیدا نشد.", alert=True)
            return
        tg.answer_callback(cid)
        tg.send_message(chat_id, "فونت خلاصهٔ خبرهای اخیر را انتخاب کن.",
                        reply_markup=news_digest.font_keyboard(cutoff, recent=True), silent=True, reply_to=msg_id)
    elif not theme:
        tg.answer_callback(cid)
        tg.send_message(chat_id, "طرح کارت خلاصه را انتخاب کن.",
                        reply_markup=news_digest.theme_keyboard(font_action, cutoff, recent=recent),
                        silent=True, reply_to=msg_id)
    elif theme in news_digest.THEMES:
        tg.answer_callback(cid, "در حال ساخت کارت خلاصه…")
        threading.Thread(target=_send_digest, args=(chat_id, msg_id, cutoff, font_action, theme, recent, owner),
                         daemon=True).start()
    else:
        tg.answer_callback(cid, "این طرح در دسترس نیست.")


@bot_update.activity
def _send_digest(chat_id, msg_id, cutoff, font_action, theme, recent, owner):
    import news_cards
    import news_digest

    try:
        draft = {}
        image_bytes = news_digest.build_digest(cutoff, font_action, theme, tg.fetch_image, recent=recent, draft=draft,
                                              download_preview=tg.download_preview_photo)
    except news_digest.EmptyDigest:
        if recent:
            tg.send_message(chat_id, "در خبرهای قبلی هم خبر فارسی آماده‌ای پیدا نشد.", silent=True, reply_to=msg_id)
        else:
            _offer_recent_digest(chat_id, msg_id, cutoff)
        return
    except news_cards.CardError as error:
        tg.send_message(chat_id, str(error), silent=True, reply_to=msg_id)
        return
    except Exception:
        log.exception("news digest render failed")
        tg.send_message(chat_id, "ساخت کارت خلاصه ناموفق بود.", silent=True, reply_to=msg_id)
        return
    sent = tg.upload_photo(chat_id, image_bytes, caption=None, filename="news-digest.jpg",
                           silent=True, reply_to=msg_id)
    if sent:
        editorial.attach_editor(tg, owner, chat_id, draft, sent)
    else:
        tg.send_message(chat_id, "ارسال خلاصه ناموفق بود. می‌توانی دوباره طرح را انتخاب کنی.",
                        silent=True, reply_to=msg_id)


@bot_update.activity
def _send_news_card(chat_id, msg_id, item, font_action, theme, photo_id, key, owner):
    import news_cards

    try:
        preview = tg.download_preview_photo(photo_id) if photo_id else None
        draft = dict(keys=[key], photo=photo_id, snapshot=db.editorial_snapshot([item]))
        image_bytes = news_cards.build_card(item, font_action, theme, tg.fetch_image, preview=preview, draft=draft)
    except news_cards.CardError as error:
        tg.send_message(chat_id, str(error), silent=True, reply_to=msg_id)
        return
    except Exception:
        log.exception("news card render failed")
        tg.send_message(chat_id, "ساخت کارت خبر ناموفق بود.", silent=True, reply_to=msg_id)
        return
    sent = tg.upload_photo(chat_id, image_bytes, caption=None, filename="news-card.jpg",
                           silent=True, reply_to=msg_id)
    if sent:
        editorial.attach_editor(tg, owner, chat_id, draft, sent)
    else:
        tg.send_message(chat_id, "ارسال کارت ناموفق بود. می‌توانی دوباره رنگ را انتخاب کنی.",
                        silent=True, reply_to=msg_id)


# فقط لینک توییت (با یا بدون https / www / mobile / query مثل ?s=46 از اپ موبایل)
_TWEET_LINK_ONLY = re.compile(
    r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/\w{1,15}/status(?:es)?/\d+/?"
    r"(?:\?\S*)?$",
    re.I,
)

# لینک مقاله عمومی: هر http(s) URL که توییت/تلگرام نباشد (تک‌لینک در پیام)
_ARTICLE_LINK_ONLY = re.compile(
    r"^https?://\S+$",
    re.I,
)

# لینک‌های سایت باشگاه، حتی وقتی خط لوله مقاله خاموش است، باید مثل یک پست
# معمولی استخراج و ترجمه شوند؛ خاموش‌بودن فقط Telegraph/Archive را غیرفعال می‌کند.
_LFC_LINK_ONLY = re.compile(
    r"^https?://(?:www\.)?liverpoolfc\.com/(?:news|article)/[^\s]+$",
    re.I,
)


@bot_update.activity
def _handle_lfc_link(url, chat_id, reply_to=None, status_msg_id=None):
    """لینک خبر سایت باشگاه را به پست معمولی تبدیل می‌کند.

    این مسیر عمداً از article_pipeline استفاده نمی‌کند و به ENABLE_ARTICLES
    وابسته نیست؛ بنابراین با خاموش‌بودن قابلیت مقاله، خبر عادی همچنان کار می‌کند.
    """
    if _update_blocks_link(chat_id, reply_to, status_msg_id):
        return
    try:
        item = lfc_official._parse_article(url)
    except Exception as e:
        log.warning("direct LFC link parse failed: %s", e)
        item = None
    _cleanup_status(chat_id, status_msg_id)
    if item and process_item(item, force=True, reply_to=reply_to):
        return
    tg.send_message(chat_id, "⚠️ استخراج خبر سایت باشگاه ناموفق بود — دوباره امتحان کن.",
                    reply_to=reply_to)


def _cleanup_status(chat_id, status_msg_id):
    """پیام «در حال استخراج…» پس از ساخته‌شدن پست پاک می‌شود تا گروه شلوغ نماند."""
    if not status_msg_id:
        return
    try:
        tg.delete_message(chat_id, status_msg_id)
    except Exception as e:
        log.debug("status cleanup failed: %s", e)


def _update_blocks_link(chat_id, reply_to, status_msg_id):
    if not bot_update.paused():
        return False
    _cleanup_status(chat_id, status_msg_id)
    tg.send_message(chat_id, "⏳ بات در حال آپدیت است؛ لینک را کمی بعد دوباره بفرست.",
                    reply_to=reply_to)
    return True


@bot_update.activity
def _handle_tweet_link(url, chat_id, reply_to=None, status_msg_id=None):
    """لینک خام توییت را مثل یک خبر عادی پردازش می‌کند — همان پیش‌نمایش و دکمه‌ها.
    reply_to → پیش‌نمایش به همان پیامِ لینک ریپلای می‌شود.
    status_msg_id → پیام «در حال استخراج…» بعد از ساخت پست پاک می‌شود."""
    if _update_blocks_link(chat_id, reply_to, status_msg_id):
        return
    from sources import twitter as twitter_src

    item = twitter_src.item_from_url(url)
    if not item:
        _cleanup_status(chat_id, status_msg_id)
        tg.send_message(chat_id, "⚠️ استخراج توییت ناموفق بود — حذف شده یا x.com بلاک کرد. دوباره امتحان کن.")
        return

    if process_item(item, force=True, reply_to=reply_to):
        _cleanup_status(chat_id, status_msg_id)
        log.info("tweet link processed: %s", url)
    else:
        _cleanup_status(chat_id, status_msg_id)
        tg.send_message(chat_id, "⚠️ پردازش توییت ناتمام ماند — لاگ را ببین.")


@bot_update.activity
def _handle_article_link(url, chat_id, reply_to=None, status_msg_id=None):
    """لینک مقاله (غیر توییت) → آرشیو + اسکرپ + ترجمه + Telegraph + Instant View."""
    if _update_blocks_link(chat_id, reply_to, status_msg_id):
        return
    import article_pipeline

    result = article_pipeline.run(url)
    _cleanup_status(chat_id, status_msg_id)
    if result.get("ok"):
        tg.send_message(
            chat_id,
            result["message"],
            disable_preview=False,
            reply_to=reply_to,
        )
    else:
        tg.send_message(
            chat_id,
            f"⚠️ پردازش مقاله ناموفق بود: {result.get('error', 'نامشخص')}",
            reply_to=reply_to,
        )


# ✏️ ویرایش با ریپلای (بدون دکمه و بدون مهلت زمانی):
#   ادمین روی پیش‌نمایش خبر ریپلای می‌زند و در همان پیام /edit می‌نویسد:
#     خط ۱: /edit
#     خط ۲: عنوان جدید (تایتل) — با هر فرمتی (بولد و...)
#     خط ۳ به بعد: بدنه جدید — فرمت HTML تلگرام عیناً حفظ می‌شود
#   /edit تنهای روی یک خبر = بدون تغییر؛ /edit با «off» = برگشت به متن AI

# entity تلگرام → تگ HTML
def _entity_to_tag(ent, frag, open_tag=True):
    t = ent.get("type", "")
    if t == "bold":
        return "<b>" + frag + "</b>" if open_tag else ""
    if t == "italic":
        return "<i>" + frag + "</i>" if open_tag else ""
    if t == "underline":
        return "<u>" + frag + "</u>" if open_tag else ""
    if t == "strikethrough":
        return "<s>" + frag + "</s>" if open_tag else ""
    if t in ("code", "pre"):
        lang = ent.get("language")
        if t == "pre" and lang:
            return f'<pre><code class="language-{lang}">' + frag + "</code></pre>"
        return "<code>" + frag + "</code>" if open_tag else ""
    if t == "spoiler":
        return "<tg-spoiler>" + frag + "</tg-spoiler>" if open_tag else ""
    if t == "text_link":
        return f'<a href="{ent.get("url", "")}">' + frag + "</a>" if open_tag else frag
    if t == "url":
        return f'<a href="{frag}">' + frag + "</a>" if open_tag else frag
    if t == "blockquote":
        return "<blockquote>" + frag + "</blockquote>" if open_tag else ""
    if t == "expandable_blockquote":
        return "<blockquote expandable>" + frag + "</blockquote>" if open_tag else ""
    # انواع دیگر (mention، hashtag، custom_emoji و...): فرمت خاصی ندارند —
    # متن عیناً حفظ می‌شود، هرگز خورده نمی‌شود.
    return frag


def _md_to_html(text):
    """مارک‌داون ساده (بولد/ایتالیک/کد) را به HTML تلگرام تبدیل می‌کند
    (برای وقتی ادمین از کلاینتی بدون فرمت‌بندی می‌فرستد)."""
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text, flags=re.S)
    text = re.sub(r"__(.+?)__", r"<b>\1</b>", text, flags=re.S)
    text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", text)
    text = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", text)
    return text


def _entities_to_html(raw_text, entities):
    """متن خام + entity های تلگرام → HTML معتبر (فرمت ادمین حفظ می‌شود).

    entity ها قبل از فراخوانی باید به آفست‌های متن همین بخش شیفت شده باشند
    (آفست‌های ورودی = UTF-16 units نسبت به ابتدای raw_text)."""
    if not entities:
        return formatter.esc(raw_text)
    # از انتها به ابتدا اعمال می‌کنیم تا آفست‌ها معتبر بمانند
    ents = sorted(entities, key=lambda e: (-(e.get("offset", 0) + e.get("length", 0))))
    out = raw_text
    for ent in ents:
        frag = _utf16_slice(out, ent.get("offset", 0),
                            ent.get("offset", 0) + ent.get("length", 0))
        if not frag:
            continue
        replacement = _entity_to_tag(ent, frag, open_tag=True)
        start = _u16_to_py(out, ent.get("offset", 0))
        end = _u16_to_py(out, ent.get("offset", 0) + ent.get("length", 0))
        out = out[:start] + replacement + out[end:]
    return out


def _transient(chat_id, text, ttl=4):
    """پیام گذرا: بعد از ttl ثانیه خودش پاک می‌شود — گروه را شلوغ نمی‌کند."""
    return admin_news.temporary_message(tg, chat_id, text, ttl=ttl)


def _utf16_slice(text, u16_start, u16_end):
    """برش متن بر اساس آفست‌های UTF-16 تلگرام (ایموجی = ۲ واحد، پایتون = ۱ کاراکتر)."""
    start = _u16_to_py(text, u16_start)
    end = _u16_to_py(text, u16_end)
    return text[start:end]


def _u16_to_py(text, u16_offset):
    """آفست UTF-16 را به ایندکس پایتون تبدیل می‌کند."""
    if u16_offset <= 0:
        return 0
    units = 0
    for i, ch in enumerate(text):
        if units >= u16_offset:
            return i
        units += 2 if ord(ch) > 0xFFFF else 1
    return len(text)


def _utf16_len(text):
    return sum(2 if ord(c) > 0xFFFF else 1 for c in text)


def _apply_reply_edit(m):
    """ریپلای ادمین با /edit یا «ادیت» را اعمال می‌کند — True اگر پیام مصرف شد.

    خط ۱: /edit، ادیت یا ویرایش (با هر آرگومانی مثل @BotName — نادیده گرفته می‌شود)
    خط ۲: عنوان جدید — اگر «#» تنها باشد عنوان دست نمی‌خورد
    خط ۳ به بعد: بدنه جدید — فرمت تلگرام (بولد و…) عیناً حفظ می‌شود
    """
    chat_id = m.get("chat", {}).get("id")
    reply = m.get("reply_to_message") or {}
    target_msg_id = reply.get("message_id")
    if not target_msg_id:
        _transient(chat_id, "برای ویرایش باید روی پیامِ خبر ریپلای کنی.")
        return True

    raw = m.get("text") or ""
    lines = raw.split("\n")
    arg = lines[0].strip()
    rest = "\n".join(lines[1:]).strip()

    row = db.get_by_admin_msg(target_msg_id)
    if not row:
        _transient(chat_id, "این پیام خبرِ شناخته‌شده‌ای نیست — فقط پیش‌نمایش‌های خود ربات قابل ویرایش‌اند.")
        return True
    item = row["payload"]
    tr = item.setdefault("translated", {})
    before = card_copy.source(item)

    arg_clean = arg.rstrip().split("@", 1)[0].strip().lower()
    # /edit، «ادیت» و «ویرایش» همگی یک دستورند؛ «خاموش» معادل off است.
    edit_off = arg_clean.endswith("off") or arg_clean.endswith("خاموش")
    # دستور تنها یا دستورِ off/خاموش → برگشت به ترجمه‌ی AI
    if not rest or edit_off:
        tr.pop("edited_html", None)
        tr.pop("edited_title_html", None)
        tr.pop("edited_body_html", None)
        if not _refresh_preview(row, item, tr):
            _transient(chat_id, 'پیش‌نمایش تغییر نکرد. ویرایش قبلی حفظ شد.')
            return True
        _transient(chat_id, "↩️ متن به ترجمه‌ی AI برگشت.")
        return True

    # خط دوم = عنوان؛ «#» تنها = فقط بدنه عوض می‌شود.
    # هر ویرایش «کامل جایگزین» است: عنوان/بدنه‌ای که در این پیام نیاید
    # حذف می‌شود (اثر ادیت قبلی پاک می‌شود)؛ فقط «#» عنوان قبلی را نگه می‌دارد.
    body_lines = rest.split("\n")
    title_raw = body_lines[0].strip().lstrip("#").strip()
    skip_title = (not title_raw)
    body_raw = "\n".join(body_lines[1:]).strip()
    if not skip_title:
        tr.pop("edited_body_html", None)   # ادیت جدید فقط عنوان → بدنه‌ی قبلی پاک
    if not body_raw:
        tr.pop("edited_title_html", None)  # ادیت جدید فقط بدنه → عنوان قبلی پاک

    # فرمت پیام ادمین را حفظ کن: entity های تلگرام (بولد/ایتالیک/لینک/کووت و...)
    # فقط داخل بخش عنوان/بدنه اعمال می‌شوند؛ entity خطِ /edit خودش نادیده گرفته می‌شود.
    # آفست‌های entity نسبت به «متن خام» پیام‌اند، اما عنوان/بدنه بعد از strip و
    # حذف «#» از جای دیگری شروع می‌شوند — پس لنگر واقعی هر بخش را داخل raw پیدا
    # می‌کنیم و آفست‌ها را دقیق نسبت به همان نقطه شیفت می‌کنیم. (قبلاً فرض می‌شد
    # عنوان بلافاصله بعد از «/edit\n» شروع می‌شود و خط خالی یا «#» همه‌ی فرمت‌ها
    # را چند کاراکتر جابه‌جا می‌کرد: تایتل نیمه‌بولد، کووت نیمه‌اعمال.)
    ents = [e for e in (m.get("entities") or []) if e.get("type") != "bot_command"]
    if ents:
        first_nl = raw.find("\n")
        if first_nl < 0:
            first_nl = len(raw) - 1
        after_cmd = raw[first_nl + 1:]
        rest_abs = first_nl + 1 + (len(after_cmd) - len(after_cmd.lstrip()))
        title_line = body_lines[0]
        t_stripped = title_line.strip()
        title_abs = rest_abs + (len(title_line) - len(title_line.lstrip())) \
            + (len(t_stripped) - len(t_stripped.lstrip("#").lstrip()))
        body_section = rest[len(title_line):]
        body_abs = rest_abs + len(title_line) \
            + (len(body_section) - len(body_section.lstrip()))

        u16_title_start = _utf16_len(raw[:title_abs])
        u16_title_end = u16_title_start + _utf16_len(title_raw)
        u16_body_start = _utf16_len(raw[:body_abs])

        title_ents, body_ents = [], []
        for e in ents:
            off, ln = e.get("offset", 0), e.get("length", 0)
            end = off + ln
            if end <= u16_title_start:
                continue  # روی خودِ /edit یا فاصله‌های خالی — بی‌اهمیت
            if off < u16_title_end:
                lo, hi = max(off, u16_title_start), min(end, u16_title_end)
                if not skip_title and hi > lo:
                    title_ents.append({**e, "offset": lo - u16_title_start,
                                       "length": hi - lo})
            elif off >= u16_body_start:
                body_ents.append({**e, "offset": off - u16_body_start})
        if skip_title:
            title_html = ""
        elif title_ents:
            title_html = _entities_to_html(title_raw, title_ents)
        else:
            title_html = _md_to_html(formatter.esc(title_raw))
        body_html = (_entities_to_html(body_raw, body_ents) if body_ents
                     else _md_to_html(formatter.esc(body_raw)))
    else:
        title_html = "" if skip_title else _md_to_html(formatter.esc(title_raw))
        body_html = _md_to_html(formatter.esc(body_raw))

    changed = False
    if not skip_title and title_html:
        # عنوان/بدنه‌ی اصلی AI دست‌نخورده می‌ماند تا /edit off بتواند کامل برگرداند
        tr["edited_title_html"] = title_html
        changed = True
    if body_html:
        tr["edited_body_html"] = body_html
        changed = True
    if not changed:
        _transient(chat_id, "چیزی برای تغییر پیدا نشد.")
        return True
    tr["edited_html"] = True

    if not _refresh_preview(row, item, tr):
        _transient(chat_id, 'پیش‌نمایش تغییر نکرد. ویرایش ذخیره نشد.')
        return True
    editorial_copy.learn(row['key'], before, card_copy.source(item))
    _transient(chat_id, "\u2705 ویرایش ذخیره شد")
    return True


def _refresh_preview(row, item, tr):
    """پیش‌نمایش گروه را بعد از ویرایش رفرش می‌کند."""
    cap = formatter.build_admin_caption(item, tr)
    kb = admin_news.review_keyboard(row["key"], item)
    try:
        if row.get("admin_msg"):
            # عکس بودن پیش‌نمایش را نمی‌دانیم — اول caption امتحان می‌شود
            if (tg.edit_caption(config.ADMIN_CHAT_ID, row["admin_msg"], cap, kb)
                    or tg.edit_text(config.ADMIN_CHAT_ID, row["admin_msg"], cap, kb)):
                item['preview_revised'] = True
                db.save(item, status=row['status'], admin_msg=row['admin_msg'])
                return True
    except Exception as e:
        log.warning("edit preview refresh failed: %s", type(e).__name__)
    return False


def _request_restart():
    _restart_requested.set()
    _stop.set()


@bot_update.activity
def handle_message(m):
    text = (m.get("text") or "").strip()
    chat_id = m.get("chat", {}).get("id")
    from_user = m.get("from", {})

    raw = text or (m.get('caption') or '').strip()
    form_reply = bool(raw and not raw.startswith('/') and editorial.sports_reply(m))
    request = raw if form_reply else persian_commands.resolve(raw)
    if text and request != text:
        text = request
        m = dict(m, text=text)
    cmd = text.split()[0].split("@")[0] if text.startswith("/") else ""
    if cmd == "/update":
        bot_update.request(tg, m, _request_restart, dry_run=DRY_RUN, service_mode=_service_mode)
        return
    if bot_update.paused():
        tg.send_message(chat_id, "⏳ بات در حال آپدیت است؛ کمی بعد دوباره امتحان کن.", silent=True)
        return

    parts = request.split(maxsplit=1)
    command = parts[0].split('@')[0] if parts else ''
    args = parts[1] if len(parts) == 2 else ''
    if form_reply:
        command, args = 'sports_reply', raw
    elif not request.startswith('/') and editorial_copy.archive_request(request):
        command, args = '/archive', request
    if form_reply or command in editorial.COMMANDS:
        if DRY_RUN:
            return
        if not editorial.authorized(from_user.get('id'), chat_id):
            tg.send_message(chat_id, editorial.DENIED, silent=True)
            return
        _run_editorial(chat_id, lambda: editorial.command(tg, m, command, args),
                       background=command in ('/cover', '/archive', '/diagnose', '/digeststory'))
        return

    # ✏️ ویرایش با ریپلای + /edit، ادیت یا ویرایش — بدون مهلت زمانی
    # فقط خودِ خط اول فرمان مهم است؛ «ادیتور» یا متن عادی اشتباهی فعال نمی‌شود.
    first_line = text.split("\n", 1)[0].strip().lower()
    first_command = first_line.split("@", 1)[0].strip()
    is_edit_command = (
        first_command in ("/edit", "ادیت", "ویرایش")
        or first_command.startswith("/edit ")
        or first_command.startswith("ادیت ")
        or first_command.startswith("ویرایش ")
    )
    if is_edit_command:
        if DRY_RUN:
            return
        if editorial.authorized(from_user.get("id"), chat_id):
            _apply_reply_edit(m)
        else:
            tg.send_message(chat_id, editorial.DENIED, silent=True)
        return

    # لینک خام توییت → استخراج کامل مثل بقیه خبرها (ادمین خودش انتخابش کرده،
    # پس فیلترهای سن/طول/کلیدواژه اینجا معنا ندارند)
    if _TWEET_LINK_ONLY.match(text) and _is_admin(from_user.get("id"), chat_id):
        status = tg.send_message(chat_id, "\U0001F50E در حال استخراج توییت...", silent=True,
                                 reply_to=m.get("message_id"))
        threading.Thread(target=_handle_tweet_link,
                         args=(text, chat_id, m.get("message_id"),
                               (status or {}).get("message_id")),
                         daemon=True).start()
        return

    # لینک سایت باشگاه → استخراج به‌عنوان پست معمولی (نه مقاله/Telegraph)
    if _LFC_LINK_ONLY.match(text) and _is_admin(from_user.get("id"), chat_id):
        status = tg.send_message(chat_id, "🔎 در حال استخراج خبر...", silent=True,
                                 reply_to=m.get("message_id"))
        threading.Thread(target=_handle_lfc_link,
                         args=(text, chat_id, m.get("message_id"),
                               (status or {}).get("message_id")),
                         daemon=True).start()
        return

    # سایر لینک‌ها فقط وقتی خط لوله مقاله با env روشن شده باشد پردازش می‌شوند.
    if (getattr(config, "ENABLE_ARTICLES", False)
            and _ARTICLE_LINK_ONLY.match(text)
            and _is_admin(from_user.get("id"), chat_id)):
        status = tg.send_message(chat_id, "📄 در حال آرشیو و ترجمه مقاله...", silent=True,
                                 reply_to=m.get("message_id"))
        threading.Thread(target=_handle_article_link,
                         args=(text, chat_id, m.get("message_id"),
                               (status or {}).get("message_id")),
                         daemon=True).start()
        return

    if not cmd:
        phrase = re.sub(r'[\u0650\u0654]', '', text).replace('\u200c', ' ').replace('ي', 'ی').replace('ۀ', 'ه')
        phrase = ' '.join(phrase.rstrip(' .!?؟').split())
        if not re.fullmatch(r'خلاصه(?: ی)? (?:(?:خبر(?: ?های)?|اخبار) )?امروز', phrase):
            return
        cmd = '/digest'

    # /id همیشه باز می‌ماند تا خودت بتونی آیدیات را بگیری و توی ADMIN_USER_IDS بگذاری
    if cmd != "/id" and not _is_admin(from_user.get("id"), chat_id):
        tg.send_message(chat_id, "\u26d4 اجازه نداری این دستور را بزنی.")
        log.warning(
            "\u062aلاش دستور از کاربر غیرمجاز: %s (%s)",
            from_user.get("id"), from_user.get("first_name"),
        )
        return

    if admin_news.command(tg, chat_id, text):
        return

    if cmd == "/id":
        tg.send_message(chat_id, f"chat_id این گفتگو: <code>{chat_id}</code>\nآیدی عددی تو: <code>{from_user.get('id')}</code>")
    elif cmd == "/status":
        tg.send_message(
            chat_id,
            "\u2705 ربات فعال است\n"
            f"حالت انتشار: <b>{'دستی' if config.PUBLISH_MODE == 'manual' else 'خودکار'}</b>\n"
            f"خبرهای ثبت‌شده: {db.count()}\n"
            f"بازه چک منابع: هر {config.POLL_INTERVAL} ثانیه\n" + queue_report(),
        )
    elif cmd == "/names":
        parts = text.split(maxsplit=3)
        if len(parts) == 4 and parts[1] in ('set', 'approve'):
            try:
                names.approve(int(parts[2]), parts[3])
                tg.send_message(chat_id, '✅ نام فارسی تأیید شد')
            except (ValueError, KeyError) as exc:
                tg.send_message(chat_id, formatter.esc(str(exc)))
        else:
            tg.send_message(chat_id, names.report())
    elif cmd == "/retry":
        parts = text.split()
        if len(parts) == 2:
            db.reset_retry(parts[1])
            tg.send_message(chat_id, 'خبر برای تلاش مجدد در صف قرار گرفت')
        else:
            tg.send_message(chat_id, 'استفاده: /retry شناسه‌خبر\n' + queue_report())
    elif cmd == "/health":
        try:
            src_report = source_health.report()
        except Exception:
            src_report = ""
        tg.send_message(
            chat_id,
            translate.chain_report() + '\n\n' + health.report(translate.chain_names()) + "\n\n"
            + channel_guard.status()
            + (("\n\n" + src_report) if src_report else ""),
        )
    elif cmd == "/errors":
        tg.send_message(chat_id, _tail_errors())
    elif cmd == "/log":
        tg.send_message(chat_id, _tail_log())
    elif cmd == "/digest":
        if not editorial.authorized(from_user.get('id'), chat_id):
            tg.send_message(chat_id, editorial.DENIED)
            return
        import news_digest

        cutoff = time.time_ns() // 1_000_000
        if news_digest.select_stories(cutoff):
            tg.send_message(chat_id, "فونت خلاصهٔ خبرهای امروز را انتخاب کن.",
                            reply_markup=news_digest.font_keyboard(cutoff), silent=True,
                            reply_to=m.get("message_id"))
        else:
            _offer_recent_digest(chat_id, m.get("message_id"), cutoff)
    elif cmd == "/sample":
        tg.send_message(chat_id, "در حال ساخت خبر نمونه...")
        threading.Thread(
            target=lambda: process_item(sample_item.get(0), force=True), daemon=True
        ).start()
    elif cmd == "/check":
        global _check_running
        if _check_running:
            tg.send_message(chat_id, "⏳ یک چک منابع همین الان در حال اجراست — صبر کن تمام شود.")
            return
        tg.send_message(chat_id, "در حال چ�� کردن منابع...")

        def _run_check():
            global _check_running
            _check_running = True
            try:
                run_cycle(force=False)
            finally:
                _check_running = False

        threading.Thread(target=_run_check, daemon=True).start()
    elif cmd in ("/start", "/help"):
        tg.send_message(
            chat_id,
            "فارسی هم می‌توانی بنویسی.\n"
            "«گرافیک» برای ساخت کارت و «روز بازی» برای پوشش مسابقه.\n"
            "«کاور» یا «میز خبر» را در پاسخ به خبر بفرست.\n"
            "راهنما · وضعیت · سلامت · صف · منابع · خلاصه امروز · استوری اخیر\n\n"
            '/queue [pending|review|failed|rejected|grouped|all] — صف تعاملی\n'
            '/queue relevance — تأیید ارتباط خبرهای مبهم\n'
            '/missed — بررسی و بازیابی خبرهای جاافتاده\n'
            '/accounts — سلامت هر اکانت\n'
            '/sources — پیشنهاد اکانت و پایش موقت\n'
            '/chain شناسه‌خبر — مسیر کامل ترجمه\n'
            '/story شناسه‌خبر — همهٔ منابع خبر\n'
            '/watch — افراد فعلی، سابق و اهداف نقل‌وانتقال\n'
            '/merge شناسه۱ شناسه۲ — تأیید تجمیع منابع\n'
            "/names — تأیید و اصلاح نام فارسی\n"
            "/retry شناسه — تلاش دوباره خبر ناموفق\n"
            "/id — نمایش chat_id این گروه\n"
            "/status — وضعیت ربات\n"
            "/digest — ساخت کارت خلاصهٔ خبرهای امروز\n"
            "/digeststory — استوری خلاصهٔ امروز\n"
            "/cover و /desk در پاسخ به خبر — ویرایش کاور، مقایسه و بازنویسی\n"
            "/press و /archive — مرور مطبوعات و جست‌وجوی خبر\n"
            "/tier و /suggestions — رتبهٔ منابع و اصلاحات پیشنهادی\n"
            "/graphic و /matchday — کارت ورزشی و پوشش مسابقه\n"
            "/diagnose — آزمون زندهٔ ترجمه\n"
            "/sample — ارسال یک خبر نمونه برای تست\n"
            "/check — چک فوری منابع واقعی\n"
            "/health — وضعیت سرویس‌های ترجمه و منابع\n"
            "/errors — آخرین خطاهای ثبت‌شده\n\n"
            "/log — ۱۰۰ خط آخر لاگ ربات\n\n"
            "/update — دریافت نسخهٔ جدید و ری‌استارت (ادمین‌های مشخص)\n\n"
            "دکمه‌های خبر:\n"
            "\U0001F4E4 نسخه آماده انتشار — نسخه تمیز در همین گروه\n"
            "\U0001F4E5 ارسال به کانال — مستقیم روی کانال عمومی\n"
            "\U0001F504 ترجمه مجدد — بازبینی ترجمه",
        )


def queue_report():
    stats = db.pipeline_stats()
    counts = health._state.get('counters', {})
    pending = sum(stats.get(k, 0) for k in ('discovered', 'new', 'processing', 'retry_pending'))
    report = (f"دریافتی: {counts.get('received', 0)} | تکراری دقیق: {counts.get('exact_duplicates', 0)}\n"
              f"منتظر پردازش: {pending} | ردشده: {stats.get('rejected', 0)} | ناموفق: {stats.get('failed', 0)}\n"
              f"نیازمند تأیید ارتباط: {stats.get('awaiting_relevance', 0)} (/queue relevance)\n"
              f"ارسال‌شده به ادمین: {stats.get('sent_admin', 0) + stats.get('pending_admin', 0)}")
    with db._lock:
        rows = db._c().execute("SELECT key,error FROM items WHERE status IN ('failed','rejected') "
                               "ORDER BY created_at DESC LIMIT 5").fetchall()
    for row in rows:
        report += '\n<code>' + row['key'] + '</code>: ' + formatter.esc(row['error'] or '')
    return report


def _tail_errors(n=12):
    """آخرین خطاها را از فایل لاگ می‌خواند."""
    path = os.path.join("logs", "errors.log")
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()[-n:]
    except FileNotFoundError:
        return "\u2705 فایل خطا هنوز ساخته نشده — یعنی هنوز خطایی رخ نداده."
    except Exception as e:
        return "خواندن لاگ ممکن نشد: " + str(e)
    if not lines:
        return "\u2705 هیچ خطایی ثبت نشده."
    body = "".join(lines)[-3000:]
    return "\U0001F41E <b>آخرین خطاها</b>\n<pre>" + formatter.esc(body) + "</pre>"


def _tail_log(n=100):
    """آخرین n خط لاگ کامل ربات را برمی‌گرداند؛ متن بلند خودکار تکه می‌شود."""
    path = os.path.join("logs", "bot.log")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = list(deque(f, maxlen=n))
    except FileNotFoundError:
        return "ℹ️ فایل لاگ هنوز ساخته نشده است."
    except Exception as e:
        return "خواندن لاگ ممکن نشد: " + formatter.esc(str(e))
    if not lines:
        return "ℹ️ لاگ هنوز خالی است."
    return (f"📜 <b>آخرین {len(lines)} خط لاگ</b>\n<pre>"
            + formatter.esc("".join(lines)) + "</pre>")


def bot_loop():
    offset = None
    while not _stop.is_set():
        try:
            # Don't hold a completed deployment behind another long poll.
            updates = tg.get_updates(offset=offset, timeout=1 if bot_update.paused() else 30)
        except Exception as e:
            log.exception("bot loop error: %s", e)
            updates = None
        if updates is None:
            # get_updates شکست خورد (قطعی تلگرام/شبکه) — بلافاصله دوباره نزنیم؛
            # وگرنه حلقه‌ی پرتعداد ۵۰۲ می‌سازد (دیشب ۱۱ درخواست در ۰.۱۳ ثانیه!)
            _stop.wait(10)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            if "callback_query" in u:
                handle_callback(u["callback_query"])
            elif "message" in u:
                handle_message(u["message"])


# ------------------------------------------------------------------ entry
def main():
    global DRY_RUN, _service_mode
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="یک سیکل و خروج")
    ap.add_argument("--test", action="store_true", help="یک سیکل با فیلتر تکراری خاموش")
    ap.add_argument("--sample", action="store_true", help="ارسال خبرهای نمونه")
    ap.add_argument("--dry-run", action="store_true", help="بدون ارسال به تلگرام")
    ap.add_argument("--commands-only", action="store_true", help="دریافت دستورات تلگرام بدون چک دوره‌ای خبرها")
    args = ap.parse_args()
    if args.commands_only and (args.once or args.test or args.sample or args.dry_run):
        ap.error("--commands-only cannot be combined with --once, --test, --sample, or --dry-run")
    DRY_RUN = args.dry_run
    _service_mode = not (args.once or args.test or args.sample)

    db.init()

    if not DRY_RUN:
        if not config.BOT_TOKEN:
            log.error("BOT_TOKEN is empty - set it in .env.")
            sys.exit(1)
        if not config.ADMIN_CHAT_ID:
            log.error("ADMIN_CHAT_ID is empty — run /id in the test group and set it in .env.")
            sys.exit(1)
        me = tg.get_me()
        if not me:
            log.error("could not connect to Telegram (check token or proxy).")
            sys.exit(1)
        log.info("connected to @%s | publish mode: %s", me.get("username"), config.PUBLISH_MODE)

        # از این به بعد هشدارهای health در گروه ادمین می‌افتند
        health.set_notifier(
            lambda text: tg.send_message(config.ADMIN_CHAT_ID, text, silent=False)
        )

    if args.sample:
        for it in sample_item.all_samples():
            process_item(it, force=True)
            time.sleep(1)
        log.info("sample items sent. keep the bot running with python main.py to test buttons.")
        return

    if not DRY_RUN and not (args.once or args.test):
        bot_update.notify_startup(tg)

    names.start_refresh(stop=_stop)

    if args.once or args.test:
        if not DRY_RUN:
            log.info("checking pending clicks/commands before new cycle...")
            drain_pending_updates()
        run_cycle(force=args.test)
        log.info("cycle finished and bot closed - buttons only work while the bot is running: python main.py")
        return

    if args.commands_only:
        log.info("service active - accepting Telegram commands only")
    else:
        threading.Thread(target=poller_loop, daemon=True).start()
        log.info("service active - checking sources every %d seconds", config.POLL_INTERVAL)
    try:
        bot_loop()
    except KeyboardInterrupt:
        _stop.set()
        log.info("shutdown.")
    if _restart_requested.is_set():
        bot_update.restart_process()


if __name__ == "__main__":
    main()
