"""Admin-only updates; preparation runs in a separate, stdlib-only process."""
import ast
from functools import wraps
import html
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import uuid

log = logging.getLogger("bot.update")
_busy = threading.Lock()
_condition = threading.Condition()
_active = 0
_paused = False
_deployment_lock = None
_running_head = None
_local = threading.local()


def paused():
    with _condition:
        return _paused


def activity(fn):
    """Count existing jobs so an update can wait without interrupting a send."""
    @wraps(fn)
    def wrapped(*args, **kwargs):
        global _active
        with _condition:
            _active += 1
        depth = getattr(_local, "depth", 0)
        _local.depth = depth + 1
        try:
            return fn(*args, **kwargs)
        finally:
            _local.depth = depth
            with _condition:
                _active -= 1
                _condition.notify_all()
    return wrapped


def new_job_paused():
    return paused() and getattr(_local, "depth", 0) <= 1


def _state_path(root):
    return Path(root) / "data" / "update.json"


def _read_state(root):
    try:
        state = json.loads(_state_path(root).read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(root, state):
    path = _state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"update-{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _lock(root):
    path = Path(root) / "data" / "update.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            handle.write(b"0")
            handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except BaseException:
        handle.close()
        raise


class UpdateError(Exception):
    pass


def _run(root, args, stage, timeout=120):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never",
               PIP_NO_INPUT="1")
    try:
        result = subprocess.run(args, cwd=root, env=env, capture_output=True,
                                text=True, encoding="utf-8", errors="replace",
                                timeout=timeout)
    except subprocess.TimeoutExpired:
        raise UpdateError(f"{stage} (مهلت {timeout} ثانیه تمام شد)") from None
    except OSError as exc:
        raise UpdateError(f"{stage} (خطای سیستم {exc.errno})") from None
    if result.returncode:
        # Only report known categories. Git and pip can print authenticated URLs.
        stderr = result.stderr.lower()
        for pattern, reason in (
            ("authentication failed|permission denied \\(publickey|could not read username", "دسترسی گیت را بررسی کن"),
            ("could not resolve|name resolution", "خطای DNS سرور"),
            ("timed out|failed to connect|network is unreachable", "اتصال شبکهٔ سرور برقرار نشد"),
            ("dubious ownership", "مالکیت پوشهٔ گیت را بررسی کن"),
            ("no space left", "فضای دیسک کافی نیست"),
            ("no module named", "یکی از بسته‌های پایتون در محیط اجرای بات نصب نیست"),
            ("permission denied", "دسترسی فایل‌های سرور را بررسی کن"),
        ):
            if re.search(pattern, stderr):
                raise UpdateError(f"{stage} ({reason})")
        raise UpdateError(f"{stage} (کد خروج {result.returncode})")
    return result.stdout if "-z" in args else result.stdout.strip()


def _protected_paths(root):
    # Older Python versions create venv without its own .gitignore. Never
    # stash the interpreter, even when the checkout's ignore rules are edited.
    paths = {".env", "data", "logs", "venv", ".venv", "*.session", "*.session-journal"}
    for child in root.iterdir():
        if child.is_dir() and (child / "pyvenv.cfg").is_file():
            paths.add(child.name)
    for location in (sys.prefix, os.environ.get("VIRTUAL_ENV")):
        if location:
            path = Path(location).absolute()
            if root in path.parents:
                paths.add(path.relative_to(root).as_posix())
    return sorted(paths)


