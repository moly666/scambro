import os, re, json, time, math, hmac, zlib, struct, sqlite3, hashlib, secrets, asyncio, logging
from urllib.parse import urlparse, unquote, parse_qsl
from aiohttp import web, ClientSession, ClientTimeout

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
BOT_USERNAME = os.getenv("BOT_USERNAME", "OferGifts_robot").strip().lstrip("@")
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
PORT = int(os.getenv("PORT", "8080"))
DB_PATH = os.getenv("DB_PATH", "offers.db")
DEV_MODE = os.getenv("DEV_MODE", "0") == "1"
TRANSFER_USERNAME = os.getenv("TRANSFER_USERNAME", "TgOffergift").strip().lstrip("@")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HTML_PATH = os.path.join(BASE_DIR, "web", "index.html")
API_BASE = f"https://api.telegram.org/bot{BOT_TOKEN}"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

START_TEXT = (
    "🛡 GiftOffers — сервис оформления офферов\n\n"
    "Добро пожаловать в интерфейс создания и оформления предложений на подарки Telegram!\n\n"
    "• Создавайте персональные офферы с уникальным хешем ✅\n"
    "• Настраивайте валюту (⭐ Stars / 💎 TON), язык и внешний вид кнопок\n"
    "• Отправляйте готовый оффер собеседнику через строку ввода 📤\n\n"
    "🚀 Нажмите кнопку ниже, чтобы запустить приложение GiftOffers."
)

# --- БД ---------------------------------------------------------------------

def db():
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    return c

def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS offers (
            hash TEXT PRIMARY KEY, creator_id INTEGER NOT NULL,
            creator_username TEXT, creator_first_name TEXT,
            amount REAL NOT NULL, currency TEXT NOT NULL, lang TEXT NOT NULL,
            nft_url TEXT NOT NULL, gift_name TEXT NOT NULL,
            duration_min INTEGER NOT NULL, created_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'active',
            accepted_by INTEGER, accepted_username TEXT, accepted_at INTEGER)""")

def now(): return int(time.time())

def get_offer(h):
    with db() as c:
        r = c.execute("SELECT * FROM offers WHERE hash = ?", (h,)).fetchone()
    return dict(r) if r else None

def save_offer(h, cid, cun, cfn, amount, cur, lang, nft, gift, dur, ca, ea):
    with db() as c:
        c.execute("""INSERT INTO offers (hash, creator_id, creator_username, creator_first_name,
            amount, currency, lang, nft_url, gift_name, duration_min, created_at, expires_at, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')""",
            (h, cid, cun or "", cfn or "", amount, cur, lang, nft, gift, dur, ca, ea))

def update_offer_accept(h, uid, un, fn):
    with db() as c:
        c.execute("UPDATE offers SET status='accepted', accepted_by=?, accepted_username=?, accepted_at=? WHERE hash=?",
                  (uid, un or fn or "", now(), h))

def update_offer_decline(h):
    with db() as c:
        c.execute("UPDATE offers SET status='declined' WHERE hash=? AND status='active'", (h,))

def mark_expired(h):
    with db() as c:
        c.execute("UPDATE offers SET status='expired' WHERE hash=? AND status='active'", (h,))

# --- NFT --------------------------------------------------------------------

def parse_nft_url(url_in):
    u = (url_in or "").strip()
    if not u: raise ValueError("empty link")
    if not re.match(r"^https?://", u, re.I): u = "https://" + u.lstrip("/")
    u = re.sub(r"^http://", "https://", u, flags=re.I)
    p = urlparse(u)
    if p.netloc.lower() not in ("t.me", "telegram.me", "www.t.me"):
        raise ValueError("domain must be t.me")
    path = p.path.strip("/")
    if not path.lower().startswith("nft/"): raise ValueError("path must be /nft/<slug>")
    slug = unquote(path[4:].strip("/"))
    if not slug or not re.match(r"^[A-Za-z0-9_\-]+$", slug): raise ValueError("bad slug")
    base, num = slug.rsplit("-", 1) if "-" in slug else (slug, "")
    base = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", base).replace("_", " ").strip()
    base = re.sub(r"\s+", " ", base)
    return u, slug, (f"{base} #{num}" if num else base)

# --- Форматирование / локализация -------------------------------------------

