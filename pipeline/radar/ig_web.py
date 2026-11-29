"""انتشار با رابط وب اینستاگرام، بدون API متا.

python -m radar.ig_web --export-session     # ورود دستی، کپی نشست برای IG_SESSION
python -m radar.ig_web --check              # بررسی نشست
python -m radar.ig_web --preview            # ورود دستی و آماده‌سازی پست، بدون Share
"""
import argparse
import base64
import binascii
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import config as cfg

L_CREATE = re.compile(r"^(Create|New post|ایجاد|ساختن|پست جدید)$", re.I)
L_POST = re.compile(r"^(Post|پست)$", re.I)
L_SELECT = re.compile(r"^(Select from computer|Select files|انتخاب از رایانه|انتخاب از کامپیوتر)$", re.I)
L_NEXT = re.compile(r"^(Next|بعدی)$", re.I)
L_SHARE = re.compile(r"^(Share|اشتراک‌گذاری|هم‌رسانی)$", re.I)
L_OK = re.compile(r"^(OK|باشه|تأیید)$", re.I)
L_DISMISS = re.compile(r"^(Not now|فعلاً نه|اکنون نه|بعداً)$", re.I)
L_DONE = re.compile(r"(your (post|reel) has been shared|پست.*به اشتراک گذاشته شد|منتشر شد)", re.I)
CREATE = ('svg[aria-label="New post"], svg[aria-label="Create"], '
          'svg[aria-label="پست جدید"], svg[aria-label="ایجاد"]')
# مرورگر UA واقعی خودش را نگه می‌دارد؛ نسخه و سیستم‌عامل ساختگی تنظیم نمی‌کنیم.


class PublishError(RuntimeError):
    def __init__(self, stage, message):
        self.stage = stage
        super().__init__(message)


def _launch(pw, headless):
    try:
        return pw.chromium.launch(channel="chrome", headless=headless)
    except Exception:
        return pw.chromium.launch(headless=headless)


def _instagram_domain(domain):
    return domain.lstrip(".") == "instagram.com" or domain.endswith(".instagram.com")


def _session():
    raw = cfg.env("IG_SESSION")
    if not raw:
        return None
    try:
        state = json.loads(base64.b64decode(raw, validate=True).decode("utf-8"))
        cookies = state["cookies"]
        if not isinstance(cookies, list) or not any(
            c.get("name") == "sessionid" and c.get("value") and _instagram_domain(c.get("domain", ""))
            for c in cookies
        ):
            raise ValueError
        # نشست این ناشر فقط برای instagram.com است؛ داده‌ی سایت‌های دیگر وارد مرورگر نمی‌شود.
        return {"cookies": [c for c in cookies if _instagram_domain(c.get("domain", ""))], "origins": []}
    except (ValueError, KeyError, TypeError, AttributeError, binascii.Error):
        raise PublishError("session", "IG_SESSION نامعتبر است؛ دوباره --export-session اجرا کن") from None


def _context(pw, state, headed=None):
    headless = cfg.env("IG_HEADED", "0") != "1" if headed is None else not headed
    browser = _launch(pw, headless)
    ctx = browser.new_context(storage_state=state, viewport={"width": 1280, "height": 900},
                              locale="en-US", timezone_id="Asia/Tehran")
    return browser, ctx


def _visible(locator):
    for i in range(locator.count()):
        item = locator.nth(i)
        if item.is_visible():
            return item
    return None


def _control(page, label):
    # Post بسته به نسخه‌ی رابط، link یا button یا متنِ یک منو است.
    for role in ("button", "link", "menuitem"):
        item = _visible(page.get_by_role(role, name=label))
        if item is not None:
            return item
    return _visible(page.get_by_text(label, exact=True))


def _create(page):
    return _control(page, L_CREATE) or _visible(page.locator(CREATE))


def _dismiss(page):
    for _ in range(3):
        item = _control(page, L_DISMISS)
        if item is None:
            break
        item.click(timeout=3000)


def _wait(page, predicate, seconds, stage, message):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        result = predicate()
        if result:
            return result
        page.wait_for_timeout(200)
    raise PublishError(stage, message)