def prepare(root, running_head=None):
    root = Path(root).resolve()

    def git(*args, stage="بررسی گیت"):
        return _run(root, ["git", *args], stage)

    if Path(git("rev-parse", "--show-toplevel")).resolve() != root:
        raise UpdateError("پوشهٔ بات باید ریشهٔ یک checkout مستقل گیت باشد")
    git("symbolic-ref", "--quiet", "HEAD", stage="شاخهٔ فعلی مشخص نیست")
    git("fetch", stage="دریافت آپدیت از گیت‌هاب")
    target = git("rev-parse", "--verify", "@{upstream}", stage="upstream شاخه تنظیم نشده")
    old = git("rev-parse", "HEAD")
    running_head = running_head or old
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", running_head):
        raise UpdateError("شناسهٔ نسخهٔ در حال اجرا معتبر نیست")
    runtime_paths = _protected_paths(root)
    if git("ls-files", "--", *runtime_paths):
        raise UpdateError("فایل تنظیمات یا اطلاعات runtime نباید در گیت ثبت شده باشد")
    if old == target == running_head:
        return {"status": "unchanged", "old_head": old, "new_head": old}
    git("merge-base", "--is-ancestor", old, target,
        stage="دریافت آپدیت ممکن نیست، شاخهٔ سرور کامیت محلی یا تاریخچهٔ متفاوت دارد")
    remote_files = git("ls-tree", "-rz", "--name-only", target).split("\0")
    if any(name.endswith((".session", ".session-journal")) or
           any(name == path or name.startswith(path + "/") for path in runtime_paths)
           for name in remote_files):
        raise UpdateError("نسخهٔ جدید فایل تنظیمات یا اطلاعات runtime را در گیت ثبت کرده است")
    # Exclude runtime even if a local .gitignore edit accidentally exposes it.
    code_paths = (".", *(f":(exclude){name}" for name in runtime_paths))
    deps_changed = False
    backup = None
    try:
        if git("status", "--porcelain", "--", *code_paths):
            changed = set()
            for args in (("diff", "--name-only", "-z"),
                         ("diff", "--cached", "--name-only", "-z"),
                         ("ls-files", "--others", "--exclude-standard", "-z")):
                changed.update(name for name in git(*args, "--", *code_paths).split("\0") if name)
            if not changed:
                raise UpdateError("فهرست تغییرات محلی برای پشتیبان‌گیری مشخص نشد")
            # Never include ignored runtime files (-a) or discard local edits.
            # Identity is command-local: server Git need not have a user configured.
            git("-c", "user.name=Bot update backup", "-c",
                "user.email=bot-update@localhost", "stash", "push", "--include-untracked",
                "--message", f"bot-update-{uuid.uuid4().hex}",
                "--", *(f":(literal){name}" for name in sorted(changed)),
                stage="پشتیبان‌گیری از تغییرات محلی")
            backup = git("rev-parse", "refs/stash")
            # A dedicated ref survives later stash pushes/drops and is recoverable.
            backup_ref = f"refs/bot-update-backups/{uuid.uuid4().hex}"
            git("update-ref", backup_ref, backup, stage="ثبت پشتیبان تغییرات محلی")
            backup = backup_ref
            if git("status", "--porcelain", "--", *code_paths):
                raise UpdateError("تغییرات محلی کامل پشتیبان‌گیری نشدند")
        # Apply exactly the commit checked above, without fetching a second time.
        git("merge", "--ff-only", target, stage="اعمال نسخهٔ بررسی‌شده")
        new = git("rev-parse", "HEAD")
        if new != target:
            raise UpdateError("نسخهٔ دریافت‌شده با نسخهٔ بررسی‌شده یکسان نیست")
        # Check syntax without importing the bot, providers or Hermes.
        for filename in git("ls-files", "-z", "*.py").rstrip("\0").split("\0"):
            if "hermes" in filename.lower():
                continue
            try:
                ast.parse((root / filename).read_text(encoding="utf-8-sig"), filename)
            except (OSError, SyntaxError, UnicodeError):
                raise UpdateError("بررسی ساختار کد نسخهٔ جدید") from None
        deps_changed = bool(git("diff", "--name-only", running_head, new, "--", "requirements.txt"))
        if deps_changed:
            _run(root, [sys.executable, "-m", "pip", "install", "-r", "requirements.txt"],
                 "نصب وابستگی‌های نسخهٔ جدید", timeout=600)
        # Isolated import smoke check: no main(), DB init or service calls.
        _run(root, [sys.executable, "-c", "import main"], "بررسی راه‌اندازی کد نسخهٔ جدید")
        result = {"status": "ready", "old_head": old, "new_head": new}
        if backup:
            result["backup_ref"] = backup
        return result
    except UpdateError as exc:
        # --keep refuses to overwrite edits made during the update.
        try:
            git("reset", "--keep", old, stage="بازگرداندن نسخهٔ قبلی")
            if deps_changed:
                _run(root, [sys.executable, "-m", "pip", "install", "-r", "requirements.txt"],
                     "بازگرداندن وابستگی‌های قبلی", timeout=600)
            if backup:
                git("stash", "apply", "--index", backup, stage="بازگرداندن تغییرات محلی")
        except UpdateError:
            saved = f"؛ پشتیبان محفوظ است: {backup}" if backup else ""
            raise UpdateError(f"{exc}؛ بازگردانی کامل نشد، بررسی دستی لازم است{saved}") from None
        raise