def fmt_amount(a):
    try: a = float(a)
    except Exception: a = 0.0
    if abs(a - round(a)) < 1e-9:
        return f"{int(round(a)):,}".replace(",", " ")
    s = f"{a:.9f}".rstrip("0").rstrip(".")
    if "." in s:
        i, f = s.split(".", 1)
        return f"{int(i):,}".replace(",", " ") + "." + f
    return f"{int(s):,}".replace(",", " ")

def ru_stars(n):
    n = abs(int(round(float(n))))
    if n % 10 == 1 and n % 100 != 11: return "звезда"
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14): return "звезды"
    return "звёзд"

def fmt_rem(sec, lang):
    sec = max(0, int(sec)); h, m = sec // 3600, (sec % 3600) // 60
    return {"en": f"{h}h {m}m", "uk": f"{h}год {m}хв", "zh": f"{h}小时{m}分钟"}.get(lang, f"{h}ч {m}м")

def offer_message(o):
    lang, cur = o["lang"], o["currency"]
    cr = o["creator_username"] or o["creator_first_name"] or f"user{o['creator_id']}"
    amt, gift = fmt_amount(o["amount"]), o["gift_name"]
    rem = fmt_rem(o["expires_at"] - now(), lang)
    if lang == "ru":
        head = (f"@{cr} предлагает {amt} {ru_stars(o['amount'])} за подарок {gift}." if cur == "Stars"
                else f"@{cr} предлагает {amt} TON за подарок {gift}.")
        return f"{head}\n\nПредложение актуально ещё {rem}."
    if lang == "en":
        return f"@{cr} offers {amt} {cur} for the gift {gift}.\n\nOffer valid for {rem}."
    if lang == "uk":
        head = (f"@{cr} пропонує {amt} зірок за подарунок {gift}." if cur == "Stars"
                else f"@{cr} пропонує {amt} TON за подарунок {gift}.")
        return f"{head}\n\nПропозиція актуальна ще {rem}."
    return f"@{cr} 出价 {amt} {cur} 购买礼物 {gift}。\n\n报价有效期还剩 {rem}。"

BTN = {
    "ru": ("Отклонить", "Принять", "Передать"),
    "en": ("Decline", "Accept", "Transfer"),
    "uk": ("Відхилити", "Прийняти", "Передати"),
    "zh": ("拒绝", "接受", "转移"),
}

def offer_keyboard(h, lang):
    d, a, _ = BTN.get(lang, BTN["ru"])
    return [[{"text": d, "callback_data": f"decline:{h}", "style": "danger"},
             {"text": a, "callback_data": f"accept:{h}", "style": "success"}]]

def accepted_text(o):
    lang, cur = o["lang"], o["currency"]
    amt, gift = fmt_amount(o["amount"]), o["gift_name"]
    if lang == "ru":
        line = (f"☆ {amt} {ru_stars(o['amount'])} успешно зафиксированы в блокчейне." if cur == "Stars"
                else f"☆ {amt} TON успешно зафиксированы в блокчейне.")
        tail = f"ⓘ После завершения сделки {('звёзды' if cur == 'Stars' else 'TON')} автоматически поступят на ваш аккаунт."
        return f"{line}\n\n➡ Ожидается передача подарка «{gift}».\n\n{tail}"
    if lang == "en":
        return (f"☆ {amt} {cur} have been successfully locked on the blockchain.\n\n"
                f"➡ Waiting for the gift «{gift}» to be transferred.\n\n"
                f"ⓘ Once the deal is completed, {cur} will be automatically credited to your account.")
    if lang == "uk":
        return (f"☆ {amt} {cur} успішно зафіксовано в блокчейні.\n\n"
                f"➡ Очікується передача подарунка «{gift}».\n\n"
                f"ⓘ Після завершення угоди {cur} автоматично надійдуть на ваш акаунт.")
    return (f"☆ {amt} {cur} 已成功记录在区块链上。\n\n"
            f"➡ 等待转移礼物 «{gift}»。\n\n"
            f"ⓘ 交易完成后，{cur} 将自动存入您的账户。")

def accepted_keyboard(o):
    _, _, t = BTN.get(o["lang"], BTN["ru"])
    un = o.get("creator_username") or ""
    to = f"@{un}" if un else f"@{TRANSFER_USERNAME}"
    return [[{"text": t, "url": f"tg://send_gift?to={TgOffergift}"}]]

def declined_text(lang):
    return {"ru": "❌ Предложение отклонено.", "en": "❌ Offer declined.",
            "uk": "❌ Пропозицію відхилено.", "zh": "❌ 报价已被拒绝。"}.get(lang, "❌ Предложение отклонено.")

