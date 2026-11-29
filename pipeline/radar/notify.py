"""فرستادن هشدارها به تلگرام، بله، ntfy، X و اینستاگرام.

هر کانال فقط وقتی فعال است که Secretهایش تنظیم شده باشد؛ خطای یک کانال بقیه را نمی‌خواباند.

    python -m radar.notify                 # همه‌ی هشدارهای out/alerts.json
    python -m radar.notify --whoami        # شناسه‌ی چت‌هایی که اخیراً به ربات پیام داده‌اند (برای TELEGRAM_CHAT_IDS)
"""
import argparse
import json
import sys
import time

import requests

from . import config as cfg, subs
from .render import MEDIA, PRIVATE, PRIVATE_MEDIA


def _ids(name):
    return [x.strip() for x in cfg.env(name).replace("\n", ",").split(",") if x.strip()]


def _public(name):
    base = cfg.env("PUBLIC_BASE_URL").rstrip("/")
    return f"{base}/media/{name}" if base and name else ""


# ---------- تلگرام و بله (API هم‌شکل) ----------
BOTS = {"telegram": ("tg", "https://api.telegram.org", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_IDS"),
        "bale": ("bale", "https://tapi.bale.ai", "BALE_BOT_TOKEN", "BALE_CHAT_IDS")}
_FILE_IDS = {}      # (ربات، فایل) → file_id؛ هر ویدیو فقط یک بار آپلود می‌شود
_SUBS = None


def _subs():
    global _SUBS
    if _SUBS is None:
        try:
            _SUBS = subs.load()
        except Exception as e:
            print(f"[notify] subscribers unreadable: {type(e).__name__}", file=sys.stderr)
            _SUBS = {}
    return _SUBS


def _media(a, name):
    return (PRIVATE_MEDIA if a.get("private") else MEDIA) / name


def recipients(prefix, groups_env, a):
    """گروه‌های ثابت (Secret) + مشترکانی که همین شهر یا محل را دنبال می‌کنند."""
    S = _subs()
    if a.get("kind") in ("report", "album"):
        mine = [k for k, v in S.items() if v.get("daily", True)]
    else:
        mine = subs.recipients(S, a["city"])
    out = [] if a.get("private") else _ids(groups_env)
    out += [k.split(":", 1)[1] for k in mine if k.startswith(prefix + ":")]
    return list(dict.fromkeys(out))


def _post(url, method, data, field=None, fname=None, key=None, a=None):
    if field and key in _FILE_IDS:
        return requests.post(f"{url}/{method}", data={**data, field: _FILE_IDS[key]}, timeout=60)
    if field:
        with open(_media(a, fname), "rb") as f:
            r = requests.post(f"{url}/{method}", data=data, files={field: f}, timeout=120)
        try:
            res = r.json().get("result") or {}
            obj = res.get(field) or res.get("video") or res.get("document") or (res.get("photo") or [{}])[-1]
            if obj.get("file_id"):
                _FILE_IDS[key] = obj["file_id"]
        except ValueError:
            pass
        return r
    return requests.post(f"{url}/{method}", data=data, timeout=60)


def send_album(name, url, chat, a):
    """همه‌ی کارت‌ها در یک پیام (آلبوم تلگرام، تا ۱۰ تا در هر پیام)؛ متن زیر اولی."""
    items = a.get("album_media") or []
    sent_all = True
    for start in range(0, len(items), 10):
        chunk = items[start:start + 10]
        media, files, handles = [], {}, []
        for j, it in enumerate(chunk):
            kind, fname = ("video", it["mp4"]) if it.get("mp4") else ("photo", it["png"])
            key = (name, "album", fname)
            ref = _FILE_IDS.get(key)
            if not ref:
                handles.append(open(_media(a, fname), "rb"))
                files[f"f{j}"] = handles[-1]
                ref = f"attach://f{j}"
            m = {"type": kind, "media": ref}
            if j == 0 and start == 0:
                m["caption"] = a["text"][:1024]
            media.append(m)
        try:
            r = requests.post(f"{url}/sendMediaGroup", data={"chat_id": chat, "media": json.dumps(media, ensure_ascii=False)},
                              files=files or None, timeout=300)
        finally:
            for f in handles:
                f.close()
        ok = r.ok and r.json().get("ok")
        if ok:          # file_id برای چت‌های بعدی، بدون آپلود دوباره
            for it, msg in zip(chunk, r.json()["result"]):
                obj = msg.get("video") or (msg.get("photo") or [{}])[-1]
                fname = it["mp4"] if it.get("mp4") else it["png"]
                if obj.get("file_id"):
                    _FILE_IDS[(name, "album", fname)] = obj["file_id"]
        sent_all = sent_all and ok
    return sent_all


def bot_send(name, a):
    prefix, api, tok_env, groups_env = BOTS[name]
    tok = cfg.env(tok_env)
    if not tok:
        return
    chats = recipients(prefix, groups_env, a)
    url = f"{api}/bot{tok}"
    cap = a["text"][:1024]
    ok = 0
    for chat in chats:
        sent = False
        if a.get("kind") == "album" and a.get("album_media"):
            sent = send_album(name, url, chat, a)
            if not sent:        # اگر آلبوم پشتیبانی نشد (مثلاً بله)، کارت‌ها تک‌تک
                for it in a["album_media"]:
                    one = {**a, "png": it["png"], "mp4": it.get("mp4"), "kind": "card"}
                    cap1 = next((ln for ln in a["text"].split("\n") if ln.startswith(f"• {it['city']}:")), it["city"])
                    for method, field, fname in (("sendVideo", "video", one.get("mp4")), ("sendPhoto", "photo", one["png"])):
                        if fname and _post(url, method, {"chat_id": chat, "caption": cap1}, field, fname,
                                           (name, method, fname), one).ok:
                            break
                sent = True
            ok += bool(sent)
            time.sleep(.06)
            continue
        for method, field, fname in (("sendAnimation", "animation", a.get("mp4")), ("sendVideo", "video", a.get("mp4")),
                                     ("sendPhoto", "photo", a.get("png"))):
            if not fname or sent:
                continue
            r = _post(url, method, {"chat_id": chat, "caption": cap}, field, fname, (name, method, fname), a)
            sent = r.ok and r.json().get("ok")
        if not sent:
            r = requests.post(f"{url}/sendMessage", data={"chat_id": chat, "text": a["text"],
                                                          "disable_web_page_preview": "true"}, timeout=60)
            sent = r.ok
            if not sent:     # شناسه‌ی چت در لاگ عمومی Actions چاپ نمی‌شود
                print(f"[notify] {name}: a send failed ({r.status_code})", file=sys.stderr)
        ok += bool(sent)
        time.sleep(.06)     # زیر سقف ۳۰ پیام در ثانیه‌ی تلگرام
    print(f"[notify] {name}: {ok}/{len(chats)} chats")


def telegram(a):
    bot_send("telegram", a)


def bale(a):
    bot_send("bale", a)


# ---------- ntfy ----------
def ntfy(a):
    topic = cfg.env("NTFY_TOPIC")
    if not topic:
        return
    server = cfg.env("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    lines = a["text"].split("\n")
    h = {"Title": lines[0].encode("utf-8"), "Priority": "5" if a.get("level", 0) >= 3 else "4",
         "Tags": "warning"}
    if _public(a.get("png")):
        h["Attach"] = _public(a.get("png"))
    r = requests.post(f"{server}/{topic}", data="\n".join(lines[1:]).encode("utf-8"), headers=h, timeout=30)
    print(f"[notify] ntfy: {r.status_code}")


# ---------- X (توییتر) ----------
def x_post(a):
    keys = [cfg.env(k) for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET")]
    if not all(keys):
        return
    from requests_oauthlib import OAuth1
    auth = OAuth1(*keys)
    body = {"text": a.get("short") or a["text"][:280]}
    pngs = [it["png"] for it in a.get("album_media", [])][:4] or ([a["png"]] if a.get("png") else [])   # X: حداکثر ۴ عکس
    ids = []
    for png in pngs:
        with open(MEDIA / png, "rb") as f:
            r = requests.post("https://api.x.com/2/media/upload", auth=auth, files={"media": f},
                              data={"media_category": "tweet_image"}, timeout=120)
        if r.ok:
            mid = (r.json().get("data") or {}).get("id") or r.json().get("media_id_string")
            if mid:
                ids.append(str(mid))
        else:
            print(f"[notify] X media upload → {r.status_code} {r.text[:200]}", file=sys.stderr)
    if ids:
        body["media"] = {"media_ids": ids}
    r = requests.post("https://api.x.com/2/tweets", auth=auth, json=body, timeout=60)
    print(f"[notify] X: {r.status_code} {'' if r.ok else r.text[:200]}")


# ---------- اینستاگرام (Graph API؛ حساب Professional) ----------
def _wait_public(url, tries=24):
    for _ in range(tries):
        try:
            if requests.head(url, timeout=15).status_code == 200:
                return True
        except requests.RequestException:
            pass
        time.sleep(10)
    return False


def _ig_wait(g, cid, tok, tries=40):
    """کانتینر ویدیو باید اول پردازش شود."""
    for _ in range(tries):
        st = requests.get(f"{g}/{cid}", params={"fields": "status_code", "access_token": tok}, timeout=30).json().get("status_code")
        if st in ("FINISHED", None, "ERROR", "EXPIRED"):
            return st in ("FINISHED", None)
        time.sleep(8)
    return False


def instagram_album(a, g, ig, tok):
    """پست کارتی (carousel): هر شهر قرمز یک اسلاید ویدیو، تا ۱۰ اسلاید."""
    urls = [(_public(n), "video" if n.endswith(".mp4") else "image") for n in ig_slides(a, limit=10)]
    if not urls or not _wait_public(urls[-1][0]):
        print("[notify] instagram album: media not public yet; skipped", file=sys.stderr)
        return
    cap = (a.get("ig_caption") or a["text"])[:2200]
    if len(urls) == 1:          # carousel دست‌کم ۲ اسلاید می‌خواهد
        u, t = urls[0]
        p = {"access_token": tok, "caption": cap, **({"media_type": "REELS", "video_url": u} if t == "video" else {"image_url": u})}
        r = requests.post(f"{g}/{ig}/media", data=p, timeout=60)
        cid = r.json().get("id") if r.ok else None
    else:
        kids = []
        for u, t in urls:
            p = {"access_token": tok, "is_carousel_item": "true",
                 **({"media_type": "VIDEO", "video_url": u} if t == "video" else {"image_url": u})}
            r = requests.post(f"{g}/{ig}/media", data=p, timeout=60)
            if r.ok:
                kids.append(r.json()["id"])
            else:
                print(f"[notify] instagram slide → {r.status_code} {r.text[:200]}", file=sys.stderr)
        kids = [k for k in kids if _ig_wait(g, k, tok)]
        if len(kids) < 2:
            print("[notify] instagram album: not enough slides", file=sys.stderr)
            return
        r = requests.post(f"{g}/{ig}/media", data={"access_token": tok, "media_type": "CAROUSEL",
                                                    "children": ",".join(kids), "caption": cap}, timeout=60)
        cid = r.json().get("id") if r.ok else None
    if not cid or not _ig_wait(g, cid, tok):
        print(f"[notify] instagram album container failed: {r.status_code} {r.text[:200]}", file=sys.stderr)
        return
    r = requests.post(f"{g}/{ig}/media_publish", data={"creation_id": cid, "access_token": tok}, timeout=60)
    print(f"[notify] instagram album ({len(urls)}): {r.status_code} {'' if r.ok else r.text[:300]}")


def ig_slides(a, limit=None):
    """اول گزارش کشور، سپس شهرها؛ سقف کل ناشر وب از IG_WEB_MAX_SLIDES."""
    limit = cfg.ig_web_max_slides() if limit is None else limit
    items = ([a["ig_lead"]] if a.get("ig_lead") else []) + (a.get("album_media") or [{"png": a.get("png"), "mp4": a.get("mp4")}])
    return [it.get("mp4") or it.get("png") for it in items if it.get("mp4") or it.get("png")][:limit]


def instagram_payloads(items):
    """خروجی مستقل اینستاگرام؛ کپشن و ادغام روی پیام تلگرام اثر نمی‌گذارد."""
    kinds = {k.strip() for k in cfg.env("IG_WEB_KINDS", "album,report").split(",") if k.strip()}
    if kinds - {"album", "report"}:
        raise ValueError("IG_WEB_KINDS فقط album و report را می‌پذیرد")
    selected = [dict(a) for a in items if a.get("kind") in kinds and not a.get("test") and not a.get("private")]
    rep = next((a for a in selected if a["kind"] == "report"), None)
    alb = next((a for a in selected if a["kind"] == "album"), None)
    if rep and alb:
        # هیچ خروجی ناقصی را به اسم پست موفق منتشر نمی‌کنیم.
        if not (rep.get("mp4") or rep.get("png")) or not alb.get("album_media"):
            raise ValueError("رسانهٔ گزارش یا آلبوم کامل ساخته نشده است")
        alb["ig_lead"] = {"png": rep.get("png"), "mp4": rep.get("mp4")}
        from .alerts import social_line
        head = [ln for ln in rep["text"].split("\n") if not ln.startswith("پیش‌بینی مدل") and ln != social_line()]
        alb["ig_caption"] = "\n".join(head) + "\n\n" + alb["text"]
        rep["ig_merged"] = True
    elif rep:
        rep["ig_solo"] = True
    return selected


def instagram_web(a):
    """وب‌سایت اینستاگرام؛ نتیجهٔ False باعث شکست job ارسال می‌شود."""
    if a.get("test") or a.get("private") or a.get("ig_merged"):
        return
    kinds = {k.strip() for k in cfg.env("IG_WEB_KINDS", "album,report").split(",")}
    if a.get("kind") not in kinds or a.get("kind") not in ("album", "report"):
        return
    if a.get("kind") == "report" and not a.get("ig_solo"):
        return
    if not cfg.env("IG_SESSION"):
        print("[notify] instagram web: IG_SESSION تنظیم نشده", file=sys.stderr)
        return False
    from . import ig_web
    paths = [str(_media(a, n)) for n in ig_slides(a)]
    if not paths:
        print("[notify] instagram web: رسانه ساخته نشده", file=sys.stderr)
        return False
    preview = cfg.env("IG_DRY_RUN", "0") == "1"
    ok = ig_web.post(paths, a.get("ig_caption") or a["text"], dry_run=preview)
    result = ("PREVIEW READY (not published)" if preview else "SHARED") if ok else "FAILED"
    print(f"[notify] instagram (web, {len(paths)} files): {result}")
    return ok


def instagram(a):
    publisher = cfg.env("IG_PUBLISHER", "auto")
    if publisher == "off":
        return
    if publisher not in ("auto", "web", "api"):
        raise ValueError("IG_PUBLISHER باید auto، web، api یا off باشد")
    ig, tok = cfg.env("IG_USER_ID"), cfg.env("IG_ACCESS_TOKEN")
    if publisher == "web" or (publisher == "auto" and cfg.env("IG_SESSION")):
        return instagram_web(a)
    if not (ig and tok):
        if publisher == "api":
            raise ValueError("تنظیمات Graph API کامل نیست")
        return
    if not cfg.env("PUBLIC_BASE_URL"):
        return
    # توکن «ورود با اینستاگرام» (بدون صفحه‌ی فیسبوک) با IG شروع می‌شود و آدرس API خودش را دارد
    host = cfg.env("IG_API_HOST") or ("graph.instagram.com" if tok.startswith("IG") else "graph.facebook.com")
    g = f"https://{host}/{cfg.env('IG_GRAPH_VERSION', 'v23.0')}"
    if a.get("ig_merged"):
        return
    if a.get("kind") == "album":
        return instagram_album(a, g, ig, tok)
    modes = [m.strip() for m in cfg.env("IG_MODE", "story").split(",") if m.strip()]
    vid, img = _public(a.get("mp4")), _public(a.get("png"))
    if not (vid or img) or not _wait_public(vid or img):
        print("[notify] instagram: media not public yet; skipped", file=sys.stderr)
        return
    for mode in modes:
        p = {"access_token": tok}
        if mode == "story":
            p.update({"media_type": "STORIES", **({"video_url": vid} if vid else {"image_url": img})})
        elif mode == "reel" and vid:
            p.update({"media_type": "REELS", "video_url": vid, "caption": a["text"][:2200]})
        else:
            p.update({"image_url": img, "caption": a["text"][:2200]})
        r = requests.post(f"{g}/{ig}/media", data=p, timeout=60)
        if not r.ok:
            print(f"[notify] instagram {mode} container → {r.status_code} {r.text[:300]}", file=sys.stderr)
            continue
        cid = r.json()["id"]
        _ig_wait(g, cid, tok)
        r = requests.post(f"{g}/{ig}/media_publish", data={"creation_id": cid, "access_token": tok}, timeout=60)
        print(f"[notify] instagram {mode}: {r.status_code} {'' if r.ok else r.text[:300]}")


CHANNELS = [telegram, bale, ntfy, x_post, instagram]


def whoami():  # noqa: C901
    tok = cfg.env("TELEGRAM_BOT_TOKEN")
    if not tok:
        print("TELEGRAM_BOT_TOKEN را در محیط بگذار.")
        return 1
    r = requests.get(f"https://api.telegram.org/bot{tok}/getUpdates", timeout=30).json()
    seen = {}
    for u in r.get("result", []):
        m = u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}
        ch = m.get("chat") or {}
        if ch:
            seen[ch["id"]] = ch.get("title") or ch.get("username") or ch.get("first_name")
    for k, v in seen.items():
        print(f"{k}\t{v}")
    if not seen:
        print("پیامی نیست: ربات را به گروه اضافه کن، در گروه یک پیام بفرست و دوباره اجرا کن.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--whoami", action="store_true")
    ap.add_argument("--only", default="", help="فقط این کانال‌ها، مثل telegram,x")
    ap.add_argument("--private", action="store_true", help="هشدارهای محل‌های اختصاصی (out/private)")
    ap.add_argument("--require-instagram", action="store_true", help="اگر پست مناسبی برای تست اینستاگرام نیست، خطا بده")
    args = ap.parse_args(argv)
    if args.whoami:
        return whoami()
    items = cfg.load_json((PRIVATE if args.private else cfg.ROOT / "out") / "alerts.json", [])
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    try:
        ig_items = instagram_payloads(items) if not args.private else []
        ig_error = None
    except ValueError as exc:
        ig_items, ig_error = [], str(exc)
    ig_by_source = {(a.get("kind"), a.get("time")): a for a in ig_items}
    failures = 0
    if args.require_instagram and (ig_error or not any(not a.get("ig_merged") for a in ig_items)):
        print(f"[notify] instagram: {ig_error or 'هیچ گزارش یا آلبوم مناسبی برای preview نیست'}", file=sys.stderr)
        return 1
    if args.private:        # محل‌های اختصاصی فقط به خود مشترک، از راه ربات
        only = (only or {"telegram", "bale"}) & {"telegram", "bale"}
    for a in items:
        for ch in CHANNELS:
            name = ch.__name__.replace("x_post", "x")
            if args.private and (name not in {"telegram", "bale"} or name not in only):
                continue
            if only and name not in only:
                continue
            report_channels = {k.strip() for k in cfg.env("REPORT_CHANNELS", "telegram,bale,ntfy,x,instagram").split(",")}
            if a.get("kind") in ("report", "album") and name not in report_channels:
                continue
            try:
                payload = a
                if name == "instagram":
                    if ig_error:
                        raise ValueError(ig_error)
                    if a.get("kind") in ("report", "album"):
                        payload = ig_by_source.get((a.get("kind"), a.get("time")))
                        if payload is None:
                            continue
                if ch(payload) is False:
                    failures += 1
            except Exception as e:      # بقیهٔ کانال‌ها ارسال می‌شوند، سپس exit غیرصفر برمی‌گردد
                failures += 1
                print(f"[notify] {name} failed: {e}", file=sys.stderr)
    print(f"[notify] {len(items)} {'private ' if args.private else ''}alerts processed; failures={failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