def _verify_account(page):
    expected = cfg.env("IG_USERNAME", "elnino_iran").lower().lstrip("@")
    if not re.fullmatch(r"[a-z0-9._]{1,30}", expected):
        raise PublishError("account", "IG_USERNAME نامعتبر است")
    # وجود تصویر یا لینک یک پیج در فید هویت حساب فعال را ثابت نمی‌کند.
    # فقط صاحب این پروفایل دکمهٔ Edit profile را می‌بیند.
    page.goto(f"https://www.instagram.com/{expected}/", wait_until="domcontentloaded", timeout=60000)
    edit = re.compile(r"^(Edit profile|ویرایش نمایه|ویرایش پروفایل)$", re.I)
    _wait(page, lambda: _control(page, edit), 25, "account",
          "ویرایش پروفایل حساب مقصد دیده نشد؛ IG_USERNAME و حساب واردشده را بررسی کن")


def _logged_in(page):
    page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)

    def ready():
        path = urlsplit(page.url).path
        if any(x in path for x in ("/challenge", "/checkpoint", "/accounts/suspended")):
            raise PublishError("session", "اینستاگرام تأیید ورود می‌خواهد؛ دستی تأیید کن و نشست تازه بگیر")
        if _visible(page.locator('input[name="username"], input[name="password"]')):
            raise PublishError("session", "نشست منقضی شده؛ دوباره --export-session اجرا کن")
        _dismiss(page)
        return _create(page)
    _wait(page, ready, 35, "session", "ورود تأیید نشد؛ دسترسی شبکه و نشست را بررسی کن")
    _verify_account(page)
    return True


def _upload_input(page, paths):
    # input اینستاگرام مخفی است و اغلب بیرون dialog قرار دارد؛ set_input_files نیازی به نمایش ندارد.
    inputs = page.locator('input[type="file"]')
    for i in range(inputs.count()):
        item = inputs.nth(i)
        accept = (item.get_attribute("accept") or "").lower()
        if any(Path(p).suffix.lower() == ".mp4" for p in paths) and "video" not in accept:
            continue
        if len(paths) > 1 and item.get_attribute("multiple") is None:
            continue
        if "image" in accept or "video" in accept:
            item.set_input_files(paths, timeout=15000)
            return True
    return False


def _upload(page, paths):
    create = _create(page)
    if create is None:
        raise PublishError("create", "دکمهٔ ساخت پست پیدا نشد")
    create.click(timeout=15000)
    post_clicked = False

    def choose():
        nonlocal post_clicked
        post = _control(page, L_POST)
        if not post_clicked and post is not None:
            post.click(timeout=10000)
            post_clicked = True
            return False
        if _upload_input(page, paths):
            return True
        select = _control(page, L_SELECT)
        if select is not None:
            # برخی نسخه‌ها input را فقط هنگام کلیک می‌سازند؛ filechooser این حالت را پوشش می‌دهد.
            with page.expect_file_chooser(timeout=10000) as chooser:
                select.click(timeout=10000)
            chooser.value.set_files(paths)
            return True
        return False
    _wait(page, choose, 35, "upload", "منوی Post یا انتخاب فایل آماده نشد")
    print(f"[ig_web] uploaded {len(paths)} file(s)", flush=True)


def _caption_box(page):
    # تک ویدیو ممکن است یک Next داشته باشد، carousel دو؛ رسیدن به textbox معیار است.
    dialog = _visible(page.get_by_role("dialog"))
    scope = dialog if dialog is not None else page
    return _visible(scope.locator('[contenteditable="true"][role="textbox"], '
                                  'textarea[aria-label*="caption" i], textarea[placeholder*="caption" i]'))