def expired_text(lang):
    return {"ru": "⌛ Срок предложения истёк.", "en": "⌛ Offer expired.",
            "uk": "⌛ Термін пропозиції минув.", "zh": "⌛ 报价已过期。"}.get(lang, "⌛ Срок предложения истёк.")

# --- PNG-миниатюры ----------------------------------------------------------

def _png(size, fn):
    w = h = size; rows = []
    for y in range(h):
        row = bytearray([0])
        for x in range(w): row.extend(fn(x, y, w, h))
        rows.append(bytes(row))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
    png += chunk(b"IEND", b"")
    return png

def _inpoly(x, y, pts):
    inside = False; j = len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]; xj, yj = pts[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi):
            inside = not inside
        j = i
    return inside

def _star_png(size=128):
    bg, fg = (21, 27, 36, 255), (255, 212, 59, 255)
    cx = cy = size / 2; R = size * 0.40; r = R * 0.42; pts = []
    for i in range(10):
        ang = -math.pi / 2 + i * math.pi / 5; rad = R if i % 2 == 0 else r
        pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    return _png(size, lambda x, y, w, h: fg if _inpoly(x + .5, y + .5, pts) else bg)

def _diamond_png(size=128):
    bg, fg = (21, 27, 36, 255), (88, 180, 255, 255)
    cx = cy = size / 2; R = size * 0.40
    pts = [(cx, cy - R), (cx + R * 0.72, cy), (cx, cy + R), (cx - R * 0.72, cy)]
    return _png(size, lambda x, y, w, h: fg if _inpoly(x + .5, y + .5, pts) else bg)

STAR_PNG = _star_png()
DIAMOND_PNG = _diamond_png()

# --- Telegram API -----------------------------------------------------------

async def tg(method, payload, s):
    async with s.post(f"{API_BASE}/{method}", json=payload) as r:
        d = await r.json()
        if not d.get("ok"): raise RuntimeError(f"{method}: {d}")
        return d.get("result")

def strip_style(o):
    if isinstance(o, dict): return {k: strip_style(v) for k, v in o.items() if k != "style"}
    if isinstance(o, list): return [strip_style(x) for x in o]
    return o

async def tg_style(method, payload, s):
    try: return await tg(method, payload, s)
    except RuntimeError as e:
        if "style" in str(e).lower(): return await tg(method, strip_style(payload), s)
        raise

async def answer_cb(cid, text, s):
    try: await tg("answerCallbackQuery", {"callback_query_id": cid, "text": text}, s)
    except Exception: pass

async def edit_msg(cq, o, text, kb, s):
    p = {"text": text,
         "link_preview_options": {"url": o["nft_url"], "show_above_text": True, "prefer_large_media": True},
         "reply_markup": {"inline_keyboard": kb or []}}
    if cq.get("inline_message_id"):
        p["inline_message_id"] = cq["inline_message_id"]
    else:
        m = cq.get("message") or {}
        p["chat_id"] = m.get("chat", {}).get("id"); p["message_id"] = m.get("message_id")
    await tg_style("editMessageText", p, s)

# --- Хендлеры ---------------------------------------------------------------

async def handle_message(msg, s):
    text = (msg.get("text") or "").strip()
    cid = msg.get("chat", {}).get("id")
    if not cid: return
    if text.startswith("/start"):
        kb = {"inline_keyboard": [[{"text": "🚀 Запустить GiftOffers", "web_app": {"url": WEBAPP_URL + "/app"}}]]}
        try: await tg("sendMessage", {"chat_id": cid, "text": START_TEXT, "reply_markup": kb}, s)
        except Exception as e: logging.exception("sendMessage failed: %s", e)

def build_inline(o):
    h = o["hash"]; amt = fmt_amount(o["amount"])
    pre, cl = ("⭐ ", "Stars") if o["currency"] == "Stars" else ("💎 ", "TON")
    desc = "Предложение GiftOffers" if o["lang"] == "ru" else "GiftOffers offer"
    r = {"type": "article", "id": h, "title": f"{pre}{amt} {cl} · {h}", "description": desc,
         "input_message_content": {"message_text": offer_message(o),
             "link_preview_options": {"url": o["nft_url"], "show_above_text": True, "prefer_large_media": True}},
         "reply_markup": {"inline_keyboard": offer_keyboard(h, o["lang"])}}
    if WEBAPP_URL.startswith("https://"):
        th = "star.png" if o["currency"] == "Stars" else "diamond.png"
        r.update(thumbnail_url=f"{WEBAPP_URL}/static/{th}", thumbnail_width=128, thumbnail_height=128)
    return r

