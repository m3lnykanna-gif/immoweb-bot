"""Telegram-бот: сповіщення про нові оголошення оренди на Immoweb, Zimmo та Immovlan.

Працює RUN_SECONDS секунд і завершується (для GitHub Actions).
RUN_SECONDS=0 — працює безкінечно (для сервера / Docker).
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import re

from dotenv import load_dotenv
import time

from telegram import Bot, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Update
from telegram.constants import ParseMode
from telegram.error import Forbidden, NetworkError, TelegramError

from db import DB
from filters import EPC_ORDER, REGIONS, Filters, parse_range
from immoweb import ImmowebClient, Listing
from immovlan import ImmovlanClient
from zimmo import ZimmoClient

load_dotenv()
logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("bot")

BOT_TOKEN = os.environ["BOT_TOKEN"]
POLL_INTERVAL = int(os.getenv("POLL_INTERVAL", "180"))
PAGES = int(os.getenv("PAGES", "2"))
ZIMMO_PAGES = int(os.getenv("ZIMMO_PAGES", "1"))  # 0 — вимкнути Zimmo
IMMOVLAN_PAGES = int(os.getenv("IMMOVLAN_PAGES", "1"))  # 0 — вимкнути Immovlan
RUN_SECONDS = int(os.getenv("RUN_SECONDS", "0"))
LANG = os.getenv("LANG_CODE") or os.getenv("LANG", "en")
if LANG not in ("en", "fr", "nl"):
    LANG = "en"

db = DB(os.getenv("DB_PATH", "bot.db"))
client = ImmowebClient(lang=LANG, search_type=os.getenv("SEARCH_TYPE", "house-and-apartment"))
zimmo = ZimmoClient()
immovlan = ImmovlanClient()
SOURCES = ("immoweb", "zimmo", "immovlan")

TYPE_UA = {"APARTMENT": "Квартира", "HOUSE": "Будинок"}
REGION_UA = {"FLANDERS": "Фландрія", "WALLONIE": "Валлонія", "WALLONIA": "Валлонія",
             "BRUSSELS": "Брюссель", "BRUXELLES": "Брюссель"}
PROVINCE_UA = {
    "Antwerp": "Антверпен", "Limburg": "Лімбург", "East Flanders": "Східна Фландрія",
    "West Flanders": "Західна Фландрія", "Flemish Brabant": "Фламандський Брабант",
    "Walloon Brabant": "Валлонський Брабант", "Hainaut": "Ено", "Liège": "Льєж",
    "Luxembourg": "Люксембург", "Namur": "Намюр", "Brussels": "Брюссель",
}


def region_ua(r: str | None) -> str | None:
    if not r:
        return None
    return REGION_UA.get(str(r).upper(), r)


SOURCE_ICON = {"IMMOWEB": "🔵", "ZIMMO": "🟢", "IMMOVLAN": "🟠"}
ADV_UA = {"owner": "🙋 Власник", "agency": "🏢 Агенція", "unknown": "невідомо"}


def money(v: float | None) -> str:
    return f"{v:,.0f}".replace(",", " ") + " €" if v is not None else "—"


def format_listing(l: Listing) -> str:
    e = lambda s: html.escape(str(s)) if s is not None else "—"
    reg = region_ua(l.region)
    if reg:
        city = f"{l.city}, {l.postal_code}" if l.city and l.postal_code else (l.city or l.postal_code)
    else:
        city = f"{l.city} ({l.postal_code})" if l.city and l.postal_code else (l.city or l.postal_code)
    if reg:
        city = f"{city or '—'} ({reg})"
    area = None
    if l.district:
        area = f"округ {l.district}"
        if l.province and l.province != l.district:
            area += f", провінція {PROVINCE_UA.get(l.province, l.province)}"
    elif l.province:
        area = f"провінція {PROVINCE_UA.get(l.province, l.province)}"
    price = money(l.price) + " / міс"
    if l.costs:
        price += f" (+{money(l.costs)} витрати)"
    title = TYPE_UA.get(l.property_type or "", (l.subtype or "Нерухомість").title())
    lines = [
        f"{SOURCE_ICON.get(l.source.upper(), '🔵')} <b>{e(l.source.upper())}</b>",
        f"🏠 <b>Нове оголошення — {e(title)}</b>",
        "",
        f"📍 <b>Місто:</b> {e(city)}",
    ]
    if area:
        lines.append(f"🧭 <b>Регіон:</b> {e(area)}")
    lines += [
        f"💶 <b>Ціна:</b> {e(price)}",
        f"🛏 <b>Спалень:</b> {e(l.bedrooms)}",
        f"⚡️ <b>EPC:</b> {e(l.epc)}",
        f"🗺 <b>Адреса:</b> {e(l.address or 'не вказана')}",
        f"👤 <b>Від кого:</b> {ADV_UA[l.advertiser]}"
        + (f" ({e(l.agency)})" if l.agency else ""),
    ]
    if l.surface:
        lines.insert(5, f"📐 <b>Площа:</b> {l.surface} м²")
    lines += ["", f'🔗 <a href="{l.url}">Відкрити оголошення</a>']
    return "\n".join(lines)


async def send_listing(bot: Bot, chat_id: int, l: Listing):
    text = format_listing(l)
    if l.photo:
        try:
            await bot.send_photo(chat_id, l.photo, caption=text, parse_mode=ParseMode.HTML)
            return
        except Forbidden:
            raise
        except TelegramError:
            pass  # фото не завантажилось — надсилаємо текстом
    await bot.send_message(chat_id, text, parse_mode=ParseMode.HTML)


# ---------- перевірка нових оголошень ----------

def seen_key(l: Listing) -> str:
    return l.id if isinstance(l.id, str) else f"immoweb:{l.id}"


def fingerprints(l: Listing) -> list[str]:
    """Відбитки житла, однакові на різних сайтах.
    1) індекс + ціна + вулиця/номер + спальні (якщо вулиця відома);
    2) індекс + ціна + спальні + площа (працює й без адреси, напр. Immovlan)."""
    if not l.postal_code or not l.price:
        return []
    out = []
    parts = (l.address or "").split(",")
    street = parts[0].lower() if len(parts) > 1 else ""  # без коми — вулиці немає
    street = re.sub(r"\b(bus|boîte|bte|box)\b.*", "", street)
    street = re.sub(r"[^a-z0-9]", "", street)
    if street:
        out.append(f"{l.postal_code}|{int(l.price)}|{street}|{l.bedrooms}")
    if l.bedrooms is not None and l.surface:
        out.append(f"{l.postal_code}|{int(l.price)}|s{l.surface}|{l.bedrooms}")
    return out


async def fetch_source(name: str) -> list[Listing]:
    try:
        if name == "immoweb":
            return await client.fetch_newest(PAGES)
        if name == "zimmo" and ZIMMO_PAGES > 0:
            return await zimmo.fetch_newest(ZIMMO_PAGES)
        if name == "immovlan" and IMMOVLAN_PAGES > 0:
            return await immovlan.fetch_newest(IMMOVLAN_PAGES)
    except Exception as exc:
        log.warning("Не вдалося отримати оголошення з %s: %s", name, exc)
    return []


async def poll_source(bot: Bot, name: str):
    listings = await fetch_source(name)
    log.info("Отримано з %s: %d оголошень", name, len(listings))
    if not listings:
        return
    ids = [seen_key(l) for l in listings]
    first_run = db.seen_count(name) == 0
    new_ids = db.filter_unseen(ids)
    db.mark_seen(ids)
    new = [l for l in reversed(listings) if seen_key(l) in new_ids]  # від старших до новіших
    if first_run:
        for l in new:
            for fp in fingerprints(l):
                db.add_fingerprint(fp)
        log.info("Перший запуск %s: запам'ятав %d оголошень, без розсилки", name, len(ids))
        return
    if not new:
        return
    log.info("Нових оголошень з %s: %d", name, len(new))
    users = db.active_users()
    for l in new:
        if name == "zimmo":
            l = await zimmo.enrich(l)  # повні дані: власник/агенція, округ, витрати
        fps = fingerprints(l)
        added = [db.add_fingerprint(fp) for fp in fps]  # додаємо всі відбитки
        if fps and not all(added):
            log.info("Пропускаю дубль з іншого сайту: %s", l.url)
            continue
        for chat_id, f in users:
            if not f.match(l):
                continue
            try:
                await send_listing(bot, chat_id, l)
            except Forbidden:
                db.set_active(chat_id, False)  # користувач заблокував бота
            except TelegramError as exc:
                log.warning("Помилка надсилання %s: %s", chat_id, exc)
            await asyncio.sleep(0.05)


async def poll(bot: Bot):
    for name in SOURCES:
        await poll_source(bot, name)


# ---------- команди ----------

HELP = (
    "Я надсилаю нові оголошення оренди з Immoweb, Zimmo та Immovlan, що підходять під твої фільтри.\n\n"
    "/filters — налаштувати фільтри\n"
    "/last — показати 3 останні оголошення за фільтрами\n"
    "/pause — призупинити сповіщення\n"
    "/resume — увімкнути сповіщення"
)


def filters_menu(f: Filters) -> tuple[str, Kb]:
    text = "⚙️ <b>Твої фільтри</b>\n\n" + html.escape(f.describe()) + "\n\nОбери, що змінити:"
    kb = Kb([
        [Btn("🗺 Регіон", callback_data="menu:region"), Btn("🏙 Міста", callback_data="ask:cities")],
        [Btn("💶 Ціна", callback_data="ask:price")],
        [Btn("🛏 Спальні", callback_data="ask:beds"), Btn("⚡️ EPC", callback_data="menu:epc")],
        [Btn("🏠 Тип", callback_data="menu:type"), Btn("👤 Від кого", callback_data="menu:adv")],
        [Btn("♻️ Скинути все", callback_data="reset")],
    ])
    return text, kb


PROMPTS = {
    "price": "Надішли діапазон ціни за місяць, напр. <code>800-1500</code>, <code>-1200</code> (до 1200), "
             "<code>900-</code> (від 900). <code>0</code> — прибрати фільтр.",
    "cities": "Надішли міста або поштові індекси через кому, напр. <code>Brussels, Gent, 1050</code>. "
              "<code>-</code> — усі міста.\n(Назви — як на сайтах, зазвичай англійською/французькою/нідерландською.)",
    "beds": "Надішли кількість спалень: <code>2</code> (мінімум 2) або <code>1-3</code>. <code>0</code> — прибрати фільтр.",
}


async def on_message(bot: Bot, msg):
    chat_id = msg.chat.id
    text = (msg.text or "").strip()
    cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else None

    if cmd:
        db.set(f"awaiting:{chat_id}", None)
    if cmd == "/start":
        db.add_user(chat_id)
        db.set_active(chat_id, True)
        await msg.reply_text("👋 Привіт! " + HELP)
    elif cmd == "/pause":
        db.set_active(chat_id, False)
        await msg.reply_text("⏸ Сповіщення призупинено. /resume — увімкнути знову.")
    elif cmd == "/resume":
        db.set_active(chat_id, True)
        await msg.reply_text("▶️ Сповіщення увімкнено.")
    elif cmd == "/filters":
        db.add_user(chat_id)
        t, kb = filters_menu(db.get_filters(chat_id))
        await msg.reply_text(t, reply_markup=kb, parse_mode=ParseMode.HTML)
    elif cmd == "/last":
        f = db.get_filters(chat_id)
        per_site = [[l for l in await fetch_source(n) if f.match(l)][:3] for n in SOURCES]
        # чергуємо сайти: Immoweb, Zimmo, Immovlan, Immoweb...
        mixed = [x for row in zip(*[p + [None] * 3 for p in per_site]) for x in row if x]
        found = [await zimmo.enrich(l) if l.source == "ZIMMO" else l for l in mixed[:3]]
        if not found:
            await msg.reply_text("Серед найновіших оголошень нічого не знайшлось за твоїми фільтрами.")
        for l in found:
            await send_listing(bot, chat_id, l)
    elif cmd:
        await msg.reply_text(HELP)
    else:
        await on_text(msg, chat_id, text)


async def on_text(msg, chat_id: int, txt: str):
    field = db.get(f"awaiting:{chat_id}")
    if not field:
        await msg.reply_text(HELP)
        return
    f = db.get_filters(chat_id)
    try:
        if field == "price":
            f.price_min, f.price_max = parse_range(txt)
        elif field == "beds":
            if txt.isdigit():
                f.bedrooms_min, f.bedrooms_max = (int(txt) or None), None
            else:
                f.bedrooms_min, f.bedrooms_max = parse_range(txt)
        elif field == "cities":
            f.cities = [] if txt in ("-", "0") else [c.strip() for c in txt.split(",") if c.strip()]
    except ValueError:
        await msg.reply_text("Не зрозумів формат 🤔 Спробуй ще раз.")
        return
    db.set(f"awaiting:{chat_id}", None)
    db.save_filters(chat_id, f)
    t, kb = filters_menu(f)
    await msg.reply_text("✅ Збережено!\n\n" + t, reply_markup=kb, parse_mode=ParseMode.HTML)


async def on_button(q):
    await q.answer()
    chat_id = q.message.chat.id
    f = db.get_filters(chat_id)
    data = q.data or ""

    if data.startswith("ask:"):
        db.set(f"awaiting:{chat_id}", data[4:])
        await q.message.reply_text(PROMPTS[data[4:]], parse_mode=ParseMode.HTML)
        return
    if data == "menu:epc":
        rows = [[Btn(c, callback_data=f"epc:{c}") for c in EPC_ORDER[i:i + 5]] for i in (0, 5)]
        rows.append([Btn("Будь-який", callback_data="epc:-"), Btn("⬅️ Назад", callback_data="back")])
        await q.edit_message_text("⚡️ Найгірший прийнятний клас EPC:", reply_markup=Kb(rows))
        return
    if data == "menu:region" or data.startswith("region:"):
        if data == "region:-":
            f.regions = []
        elif data.startswith("region:"):
            r = data[7:]
            f.regions = [x for x in f.regions if x != r] if r in f.regions else f.regions + [r]
        if data != "menu:region":
            db.save_filters(chat_id, f)
        rows = [[Btn(("✅ " if r in f.regions else "▫️ ") + name, callback_data=f"region:{r}")]
                for r, name in REGIONS.items()]
        rows.append([Btn("Усі регіони", callback_data="region:-"), Btn("⬅️ Готово", callback_data="back")])
        await q.edit_message_text("🗺 Обери регіони (можна кілька):", reply_markup=Kb(rows))
        return
    if data == "menu:type":
        await q.edit_message_text("🏠 Тип житла:", reply_markup=Kb([
            [Btn("Усі", callback_data="type:-"), Btn("Квартира", callback_data="type:APARTMENT"),
             Btn("Будинок", callback_data="type:HOUSE")],
            [Btn("⬅️ Назад", callback_data="back")],
        ]))
        return
    if data == "menu:adv":
        await q.edit_message_text("👤 Від кого оголошення:", reply_markup=Kb([
            [Btn("Усі", callback_data="adv:-")],
            [Btn("🙋 Тільки власник", callback_data="adv:owner")],
            [Btn("🏢 Тільки агенції", callback_data="adv:agency")],
            [Btn("⬅️ Назад", callback_data="back")],
        ]))
        return

    if data.startswith("epc:"):
        f.epc_max = None if data[4:] == "-" else data[4:]
    elif data.startswith("type:"):
        f.property_type = None if data[5:] == "-" else data[5:]
    elif data.startswith("adv:"):
        f.advertiser = None if data[4:] == "-" else data[4:]
    elif data == "reset":
        f = Filters()
    db.save_filters(chat_id, f)
    t, kb = filters_menu(f)
    await q.edit_message_text(t, reply_markup=kb, parse_mode=ParseMode.HTML)


async def handle(bot: Bot, update: Update):
    try:
        if update.callback_query:
            await on_button(update.callback_query)
        elif update.message and update.message.text:
            await on_message(bot, update.message)
    except Forbidden:
        if update.effective_chat:
            db.set_active(update.effective_chat.id, False)
    except TelegramError as exc:
        log.warning("Помилка обробки оновлення: %s", exc)


# ---------- головний цикл ----------

async def run():
    started = time.monotonic()
    deadline = started + RUN_SECONDS if RUN_SECONDS > 0 else None
    last_poll = 0.0
    async with Bot(BOT_TOKEN) as bot:
        await bot.delete_webhook()
        log.info("Бот запущено (%s)", f"на {RUN_SECONDS} с" if deadline else "безкінечно")
        while True:
            now = time.monotonic()
            if deadline and now >= deadline:
                break
            if now - last_poll >= POLL_INTERVAL:
                last_poll = now
                await poll(bot)
            # чекаємо повідомлення від користувачів (long polling)
            wait = 25 if not deadline else max(1, min(25, int(deadline - time.monotonic())))
            offset = int(db.get("offset", "0"))
            try:
                updates = await bot.get_updates(
                    offset=offset or None, timeout=wait,
                    allowed_updates=["message", "callback_query"],
                    read_timeout=wait + 10,
                )
            except NetworkError as exc:
                log.warning("Telegram недоступний: %s", exc)
                await asyncio.sleep(5)
                continue
            for upd in updates:
                db.set("offset", str(upd.update_id + 1))
                await handle(bot, upd)
    await client.close()
    await zimmo.close()
    await immovlan.close()
    log.info("Завершено")


def main():
    asyncio.run(run())


if __name__ == "__main__":
    main()