def _compose(page, caption, media_count=1):
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
    next_count = 0

    def advance():
        nonlocal next_count
        box = _caption_box(page)
        if box is not None:
            return box
        ok = _control(page, L_OK)
        if ok is not None:
            ok.click(timeout=10000)
            return None
        nxt = _control(page, L_NEXT)
        if nxt is not None and nxt.is_enabled():
            if next_count >= 3:
                raise PublishError("compose", "پس از سه مرحلهٔ Next، صفحهٔ کپشن پیدا نشد")
            try:
                nxt.click(timeout=3000)
            except PlaywrightTimeoutError:
                # ممکن است بارگذاری ویدیو موقتاً روی Next را بپوشاند؛ دوباره وضعیت صفحه را بخوان.
                # این تلاش مجدد فقط برای Next است، هرگز برای Share.
                return None
            next_count += 1
            # فرصت یک بار render بعد از تغییر مرحله؛ تصمیم بعدی باز بر اساس DOM است.
            page.wait_for_timeout(700)
        return None
    # زمان ده اسلاید قبلی ثابت می‌ماند؛ برای پردازش آلبوم بزرگ‌تر فرصت بیشتری می‌دهیم.
    box = _wait(page, advance, max(120, media_count * 12), "compose", "پردازش رسانه یا صفحهٔ کپشن آماده نشد")
    box.fill(caption)
    return _wait(page, lambda: _control(page, L_SHARE), 15, "compose", "دکمهٔ Share پیدا نشد")


def _validate(paths, caption):
    try:
        limit = cfg.ig_web_max_slides()
    except ValueError as exc:
        raise PublishError("config", str(exc)) from None
    if not 1 <= len(paths) <= limit:
        raise PublishError("media", f"پست باید بین 1 تا {limit} فایل داشته باشد (IG_WEB_MAX_SLIDES)")
    for path in paths:
        p = Path(path)
        if not p.is_file() or p.stat().st_size == 0 or p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".mp4"):
            raise PublishError("media", "یکی از فایل‌های رسانه وجود ندارد، خالی است یا فرمت پشتیبانی نمی‌شود")
    if len(caption) > 2200:
        raise PublishError("caption", "کپشن بیش از ۲۲۰۰ نویسه است؛ قبل از ارسال کوتاهش کن")


def publish(page, paths, caption, dry_run=False):
    """dry_run: تا کپشن و Share آماده می‌شود و هرگز Share را نمی‌زند."""
    paths = [str(Path(p).resolve()) for p in paths]
    _validate(paths, caption)
    stage = "session"
    try:
        _logged_in(page)
        stage = "upload"
        _upload(page, paths)
        stage = "compose"
        share = _compose(page, caption, media_count=len(paths))
        if dry_run:
            print("[ig_web] PREVIEW READY — Share کلیک نشد", flush=True)
            return
        stage = "share"
        share.click(timeout=20000)
        # هرگز پس از Share خودکار تکرار نمی‌کنیم؛ timeout می‌تواند به معنی انتشارِ تأییدنشده باشد.
        stage = "confirmation"
        _wait(page, lambda: _visible(page.get_by_text(L_DONE)), 300, "confirmation",
              "نتیجهٔ انتشار نامشخص است؛ قبل از تکرار، پیج را بررسی کن")
        print("[ig_web] SHARED — تأیید انتشار دریافت شد", flush=True)
    except PublishError:
        raise
    except Exception as exc:
        message = ("نتیجهٔ انتشار نامشخص است؛ قبل از تکرار، پیج را بررسی کن" if stage in ("share", "confirmation")
                   else "این مرحله کامل نشد؛ شبکه یا رابط اینستاگرام را بررسی کن")
        # متن خام Playwright ممکن است caption، URL حساس یا دادهٔ نشست داشته باشد.
        raise PublishError(stage, f"{message} ({type(exc).__name__})") from None


def _diagnostics(page, error):
    """فقط شمارنده و نام مرحله؛ بدون HTML، کوکی، متن فید، تصویر صفحه یا URL پرس‌وجو."""
    data = {"stage": error.stage, "error": str(error), "file_inputs": None}
    if page is not None:
        try:
            data["file_inputs"] = page.locator('input[type="file"]').count()
            data["controls"] = {name: _control(page, label) is not None for name, label in
                                (("create", L_CREATE), ("post", L_POST), ("select", L_SELECT),
                                 ("next", L_NEXT), ("share", L_SHARE))}
        except Exception:
            pass
    dest = cfg.env("IG_DIAGNOSTICS_DIR")
    if dest:
        cfg.save_json(Path(dest) / "status.json", data)
    print(f"[ig_web] FAILED stage={error.stage}: {error}", file=sys.stderr, flush=True)