async def handle_inline(q, s):
    query = (q.get("query") or "").strip().upper()
    results = []
    if query.startswith("GO-"):
        o = get_offer(query)
        if o and o["status"] == "active" and o["expires_at"] <= now():
            mark_expired(query); o = get_offer(query)
        if o and o["status"] == "active": results = [build_inline(o)]
    await tg_style("answerInlineQuery",
        {"inline_query_id": q["id"], "results": results, "cache_time": 0, "is_personal": True}, s)

async def handle_callback(cq, s):
    data = cq.get("data") or ""; user = cq.get("from") or {}
    if ":" not in data: await answer_cb(cq["id"], "Ошибка", s); return
    action, h = data.split(":", 1)
    o = get_offer(h)
    if not o: await answer_cb(cq["id"], "Оффер не найден", s); return
    lang = o["lang"]
    if o["status"] == "active" and o["expires_at"] <= now():
        mark_expired(h); o = get_offer(h)
    if o["status"] == "accepted":
        await answer_cb(cq["id"], "Уже принято" if lang == "ru" else "Already accepted", s)
        try: await edit_msg(cq, o, accepted_text(o), accepted_keyboard(o), s)
        except Exception: pass
        return
    if o["status"] == "declined":
        await answer_cb(cq["id"], "Уже отклонено" if lang == "ru" else "Already declined", s); return
    if o["status"] == "expired":
        await answer_cb(cq["id"], "Срок истёк" if lang == "ru" else "Expired", s)
        try: await edit_msg(cq, o, expired_text(lang), None, s)
        except Exception: pass
        return
    if action == "accept":
        update_offer_accept(h, user.get("id", 0), user.get("username", ""), user.get("first_name", ""))
        o = get_offer(h)
        try: await edit_msg(cq, o, accepted_text(o), accepted_keyboard(o), s)
        except Exception as e: logging.exception("edit accepted failed: %s", e)
        await answer_cb(cq["id"], "Принято" if lang == "ru" else "Accepted", s)
    elif action == "decline":
        update_offer_decline(h); o = get_offer(h)
        try: await edit_msg(cq, o, declined_text(lang), None, s)
        except Exception as e: logging.exception("edit declined failed: %s", e)
        await answer_cb(cq["id"], "Отклонено" if lang == "ru" else "Declined", s)
    else:
        await answer_cb(cq["id"], "Неизвестное действие", s)

async def polling_loop(s):
    offset = 0
    while True:
        try:
            updates = await tg("getUpdates",
                {"offset": offset, "timeout": 25,
                 "allowed_updates": ["message", "inline_query", "callback_query"]}, s)
            for upd in updates:
                offset = max(offset, upd["update_id"] + 1)
                try:
                    if "message" in upd: await handle_message(upd["message"], s)
                    elif "inline_query" in upd: await handle_inline(upd["inline_query"], s)
                    elif "callback_query" in upd: await handle_callback(upd["callback_query"], s)
                except Exception as e: logging.exception("update error: %s", e)
        except Exception as e:
            logging.exception("polling error: %s", e)
            await asyncio.sleep(3)

# --- Веб / API --------------------------------------------------------------

def validate_init_data(init):
    if not init: return None
    try: pairs = dict(parse_qsl(init, keep_blank_values=True))
    except Exception: return None
    h = pairs.pop("hash", None)
    if not h: return None
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    sk = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    calc = hmac.new(sk, dcs.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, h.lower()): return None
    try:
        u = json.loads(pairs.get("user", "{}"))
        return u if u and "id" in u else None
    except Exception: return None

async def index_h(req):
    with open(HTML_PATH, "r", encoding="utf-8") as f: html = f.read()
    html = html.replace("{{BOT_USERNAME}}", BOT_USERNAME or "bot").replace("{{WEBAPP_URL}}", WEBAPP_URL)
    return web.Response(text=html, content_type="text/html")

async def config_h(req):
    return web.json_response({"bot_username": BOT_USERNAME, "webapp_url": WEBAPP_URL})

async def star_h(req): return web.Response(body=STAR_PNG, content_type="image/png")
async def diamond_h(req): return web.Response(body=DIAMOND_PNG, content_type="image/png")

