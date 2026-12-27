"""کلاینت سبک Telegram Bot API (بدون وابستگی به کتابخانه سنگین)."""
import json
import os
import time
import logging
import requests

import config

log = logging.getLogger("telegram")
API_BASE = "https://api.telegram.org/bot"


class UnconfirmedDelivery(Exception):
    """Telegram may have accepted the public post before the transport failed."""


class _Rejected:
    def __bool__(self):
        return False


REJECTED = _Rejected()


def _public_result(data, count=1):
    if data.get('ok') is False and 400 <= (data.get('error_code') or 0) < 500:
        return REJECTED
    sent = data.get('result')
    messages = sent if isinstance(sent, list) else [sent]
    if (data.get('ok') is not True or len(messages) != count
            or not all(isinstance(m, dict) and type(m.get('message_id')) is int
                       and m['message_id'] > 0 for m in messages)):
        raise UnconfirmedDelivery()
    return sent


def _public(chat_id):
    target = config.channel_target()
    return bool(target) and str(chat_id) == str(target)


def preview_photo_id(messages):
    if not isinstance(messages, list):
        messages = [messages]
    for message in messages:
        if not isinstance(message, dict):
            continue
        if message.get('preview_photo_id'):
            return message['preview_photo_id']
        photos = message.get('photo') or []
        if photos:
            return max(photos, key=lambda p: p['width'] * p['height'])['file_id']
        thumb = (message.get('video') or {}).get('thumbnail') or {}
        if thumb.get('file_id'):
            return thumb['file_id']
    return None