def request(tg, message, restart, *, dry_run=False, service_mode=True):
    """Fail closed, including when the legacy admin allowlist is empty."""
    global _paused, _deployment_lock
    import config
    chat = message.get("chat", {}).get("id")
    user = message.get("from", {}).get("id")
    if (not config.ADMIN_USER_IDS or user not in config.ADMIN_USER_IDS
            or str(chat) != str(config.ADMIN_CHAT_ID)):
        tg.send_message(chat, "⛔ /update فقط در گروه ادمین و برای ADMIN_USER_IDS مشخص مجاز است.")
        return
    if not config.UPDATE_ENABLED or dry_run or not service_mode:
        tg.send_message(chat, "برای /update باید UPDATE_ENABLED=true باشد و بات در حالت دائمی، بدون dry-run اجرا شود.")
        return
    if len((message.get("text") or "").split()) != 1:
        tg.send_message(chat, "فقط /update را بفرست؛ شاخه و دستور اضافی پذیرفته نمی‌شود.")
        return
    if not _busy.acquire(blocking=False):
        tg.send_message(chat, "⏳ یک آپدیت در حال انجام است.")
        return
    root = config.BASE_DIR
    state = {"request_id": f"{chat}:{message.get('message_id')}", "chat_id": chat,
             "status": "running", "started_at": time.time()}
    try:
        _deployment_lock = _lock(root)
        if _read_state(root).get("request_id") == state["request_id"]:
            raise UpdateError("این درخواست قبلاً بررسی شده؛ برای درخواست تازه دوباره /update بفرست")
        _write_state(root, state)
        with _condition:
            _paused = True
        tg.send_message(chat, "🔄 آپدیت شروع شد؛ منتظر پایان پردازش خبرهای فعلی می‌مانم…")
        threading.Thread(target=_worker, args=(root, tg, state, restart),
                         name="bot-update", daemon=True).start()
    except Exception as exc:
        _release()
        if isinstance(exc, UpdateError):
            reason = str(exc)
        elif isinstance(exc, BlockingIOError):
            reason = "قفل آپدیت در اختیار اجرای دیگری است."
        elif isinstance(exc, OSError):
            reason = f"دسترسی به پوشهٔ data را بررسی کن (خطای سیستم {exc.errno})."
        else:
            reason = "اجرای پردازش پس‌زمینه ممکن نشد."
        tg.send_message(chat, f"آپدیت شروع نشد. {html.escape(reason)}")


def _release():
    global _paused, _deployment_lock
    with _condition:
        _paused = False
    if _deployment_lock is not None:
        _deployment_lock.close()
        _deployment_lock = None
    if _busy.locked():
        _busy.release()