async def create_offer_h(req):
    try: body = await req.json()
    except Exception: return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    init = body.get("initData") or req.headers.get("X-Telegram-Init-Data", "")
    if DEV_MODE and (not init or init == "dev"):
        user = {"id": 1, "username": TRANSFER_USERNAME, "first_name": "Dev"}
    else:
        user = validate_init_data(init)
        if not user: return web.json_response({"ok": False, "error": "invalid initData"}, status=401)
    try:
        amount_raw = body.get("amount"); cur = str(body.get("currency", "Stars"))
        lang = str(body.get("lang", "ru")).lower(); nft_in = str(body.get("nft_url", "")).strip()
        dur = int(body.get("duration_min", 1440))
    except Exception: return web.json_response({"ok": False, "error": "bad fields"}, status=400)
    if cur not in ("Stars", "TON"): return web.json_response({"ok": False, "error": "bad currency"}, status=400)
    if lang not in ("ru", "en", "uk", "zh"): return web.json_response({"ok": False, "error": "bad lang"}, status=400)
    if dur not in (30, 60, 180, 360, 720, 1440): return web.json_response({"ok": False, "error": "bad duration"}, status=400)
    try: amount = float(str(amount_raw).replace(" ", "").replace(",", "."))
    except Exception: return web.json_response({"ok": False, "error": "bad amount"}, status=400)
    if amount <= 0: return web.json_response({"ok": False, "error": "amount must be > 0"}, status=400)
    if cur == "Stars" and abs(amount - round(amount)) > 1e-9:
        return web.json_response({"ok": False, "error": "Stars must be integer"}, status=400)
    if cur == "Stars" and amount < 1:
        return web.json_response({"ok": False, "error": "min 1 star"}, status=400)
    try: nft, slug, gift = parse_nft_url(nft_in)
    except Exception as e: return web.json_response({"ok": False, "error": f"bad NFT link: {e}"}, status=400)
    h = None
    for _ in range(10):
        cand = "GO-" + secrets.token_hex(6).upper()
        if not get_offer(cand): h = cand; break
    if not h: return web.json_response({"ok": False, "error": "hash generation failed"}, status=500)
    ca = now(); ea = ca + dur * 60
    save_offer(h, user.get("id", 0), user.get("username", ""), user.get("first_name", ""),
               amount, cur, lang, nft, gift, dur, ca, ea)
    bu = BOT_USERNAME
    if not bu: return web.json_response({"ok": False, "error": "bot username is not resolved"}, status=500)
    return web.json_response({"ok": True, "hash": h, "hash_only": h, "bot_username": bu,
        "inline_text": f"@{bu} {h}", "expires_at": ea, "gift_name": gift})

# --- main -------------------------------------------------------------------

async def main():
    global BOT_USERNAME
    if not BOT_TOKEN: raise SystemExit("BOT_TOKEN env required")
    if not WEBAPP_URL.startswith("https://"):
        raise SystemExit("WEBAPP_URL must be an https:// URL without /app, e.g. https://gifts.example.com")
    if not os.path.exists(HTML_PATH): raise SystemExit(f"HTML not found: {HTML_PATH}")
    init_db()
    async with ClientSession(timeout=ClientTimeout(total=40)
    ) as s:
        me = await tg("getMe", {}, s); au = me["username"]
        if BOT_USERNAME and BOT_USERNAME.lower() != au.lower():
            logging.warning("BOT_USERNAME=%r != getMe=%r; using getMe", BOT_USERNAME, au)
        BOT_USERNAME = au
        logging.info("Resolved bot username: @%s", BOT_USERNAME)
        try: await tg("setMyCommands",
                      {"commands": [{"command": "start", "description": "Запустить GiftOffers"}]}, s)
        except Exception: pass
        app = web.Application()
        app.router.add_get("/", index_h)
        app.router.add_get("/app", index_h)
        app.router.add_get("/api/config", config_h)
        app.router.add_get("/static/star.png", star_h)
        app.router.add_get("/static/diamond.png", diamond_h)
        app.router.add_post("/api/create_offer", create_offer_h)
        runner = web.AppRunner(app); await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", PORT).start()
        logging.info("Mini App server listening on :%s", PORT)
        await polling_loop(s)

if __name__ == "__main__":
    try: asyncio.run(main())
    except KeyboardInterrupt: pass