class Telegram:
    def __init__(self, token=None, proxy=None):
        self.token = token or config.BOT_TOKEN
        self.s = requests.Session()
        proxy = proxy if proxy is not None else config.PROXY
        if proxy:
            self.s.proxies = {"http": proxy, "https": proxy}
        self.last_error = ""

    def call(self, method, **params):
        url = API_BASE + self.token + "/" + method
        public_send = method.startswith('send') and _public(params.get('chat_id'))
        timeout = params.pop("_timeout", 60)
        params = {k: v for k, v in params.items() if v is not None}
        for attempt in range(3):
            try:
                r = self.s.post(url, json=params, timeout=timeout)
                data = r.json()
                if public_send:
                    return _public_result(data, len(params['media']) if method == 'sendMediaGroup' else 1)
                if data.get("ok"):
                    return data["result"]
                if data.get("error_code") == 429:
                    wait = data.get("parameters", {}).get("retry_after", 5)
                    log.warning("rate limited, sleeping %ss", wait)
                    time.sleep(wait + 1)
                    continue
                code = data.get("error_code") or 0
                description = str(data.get("description") or "")
                if code == 400 and method in {
                    "editMessageText", "editMessageCaption", "editMessageReplyMarkup"
                } and "message is not modified" in description.casefold():
                    # Desired text/markup is already present; Telegram treats
                    # this idempotent edit as a 400, but it is operational success.
                    self.last_error = ""
                    return {"message_id": params.get("message_id"), "unchanged": True}
                if code >= 500:
                    # خطای موقت سرور/گیت‌وی — فشار نیاوریم، کمی صبر و دوباره
                    wait = 3 * (attempt + 1)
                    if method == "getUpdates":
                        log.debug("telegram getUpdates server error %s (%d/3) — sleeping %ss",
                                  code, attempt + 1, wait)
                    else:
                        log.warning("telegram %s server error %s (%d/3) — sleeping %ss",
                                    method, code, attempt + 1, wait)
                    self.last_error = data.get("description") or ("HTTP " + str(code))
                    time.sleep(wait)
                    continue
                log.error("telegram %s failed: %s — %s", method,
                          data.get("error_code"), data.get("description"))
                self.last_error = data.get("description") or str(data)
                return None
            except Exception as e:
                if public_send:
                    raise UnconfirmedDelivery() from None
                wait = 2 * (attempt + 1)
                if method == "getUpdates" and "Read timed out" in str(e):
                    log.debug("telegram getUpdates timeout (%s/3) — sleeping %ss", attempt + 1, wait)
                else:
                    log.warning("telegram %s error (%s/3): %s", method, attempt + 1, type(e).__name__)
                time.sleep(wait)
        return None

    # --- helpers ---
    def send_message(self, chat_id, text, reply_markup=None, disable_preview=True,
                     silent=False, reply_to=None):
        if text is None:
            text = ""
        if isinstance(text, str):
            text = text.replace("\u200b", "").replace("\u2060", "").replace("\ufeff", "")
            if not text.strip():
                text = "•"
        if len(text.encode('utf-16-le')) // 2 > 3500:
            from telegram_text import split_html
            parts = split_html(text)
            first = None
            for index, part in enumerate(parts):
                result = self.call('sendMessage', chat_id=chat_id, text=part, parse_mode='HTML',
                                   disable_web_page_preview=disable_preview,
                                   disable_notification=silent,
                                   reply_markup=reply_markup if index == 0 else None,
                                   reply_to_message_id=reply_to if index == 0 else first.get('message_id'))
                if not result:
                    if first and _public(chat_id):
                        raise UnconfirmedDelivery()
                    return result
                first = first or result
            return first
        return self.call(
            "sendMessage",
            chat_id=chat_id,
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=disable_preview,
            disable_notification=silent,
            reply_markup=reply_markup,
            reply_to_message_id=reply_to,
        )

    def upload_photo(self, chat_id, image_bytes, caption, reply_markup=None,
                     silent=False, filename="photo.jpg", reply_to=None):
        """آپلود مستقیم فایل — وقتی خود تلگرام نتواند URL را بگیرد."""
        url = API_BASE + self.token + "/sendPhoto"
        data = {"chat_id": str(chat_id), "parse_mode": "HTML",
                "disable_notification": "true" if silent else "false"}
        if caption:
            data["caption"] = caption
        if reply_markup:
            data["reply_markup"] = json.dumps(reply_markup)
        if reply_to:
            data["reply_to_message_id"] = str(reply_to)
        try:
            r = self.s.post(url, data=data,
                            files={"photo": (filename, image_bytes)}, timeout=90)
            res = r.json()
            if _public(chat_id):
                return _public_result(res)
            if res.get("ok"):
                return res["result"]
            log.error("telegram upload_photo failed: %s", res.get("description"))
            self.last_error = res.get("description") or str(res)
        except Exception as e:
            if _public(chat_id):
                raise UnconfirmedDelivery() from None
            log.warning("telegram upload_photo error: %s", type(e).__name__)
            self.last_error = type(e).__name__
        return None

    def download_preview_photo(self, file_id):
        info = self.call('getFile', file_id=file_id)
        if not info or not info.get('file_path') or info.get('file_size', 0) > 15 * 1024 * 1024:
            return None
        try:
            response = self.s.get(f"https://api.telegram.org/file/bot{self.token}/{info['file_path']}", timeout=20)
            return response.content if response.ok else None
        except requests.RequestException:
            return None

    def fetch_image(self, image_url):
        """خودمان عکس را می‌گیریم (با User-Agent واقعی)."""
        try:
            r = self.s.get(
                image_url,
                headers={"User-Agent": getattr(config, "USER_AGENT", "Mozilla/5.0"),
                         "Accept": "image/*,*/*"},
                timeout=45,
            )
            ctype = r.headers.get("Content-Type", "")
            if r.status_code == 200 and "image" in ctype and len(r.content) > 1024:
                return r.content
            if r.status_code == 200 and "image" not in ctype:
                log.warning("fetch_image: response is not an image (%s)", ctype)
                self.last_error = "آدرس عکس نیست (Content-Type: " + ctype + ")"
                return None
            log.warning("fetch_image %s → HTTP %s (%s bytes)",
                        image_url[:70], r.status_code, len(r.content))
            self.last_error = "دانلود عکس: HTTP " + str(r.status_code)
        except Exception as e:
            log.warning("fetch_image error: %s", e)
            self.last_error = str(e)
        return None

    def send_photo(self, chat_id, photo, caption, reply_markup=None, silent=False,
                   reply_to=None):
        """اول URL را به تلگرام می‌دهیم؛ اگر نتوانست بگیرد، خودمان آپلود می‌کنیم.

        اگر photo مسیر یک فایل روی دیسک باشد، مستقیم آپلود می‌شود.
        """
        if isinstance(photo, str) and not photo.startswith("http") and os.path.isfile(photo):
            with open(photo, "rb") as fh:
                return self.upload_photo(chat_id, fh.read(), caption, reply_markup,
                                         silent, os.path.basename(photo), reply_to=reply_to)
        res = self.call(
            "sendPhoto",
            chat_id=chat_id,
            photo=photo,
            caption=caption,
            parse_mode="HTML",
            disable_notification=silent,
            reply_markup=reply_markup,
            reply_to_message_id=reply_to,
        )
        if res:
            return res
        if isinstance(photo, str) and photo.startswith("http"):
            log.info("Telegram could not fetch the image itself — manual download and upload...")
            blob = self.fetch_image(photo)
            if blob:
                return self.upload_photo(chat_id, blob, caption, reply_markup, silent,
                                         reply_to=reply_to)
        return res

    def fetch_video(self, video_url):
        """دانلود ویدیو فقط وقتی تلگرام نتواند URL را مستقیم بگیرد."""
        try:
            r = self.s.get(
                video_url,
                headers={"User-Agent": getattr(config, "USER_AGENT", "Mozilla/5.0")},
                timeout=120, stream=True,
            )
            ctype = r.headers.get("Content-Type", "")
            if r.status_code != 200:
                log.warning("fetch_video %s → HTTP %s (%s)", video_url[:70], r.status_code, ctype)
                self.last_error = "دانلود ویدیو: HTTP " + str(r.status_code)
                return None

            # بررسی حجم قبل از دانلود کامل
            clen = r.headers.get("Content-Length")
            if clen and int(clen) > 48 * 1024 * 1024:
                log.warning("fetch_video: size too large according to Content-Length (%s bytes)", clen)
                self.last_error = "حجم ویدیو بیشتر از سقف مجاز بات تلگرام است"
                return None

            chunks = []
            total = 0
            for chunk in r.iter_content(chunk_size=1024 * 256):
                chunks.append(chunk)
                total += len(chunk)
                if total > 48 * 1024 * 1024:
                    log.warning("fetch_video: video exceeded 48MB while streaming — aborting")
                    self.last_error = "حجم ویدیو بیش از ۴۸ مگابایت است"
                    return None
            return b"".join(chunks)
        except Exception as e:
            log.warning("fetch_video error: %s", e)
            self.last_error = str(e)
        return None

    def upload_video(self, chat_id, video_bytes, caption=None, reply_markup=None,
                     silent=False, filename="video.mp4", reply_to=None):
        """آپلود مستقیم ویدیو — وقتی خود تلگرام نتواند URL را بگیرد."""
        if not video_bytes:
            return None
        max_bytes = 48 * 1024 * 1024  # سقف امن تلگرام برای بات‌ها: ۴۸ مگابایت
        if len(video_bytes) > max_bytes:
            log.warning("upload_video skipped: file size too large (%d MB > 48 MB)",
                        len(video_bytes) // (1024 * 1024))
            self.last_error = f"حجم ویدیو بیش از سقف تلگرام است ({len(video_bytes) // (1024 * 1024)}MB)"
            return None
        url = API_BASE + self.token + "/sendVideo"
        data = {"chat_id": str(chat_id), "parse_mode": "HTML",
                "disable_notification": "true" if silent else "false"}
        if caption:
            data["caption"] = caption
        if reply_markup:
            data["reply_markup"] = json.dumps(reply_markup)
        if reply_to:
            data["reply_to_message_id"] = str(reply_to)
        try:
            r = self.s.post(url, data=data,
                            files={"video": (filename, video_bytes)}, timeout=300)
            res = r.json()
            if _public(chat_id):
                return _public_result(res)
            if res.get("ok"):
                return res["result"]
            log.error("telegram upload_video failed: %s", res.get("description"))
            self.last_error = res.get("description") or str(res)
        except Exception as e:
            if _public(chat_id):
                raise UnconfirmedDelivery() from None
            log.warning("telegram upload_video error: %s", type(e).__name__)
            self.last_error = type(e).__name__
        return None

    def send_video(self, chat_id, video_url, caption=None, reply_markup=None,
                   silent=False, thumb=None, reply_to=None):
        """اول URL را به تلگرام می‌دهیم (خودش دانلود می‌کند)؛ اگر نشد
        خودمان دانلود و آپلود می‌کنیم. thumb فقط وقتی خودمان آپلود می‌کنیم."""
        if isinstance(video_url, str) and os.path.isfile(video_url):
            with open(video_url, 'rb') as video_file:
                return self.upload_video(chat_id, video_file.read(), caption,
                                         reply_markup, silent, reply_to=reply_to)
        res = self.call(
            "sendVideo",
            chat_id=chat_id,
            video=video_url,
            caption=caption,
            parse_mode="HTML",
            disable_notification=silent,
            reply_markup=reply_markup,
            reply_to_message_id=reply_to,
        )
        if res:
            return res
        if isinstance(video_url, str) and video_url.startswith("http"):
            log.info("Telegram could not fetch the video itself — manual download and upload...")
            blob = self.fetch_video(video_url)
            if blob:
                return self.upload_video(chat_id, blob, caption, reply_markup, silent,
                                         reply_to=reply_to)
        return res

    def send_media_group(self, chat_id, image_urls, caption=None, silent=False,
                        media_type="photo", reply_to=None):
        """چند عکس/ویدیو را یکجا به صورت آلبوم می‌فرستد (2 تا 10 مورد).

        برای ویدیوها، media_type='video' و caption فقط روی مورد اول می‌آید
        (محدودیت تلگرام). برای عکس‌ها رفتار قدیمی حفظ می‌شود.
        """
        urls = [u for u in (image_urls or []) if u][:10]
        if len(urls) < 2:
            return None

        from telegram_text import split_html
        parts = split_html(caption, limit=1000) if caption else ['']
        caption = parts[0]

        def finish(result):
            for part in parts[1:]:
                if not self.send_message(chat_id, part, silent=silent,
                                         reply_to=result[0].get('message_id')):
                    if _public(chat_id):
                        raise UnconfirmedDelivery()
                    return None
            return result

        media = []
        for i, u in enumerate(urls):
            entry = {"type": media_type, "media": u}
            if i == 0 and caption:
                entry["caption"] = caption
                entry["parse_mode"] = "HTML"
            media.append(entry)

        res = self.call(
            "sendMediaGroup",
            chat_id=chat_id,
            media=media,
            reply_to_message_id=reply_to,
            disable_notification=silent,
        )
        if res:
            return finish(res)

        log.info("sendMediaGroup with URL failed (%s) — manual upload fallback", self.last_error)
        files = {}
        media2 = []
        for i, u in enumerate(urls):
            if media_type == "video":
                blob = self.fetch_video(u)
                if not blob:
                    continue
                key = f"video{i}"
                files[key] = (f"video{i}.mp4", blob)
                entry = {"type": "video", "media": f"attach://{key}"}
            else:
                blob = self.fetch_image(u)
                if not blob:
                    continue
                key = f"photo{i}"
                files[key] = (f"photo{i}.jpg", blob)
                entry = {"type": "photo", "media": f"attach://{key}"}
            if not media2 and caption:
                entry["caption"] = caption
                entry["parse_mode"] = "HTML"
            media2.append(entry)
        if len(media2) < 2:
            return None
        url = API_BASE + self.token + "/sendMediaGroup"
        data = {"chat_id": str(chat_id), "media": json.dumps(media2),
                "disable_notification": "true" if silent else "false"}
        if reply_to:
            data["reply_to_message_id"] = str(reply_to)
        try:
            r = self.s.post(url, data=data, files=files, timeout=120)
            resj = r.json()
            if _public(chat_id):
                result = _public_result(resj, len(urls))
                return finish(result) if result else result
            if resj.get("ok"):
                return finish(resj["result"])
            log.error("sendMediaGroup (manual upload) also failed: %s", resj.get("description"))
            self.last_error = resj.get("description") or str(resj)
        except Exception as e:
            if _public(chat_id):
                raise UnconfirmedDelivery() from None
            log.warning("sendMediaGroup manual upload error: %s", type(e).__name__)
            self.last_error = type(e).__name__
        return None

    def send_post(self, chat_id, text, image=None, images=None, video=None, thumb=None,
                  reply_markup=None, silent=False, reply_to=None, require_photo=False):
        """اگر ویدیو بود sendVideo می‌فرستد؛ اگر ≤۲ عکس داشت و دکمه‌ای در کار
        نبود آلبوم؛ ورنه طبق رفتار قدیمی: یک عکس + متن (یا فقط متن)."""
        imgs = [u for u in (images or []) if u]

        if require_photo:
            from telegram_text import split_html
            parts = split_html(text, limit=1000) if text else ['']
            first = self.send_photo(chat_id, image, parts[0], silent=silent, reply_to=reply_to)
            if first:
                for part in parts[1:]:
                    if not self.send_message(chat_id, part, silent=silent, reply_to=first['message_id']):
                        raise UnconfirmedDelivery()
            return first

        if video:
            from telegram_text import split_html
            parts = split_html(text, limit=1000) if text else ['']
            res = self.send_video(chat_id, video, parts[0], reply_markup, silent, thumb,
                                  reply_to=reply_to)
            if res:
                for part in parts[1:]:
                    if not self.send_message(chat_id, part, silent=silent,
                                             reply_to=res.get('message_id')):
                        if _public(chat_id):
                            raise UnconfirmedDelivery()
                        return None
                return res
            log.warning("video send failed (%s) — continuing with poster/photo", self.last_error)
            if thumb:
                image = thumb
            elif not image and imgs:
                image = imgs[0]

        if len(imgs) >= 2 and not reply_markup:
            res = self.send_media_group(chat_id, imgs, caption=text, silent=silent, reply_to=reply_to)
            if res:
                return res
            log.warning("album failed (%s) — continuing with a single photo", self.last_error)

        if not image and imgs:
            image = imgs[0]

        if image and len(text) <= 1024:
            res = self.send_photo(chat_id, image, text, reply_markup, silent,
                                  reply_to=reply_to)
            if res:
                return res
            log.warning("send with photo failed (%s) — text only will be sent", self.last_error)
        elif image:
            sent_photo = self.send_photo(chat_id, image, "", None, silent, reply_to=reply_to)
            if not sent_photo:
                log.warning("separate photo send failed (%s)", self.last_error)
            else:
                message = self.send_message(chat_id, text, reply_markup, silent=silent, reply_to=reply_to)
                if not message and _public(chat_id):
                    raise UnconfirmedDelivery()
                if isinstance(message, dict):
                    message['preview_photo_id'] = preview_photo_id(sent_photo)
                return message
        return self.send_message(chat_id, text, reply_markup, silent=silent,
                                 reply_to=reply_to)

    def edit_caption(self, chat_id, message_id, caption, reply_markup=None):
        return self.call(
            "editMessageCaption",
            chat_id=chat_id,
            message_id=message_id,
            caption=caption,
            parse_mode="HTML",
            reply_markup=reply_markup,
        )

    def edit_text(self, chat_id, message_id, text, reply_markup=None):
        return self.call(
            "editMessageText",
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=reply_markup,
        )

    def edit_markup(self, chat_id, message_id, reply_markup=None):
        return self.call(
            "editMessageReplyMarkup",
            chat_id=chat_id,
            message_id=message_id,
            reply_markup=reply_markup,
        )

    def answer_callback(self, callback_id, text="", alert=False):
        return self.call(
            "answerCallbackQuery", callback_query_id=callback_id, text=text, show_alert=alert
        )

    def forward_message(self, chat_id, from_chat_id, message_id):
        return self.call(
            "forwardMessage",
            chat_id=chat_id,
            from_chat_id=from_chat_id,
            message_id=message_id,
        )

    def delete_message(self, chat_id, message_id):
        """حذف پیام (برای پاک‌کردن پیام‌های وضعیت «در حال استخراج…»)."""
        return self.call("deleteMessage", chat_id=chat_id, message_id=message_id)

    def get_updates(self, offset=None, timeout=30):
        """لیست آپدیت‌ها؛ در صورت خطا None (تا caller بتواند backoff کند)."""
        return self.call(
            "getUpdates",
            offset=offset,
            timeout=timeout,
            allowed_updates=["callback_query", "message"],
            _timeout=timeout + 15,
        )

    def get_me(self):
        return self.call("getMe")