def post(paths, caption, dry_run=False):
    browser = page = None
    try:
        state = _session()
        if not state:
            raise PublishError("session", "IG_SESSION تنظیم نشده")
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            try:
                browser, ctx = _context(pw, state)
                page = ctx.new_page()
                publish(page, paths, caption, dry_run=dry_run)
                return True
            except PublishError as exc:
                _diagnostics(page, exc)
                return False
            except Exception as exc:
                _diagnostics(page, PublishError("browser", f"راه‌اندازی مرورگر ناموفق بود ({type(exc).__name__})"))
                return False
            finally:
                if browser:
                    browser.close()
    except PublishError as exc:
        _diagnostics(None, exc)
        return False


def _copy_session(ctx):
    cookies = [c for c in ctx.storage_state()["cookies"] if _instagram_domain(c["domain"])]
    if not any(c["name"] == "sessionid" for c in cookies):
        print("کوکی ورود پیدا نشد؛ ورود را کامل کن و دوباره امتحان کن.")
        return 1
    blob = base64.b64encode(json.dumps({"cookies": cookies, "origins": []}).encode()).decode()
    # این مقدار معادل دسترسی حساب است؛ هرگز در stdout یا لاگ چاپش نمی‌کنیم.
    try:
        subprocess.run(["pbcopy"], input=blob.encode(), check=True)
    except (OSError, subprocess.CalledProcessError):
        print("کپی نشست انجام نشد؛ این دستور را روی مک اجرا کن.")
        return 1
    print("نشست در کلیپ‌بورد کپی شد؛ فقط در Secret گیت‌هاب به نام IG_SESSION ذخیره کن.")
    return 0


def export_session(preview=False, alerts_file=None, media_dir=None):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser, ctx = _context(pw, None, headed=True)
        try:
            page = ctx.new_page()
            page.goto("https://www.instagram.com/accounts/login/", timeout=60000)
            print("در پنجرهٔ بازشده خودت با حساب elnino_iran وارد شو؛ رمز را در چت یا ترمینال ننویس.", flush=True)
            input("وقتی صفحهٔ اصلی حساب را دیدی، اینجا Enter بزن… ")
            if preview:
                from .notify import instagram_payloads, ig_slides, _media
                items = cfg.load_json(alerts_file or cfg.ROOT / "out" / "alerts.json", [])
                payloads = [a for a in instagram_payloads(items) if not a.get("ig_merged")]
                if not payloads:
                    raise PublishError("media", "گزارش یا آلبوم آماده‌ای در out/alerts.json نیست")
                a = payloads[0]
                publish(page, [str(Path(media_dir) / n if media_dir else _media(a, n)) for n in ig_slides(a)],
                        a.get("ig_caption") or a["text"], dry_run=True)
                input("پیش‌نمایش آماده است؛ پس از بررسی برای بستن مرورگر Enter بزن… ")
            else:
                _logged_in(page)
            return _copy_session(ctx)
        except PublishError as exc:
            _diagnostics(page, exc)
            return 1
        finally:
            browser.close()


def check():
    try:
        state = _session()
        if not state:
            raise PublishError("session", "IG_SESSION تنظیم نشده")
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser, ctx = _context(pw, state)
            try:
                _logged_in(ctx.new_page())
            finally:
                browser.close()
    except PublishError as exc:
        _diagnostics(None, exc)
        return 1
    except Exception as exc:
        _diagnostics(None, PublishError("network", f"دسترسی یا مرورگر ناموفق بود ({type(exc).__name__})"))
        return 1
    print("[ig_web] نشست معتبر است")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--export-session", action="store_true")
    group.add_argument("--check", action="store_true")
    group.add_argument("--preview", action="store_true", help="ورود دستی و آزمایش پست آماده، بدون Share")
    ap.add_argument("--alerts-file", type=Path, help="فایل هشدار آماده برای preview")
    ap.add_argument("--media-dir", type=Path, help="پوشهٔ رسانه برای preview")
    a = ap.parse_args(argv)
    if a.export_session or a.preview:
        return export_session(preview=a.preview, alerts_file=a.alerts_file, media_dir=a.media_dir)
    if a.check:
        return check()
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