def _worker(root, tg, state, restart):
    import config
    ready = False
    try:
        with _condition:
            if not _condition.wait_for(lambda: _active == 0, timeout=config.UPDATE_DRAIN_TIMEOUT):
                raise UpdateError("خبرهای در حال پردازش در زمان مقرر تمام نشدند")
        tg.send_message(state["chat_id"], "⬇️ در حال دریافت و بررسی نسخهٔ جدید…")
        kwargs = {"pass_fds": (_deployment_lock.fileno(),)} if os.name != "nt" else {}
        command = [sys.executable, str(Path(__file__).resolve()), "--prepare", str(root)]
        if _running_head:
            command.append(_running_head)
        result = subprocess.run(
            command,
            cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace",
            **kwargs,
        )
        try:
            outcome = json.loads(result.stdout)
        except ValueError:
            raise UpdateError(f"پردازش آماده‌سازی پاسخ نداد (کد خروج {result.returncode})") from None
        if result.returncode or outcome.get("status") == "failed":
            raise UpdateError(outcome.get("error", "آماده‌سازی آپدیت"))
        if outcome.get("status") not in ("ready", "unchanged"):
            raise UpdateError("پاسخ نامعتبر آماده‌سازی آپدیت")
        state.update(outcome)
        _write_state(root, state)
        if state.get("backup_ref"):
            tg.send_message(state["chat_id"],
                            "💾 تغییرات محلی سرور پشتیبان‌گیری شد؛ نسخهٔ پوش‌شده جایگزین می‌شود.")
        if state["status"] == "unchanged":
            head = html.escape(state["new_head"][:12])
            tg.send_message(state["chat_id"], f"✅ آخرین نسخه روی بات فعاله. کامیت <code>{head}</code>")
            return
        tg.send_message(state["chat_id"], "♻️ بررسی تمام شد؛ بات در حال ری‌استارت است…")
        restart()
        ready = True  # Keep the deployment lock until exec replaces this process.
    except Exception as exc:
        error = str(exc) if isinstance(exc, UpdateError) else "خطای داخلی آپدیت"
        log.error("update failed: %s", error)
        state.update(status="failed", error=error)
        try:
            _write_state(root, state)
        finally:
            tg.send_message(state["chat_id"], f"❌ آپدیت انجام نشد: {html.escape(error)}\nبات ری‌استارت نشد.")
    finally:
        if not ready:
            _release()


def notify_startup(tg):
    global _running_head
    import config
    state = _read_state(config.BASE_DIR)
    _running_head = None
    if config.UPDATE_ENABLED or state.get("status") == "ready":
        try:
            _running_head = _run(config.BASE_DIR, ["git", "rev-parse", "--verify", "HEAD"],
                                 "تشخیص نسخهٔ در حال اجرا", timeout=5)
        except UpdateError as exc:
            log.warning("update: %s", exc)
    if state.get("status") != "ready":
        return
    if not _running_head or _running_head != state.get("new_head"):
        state.update(status="failed", error="نسخهٔ فعال با کامیت مورد انتظار تطبیق داده نشد")
        _write_state(config.BASE_DIR, state)
        tg.send_message(state["chat_id"], "⚠️ بات روشن شد ولی اجرای نسخهٔ جدید تأیید نشد. دوباره /update را بزن.")
        return
    head = _running_head[:12]
    if tg.send_message(state["chat_id"], f"✅ بات با نسخهٔ جدید روشن شد.\nکامیت: <code>{html.escape(head)}</code>"):
        state["status"] = "complete"
        _write_state(config.BASE_DIR, state)


def restart_process():
    """Replace only this bot; preserve interpreter, arguments and watchdog PID."""
    import config
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execv(sys.executable, [sys.executable, str(config.BASE_DIR / "main.py"), *sys.argv[1:]])
    except OSError:
        _release()
        raise


if __name__ == "__main__":
    try:
        if len(sys.argv) not in (3, 4) or sys.argv[1] != "--prepare":
            raise UpdateError("آرگومان نامعتبر")
        print(json.dumps(prepare(*sys.argv[2:]), ensure_ascii=True))
    except Exception as exc:
        error = str(exc) if isinstance(exc, UpdateError) else "خطای داخلی آماده‌سازی"
        print(json.dumps({"status": "failed", "error": error}, ensure_ascii=True))
        sys.exit(1)
