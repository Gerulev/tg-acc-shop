import asyncio
import base64
import hashlib
import hmac
import html
import ipaddress
import json
import os
import random
import re
import sqlite3
import struct
import tempfile
import zipfile
from datetime import datetime, timezone
import secrets
import time
from urllib.parse import parse_qsl

import aiohttp
import asyncpg
from aiohttp import web
from aiogram import BaseMiddleware, Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    LabeledPrice,
    PreCheckoutQuery,
    WebAppInfo,
    FSInputFile,
)
import io
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.errors import (
    FloodWaitError, PhoneCodeInvalidError, PhoneCodeExpiredError,
    PhoneNumberInvalidError, SessionPasswordNeededError,
)
from telethon.tl.functions.account import UpdateProfileRequest
from telethon.tl.functions.photos import UploadProfilePhotoRequest

# Сообщение с фото (баннер приветствия) нельзя превратить в текст через edit_text —
# Telegram отвечает ошибкой "there is no text in the message to edit". Патчим edit_text
# глобально: если в сообщении есть фото — удаляем его и шлём новое текстовое вместо правки.
# Это чинит разом ВСЕ кнопки меню (владелец, модератор и т.д.), которые открываются
# с баннера-картинки под /start и "В меню".
_orig_edit_text = Message.edit_text


async def _smart_edit_text(self, text=None, **kwargs):
    if getattr(self, "photo", None):
        try:
            await self.delete()
        except Exception:
            pass
        return await self.answer(text, **kwargs)
    return await _orig_edit_text(self, text, **kwargs)


Message.edit_text = _smart_edit_text

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
CRYPTO_WALLET = os.getenv(
    "CRYPTO_WALLET",
    "UQBKmNK9ynwmMR_ORkA7Ii2TunYn8RpWsVDEZHOTOZ89ajux",
)
TG_API_ID = int(os.getenv("TG_API_ID", "0") or "0")
TG_API_HASH = os.getenv("TG_API_HASH", "").strip()
SUPPORT_USERNAME = "gerulev"
OWNER_ID = int(os.getenv("OWNER_ID", "622034883") or "622034883")
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()   # ссылка на мини-апп (GitHub Pages), https://...
WEBAPP_VER = os.getenv("WEBAPP_VER", "1").strip()  # меняй при обновлении, чтобы Telegram не держал старую версию
REVIEWS_CHANNEL_URL = "https://t.me/+7N5DvqV20UM3Nzll"

RUB_PER_STAR = float(os.getenv("RUB_PER_STAR", "1.4") or "1.4")
RUB_PER_USDT = float(os.getenv("RUB_PER_USDT", "95") or "95")
TONCENTER_API_KEY = os.getenv("TONCENTER_API_KEY", "").strip()   # желательно (бесплатно у @tonapibot)
MIN_USDT = float(os.getenv("MIN_USDT", "1") or "1")
USDT_JETTON_MASTER = os.getenv("USDT_JETTON_MASTER", "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs").strip()

CATALOG: dict[str, dict] = {}
ADMIN_IDS: set[int] = set()
WAITING_INPUT: dict[int, str] = {}
LAST_ISSUED_ACCOUNT: dict[int, dict] = {}
PURCHASE_HISTORY: dict[int, list[dict]] = {}
USER_RUB_BALANCE: dict[int, float] = {}
LAST_API_ACTION: dict[tuple[int, str], float] = {}
TOTAL_SOLD_COUNT: int = 0
RECENT_SALES: list[dict] = []          # бегущая строка: последние продажи
REVIEWS: list[dict] = []               # отзывы (новые в начале)
SUPPORT: dict[int, list[dict]] = {}    # чат поддержки: user_id -> сообщения
PENDING_USDT: dict[str, dict] = {}     # точная сумма USDT -> {uid, ts} (сумма с уникальным "хвостом" — так матчим платёж)
PROCESSED_TX: list[str] = []           # уже зачисленные транзакции (TON/USDT)
LAST_SPIN: dict[int, int] = {}         # рулетка: user_id -> номер дня (МСК) последней крутки
ADMIN_LOG: list[dict] = []           # журнал действий админов (видит владелец)
KNOWN_USERS: set[int] = set()          # все, кто открывал бота / мини-апп (для рассылки)
USER_NAMES: dict[int, str] = {}        # имена для таблицы лидеров
TX_LOG: dict[int, list[dict]] = {}     # история баланса: user_id -> операции
DEPOSITED: dict[int, float] = {}       # сколько человек пополнил (для лидеров)
REF_OF: dict[int, int] = {}            # друг -> кто пригласил
REF_PAID: list[int] = []               # друзья, за которых бонус уже выплачен
REF_EARNED: dict[int, float] = {}      # сколько заработал на рефералах
PROMOS: dict[str, dict] = {}           # промокоды
BCAST_PENDING: dict[int, str] = {}     # текст рассылки до подтверждения
REQ_CHANNEL: dict | None = None        # обязательная подписка: {"id", "title", "link"}
MAINTENANCE: bool = False              # технические работы — включено: бот и магазин доступны только владельцу
SUB_CACHE: dict[int, tuple[float, bool]] = {}   # кэш проверки подписки
PENDING_CHANNEL: dict[int, dict] = {}  # канал, который владелец сейчас настраивает
DEFAULT_CHANNEL_LINK = os.getenv("CHANNEL_LINK", "https://t.me/+WFd6USOIgnYyZjFl").strip()
_SUB_WARNED = 0.0
RESTOCK_PENDING: dict[str, dict] = {}   # новая «пачка» аккаунтов для поста «Товар пополнен»: {ключ: {iso, name, n}}
LIVE_POST: dict | None = None          # последний пост в канале, который бот сам обновляет при продаже: {chat_id, message_id, countries:[{iso,name}]}
STAGED_ACCOUNTS: dict[str, list] = {}   # черновик: аккаунты уже добавлены, но ещё не видны покупателям — до «Выложить»
BULK_BATCH: dict[str, dict] = {}        # {str(uid): {iso: {"name": str, "items": [acc,...]}}} — массовая загрузка без выбора позиции
FAKE_LEADERS: dict[str, list] = {"buyers": [], "donors": []}   # вручную добавленные записи в таблицу лидеров (витрина)
PENDING_PHONE_LOGIN: dict[int, dict] = {}   # {uid: {"client", "phone", "hash", "mode": "admin"|"sell"}} — вход по номеру телефона, в памяти, не сохраняется в БД
PENDING_SELL: dict[int, dict] = {}     # {uid: {"acc": {...}, "ci": {...}}} — юзер зашёл по коду, ждём от него цену продажи (в памяти)

# ───── P2P-биржа: любой пользователь может выставить свой акк на продажу ─────
MARKET_FEE_PCT = float(os.getenv("MARKET_FEE_PCT", "15") or "15")             # % комиссии площадки с продаж обычных пользователей
SESSION_CHECK_INTERVAL_SEC = int(os.getenv("SESSION_CHECK_INTERVAL_SEC", "3600") or "3600")  # как часто проверять живость сессий (сек)
SALES_BALANCE: dict[int, float] = {}        # баланс с продаж (заработок продавца), отдельно от баланса на покупки
SELLER_REVIEWS: dict[str, list] = {}        # str(seller_id) -> [{"id","order_id","from_id","from_name","rating","text","ts"}]
WITHDRAW_REQUESTS: dict[str, dict] = {}     # id -> {"uid","amount","requisites","ts","status": pending/paid/declined}

# ───── категории биржи: NFT-подарки / юзернеймы / каналы-группы / услуги ─────
# (аккаунты Telegram остаются в CATALOG — отдельная, уже рабочая система)
CATEGORY_LABELS: dict[str, str] = {
    "accounts_tg": "🎮 Аккаунты Telegram",
    "nft": "🎁 NFT-подарки",
    "username": "🏷 Юзернеймы",
    "group": "📢 Каналы и группы",
    "service": "🛠 Услуги",
}
MARKET_LISTINGS: dict[str, dict] = {}       # id -> {category, title, description, price_rub, seller_id, seller_name, ts, active}
LISTING_MIN_GAP_SEC = float(os.getenv("LISTING_MIN_GAP_SEC", "6") or "6")   # антиспам: мин. пауза между созданием лотов одним юзером
MAX_ACTIVE_LISTINGS_PER_SELLER = int(os.getenv("MAX_ACTIVE_LISTINGS_PER_SELLER", "15") or "15")   # антиспам: потолок активных лотов на продавца
ESCROW_ORDERS: dict[str, dict] = {}         # id -> {listing_id, category, title, price_rub, seller_id, buyer_id, buyer_name, ts, status, seller_cut, commission, reviewed}
FAVORITES: dict[int, list] = {}             # uid -> [listing_id, ...]
SELLER_REPORTS: list = []                   # [{id, reporter_id, seller_id, reason, ts, status}]
BLOCKED_SELLERS: dict[int, list] = {}        # uid -> [seller_id, ...], лоты заблокированных скрыты только у блокирующего
SELLER_FOLLOWS: dict[int, list] = {}         # uid -> [seller_id, ...] — на кого подписан, получает пуш о новых лотах
LAST_SEEN: dict[int, float] = {}             # uid -> unix-время последнего запроса к API (для автоответчика), в памяти, не персистится
AUTO_REPLY: dict[int, str] = {}              # uid -> текст автоответа «меня нет на связи»
AUTO_REPLY_SENT: dict[str, float] = {}       # thread_id -> когда последний раз сработал автоответ в этом чате (не спамить каждым сообщением)
AUTO_REPLY_AFTER_MIN = int(os.getenv("AUTO_REPLY_AFTER_MIN", "60") or "60")   # через сколько минут неактивности включать автоответ
AUTO_REPLY_COOLDOWN_MIN = int(os.getenv("AUTO_REPLY_COOLDOWN_MIN", "180") or "180")   # не чаще раза в N минут на один чат
VIEW_SEEN: dict[int, tuple[float, set]] = {} # uid -> (день_эпохи, {lid,...}) — чтобы не крутить счётчик просмотров без толку
WEB_USER_PROFILES: dict[int, dict] = {}     # uid -> {id, username, first_name, photo_url} — вход через Telegram Login Widget на веб-версии
VERIFIED_SELLER_MIN_DEALS = 5                # сколько завершённых сделок без споров нужно для бейджа «Проверенный продавец»

# ───── чаты покупатель↔продавец (всё в мини-аппе) ─────
CHAT_THREADS: dict[str, dict] = {}          # thread_id -> {"users":[a,b], "messages":[{"from","text","ts"}], "read":{uid:ts}, "order_id", "title"}


def chat_thread_id(uid1: int, uid2: int, order_id: str | None = None) -> str:
    a, b = sorted([int(uid1), int(uid2)])
    return f"o{order_id}" if order_id else f"u{a}_{b}"


def ensure_chat_thread(uid1: int, uid2: int, order_id: str | None = None, title: str = "") -> str:
    tid = chat_thread_id(uid1, uid2, order_id)
    if tid not in CHAT_THREADS:
        CHAT_THREADS[tid] = {"users": [int(uid1), int(uid2)], "messages": [], "read": {}, "order_id": order_id, "title": title}
    return tid


def resolve_auto_reply_text(other_uid: int, thread: dict) -> str | None:
    """У каждого чата может быть свой автоответ (привязан к лоту/заказу этого чата),
    если продавец его не задавал для конкретного лота — берём общий автоответ из профиля."""
    order_id = thread.get("order_id")
    if order_id:
        order = ESCROW_ORDERS.get(str(order_id))
        if order and order.get("seller_id") == other_uid:
            listing = MARKET_LISTINGS.get(order.get("listing_id"))
            if listing and listing.get("auto_reply"):
                return listing["auto_reply"]
    return AUTO_REPLY.get(other_uid) or None


def chat_unread_total(uid: int) -> int:
    uid = int(uid)
    total = 0
    for t in CHAT_THREADS.values():
        if uid not in t.get("users", []):
            continue
        read_ts = t.get("read", {}).get(str(uid), 0)
        total += sum(1 for m in t.get("messages", []) if m.get("ts", 0) > read_ts and m.get("from") != uid)
    return total

# ───── пополнение подарками (Stars Gifts) на личный акк владельца ─────
GIFT_DENOMS = sorted(set(int(x) for x in os.getenv("GIFT_DENOMS", "15,25,50,100").split(",") if x.strip().isdigit())) or [15, 25, 50, 100]
GIFT_ACCOUNT_SESSION: str = ""     # Telethon-сессия личного акка владельца, принимающего подарки (StringSession)
GIFT_ACCOUNT_PHONE: str = ""
GIFT_ACCOUNT_USERNAME: str = ""
PENDING_GIFT_DEPOSITS: dict[str, dict] = {}   # code -> {"uid","target_stars","combo","stars_got","rub","ts","status"}
_gift_client: "TelegramClient | None" = None
PLATFORM_REVENUE_RUB: float = 0.0   # сколько всего заработано комиссией площадки с P2P-продаж (для статистики)
CARD_REQUISITES: str = ""              # реквизиты СБП/карты для ручного пополнения (владелец вписывает сам)
CARD_DEPOSITS: dict[str, dict] = {}    # id -> {uid, amount_rub, ts, status: pending/confirmed/rejected}
PENDING_2FA: dict[int, tuple] = {}   # {uid: ("staged", ключ, индекс)} или {uid: ("bulk", iso, индекс)} — ждём пароль после файла сессии
MINIAPP_SHORT = os.getenv("MINIAPP_SHORT", "").strip()   # short name мини-аппа из BotFather (/newapp) — кнопка в канале откроет магазин сразу
POST_CHANNEL = os.getenv("POST_CHANNEL", "").strip()     # куда постить «Товар пополнен»: @канал или -100...; пусто — канал обязательной подписки
BOT_USERNAME = ""
REF_BONUS = float(os.getenv("REF_BONUS", "1") or "1")            # ₽ за одного друга
REF_TRIGGER = os.getenv("REF_TRIGGER", "purchase")               # purchase — за первую покупку друга, join — за переход по ссылке
ROULETTE_PRIZES = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]      # призы в ₽
ROULETTE_WEIGHTS = [28, 20, 15, 11, 8, 6, 5, 4, 2, 1]  # шансы: чем больше число, тем чаще выпадает
MSK_OFFSET = 3 * 3600
_rng = random.SystemRandom()

DB_POOL: asyncpg.Pool | None = None
_SAVE_LOCK = asyncio.Lock()

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, X-Init-Data, X-Web-Token",
}


# ───────────────────────── БД ─────────────────────────

async def init_db() -> None:
    global DB_POOL
    if not DATABASE_URL:
        print("ВНИМАНИЕ: DATABASE_URL не задан — данные не будут сохраняться в PostgreSQL.")
        return
    DB_POOL = await asyncpg.create_pool(dsn=DATABASE_URL, min_size=1, max_size=5)
    async with DB_POOL.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_state (
                id INTEGER PRIMARY KEY,
                payload JSONB NOT NULL
            )
            """
        )


async def load_data() -> None:
    global CATALOG, ADMIN_IDS, PURCHASE_HISTORY, USER_RUB_BALANCE, TOTAL_SOLD_COUNT
    global RECENT_SALES, REVIEWS, SUPPORT, PENDING_USDT, PROCESSED_TX, LAST_SPIN, ADMIN_LOG
    global KNOWN_USERS, USER_NAMES, TX_LOG, DEPOSITED, REF_OF, REF_PAID, REF_EARNED, PROMOS, REQ_CHANNEL, RESTOCK_PENDING, STAGED_ACCOUNTS, MAINTENANCE
    global CARD_REQUISITES, CARD_DEPOSITS, LIVE_POST, BULK_BATCH, FAKE_LEADERS
    global SALES_BALANCE, SELLER_REVIEWS, WITHDRAW_REQUESTS
    global GIFT_ACCOUNT_SESSION, GIFT_ACCOUNT_PHONE, GIFT_ACCOUNT_USERNAME, PENDING_GIFT_DEPOSITS
    global PLATFORM_REVENUE_RUB
    global MARKET_LISTINGS, ESCROW_ORDERS, CHAT_THREADS, FAVORITES, SELLER_REPORTS, BLOCKED_SELLERS, WEB_USER_PROFILES
    global SELLER_FOLLOWS, AUTO_REPLY
    if not DB_POOL:
        return
    try:
        async with DB_POOL.acquire() as conn:
            row = await conn.fetchrow("SELECT payload FROM bot_state WHERE id = 1")
            if not row or not row["payload"]:
                return
            raw = row["payload"]
            data = json.loads(raw) if isinstance(raw, str) else dict(raw)

            CATALOG = data.get("catalog", {})
            CATALOG = {k: v for k, v in CATALOG.items() if v.get("accounts")}   # чистим уже накопившиеся пустые позиции (0 шт.)
            ADMIN_IDS = set(int(x) for x in data.get("admin_ids", []))
            PURCHASE_HISTORY = {int(k): v for k, v in data.get("purchase_history", {}).items()}
            USER_RUB_BALANCE = {int(k): float(v) for k, v in data.get("user_balances", {}).items()}
            TOTAL_SOLD_COUNT = int(data.get("total_sold_count", 0))
            RECENT_SALES = list(data.get("recent_sales", []))
            REVIEWS = list(data.get("reviews", []))
            SUPPORT = {int(k): v for k, v in data.get("support", {}).items()}
            PENDING_USDT = dict(data.get("pending_usdt", {}))
            PROCESSED_TX = list(data.get("processed_tx", []))
            LAST_SPIN = {int(k): int(v) for k, v in data.get("last_spin", {}).items()}
            ADMIN_LOG = list(data.get("admin_log", []))
            USER_NAMES = {int(k): v for k, v in data.get("user_names", {}).items()}
            TX_LOG = {int(k): v for k, v in data.get("tx_log", {}).items()}
            DEPOSITED = {int(k): float(v) for k, v in data.get("deposited", {}).items()}
            REF_OF = {int(k): int(v) for k, v in data.get("ref_of", {}).items()}
            REF_PAID = [int(x) for x in data.get("ref_paid", [])]
            REF_EARNED = {int(k): float(v) for k, v in data.get("ref_earned", {}).items()}
            PROMOS = dict(data.get("promos", {}))
            REQ_CHANNEL = data.get("req_channel") or None
            RESTOCK_PENDING = dict(data.get("restock_pending") or {})
            STAGED_ACCOUNTS = dict(data.get("staged_accounts") or {})
            MAINTENANCE = bool(data.get("maintenance") or False)
            CARD_REQUISITES = str(data.get("card_requisites") or "")
            CARD_DEPOSITS = dict(data.get("card_deposits") or {})
            BULK_BATCH = dict(data.get("bulk_batch") or {})
            LIVE_POST = data.get("live_post") or None
            FAKE_LEADERS = {"buyers": list((data.get("fake_leaders") or {}).get("buyers") or []),
                             "donors": list((data.get("fake_leaders") or {}).get("donors") or [])}
            SALES_BALANCE = {int(k): float(v) for k, v in (data.get("sales_balance") or {}).items()}
            SELLER_REVIEWS = dict(data.get("seller_reviews") or {})
            WITHDRAW_REQUESTS = dict(data.get("withdraw_requests") or {})
            GIFT_ACCOUNT_SESSION = data.get("gift_account_session") or ""
            GIFT_ACCOUNT_PHONE = data.get("gift_account_phone") or ""
            GIFT_ACCOUNT_USERNAME = data.get("gift_account_username") or ""
            PENDING_GIFT_DEPOSITS = dict(data.get("pending_gift_deposits") or {})
            PLATFORM_REVENUE_RUB = float(data.get("platform_revenue_rub") or 0.0)
            MARKET_LISTINGS = dict(data.get("market_listings") or {})
            SELLER_FOLLOWS = {int(k): list(v) for k, v in (data.get("seller_follows") or {}).items()}
            AUTO_REPLY = {int(k): str(v) for k, v in (data.get("auto_reply") or {}).items()}
            ESCROW_ORDERS = dict(data.get("escrow_orders") or {})
            CHAT_THREADS = dict(data.get("chat_threads") or {})
            FAVORITES = {int(k): list(v) for k, v in (data.get("favorites") or {}).items()}
            SELLER_REPORTS = list(data.get("seller_reports") or [])
            BLOCKED_SELLERS = {int(k): list(v) for k, v in (data.get("blocked_sellers") or {}).items()}
            WEB_USER_PROFILES = {int(k): dict(v) for k, v in (data.get("web_user_profiles") or {}).items()}
            KNOWN_USERS = set(int(x) for x in data.get("known_users", [])) | set(PURCHASE_HISTORY) | set(USER_RUB_BALANCE) | set(SUPPORT)
            ensure_account_ids()
    except Exception as e:
        print(f"Ошибка при загрузке данных из PostgreSQL: {e}")


async def save_data() -> None:
    if not DB_POOL:
        return
    payload = {
        "catalog": CATALOG,
        "admin_ids": list(ADMIN_IDS),
        "purchase_history": PURCHASE_HISTORY,
        "user_balances": USER_RUB_BALANCE,
        "total_sold_count": TOTAL_SOLD_COUNT,
        "recent_sales": RECENT_SALES,
        "reviews": REVIEWS,
        "support": SUPPORT,
        "pending_usdt": PENDING_USDT,
        "processed_tx": PROCESSED_TX[-1000:],
        "last_spin": LAST_SPIN,
        "admin_log": ADMIN_LOG[-300:],
        "known_users": list(KNOWN_USERS),
        "user_names": USER_NAMES,
        "tx_log": TX_LOG,
        "deposited": DEPOSITED,
        "ref_of": REF_OF,
        "ref_paid": REF_PAID,
        "ref_earned": REF_EARNED,
        "promos": PROMOS,
        "req_channel": REQ_CHANNEL,
        "restock_pending": RESTOCK_PENDING,
        "staged_accounts": STAGED_ACCOUNTS,
        "maintenance": MAINTENANCE,
        "card_requisites": CARD_REQUISITES,
        "card_deposits": CARD_DEPOSITS,
        "bulk_batch": BULK_BATCH,
        "live_post": LIVE_POST,
        "fake_leaders": FAKE_LEADERS,
        "sales_balance": SALES_BALANCE,
        "seller_reviews": SELLER_REVIEWS,
        "withdraw_requests": WITHDRAW_REQUESTS,
        "gift_account_session": GIFT_ACCOUNT_SESSION,
        "gift_account_phone": GIFT_ACCOUNT_PHONE,
        "gift_account_username": GIFT_ACCOUNT_USERNAME,
        "pending_gift_deposits": PENDING_GIFT_DEPOSITS,
        "platform_revenue_rub": PLATFORM_REVENUE_RUB,
        "market_listings": MARKET_LISTINGS,
        "seller_follows": SELLER_FOLLOWS,
        "auto_reply": AUTO_REPLY,
        "escrow_orders": ESCROW_ORDERS,
        "chat_threads": CHAT_THREADS,
        "favorites": FAVORITES,
        "seller_reports": SELLER_REPORTS[-500:],
        "blocked_sellers": BLOCKED_SELLERS,
        "web_user_profiles": WEB_USER_PROFILES,
    }
    try:
        async with _SAVE_LOCK:
            async with DB_POOL.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO bot_state (id, payload)
                    VALUES (1, $1::jsonb)
                    ON CONFLICT (id) DO UPDATE SET payload = EXCLUDED.payload
                    """,
                    json.dumps(payload, ensure_ascii=False),
                )
    except Exception as e:
        print(f"Ошибка при сохранении данных в PostgreSQL: {e}")


# ───────────────────────── Утилиты ─────────────────────────

def is_owner(user_id: int) -> bool:
    return user_id == OWNER_ID


def is_admin(user_id: int) -> bool:
    return user_id == OWNER_ID or user_id in ADMIN_IDS


def check_rate_limit(user_id: int, action: str, min_gap_sec: float = 1.5) -> bool:
    now = time.monotonic()
    key = (user_id, action)
    if now - LAST_API_ACTION.get(key, 0.0) < min_gap_sec:
        return False
    LAST_API_ACTION[key] = now
    return True


def get_rub_balance(user_id: int) -> float:
    return round(float(USER_RUB_BALANCE.get(user_id, 0.0)), 2)


async def add_rub_balance(user_id: int, amount_rub: float) -> float:
    nxt = round(max(0.0, get_rub_balance(user_id) + float(amount_rub)), 2)
    USER_RUB_BALANCE[user_id] = nxt
    await save_data()
    return nxt


def get_sales_balance(user_id: int) -> float:
    return round(float(SALES_BALANCE.get(user_id, 0.0)), 2)


def seller_rating(seller_id: int) -> dict:
    """Средний рейтинг и кол-во отзывов продавца (по SELLER_REVIEWS)."""
    revs = SELLER_REVIEWS.get(str(seller_id), [])
    n = len(revs)
    avg = round(sum(r["rating"] for r in revs) / n, 1) if n else 0.0
    return {"avg": avg, "count": n}


def seller_deals_count(seller_id: int) -> int:
    """Сколько сделок продавец уже завершил (биржа + проданные аккаунты) — основа бейджа «Проверенный»."""
    seller_id = int(seller_id)
    n = sum(1 for o in ESCROW_ORDERS.values() if o.get("seller_id") == seller_id and o.get("status") == "done")
    for lst in PURCHASE_HISTORY.values():
        for r in lst:
            if isinstance(r, dict) and r.get("seller_id") == seller_id:
                finished = r["finished"] if "finished" in r else bool(r.get("code"))
                if finished:
                    n += 1
    return n


def seller_public(seller_id: int | None, viewer_uid: int | None = None) -> dict | None:
    if not seller_id:
        return None
    r = seller_rating(seller_id)
    deals = seller_deals_count(seller_id)
    return {
        "id": seller_id,
        "name": USER_NAMES.get(seller_id, "Продавец"),
        "rating": r["avg"],
        "reviews": r["count"],
        "deals": deals,
        "verified": deals >= VERIFIED_SELLER_MIN_DEALS,
        "is_following": is_following_seller(viewer_uid, seller_id),
    }


def listing_view(lid: str, it: dict, viewer_uid: int | None = None) -> dict:
    """Публичный вид лота биржи (NFT/юзернейм/канал/услуга) для мини-аппа."""
    return {
        "id": lid,
        "category": it.get("category"),
        "title": it.get("title") or "",
        "description": it.get("description") or "",
        "price_rub": float(it.get("price_rub") or 0),
        "seller": seller_public(it.get("seller_id"), viewer_uid),
        "ts": it.get("ts", 0),
        "images": it.get("images") or ([it["image"]] if it.get("image") else []),
        "is_favorite": bool(viewer_uid) and lid in FAVORITES.get(int(viewer_uid or 0), []),
        "views": int(it.get("views") or 0),
        "auto_reply": it.get("auto_reply") or "",
    }


def is_following_seller(viewer_uid: int | None, seller_id: int | None) -> bool:
    if not viewer_uid or not seller_id:
        return False
    return int(seller_id) in SELLER_FOLLOWS.get(int(viewer_uid), [])


async def notify_followers(it: dict) -> None:
    """После публикации нового лота — пуш тем, кто подписан на этого продавца."""
    if not bot:
        return
    seller_id = it.get("seller_id")
    if not seller_id:
        return
    category, price, title = it["category"], float(it["price_rub"]), it["title"]
    for uid, follows in list(SELLER_FOLLOWS.items()):
        if int(seller_id) not in follows or uid == seller_id:
            continue
        try:
            await bot.send_message(
                uid,
                f"🔔 <b>{html.escape(USER_NAMES.get(int(seller_id), 'Продавец'))} выставил новый лот!</b>\n"
                f"{CATEGORY_LABELS.get(category, category)} • «{html.escape(title)}» — <b>{price:.0f} ₽</b>",
                parse_mode="HTML",
            )
        except Exception:
            pass


def market_listings_public(
    category: str | None = None,
    viewer_uid: int | None = None,
    query: str | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    sort_by: str = "new",
) -> list[dict]:
    """sort_by: new (по умолчанию), price_asc, price_desc."""
    blocked = set(BLOCKED_SELLERS.get(int(viewer_uid or 0), [])) if viewer_uid else set()
    items = [
        listing_view(lid, it, viewer_uid)
        for lid, it in MARKET_LISTINGS.items()
        if it.get("active") and int(it.get("seller_id") or 0) not in blocked
    ]
    if category:
        items = [x for x in items if x["category"] == category]
    if query:
        q = query.strip().lower()
        items = [x for x in items if q in x["title"].lower() or q in (x["description"] or "").lower()]
    if min_price is not None:
        items = [x for x in items if x["price_rub"] >= min_price]
    if max_price is not None:
        items = [x for x in items if x["price_rub"] <= max_price]
    if sort_by == "price_asc":
        items.sort(key=lambda x: x["price_rub"])
    elif sort_by == "price_desc":
        items.sort(key=lambda x: -x["price_rub"])
    else:
        items.sort(key=lambda x: -x["ts"])
    return items


def count_active_listings(uid: int) -> int:
    """Сколько активных лотов сейчас держит продавец — для антиспам-лимита."""
    return sum(1 for it in MARKET_LISTINGS.values() if it.get("seller_id") == uid and it.get("active"))


def escrow_order_view(oid: str, o: dict) -> dict:
    return {
        "order_id": oid,
        "kind": "market",
        "category": o.get("category"),
        "title": o.get("title") or "",
        "price_rub": float(o.get("price_rub") or 0),
        "seller": seller_public(o.get("seller_id")),
        "seller_id": o.get("seller_id"),
        "buyer_id": o.get("buyer_id"),
        "status": o.get("status"),   # pending_transfer -> done / refunded
        "finished": o.get("status") == "done",
        "reviewed": bool(o.get("reviewed")),
        "seller_reviewed": bool(o.get("reviewed")),
        "disputed": bool(o.get("disputed")),
        "seller_sent": bool(o.get("seller_sent")),
        "ts": o.get("ts", 0),
    }


def chat_order_summary(order_id: str | None, viewer_uid: int) -> dict | None:
    """Карточка сделки для шапки чата: что за заказ, статус и какие действия доступны смотрящему."""
    if not order_id:
        return None
    order_id = str(order_id)
    o = ESCROW_ORDERS.get(order_id)
    if o:
        v = escrow_order_view(order_id, o)
        is_buyer = int(viewer_uid) == int(o.get("buyer_id") or 0)
        pending = v["status"] == "pending_transfer" and not v["disputed"]
        is_seller = int(viewer_uid) == int(o.get("seller_id") or 0)
        return {
            "order_id": order_id,
            "kind": "market",
            "title": v["title"] or CATEGORY_LABELS.get(v["category"], "Лот"),
            "category_label": CATEGORY_LABELS.get(v["category"], "Биржа"),
            "price_rub": v["price_rub"],
            "status": "refunded" if v["status"] == "refunded" else "disputed" if v["disputed"] else "done" if v["finished"] else "pending",
            "is_buyer": is_buyer,
            "seller_sent": v["seller_sent"],
            "can_confirm": is_buyer and pending,
            "can_dispute": is_buyer and pending,
            "can_mark_sent": is_seller and pending and not v["seller_sent"],
            "can_finish": False,
        }
    for uid_h, lst in PURCHASE_HISTORY.items():
        for r in lst:
            if isinstance(r, dict) and r.get("order_id") == order_id:
                is_buyer = int(viewer_uid) == int(uid_h)
                finished = r["finished"] if "finished" in r else bool(r.get("code"))
                return {
                    "order_id": order_id,
                    "kind": "account",
                    "title": r.get("title") or "Аккаунт Telegram",
                    "category_label": CATEGORY_LABELS.get("accounts_tg", "Аккаунты Telegram"),
                    "price_rub": r.get("price_rub", 0),
                    "status": "done" if finished else "pending",
                    "is_buyer": is_buyer,
                    "seller_sent": False,
                    "can_confirm": False,
                    "can_dispute": False,
                    "can_mark_sent": False,
                    "can_finish": is_buyer and not finished,
                }
    return None


async def notify_owner(bot_instance: Bot, text: str) -> None:
    if not OWNER_ID:
        return
    try:
        await bot_instance.send_message(chat_id=OWNER_ID, text=text, parse_mode="HTML")
    except Exception:
        pass


async def notify_staff(bot_instance: Bot, text: str) -> None:
    for sid in {OWNER_ID, *ADMIN_IDS}:
        try:
            await bot_instance.send_message(chat_id=sid, text=text, parse_mode="HTML")
        except Exception:
            pass


def tx_add(uid: int, kind: str, amount: float, note: str = "") -> None:
    TX_LOG.setdefault(uid, []).append({"ts": int(time.time()), "kind": kind, "amount": round(float(amount), 2), "note": note})
    del TX_LOG[uid][:-100]
    if kind.startswith("dep"):
        DEPOSITED[uid] = round(DEPOSITED.get(uid, 0.0) + float(amount), 2)


async def ref_try_pay(friend: int, event: str) -> None:
    inviter = REF_OF.get(friend)
    if not inviter or friend in REF_PAID or REF_TRIGGER != event:
        return
    REF_PAID.append(friend)
    REF_EARNED[inviter] = round(REF_EARNED.get(inviter, 0.0) + REF_BONUS, 2)
    tx_add(inviter, "ref", REF_BONUS, f"друг {USER_NAMES.get(friend, friend)}")
    await add_rub_balance(inviter, REF_BONUS)
    if bot:
        try:
            await bot.send_message(inviter, f"🎁 <b>+{REF_BONUS:.0f} ₽</b> на баланс — твой друг {html.escape(str(USER_NAMES.get(friend, '')))} {'купил аккаунт' if event == 'purchase' else 'зашёл по твоей ссылке'}!", parse_mode="HTML")
        except Exception:
            pass


async def register_user(uid: int, name: str = "", ref: int | None = None) -> None:
    new = uid not in KNOWN_USERS
    KNOWN_USERS.add(uid)
    if name:
        USER_NAMES[uid] = name
    if new and ref and ref != uid and uid not in REF_OF and ref in KNOWN_USERS:
        REF_OF[uid] = ref
        await ref_try_pay(uid, "join")
    if new:
        await save_data()


def referral_payload(uid: int) -> dict:
    friends = [f for f, i in REF_OF.items() if i == uid]
    return {
        "link": f"https://t.me/{BOT_USERNAME}?start=ref_{uid}" if BOT_USERNAME else "",
        "invited": len(friends),
        "paid": len([f for f in friends if f in REF_PAID]),
        "earned": REF_EARNED.get(uid, 0.0),
        "bonus": REF_BONUS,
        "trigger": REF_TRIGGER,
    }


def leaders_payload(uid: int) -> dict:
    buyers = []
    for u, recs in PURCHASE_HISTORY.items():
        rr = [r for r in recs if isinstance(r, dict)]
        if rr:
            buyers.append({"uid": u, "name": USER_NAMES.get(u, "Покупатель"), "buys": len(rr),
                           "spent": round(sum(float(r.get("price_rub") or 0) for r in rr), 2)})
    for f in FAKE_LEADERS.get("buyers") or []:
        buyers.append({"uid": 0, "name": f.get("name", "Покупатель"), "buys": int(f.get("buys") or 0),
                       "spent": round(float(f.get("spent") or 0), 2)})
    buyers.sort(key=lambda x: (-x["buys"], -x["spent"]))
    donors = [{"uid": u, "name": USER_NAMES.get(u, "Покупатель"), "dep": round(float(v), 2)}
              for u, v in USER_RUB_BALANCE.items() if v and v > 0]
    for f in FAKE_LEADERS.get("donors") or []:
        donors.append({"uid": 0, "name": f.get("name", "Покупатель"), "dep": round(float(f.get("dep") or 0), 2)})
    donors.sort(key=lambda x: -x["dep"])

    def pack(lst: list[dict]) -> list[dict]:
        return [{**{k: v for k, v in x.items() if k != "uid"}, "me": bool(uid) and x["uid"] == uid} for x in lst[:10]]

    return {"buyers": pack(buyers), "donors": pack(donors)}


def all_user_ids() -> list[int]:
    return sorted(KNOWN_USERS | set(USER_RUB_BALANCE) | set(PURCHASE_HISTORY) | set(SUPPORT))


def stats_text() -> str:
    from collections import Counter
    now = time.time()
    recs = [r for v in PURCHASE_HISTORY.values() for r in v if isinstance(r, dict)]

    def sales(since: float) -> tuple[int, float]:
        rr = [r for r in recs if r.get("ts", 0) >= since]
        return len(rr), sum(float(r.get("price_rub") or 0) for r in rr)

    def deps(since: float) -> float:
        return sum(e["amount"] for v in TX_LOG.values() for e in v if e["kind"].startswith("dep") and e["ts"] >= since)

    lines = ["📈 <b>Статистика</b>", "━━━━━━━━━━━━━━━"]
    for title, secs in (("24 часа", 86400), ("7 дней", 7 * 86400), ("30 дней", 30 * 86400)):
        n, rev = sales(now - secs)
        lines.append(f"<b>{title}</b>: продаж {n} • выручка {rev:.0f} ₽ • пополнений {deps(now - secs):.0f} ₽")
    n_all, rev_all = len(recs), sum(float(r.get("price_rub") or 0) for r in recs)
    lines.append(f"<b>Всего</b>: продаж {n_all} • выручка {rev_all:.0f} ₽ • пополнений {sum(DEPOSITED.values()):.0f} ₽")
    stock = sum(len(v.get("accounts", [])) for v in CATALOG.values())
    stock_val = sum(float(a.get("price_rub") or v["price_rub"]) for v in CATALOG.values() for a in v.get("accounts", []))
    bal = sum(b for u, b in USER_RUB_BALANCE.items() if u != OWNER_ID)
    lines += ["", f"👥 Пользователей: <b>{len(KNOWN_USERS)}</b> • покупали: <b>{sum(1 for v in PURCHASE_HISTORY.values() if v)}</b>",
              f"💼 Баланс у пользователей: <b>{bal:.0f} ₽</b>",
              f"📦 На складе: <b>{stock}</b> шт. на <b>{stock_val:.0f} ₽</b>"]
    top_c = Counter(country_info(r.get("phone", ""))["name"] for r in recs).most_common(5)
    if top_c:
        lines += ["", "🌍 <b>Топ стран по продажам</b>", "  ".join(f"{n} ×{c}" for n, c in top_c)]
    lb = leaders_payload(0)["buyers"][:3]
    if lb:
        lines += ["", "🏆 <b>Топ покупателей</b>"] + [f"{i + 1}. {html.escape(x['name'])} — {x['buys']} шт. • {x['spent']:.0f} ₽" for i, x in enumerate(lb)]
    lines += ["", f"🎁 Рефералов: <b>{len(REF_OF)}</b> (выплачено {sum(REF_EARNED.values()):.0f} ₽)"]
    return "\n".join(lines)


async def _run_broadcast(bot_instance: Bot, owner_id: int, text: str) -> None:
    ok = fail = 0
    for u in all_user_ids():
        try:
            await bot_instance.send_message(u, text, parse_mode="HTML")
            ok += 1
        except Exception:
            fail += 1
        await asyncio.sleep(0.06)
    await bot_instance.send_message(owner_id, f"📢 <b>Рассылка завершена</b>\n✅ Доставлено: {ok}\n❌ Не доставлено: {fail}", parse_mode="HTML")


def who(user) -> str:
    if not user:
        return "?"
    return f"@{user.username}" if getattr(user, "username", None) else (getattr(user, "first_name", None) or str(user.id))


async def log_action(bot_instance: Bot | None, actor_id: int, actor_name: str, text: str) -> None:
    """Действия админов (не владельца) пишутся в журнал и сразу приходят владельцу."""
    if is_owner(actor_id):
        return
    ADMIN_LOG.append({"ts": int(time.time()), "uid": actor_id, "name": actor_name, "text": text})
    del ADMIN_LOG[:-300]
    await save_data()
    if bot_instance:
        await notify_owner(bot_instance, f"🛡 <b>Действие админа</b>\n{html.escape(actor_name)} (<code>{actor_id}</code>)\n{text}")


def verify_init_data(init_data: str, max_age: int = 3 * 86400) -> dict | None:
    """Проверка подписи Telegram WebApp initData. Возвращает dict пользователя или None."""
    if not init_data or not BOT_TOKEN:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        recv_hash = pairs.pop("hash", "")
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, recv_hash):
            return None
        if time.time() - int(pairs.get("auth_date", "0")) > max_age:
            return None
        user = json.loads(pairs.get("user", "{}"))
        user["_sp"] = pairs.get("start_param", "")
        return user if user.get("id") else None
    except Exception:
        return None


def verify_telegram_login_widget(payload: dict, max_age: int = 86400) -> dict | None:
    """Проверка подписи Telegram Login Widget (вход на веб-версию сайта вне Telegram).
    Алгоритм отличается от initData: secret = SHA256(bot_token), а не HMAC('WebAppData', ...)."""
    if not payload or not BOT_TOKEN:
        return None
    try:
        data = {k: v for k, v in payload.items() if k != "hash" and v not in (None, "")}
        recv_hash = str(payload.get("hash") or "")
        check = "\n".join(f"{k}={data[k]}" for k in sorted(data))
        secret = hashlib.sha256(BOT_TOKEN.encode()).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, recv_hash):
            return None
        if time.time() - int(data.get("auth_date", 0)) > max_age:
            return None
        return data if data.get("id") else None
    except Exception:
        return None


def make_web_token(uid: int, days: int = 30) -> str:
    exp = int(time.time()) + days * 86400
    msg = f"{uid}.{exp}"
    secret = hashlib.sha256(BOT_TOKEN.encode()).digest()
    sig = hmac.new(secret, msg.encode(), hashlib.sha256).hexdigest()
    return f"{msg}.{sig}"


def verify_web_token(token: str) -> int | None:
    """Проверка самодостаточного веб-токена (аналог сессии, но без кук — просто заголовок X-Web-Token).
    Куки не используем: фронт (GitHub Pages) и бэкенд (Render) — разные домены, а cross-site куки
    часто блокируются Safari/iOS по умолчанию, токен в заголовке работает везде одинаково."""
    if not token or not BOT_TOKEN:
        return None
    try:
        uid_s, exp_s, sig = token.split(".", 2)
        msg = f"{uid_s}.{exp_s}"
        secret = hashlib.sha256(BOT_TOKEN.encode()).digest()
        calc = hmac.new(secret, msg.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, sig):
            return None
        if int(exp_s) < time.time():
            return None
        return int(uid_s)
    except Exception:
        return None


def display_name(user: dict) -> str:
    if user.get("username"):
        return f"@{user['username']}"
    return (user.get("first_name") or "Покупатель")[:24]


def _parse_account_secret(raw_secret: str) -> tuple[str, str]:
    session_str = ""
    two_fa = ""
    if ":" in raw_secret:
        left, right = raw_secret.split(":", 1)
        if len(left) > 40:
            session_str, two_fa = left.strip(), right.strip()
        elif len(right) > 40:
            two_fa, session_str = left.strip(), right.strip()
        else:
            two_fa = raw_secret.strip()
    else:
        if len(raw_secret) > 40:
            session_str = raw_secret.strip()
        else:
            two_fa = raw_secret.strip()
    return session_str, two_fa


async def fetch_tg_login_code(session_str: str, max_age: int = 180) -> str | None:
    if not TG_API_ID or not TG_API_HASH or not session_str:
        return None
    client = TelegramClient(StringSession(session_str), TG_API_ID, TG_API_HASH)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            return None
        messages = await client.get_messages(777000, limit=5)
        for msg in messages:
            # берём только свежий код (не старше max_age сек), чтобы не выдать старый
            if msg.date and (datetime.now(timezone.utc) - msg.date).total_seconds() > max_age:
                continue
            match = re.search(r"\b(\d{5})\b", msg.message or "")
            if match:
                return match.group(1)
        return None
    except Exception:
        return None
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


_TG_DC_IPS = {1: "149.154.175.53", 2: "149.154.167.51", 3: "149.154.175.100", 4: "149.154.167.91", 5: "91.108.56.130"}

# грубая community-эвристика «ID → примерная дата регистрации» (точных данных Telegram не даёт)
_ID_AGE_TABLE = [
    (1_000_000, "2013-08-01"), (10_000_000, "2014-03-01"), (50_000_000, "2015-06-01"),
    (100_000_000, "2016-05-01"), (200_000_000, "2017-06-01"), (300_000_000, "2018-03-01"),
    (400_000_000, "2018-10-01"), (500_000_000, "2019-03-01"), (600_000_000, "2019-08-01"),
    (700_000_000, "2020-01-01"), (800_000_000, "2020-04-01"), (900_000_000, "2020-07-01"),
    (1_000_000_000, "2020-09-01"), (1_100_000_000, "2020-11-01"), (1_200_000_000, "2021-01-01"),
    (1_300_000_000, "2021-03-01"), (1_400_000_000, "2021-05-01"), (1_500_000_000, "2021-07-01"),
    (1_600_000_000, "2021-09-01"), (1_700_000_000, "2021-11-01"), (1_800_000_000, "2022-02-01"),
    (1_900_000_000, "2022-05-01"), (2_000_000_000, "2022-08-01"), (2_100_000_000, "2022-11-01"),
    (2_200_000_000, "2023-02-01"), (2_300_000_000, "2023-06-01"), (2_400_000_000, "2023-10-01"),
    (2_500_000_000, "2024-02-01"), (2_600_000_000, "2024-06-01"), (2_700_000_000, "2024-10-01"),
    (2_800_000_000, "2025-02-01"), (2_900_000_000, "2025-06-01"), (3_000_000_000, "2025-10-01"),
    (3_200_000_000, "2026-03-01"), (3_400_000_000, "2026-08-01"),
]


def estimate_reg_date(user_id: int) -> str:
    """Примерная (± пара месяцев) дата регистрации по ID — точного способа Telegram не даёт."""
    for threshold, iso in _ID_AGE_TABLE:
        if user_id <= threshold:
            return iso
    return _ID_AGE_TABLE[-1][1]


def session_file_to_string(raw: bytes) -> str | None:
    """Читает файл .session (SQLite-база Telethon) из байтов и собирает строку StringSession."""
    with tempfile.NamedTemporaryFile(suffix=".session") as tmp:
        tmp.write(raw)
        tmp.flush()
        try:
            conn = sqlite3.connect(tmp.name)
            row = conn.execute("select dc_id, server_address, port, auth_key from sessions limit 1").fetchone()
            conn.close()
        except Exception:
            return None
    if not row:
        return None
    dc_id, server_address, port, auth_key = row
    if not auth_key or len(auth_key) != 256:
        return None
    try:
        ip_packed = ipaddress.ip_address(server_address or _TG_DC_IPS.get(dc_id, "149.154.167.51")).packed
        packed = struct.pack(">B4sH256s", dc_id, ip_packed, port or 443, auth_key)
        return "1" + base64.urlsafe_b64encode(packed).decode()
    except Exception:
        return None


async def tdata_zip_to_string(raw: bytes) -> str | None:
    """Конвертирует zip-архив с папкой tdata (Telegram Desktop) в Telethon StringSession через opentele."""
    try:
        from opentele.td import TDesktop
        from opentele.api import API, UseCurrentSession
    except ImportError:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        zpath = os.path.join(tmp, "in.zip")
        with open(zpath, "wb") as f:
            f.write(raw)
        extract_dir = os.path.join(tmp, "extracted")
        try:
            with zipfile.ZipFile(zpath) as zf:
                zf.extractall(extract_dir)
        except Exception:
            return None
        tdata_root = None
        for root, _dirs, files in os.walk(extract_dir):
            if "key_datas" in files:
                tdata_root = root
                break
        if not tdata_root:
            return None
        client = None
        try:
            tdesk = TDesktop(tdata_root)
            if not tdesk.isLoaded():
                return None
            client = await tdesk.ToTelethon(session=StringSession(), flag=UseCurrentSession, api=API.TelegramDesktop.Generate())
            await client.connect()
            if not await client.is_user_authorized():
                return None
            return client.session.save()
        except Exception:
            return None
        finally:
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass


async def inspect_session(session_str: str) -> dict | None:
    """Подключается под сессией и узнаёт номер, Premium и примерную дату регистрации."""
    if not TG_API_ID or not TG_API_HASH or not session_str:
        return None
    client = TelegramClient(StringSession(session_str), TG_API_ID, TG_API_HASH)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            return None
        me = await client.get_me()
        return {
            "phone": "+" + re.sub(r"\D", "", str(me.phone or "")),
            "premium": bool(getattr(me, "premium", False)),
            "reg": estimate_reg_date(me.id),
        }
    except Exception:
        return None
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


DARKHUB_LOGO_B64 = (
    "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"
)


async def _clean_all_dialogs(client: "TelegramClient", delay: float = 0.35, limit: int = 4000) -> int:
    """Удаляет все чаты/диалоги у аккаунта (без выхода из каналов с правами админа отдельно — просто leave/delete)."""
    count = 0
    try:
        async for d in client.iter_dialogs(limit=limit):
            try:
                await client.delete_dialog(d, revoke=False)
                count += 1
            except FloodWaitError as e:
                await asyncio.sleep(min(e.seconds, 30) + 1)
                continue
            except Exception:
                continue
            await asyncio.sleep(delay)
    except Exception:
        pass
    return count


async def brand_and_clean_account(session_str: str, country_name: str) -> dict:
    """Подключается к аккаунту: ставит имя = название страны, аватар RIFT, чистит все чаты.
    Возвращает {"renamed": bool, "avatar": bool, "cleaned": int}."""
    result = {"renamed": False, "avatar": False, "cleaned": 0}
    if not TG_API_ID or not TG_API_HASH or not session_str:
        return result
    client = TelegramClient(StringSession(session_str), TG_API_ID, TG_API_HASH)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            return result
        try:
            await client(UpdateProfileRequest(first_name=(country_name or "RIFT")[:64], last_name=""))
            result["renamed"] = True
        except Exception:
            pass
        try:
            photo_bytes = base64.b64decode(DARKHUB_LOGO_B64)
            up = await client.upload_file(io.BytesIO(photo_bytes), file_name="darkhub.jpg")
            await client(UploadProfilePhotoRequest(file=up))
            result["avatar"] = True
        except Exception:
            pass
        result["cleaned"] = await _clean_all_dialogs(client)
    except Exception:
        pass
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass
    return result


COUNTRIES = {
    "1": ("us", "США"), "7": ("ru", "Россия"), "20": ("eg", "Египет"), "27": ("za", "ЮАР"), "30": ("gr", "Греция"),
    "31": ("nl", "Нидерланды"), "32": ("be", "Бельгия"), "33": ("fr", "Франция"), "34": ("es", "Испания"),
    "36": ("hu", "Венгрия"), "39": ("it", "Италия"), "40": ("ro", "Румыния"), "41": ("ch", "Швейцария"),
    "43": ("at", "Австрия"), "44": ("gb", "Великобритания"), "45": ("dk", "Дания"), "46": ("se", "Швеция"),
    "47": ("no", "Норвегия"), "48": ("pl", "Польша"), "49": ("de", "Германия"), "51": ("pe", "Перу"),
    "52": ("mx", "Мексика"), "54": ("ar", "Аргентина"), "55": ("br", "Бразилия"), "56": ("cl", "Чили"),
    "57": ("co", "Колумбия"), "58": ("ve", "Венесуэла"), "60": ("my", "Малайзия"), "61": ("au", "Австралия"),
    "62": ("id", "Индонезия"), "63": ("ph", "Филиппины"), "64": ("nz", "Новая Зеландия"), "65": ("sg", "Сингапур"),
    "66": ("th", "Таиланд"), "81": ("jp", "Япония"), "82": ("kr", "Южная Корея"), "84": ("vn", "Вьетнам"),
    "86": ("cn", "Китай"), "90": ("tr", "Турция"), "91": ("in", "Индия"), "92": ("pk", "Пакистан"),
    "93": ("af", "Афганистан"), "94": ("lk", "Шри-Ланка"), "95": ("mm", "Мьянма"), "98": ("ir", "Иран"),
    "212": ("ma", "Марокко"), "213": ("dz", "Алжир"), "216": ("tn", "Тунис"), "234": ("ng", "Нигерия"),
    "254": ("ke", "Кения"), "351": ("pt", "Португалия"), "352": ("lu", "Люксембург"), "353": ("ie", "Ирландия"),
    "358": ("fi", "Финляндия"), "359": ("bg", "Болгария"), "370": ("lt", "Литва"), "371": ("lv", "Латвия"),
    "372": ("ee", "Эстония"), "373": ("md", "Молдова"), "374": ("am", "Армения"), "375": ("by", "Беларусь"),
    "380": ("ua", "Украина"), "381": ("rs", "Сербия"), "385": ("hr", "Хорватия"), "386": ("si", "Словения"),
    "420": ("cz", "Чехия"), "421": ("sk", "Словакия"), "852": ("hk", "Гонконг"), "855": ("kh", "Камбоджа"),
    "856": ("la", "Лаос"), "880": ("bd", "Бангладеш"), "886": ("tw", "Тайвань"), "961": ("lb", "Ливан"),
    "962": ("jo", "Иордания"), "964": ("iq", "Ирак"), "965": ("kw", "Кувейт"), "966": ("sa", "Саудовская Аравия"),
    "971": ("ae", "ОАЭ"), "972": ("il", "Израиль"), "974": ("qa", "Катар"), "976": ("mn", "Монголия"),
    "977": ("np", "Непал"), "992": ("tj", "Таджикистан"), "993": ("tm", "Туркменистан"), "994": ("az", "Азербайджан"),
    "995": ("ge", "Грузия"), "996": ("kg", "Киргизия"), "998": ("uz", "Узбекистан"),
}
COUNTRIES.update({
    "211": ("ss", "Южный Судан"), "218": ("ly", "Ливия"), "220": ("gm", "Гамбия"), "221": ("sn", "Сенегал"),
    "225": ("ci", "Кот-д'Ивуар"), "231": ("lr", "Либерия"), "232": ("sl", "Сьерра-Леоне"), "233": ("gh", "Гана"),
    "235": ("td", "Чад"), "237": ("cm", "Камерун"), "241": ("ga", "Габон"), "242": ("cg", "Конго"),
    "243": ("cd", "ДР Конго"), "244": ("ao", "Ангола"), "249": ("sd", "Судан"), "250": ("rw", "Руанда"),
    "251": ("et", "Эфиопия"), "255": ("tz", "Танзания"), "256": ("ug", "Уганда"), "258": ("mz", "Мозамбик"),
    "260": ("zm", "Замбия"), "261": ("mg", "Мадагаскар"), "263": ("zw", "Зимбабве"), "264": ("na", "Намибия"),
    "267": ("bw", "Ботсвана"), "355": ("al", "Албания"), "356": ("mt", "Мальта"), "357": ("cy", "Кипр"),
    "382": ("me", "Черногория"), "387": ("ba", "Босния и Герцеговина"), "389": ("mk", "Северная Македония"),
    "502": ("gt", "Гватемала"), "503": ("sv", "Сальвадор"), "504": ("hn", "Гондурас"), "505": ("ni", "Никарагуа"),
    "506": ("cr", "Коста-Рика"), "507": ("pa", "Панама"), "509": ("ht", "Гаити"), "591": ("bo", "Боливия"),
    "592": ("gy", "Гайана"), "593": ("ec", "Эквадор"), "595": ("py", "Парагвай"), "598": ("uy", "Уругвай"),
    "673": ("bn", "Бруней"), "853": ("mo", "Макао"), "960": ("mv", "Мальдивы"), "963": ("sy", "Сирия"),
    "967": ("ye", "Йемен"), "968": ("om", "Оман"), "973": ("bh", "Бахрейн"), "975": ("bt", "Бутан"),
})
PRICE_SPLIT = float(os.getenv("PRICE_SPLIT", "150") or "150")   # до этой цены — «дешёвые», выше — «дорогие» (распределяется само)
GUARANTEE_HOURS = int(os.getenv("GUARANTEE_HOURS", "5") or "0")   # часов на возврат, пока код не получен; 0 — гарантия выключена


def country_info(phone: str) -> dict:
    """Страна и флаг определяются по коду номера."""
    d = re.sub(r"\D", "", phone or "")
    if d.startswith("7") and len(d) > 1 and d[1] in "67":
        return {"iso": "kz", "name": "Казахстан", "dial": "7"}
    for ln in (3, 2, 1):
        if d[:ln] in COUNTRIES:
            iso, name = COUNTRIES[d[:ln]]
            return {"iso": iso, "name": name, "dial": d[:ln]}
    return {"iso": "", "name": "Другая страна", "dial": d[:2]}


def flag_emoji(iso: str) -> str:
    return "".join(chr(0x1F1E6 + ord(c) - 97) for c in iso.lower()) if iso else "🌐"


_NAME_TO_ISO: dict[str, str] = {"казахстан": "kz"}
for _iso, _name in COUNTRIES.values():
    _NAME_TO_ISO[_name.lower()] = _iso


def find_iso_by_name(name: str) -> str | None:
    """Находит ISO страны по названию (нестрого: по вхождению подстроки в обе стороны)."""
    n = name.strip().lower()
    if not n:
        return None
    if n in _NAME_TO_ISO:
        return _NAME_TO_ISO[n]
    for full, iso in _NAME_TO_ISO.items():
        if n in full or full in n:
            return iso
    return None


def find_country_key(iso: str) -> str | None:
    """Ищет уже существующую позицию в каталоге для этой страны (по стране первого аккаунта в ней)."""
    for k, v in CATALOG.items():
        accs = v.get("accounts") or []
        if accs and country_info(accs[0].get("phone", "")).get("iso") == iso:
            return k
    return None


def ensure_position_key(iso: str, name: str, price_rub: float) -> str:
    """Находит или создаёт позицию каталога под страну, выставляет/обновляет цену. Возвращает ключ."""
    existing = find_country_key(iso)
    if existing:
        CATALOG[existing]["price_rub"] = price_rub
        return existing
    key = iso or secrets.token_hex(3)
    n = 1
    while key in CATALOG:
        n += 1
        key = f"{iso}{n}"
    CATALOG[key] = {"title": f"{flag_emoji(iso)} {name}", "price_rub": price_rub, "description": "", "accounts": []}
    return key


def ensure_market_position(iso: str, name: str, fallback_price: float) -> str:
    """Как ensure_position_key, но НЕ трогает цену уже существующей позиции (у биржевых акков своя цена на штуку)."""
    existing = find_country_key(iso)
    if existing:
        return existing
    return ensure_position_key(iso, name, fallback_price)


def country_label(phone: str) -> str:
    ci = country_info(phone)
    return f"{ci['name']} [+{ci['dial']}]"


def ensure_account_ids() -> None:
    for item in CATALOG.values():
        for acc in item.get("accounts", []):
            if not acc.get("id"):
                acc["id"] = secrets.token_hex(3)


def _parse_date(tok: str) -> str | None:
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(tok, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def parse_account_line(line: str) -> tuple[dict | None, list[str]]:
    """+номер[:сессия[:2FA]] | дата | сб / без сб | prem | цена"""
    warn: list[str] = []
    main, *meta = [p.strip() for p in line.split("|")]
    phone, _, secret = main.partition(":")
    digits = re.sub(r"\D", "", phone)
    if len(digits) < 7:
        return None, [f"не понял номер: {line[:25]}"]
    acc: dict = {"id": secrets.token_hex(3), "phone": "+" + digits, "secret": secret.strip()}
    for tok in meta:
        t = tok.lower().strip()
        if not t:
            continue
        iso_date = _parse_date(t)
        if iso_date:
            acc["reg"] = iso_date
        elif t in ("без сб", "без спамблока", "нет сб", "чистый", "nosb", "clean"):
            acc["sb"] = False
        elif t in ("сб", "спамблок", "sb", "spam", "spamblock"):
            acc["sb"] = True
        elif t in ("prem", "premium", "прем", "премиум"):
            acc["premium"] = True
        elif re.fullmatch(r"\d+([.,]\d+)?", t):
            acc["price_rub"] = float(t.replace(",", "."))
        else:
            warn.append(f"«{tok[:15]}» пропущено")
    return acc, warn


def lot_view(key: str, item: dict, acc: dict) -> dict:
    digits = re.sub(r"\D", "", acc.get("phone", ""))
    session, _ = _parse_account_secret(acc.get("secret", ""))
    return {
        "id": acc.get("id", ""),
        "key": key,
        "title": item["title"],
        "mask": f"+{digits[:3]}…{digits[-4:]}" if len(digits) > 8 else f"+{digits[:2]}…{digits[-2:]}",
        "country": country_info(acc.get("phone", "")),
        "reg": acc.get("reg", ""),
        "sb": acc.get("sb"),
        "premium": bool(acc.get("premium")),
        "auto": bool(session),
        "price_rub": round(float(acc.get("price_rub") or item["price_rub"]), 2),
        "seller": seller_public(acc.get("seller_id")),
    }


def lots_out() -> list[dict]:
    return [lot_view(k, it, a) for k, it in CATALOG.items() for a in it.get("accounts", []) if a.get("id")]


DISCOUNT_QTY = int(os.getenv("DISCOUNT_QTY", "3") or "3")       # от скольки штук за раз даём скидку
DISCOUNT_PCT = float(os.getenv("DISCOUNT_PCT", "10") or "10")   # размер скидки, %


async def do_purchase(uid: int, key: str, acc_id: str | None = None, charge: bool = True,
                       price_override: float | None = None) -> tuple[dict | None, str | None]:
    """Единая покупка для бота и мини-аппа. Баланс списывается С КОНКРЕТНОГО пользователя.
    charge=False — выдать аккаунт бесплатно (замена по гарантии), price_override — своя цена за штуку (для скидки)."""
    global TOTAL_SOLD_COUNT
    item = CATALOG.get(key)
    accounts = item.get("accounts", []) if item else []
    if not accounts:
        return None, "Нет в наличии"
    if acc_id:
        idx = next((i for i, a in enumerate(accounts) if a.get("id") == acc_id), None)
        if idx is None:
            return None, "Этот аккаунт уже продан"
    else:
        idx = 0
    acc = accounts[idx]
    price = round(price_override, 2) if price_override is not None else round(float(acc.get("price_rub") or item["price_rub"]), 2)
    if charge and get_rub_balance(uid) < price:
        return None, f"Недостаточно средств ({price:.2f} ₽). Пополни баланс!"

    seller_id = acc.get("seller_id")
    # всё синхронно до await — гонок между покупателями нет
    accounts.pop(idx)
    if not accounts and key in CATALOG:
        del CATALOG[key]   # позиция опустела — удаляем сама, чтобы не висела "0 шт." в списке
    if charge:
        USER_RUB_BALANCE[uid] = round(get_rub_balance(uid) - price, 2)
    TOTAL_SOLD_COUNT += 1

    global PLATFORM_REVENUE_RUB
    seller_cut = 0.0
    if charge and seller_id and int(seller_id) != uid:
        seller_cut = round(price * (1 - MARKET_FEE_PCT / 100), 2)
        USER_RUB_BALANCE[int(seller_id)] = round(get_rub_balance(int(seller_id)) + seller_cut, 2)
        commission = round(price - seller_cut, 2)
        PLATFORM_REVENUE_RUB = round(PLATFORM_REVENUE_RUB + commission, 2)
        USER_RUB_BALANCE[OWNER_ID] = round(get_rub_balance(OWNER_ID) + commission, 2)   # комиссия падает тебе на баланс
    else:
        seller_id = None

    session_str, two_fa = _parse_account_secret(acc.get("secret", ""))
    label = country_label(acc.get("phone", ""))
    if charge:
        tx_add(uid, "buy", -price, label)
    rec = {
        "order_id": f"ORD-{secrets.token_hex(3).upper()}",
        "key": key,
        "title": label,
        "phone": acc.get("phone", ""),
        "session_string": session_str,
        "two_fa": two_fa,
        "code": "",
        "price_rub": price if charge else 0.0,
        "ts": int(time.time()),
        "reviewed": False,
        "finished": False,
        "refunded": False,
        "reg": acc.get("reg", ""),
        "sb": acc.get("sb"),
        "premium": bool(acc.get("premium")),
        "left": len(accounts),
        "replacement": not charge,
        "seller_id": seller_id,
        "seller_cut": seller_cut,
        "seller_reviewed": False,
    }
    LAST_ISSUED_ACCOUNT[uid] = rec
    PURCHASE_HISTORY.setdefault(uid, []).append(rec)
    RECENT_SALES.insert(0, {"title": label, "ts": rec["ts"]})
    del RECENT_SALES[30:]
    await save_data()
    if charge:
        await ref_try_pay(uid, "purchase")
    if seller_id and bot:
        asyncio.create_task(bot.send_message(
            seller_id,
            f"💸 <b>Твой аккаунт продан!</b>\n{html.escape(label)} • цена {price:.0f} ₽\n"
            f"Комиссия площадки {MARKET_FEE_PCT:.0f}% → тебе зачислено <b>{seller_cut:.0f} ₽</b> на баланс с продаж.",
            parse_mode="HTML",
        ))
    asyncio.create_task(refresh_live_post())
    return rec, None


async def do_purchase_multi(uid: int, key: str, acc_ids: list[str]) -> tuple[list[dict] | None, str | None, float]:
    """Покупка нескольких конкретных аккаунтов одной позиции за раз, со скидкой от DISCOUNT_QTY штук."""
    item = CATALOG.get(key)
    accounts = item.get("accounts", []) if item else []
    avail = {a.get("id"): a for a in accounts}
    acc_ids = [i for i in dict.fromkeys(acc_ids) if i]   # без дублей, с сохранением порядка
    missing = [i for i in acc_ids if i not in avail]
    if missing or len(acc_ids) < 2:
        return None, "Часть выбранных аккаунтов уже куплена — обнови список", 0.0
    qty = len(acc_ids)
    prices = [round(float(avail[i].get("price_rub") or item["price_rub"]), 2) for i in acc_ids]
    discount_pct = DISCOUNT_PCT if qty >= DISCOUNT_QTY else 0.0
    unit_prices = [round(p * (1 - discount_pct / 100), 2) for p in prices]
    if get_rub_balance(uid) < sum(unit_prices):
        return None, f"Недостаточно средств ({sum(unit_prices):.2f} ₽). Пополни баланс!", 0.0
    recs = []
    for aid, up in zip(acc_ids, unit_prices):
        rec, err = await do_purchase(uid, key, aid, charge=True, price_override=up)
        if err:
            break
        recs.append(rec)
    if not recs:
        return None, "Не удалось купить ни одного аккаунта", 0.0
    return recs, None, discount_pct


def public_order(o: dict) -> dict:
    finished = o["finished"] if "finished" in o else bool(o.get("code"))   # старые заказы с кодом считались завершёнными
    return {
        "order_id": o.get("order_id", ""),
        "title": o.get("title", ""),
        "phone": o.get("phone", ""),
        "two_fa": o.get("two_fa", ""),
        "code": o.get("code", ""),
        "reviewed": bool(o.get("reviewed")),
        "finished": bool(finished),
        "refunded": bool(o.get("refunded")),
        "replacement": bool(o.get("replacement")),
        "country": country_info(o.get("phone", "")),
        "reg": o.get("reg", ""),
        "sb": o.get("sb"),
        "premium": bool(o.get("premium")),
        "price_rub": o.get("price_rub", 0),
        "ts": o.get("ts", 0),
        "seller": seller_public(o.get("seller_id")),
        "seller_reviewed": bool(o.get("seller_reviewed")),
        "kind": "account",
    }


def reviews_payload(uid: int = 0) -> dict:
    n = len(REVIEWS)
    avg = round(sum(r["rating"] for r in REVIEWS) / n, 1) if n else 0
    return {
        "avg": avg,
        "count": n,
        "list": [
            {"id": r.get("id", ""), "name": r["name"], "rating": r["rating"], "text": r["text"], "ts": r["ts"],
             "edited": bool(r.get("edited")), "mine": r.get("user_id") == uid}
            for r in REVIEWS[:60]
        ],
    }


def build_state_payload(user_id: int) -> dict:
    items_out = []
    for key, item in CATALOG.items():
        cnt = len(item.get("accounts", []))
        if cnt > 0:
            items_out.append({
                "key": key,
                "title": item["title"],
                "description": item.get("description", ""),
                "price_rub": round(float(item["price_rub"]), 2),
                "count": cnt,
            })
    return {
        "ok": True,
        "user_id": user_id,
        "balance_rub": get_rub_balance(user_id),
        "chat_unread": chat_unread_total(user_id),
        "market_fee_pct": MARKET_FEE_PCT,
        "bot_username": BOT_USERNAME,
        "gift_enabled": bool(GIFT_ACCOUNT_SESSION and GIFT_ACCOUNT_USERNAME),
        "gift_denoms": GIFT_DENOMS,
        "gift_username": GIFT_ACCOUNT_USERNAME,
        "gift_pending": [
            dict(r, code=c) for c, r in PENDING_GIFT_DEPOSITS.items() if r.get("uid") == user_id and r.get("status") == "pending"
        ],
        "seller_rating": seller_rating(user_id),
        "seller_reviews": SELLER_REVIEWS.get(str(user_id), [])[:60],
        "withdraw_pending": [w for w in WITHDRAW_REQUESTS.values() if w.get("uid") == user_id and w.get("status") == "pending"],
        "withdraw_all_pending": (
            [dict(w, id=wid) for wid, w in WITHDRAW_REQUESTS.items() if w.get("status") == "pending"]
            if is_admin(user_id) else []
        ),
        "rub_per_star": RUB_PER_STAR,
        "rub_per_usdt": RUB_PER_USDT,
        "crypto_wallet": CRYPTO_WALLET,
        "orders": (
            [public_order(o) for o in PURCHASE_HISTORY.get(user_id, []) if isinstance(o, dict)]
            + [escrow_order_view(oid, o) for oid, o in ESCROW_ORDERS.items()
               if o.get("buyer_id") == user_id or o.get("seller_id") == user_id]
        ),
        "items": items_out,
        "categories": [
            {"key": k, "label": lbl,
             "count": (sum(len(v.get("accounts", [])) for v in CATALOG.values()) if k == "accounts_tg"
                       else sum(1 for x in MARKET_LISTINGS.values() if x.get("active") and x.get("category") == k))}
            for k, lbl in CATEGORY_LABELS.items()
        ],
        "market_listings": market_listings_public(viewer_uid=user_id),
        "my_listings": [listing_view(lid, it, user_id) for lid, it in MARKET_LISTINGS.items() if it.get("seller_id") == user_id and it.get("active")],
        "favorites": [listing_view(lid, MARKET_LISTINGS[lid], user_id) for lid in FAVORITES.get(user_id, []) if lid in MARKET_LISTINGS and MARKET_LISTINGS[lid].get("active")],
        "following": [seller_public(sid, user_id) for sid in SELLER_FOLLOWS.get(user_id, []) if sid],
        "auto_reply_text": AUTO_REPLY.get(user_id, ""),
        "lots": lots_out(),
        "guarantee_hours": GUARANTEE_HOURS,
        "discount_qty": DISCOUNT_QTY,
        "discount_pct": DISCOUNT_PCT,
        "price_split": PRICE_SPLIT,
        "total_sold_count": TOTAL_SOLD_COUNT,
        "card_requisites": CARD_REQUISITES,
        "card_pending": [
            {"id": did, "amount_rub": d["amount_rub"], "ts": d["ts"], "status": d["status"]}
            for did, d in CARD_DEPOSITS.items() if d.get("uid") == user_id and d.get("status") == "pending"
        ],
        "recent_sales": [s for s in RECENT_SALES if time.time() - float(s.get("ts", 0)) < 24 * 3600][:15],
        "reviews": reviews_payload(user_id),
        "is_staff": is_admin(user_id),
        "history": list(reversed(TX_LOG.get(user_id, [])))[:50],
        "referral": referral_payload(user_id),
        "leaders": leaders_payload(user_id),
    }


async def support_reply(bot_instance: Bot, uid: int, text: str) -> None:
    SUPPORT.setdefault(uid, []).append({"from": "admin", "text": text[:2000], "ts": int(time.time())})
    del SUPPORT[uid][:-200]
    await save_data()
    try:
        await bot_instance.send_message(
            chat_id=uid,
            text=f"💬 <b>Ответ поддержки:</b>\n\n{html.escape(text)}\n\n<i>Продолжить диалог можно в мини-приложении → чат.</i>",
            parse_mode="HTML",
        )
    except Exception:
        pass


# ───────────────────────── Автопроверка USDT (TON, jetton) ─────────────────────────

def usdt_amount_for(uid: int, requested: float) -> str:
    """Уникальная сумма USDT с «хвостом» в 6-м знаке — по ней находим, кому зачислить (мемо у джеттонов ненадёжен).
    Каждый вызов выдаёт новый код — можно запрашивать пополнение сколько угодно раз подряд, старые коды просто
    тоже остаются действительными (висят 3 дня), пока их не оплатят или они не истекут."""
    now = time.time()
    for k in [k for k, v in PENDING_USDT.items() if now - v["ts"] > 3 * 86400]:
        del PENDING_USDT[k]
    base = round(requested, 2)
    for _ in range(80):
        tail = secrets.randbelow(900) + 100   # 0.000100 .. 0.000999
        key = f"{base + tail / 1_000_000:.6f}"
        if key not in PENDING_USDT:
            PENDING_USDT[key] = {"uid": uid, "ts": int(now)}
            return key
    key = f"{base:.6f}"
    PENDING_USDT[key] = {"uid": uid, "ts": int(now)}
    return key


async def usdt_poll_once(bot_instance: Bot | None) -> None:
    headers = {"X-API-Key": TONCENTER_API_KEY} if TONCENTER_API_KEY else {}
    params = {
        "owner_address": CRYPTO_WALLET,
        "jetton_master": USDT_JETTON_MASTER,
        "direction": "in",
        "limit": "50",
        "sort": "desc",
    }
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as sess:
        async with sess.get("https://toncenter.com/api/v3/jetton/transfers", params=params, headers=headers) as r:
            data = await r.json(content_type=None)
    transfers = data.get("jetton_transfers") or []

    for tr in reversed(transfers):                       # от старых к новым
        thash = tr.get("transaction_hash") or ""
        key = f"usdt:{thash}"
        if not thash or key in PROCESSED_TX or tr.get("transaction_aborted"):
            continue
        try:
            raw = int(tr.get("amount") or 0)
        except (ValueError, TypeError):
            continue
        if raw <= 0:
            continue
        amt = raw / 1_000_000   # USDT jetton — 6 знаков
        amt_key = f"{amt:.6f}"
        pend = PENDING_USDT.get(amt_key)
        if not pend:
            continue

        PROCESSED_TX.append(key)                         # помечаем сразу — двойного зачисления не будет
        del PROCESSED_TX[:-1000]
        del PENDING_USDT[amt_key]
        uid = int(pend["uid"])
        if amt < MIN_USDT:
            await save_data()
            if bot_instance:
                await notify_owner(bot_instance, f"⚠️ USDT ниже минимума ({amt:.4f}) от <code>{uid}</code> — не зачислено автоматически.")
            continue
        rub = round(amt * RUB_PER_USDT, 2)
        tx_add(uid, "dep_usdt", rub, f"{amt:.4f} USDT")
        new_bal = await add_rub_balance(uid, rub)
        if bot_instance:
            try:
                await bot_instance.send_message(
                    uid,
                    f"✅ <b>Получено {amt:.4f} USDT</b>\nНачислено <b>+{rub:.2f} ₽</b>. Баланс: <b>{new_bal:.2f} ₽</b>.",
                    parse_mode="HTML",
                )
            except Exception:
                pass
            await notify_owner(bot_instance, f"💎 Авто-зачисление USDT: <code>{uid}</code> • {amt:.4f} USDT → +{rub:.2f} ₽ (баланс {new_bal:.2f} ₽)")


async def check_spamblock(session_str: str) -> bool | None:
    """Пишет @SpamBot и смотрит ответ. True — в спамблоке, False — чист, None — не удалось проверить."""
    if not TG_API_ID or not TG_API_HASH or not session_str:
        return None
    client = TelegramClient(StringSession(session_str), TG_API_ID, TG_API_HASH)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            return None
        await client.send_message("SpamBot", "/start")
        await asyncio.sleep(2.5)
        msgs = await client.get_messages("SpamBot", limit=1)
        if not msgs or not msgs[0].message:
            return None
        text = msgs[0].message.lower()
        if any(p in text for p in ("good news", "no limits", "свободен", "нет ограничен")):
            return False
        if any(p in text for p in ("limited", "ограничен", "заблокирован", "restrict")):
            return True
        return None
    except Exception:
        return None
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def check_session_alive(session_str: str) -> bool:
    """True, если сессия ещё рабочая (подключается и авторизована)."""
    if not TG_API_ID or not TG_API_HASH or not session_str:
        return True   # нечем проверить — не трогаем аккаунт
    client = TelegramClient(StringSession(session_str), TG_API_ID, TG_API_HASH)
    try:
        await client.connect()
        return await client.is_user_authorized()
    except Exception:
        return False
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def health_check_all(bot_instance: Bot | None, notify_always: bool = False) -> tuple[int, int]:
    """Проверяет все сессии в наличии, убирает мёртвые (в т.ч. если продавец сам вышел из сессии бота —
    биржевой акк автоматически снимается с продажи). Возвращает (проверено, убрано)."""
    checked = removed = 0
    dead_report: list[str] = []
    seller_notify: dict[int, list[str]] = {}
    for key in list(CATALOG.keys()):
        item = CATALOG.get(key)
        if not item:
            continue
        alive_accounts = []
        for acc in item.get("accounts", []):
            session_str, _ = _parse_account_secret(acc.get("secret", ""))
            if not session_str:
                alive_accounts.append(acc)   # нет сессии для проверки (например без неё добавлено вручную) — не трогаем
                continue
            checked += 1
            ok = await check_session_alive(session_str)
            if ok:
                alive_accounts.append(acc)
            else:
                removed += 1
                dead_report.append(f"{flag_emoji(country_info(acc.get('phone','')).get('iso',''))} {acc.get('phone','?')} ({item['title']})")
                seller_id = acc.get("seller_id")
                if seller_id:
                    seller_notify.setdefault(int(seller_id), []).append(acc.get("phone", "?"))
            await asyncio.sleep(1.2)   # не долбим Telegram пачкой запросов подряд
        item["accounts"] = alive_accounts
        if not item["accounts"]:
            del CATALOG[key]
    if removed or notify_always:
        await save_data()
        text = f"🩺 <b>Проверка сессий завершена</b>\nПроверено: {checked} • Убрано мёртвых: {removed}"
        if dead_report:
            text += "\n\n" + "\n".join(dead_report[:30])
            if len(dead_report) > 30:
                text += f"\n…и ещё {len(dead_report) - 30}"
        await notify_owner(bot_instance, text)
    if bot_instance:
        for seller_id, phones in seller_notify.items():
            try:
                await bot_instance.send_message(
                    seller_id,
                    "⚠️ <b>Твой аккаунт снят с продажи</b>\n" + "\n".join(phones) +
                    "\n\nСессия бота на нём больше не активна (похоже, ты сам вышел из неё в Telegram). "
                    "Если это ошибка — выставь аккаунт заново кнопкой «Продать аккаунт».",
                    parse_mode="HTML",
                )
            except Exception:
                pass
    return checked, removed


async def health_check_loop(bot_instance: Bot | None) -> None:
    await asyncio.sleep(120)   # не сразу при старте
    while True:
        try:
            await health_check_all(bot_instance, notify_always=False)
        except Exception as e:
            print(f"health_check error: {e}")
        await asyncio.sleep(SESSION_CHECK_INTERVAL_SEC)


async def usdt_poll_loop(bot_instance: Bot | None) -> None:
    await asyncio.sleep(5)
    while True:
        delay = 10
        try:
            if PENDING_USDT:                                # без ожидающих платежей API не дёргаем
                await usdt_poll_once(bot_instance)
        except Exception as e:
            print(f"USDT poll error: {e}")
            delay = 20
        await asyncio.sleep(delay)


# ───────────────────────── Клавиатуры ─────────────────────────

def _format_user_label(user) -> str:
    if not user:
        return "друг"
    if getattr(user, "username", None):
        return f"@{html.escape(user.username)}"
    full_name = " ".join(
        part for part in (getattr(user, "first_name", None), getattr(user, "last_name", None)) if part
    ).strip()
    return html.escape(full_name) if full_name else "друг"


def get_welcome_text(user=None) -> str:
    return (
        f"🔷 <b>Привет, {_format_user_label(user)}!</b>\n\n"
        "<b>RIFT</b> — биржа Telegram: аккаунты, NFT-подарки, редкие юзернеймы, каналы/группы и услуги.\n\n"
        "Покупай и продавай напрямую у других пользователей — сделка защищена: деньги покупателя "
        "хранятся на площадке, пока он не подтвердит получение. Общение с продавцом и оформление лотов — "
        "прямо в приложении, без переписки с ботом.\n\n"
        "Жми «Каталог», чтобы посмотреть лоты, или «Продать», чтобы выставить свой."
    )


WELCOME_BANNER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "welcome_banner.jpg")
_welcome_banner_file_id: str = ""


async def show_welcome(msg: Message, user) -> None:
    """Приветствие: баннер-картинка + текст + меню. Если файла баннера нет — просто текст."""
    global _welcome_banner_file_id
    kb = main_menu_keyboard(user.id)
    text = get_welcome_text(user)
    if os.path.isfile(WELCOME_BANNER_PATH):
        try:
            photo = _welcome_banner_file_id or FSInputFile(WELCOME_BANNER_PATH)
            sent = await msg.answer_photo(photo, caption=text, parse_mode="HTML", reply_markup=kb)
            if sent.photo:
                _welcome_banner_file_id = sent.photo[-1].file_id  # дальше Telegram берёт картинку из кэша, без реаплоада
            return
        except Exception as e:
            print(f"welcome banner error: {e}")
            _welcome_banner_file_id = ""
    await msg.answer(text, parse_mode="HTML", reply_markup=kb)


def app_btn(text: str, page: str) -> InlineKeyboardButton | None:
    """Кнопка открывает мини-апп сразу на нужной вкладке (shop, profile, deposit, reviews, orders, chats, leaders, faq, help)."""
    if WEBAPP_URL:
        sep = "&" if "?" in WEBAPP_URL else "?"
        return InlineKeyboardButton(text=text, web_app=WebAppInfo(url=f"{WEBAPP_URL}{sep}v={WEBAPP_VER}&page={page}"))
    fallback = {"shop": "menu_catalog", "profile": "menu_profile", "deposit": "menu_deposit", "faq": "menu_rules"}
    if page in fallback:
        return InlineKeyboardButton(text=text, callback_data=fallback[page])
    if page == "reviews":
        return InlineKeyboardButton(text=text, url=REVIEWS_CHANNEL_URL)
    if page == "help":
        return InlineKeyboardButton(text=text, url=f"https://t.me/{SUPPORT_USERNAME}")
    return None   # без WEBAPP_URL этих кнопок нет (заказы, рулетка, лидеры)


def main_menu_keyboard(user_id: int) -> InlineKeyboardMarkup:
    rows = [
        [app_btn("🛒 КАТАЛОГ / МАГАЗИН", "shop")],
        [app_btn("📤 Продать", "sell") or InlineKeyboardButton(text="📤 Продать", callback_data="sell_start")],
        [app_btn("👤 Профиль", "profile"), app_btn("💳 Пополнить", "deposit")],
        [app_btn("📦 Заказы", "orders"), app_btn("💬 Чаты", "chats")],
        [app_btn("🏆 Лидеры", "leaders"), app_btn("🆘 Поддержка", "help")],
        [app_btn("❓ FAQ", "faq")],
    ]
    rows = [[b for b in row if b] for row in rows]
    rows = [row for row in rows if row]
    if is_owner(user_id):
        rows.append([InlineKeyboardButton(text="👑 Панель владельца", callback_data="owner_panel")])
    elif is_admin(user_id):
        rows.append([InlineKeyboardButton(text="🛠 Админка", callback_data="staff_panel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _stock_rows() -> list[list[InlineKeyboardButton]]:
    return [
        [InlineKeyboardButton(
            text=f"➕ Залить в {item['title']} ({len(item.get('accounts', []))} шт.)",
            callback_data=f"staff_add:{key}",
        )]
        for key, item in CATALOG.items()
    ]


def panel_keyboard(owner: bool) -> InlineKeyboardMarkup:
    # Ручное «залить аккаунты сам» и «войти по номеру» убраны — теперь продавцы сами
    # выставляют аккаунты через мини-апп (/start sell), ручной стаф-аплоад больше не нужен.
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="📦 Позиции / удаление", callback_data="pos_list"),
            InlineKeyboardButton(text="📁 Новая позиция", callback_data="owner_new_cat"),
        ],
    ]
    staged_total = sum(len(v) for v in STAGED_ACCOUNTS.values())
    if staged_total:
        rows.append([InlineKeyboardButton(text=f"📤 Выложить черновик ({staged_total} шт.)", callback_data="owner_publish")])
    if owner:
        rows += [
            [InlineKeyboardButton(text="📈 Статистика", callback_data="owner_stats"),
             InlineKeyboardButton(text="🎟 Промокоды", callback_data="owner_promos")],
            [InlineKeyboardButton(text="📢 Рассылка", callback_data="owner_bcast"),
             InlineKeyboardButton(text="📜 Журнал действий", callback_data="owner_log")],
            [InlineKeyboardButton(text="💰 Выдать баланс", callback_data="owner_give_bal"),
             InlineKeyboardButton(text="🔎 Баланс по ID", callback_data="staff_check_bal")],
            [InlineKeyboardButton(text="🛡 Админы", callback_data="owner_admins"),
             InlineKeyboardButton(text="📣 Подписка на канал", callback_data="owner_sub")],
            [InlineKeyboardButton(
                text="📨 Пост «Товар пополнен»" + (f" ({sum(e['n'] for e in RESTOCK_PENDING.values())} нов.)" if RESTOCK_PENDING else ""),
                callback_data="owner_post")],
            [InlineKeyboardButton(
                text=("🛠 Тех. работы: 🔴 ВКЛ (выключить)" if MAINTENANCE else "🛠 Тех. работы: выключены"),
                callback_data="maint_toggle")],
            [InlineKeyboardButton(text="🩺 Проверить сессии сейчас", callback_data="health_check")],
            [InlineKeyboardButton(text="🏆 Лидеры (витрина)", callback_data="lb_menu")],
            [InlineKeyboardButton(
                text=("💳 Реквизиты СБП: " + (CARD_REQUISITES[:20] if CARD_REQUISITES else "не заданы")),
                callback_data="card_req_set")],
            [InlineKeyboardButton(
                text=("🎁 Приём подарками: 🟢 " + GIFT_ACCOUNT_PHONE if GIFT_ACCOUNT_SESSION else "🎁 Приём подарками: не подключено"),
                callback_data="gift_acc_menu")],
        ]
    else:
        rows.append([InlineKeyboardButton(text="🔎 Баланс по ID", callback_data="staff_check_bal")])
    rows.append([InlineKeyboardButton(text="⬅️ В меню", callback_data="back_main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def owner_panel_keyboard() -> InlineKeyboardMarkup:
    return panel_keyboard(True)


def admin_panel_keyboard() -> InlineKeyboardMarkup:
    return panel_keyboard(False)


def panel_text(owner: bool) -> str:
    buyers = sum(1 for v in PURCHASE_HISTORY.values() if v)
    total_stock = sum(len(v.get("accounts", [])) for v in CATALOG.values())
    # распределение: СБ / без СБ  ×  дешёвые / дорогие (по цене, само)
    cat = {"0": [0, 0], "1": [0, 0], "n": [0, 0]}
    by_country: dict[tuple[str, str], int] = {}
    for v in CATALOG.values():
        for a in v.get("accounts", []):
            k = "0" if a.get("sb") is False else "1" if a.get("sb") is True else "n"
            price = float(a.get("price_rub") or v["price_rub"])
            cat[k][0 if price <= PRICE_SPLIT else 1] += 1
            ci = country_info(a.get("phone", ""))
            by_country[(ci["iso"], ci["name"])] = by_country.get((ci["iso"], ci["name"]), 0) + 1
    lines = [
        "👑 <b>Панель владельца</b>" if owner else "🛠 <b>Админка</b>",
        "━━━━━━━━━━━━━━━",
        f"📊 Продано: <b>{TOTAL_SOLD_COUNT}</b>  •  В наличии: <b>{total_stock}</b>",
    ]
    staged_total = sum(len(v) for v in STAGED_ACCOUNTS.values())
    if staged_total:
        lines.append(f"📝 В черновике (не видно покупателям): <b>{staged_total}</b> шт. — жми «Выложить черновик»")
    if owner:
        lines.append(f"👥 Покупателей: <b>{buyers}</b>  •  Админов: <b>{len(ADMIN_IDS)}</b>")
        lines.append(f"💸 Комиссия с P2P-продаж (всего): <b>{PLATFORM_REVENUE_RUB:.2f} ₽</b> — падает тебе на баланс сразу при продаже")
        lines.append("📣 Подписка: " + (f"<b>{html.escape(REQ_CHANNEL['title'])}</b>" if REQ_CHANNEL else "выключена"))
        if MAINTENANCE:
            lines.append("🛠 <b>Тех. работы включены — бот и магазин видишь только ты.</b>")
    lines += [
        "",
        "🗂 <b>Распределение</b>",
        f"✅ Без СБ: <b>{sum(cat['0'])}</b>  (дешёвых {cat['0'][0]} • дорогих {cat['0'][1]})",
        f"⚠️ С СБ: <b>{sum(cat['1'])}</b>  (дешёвых {cat['1'][0]} • дорогих {cat['1'][1]})",
    ]
    if sum(cat["n"]):
        lines.append(f"❔ Без отметки: <b>{sum(cat['n'])}</b>")
    lines.append(f"<i>Дешёвые — до {PRICE_SPLIT:.0f} ₽, дорогие — дороже. Распределяется по цене само.</i>")
    lines += ["", "📦 <b>Позиции</b>"]
    if not CATALOG:
        lines.append("— пока нет, создай через «Новая позиция»")
    else:
        for k, v in sorted(CATALOG.items(), key=lambda kv: float(kv[1]["price_rub"])):
            cnt = len(v.get("accounts", []))
            lines.append(f"{'🟢' if cnt else '🔴'} <b>{html.escape(v['title'])}</b> — <b>{cnt} шт.</b> • {v['price_rub']:.0f} ₽")
    if by_country:
        lines += ["", "🌍 <b>Страны</b>"]
        lines.append("  ".join(f"{flag_emoji(i)} {n} ×{c}" for (i, n), c in sorted(by_country.items(), key=lambda x: -x[1])))
    lines += ["━━━━━━━━━━━━━━━", "➕ <b>Как добавить:</b> «Добавить аккаунты» → тип (СБ / без СБ) → позиция → отправь список",
              "🗑 <b>Как удалить:</b> «Позиции / удаление» → выбери позицию",
              "<i>Проданный аккаунт сам удаляется со склада.</i>"]
    if owner:
        lines += ["", "🔑 Код вручную: <code>/code ID КОД</code>",
                  "💬 Ответ в поддержку: реплаем или <code>/reply ID текст</code>"]
    return "\n".join(lines)


def catalog_items_keyboard() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for key, item in sorted(CATALOG.items(), key=lambda kv: float(kv[1]["price_rub"])):
        cnt = len(item.get("accounts", []))
        if cnt > 0:
            rows.append([InlineKeyboardButton(
                text=f"{item['title']} — {item['price_rub']:.0f} ₽ ({cnt} шт.)",
                callback_data=f"item_view:{key}",
            )])
    rows.append([InlineKeyboardButton(text="⬅️ В меню", callback_data="back_main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def item_view_keyboard(key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Купить за ₽", callback_data=f"buy_acc:{key}")],
        [InlineKeyboardButton(text="⬅️ В каталог", callback_data="menu_catalog")],
    ])


def issued_account_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📩 Получить / запросить код входа", callback_data="req_code")],
        [InlineKeyboardButton(text="⬅️ В меню", callback_data="back_main")],
    ])


def deposit_choice_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="⭐ Звёзды → ₽", callback_data="dep_method:stars"),
            InlineKeyboardButton(text="💎 USDT → ₽", callback_data="dep_method:usdt"),
        ],
        [InlineKeyboardButton(text="⬅️ В меню", callback_data="back_main")],
    ])


def back_main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🆘 Поддержка", url=f"https://t.me/{SUPPORT_USERNAME}")],
        [InlineKeyboardButton(text="⬅️ В меню", callback_data="back_main")],
    ])


if not BOT_TOKEN:
    print("ВНИМАНИЕ: BOT_TOKEN не задан в переменных окружения.")

bot = Bot(token=BOT_TOKEN) if BOT_TOKEN else None
dp = Dispatcher()


# ───────────────────────── Обязательная подписка на канал ─────────────────────────

def channel_public() -> dict:
    return {"title": (REQ_CHANNEL or {}).get("title", ""), "link": (REQ_CHANNEL or {}).get("link", "")}


async def is_subscribed(uid: int, force: bool = False) -> bool:
    """True, если подписка не требуется или человек подписан. Владелец и админы проходят всегда."""
    global _SUB_WARNED
    ch = REQ_CHANNEL
    if not ch or not bot or is_admin(uid):
        return True
    now = time.time()
    cached = SUB_CACHE.get(uid)
    if cached and not force and now - cached[0] < (120 if cached[1] else 5):
        return cached[1]
    try:
        m = await bot.get_chat_member(ch["id"], uid)
        ok = m.status in ("member", "administrator", "creator") or (m.status == "restricted" and bool(getattr(m, "is_member", False)))
    except Exception as e:
        print(f"sub check error: {e}")
        if now - _SUB_WARNED > 1800:                      # не блокируем людей, если бот потерял права, но предупреждаем владельца
            _SUB_WARNED = now
            await notify_owner(bot, "⚠️ Не могу проверить подписку: бот должен быть <b>администратором канала</b>. Пока проверка отключена.")
        return True
    SUB_CACHE[uid] = (now, ok)
    return ok


async def send_gate(event) -> None:
    ch = REQ_CHANNEL or {}
    rows = []
    if ch.get("link"):
        rows.append([InlineKeyboardButton(text="📣 Подписаться на канал", url=ch["link"])])
    rows.append([InlineKeyboardButton(text="✅ Я подписался", callback_data="sub_check")])
    text = (
        "🔒 <b>Сначала подпишись на канал</b>\n\n"
        f"Чтобы пользоваться RIFT, нужно быть подписанным на канал <b>{html.escape(ch.get('title') or 'RIFT')}</b>.\n"
        "Нажми «Подписаться», затем «Я подписался»."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    if isinstance(event, CallbackQuery):
        await event.answer("Сначала подпишись на канал", show_alert=True)
        if event.message:
            await event.message.answer(text, parse_mode="HTML", reply_markup=kb)
    else:
        await event.answer(text, parse_mode="HTML", reply_markup=kb)


class MaintenanceGate(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if not MAINTENANCE or user is None or is_owner(user.id):
            return await handler(event, data)
        text = "🛠 <b>Ведутся технические работы.</b>\nЗагляните чуть позже."
        if isinstance(event, CallbackQuery):
            await event.answer("Ведутся технические работы", show_alert=True)
            return None
        if isinstance(event, Message):
            await event.answer(text, parse_mode="HTML")
        return None


class SubGate(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if not REQ_CHANNEL or user is None or is_admin(user.id):
            return await handler(event, data)
        if isinstance(event, Message) and event.successful_payment:     # оплата звёздами не блокируется
            return await handler(event, data)
        if isinstance(event, CallbackQuery) and event.data == "sub_check":
            return await handler(event, data)
        if await is_subscribed(user.id):
            return await handler(event, data)
        if isinstance(event, Message) and (event.text or "").startswith("/start"):   # реферал запоминаем, даже если ещё не подписан
            parts = (event.text or "").split(maxsplit=1)
            arg = parts[1] if len(parts) > 1 else ""
            ref = int(arg[4:]) if arg.startswith("ref_") and arg[4:].isdigit() else None
            await register_user(user.id, who(user), ref)
        await send_gate(event)
        return None


dp.message.outer_middleware(MaintenanceGate())
dp.callback_query.outer_middleware(MaintenanceGate())
dp.message.outer_middleware(SubGate())
dp.callback_query.outer_middleware(SubGate())


# ───────────────────────── Хендлеры бота ─────────────────────────

@dp.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject):
    WAITING_INPUT.pop(message.from_user.id, None)
    arg = command.args or ""
    ref = int(arg[4:]) if arg.startswith("ref_") and arg[4:].isdigit() else None
    await register_user(message.from_user.id, who(message.from_user), ref)
    if arg == "sell":
        uid = message.from_user.id
        if not TG_API_ID or not TG_API_HASH:
            await message.answer("Продажа временно недоступна — владелец ещё не настроил бота.")
            return
        WAITING_INPUT[uid] = "sell_phone"
        await message.answer(
            "📤 <b>Продать аккаунт</b>\n\n"
            f"Это биржа — ты сам выставляешь свои аккаунты, площадка берёт {MARKET_FEE_PCT:.0f}% комиссии с продажи, остальное идёт на твой «баланс с продаж».\n\n"
            "Никаких файлов сессий/tdata присылать не нужно — бот сам зайдёт на аккаунт по коду.\n\n"
            "Напиши номер телефона аккаунта в международном формате, например:\n<code>+79991234567</code>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Отмена", callback_data="phone_cancel")]]),
        )
        return
    if arg.startswith("lot_") and arg[4:]:
        lot_id = arg[4:]
        if WEBAPP_URL:
            sep = "&" if "?" in WEBAPP_URL else "?"
            kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
                text="🔍 Открыть лот",
                web_app=WebAppInfo(url=f"{WEBAPP_URL}{sep}v={WEBAPP_VER}&page=shop&lot={lot_id}"),
            )]])
            await message.answer("Жми, чтобы открыть этот лот в RIFT:", reply_markup=kb)
        else:
            await show_welcome(message, message.from_user)
        return
    await show_welcome(message, message.from_user)


@dp.message(Command("code"))
async def cmd_code(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3 or not parts[1].isdigit():
        await message.answer("Формат: <code>/code USER_ID КОД</code>", parse_mode="HTML")
        return

    uid = int(parts[1])
    code = parts[2].strip()
    for rec in reversed(PURCHASE_HISTORY.get(uid, [])):
        if isinstance(rec, dict) and not rec.get("code"):
            rec["code"] = code
            break
    if LAST_ISSUED_ACCOUNT.get(uid):
        LAST_ISSUED_ACCOUNT[uid]["code"] = code
    await save_data()

    acc = LAST_ISSUED_ACCOUNT.get(uid) or {}
    phone = acc.get("phone", "")
    two_fa = acc.get("two_fa") or ""
    phone_line = f"\n<b>Номер:</b> <code>{phone}</code>" if phone else ""
    two_fa_line = f"\n🔐 <b>2FA:</b> <code>{two_fa}</code>" if two_fa else ""

    await message.bot.send_message(
        chat_id=uid,
        text=f"🔑 <b>Код входа:</b> <code>{code}</code>{phone_line}{two_fa_line}",
        parse_mode="HTML",
    )
    await log_action(message.bot, message.from_user.id, who(message.from_user), f"отправил код пользователю <code>{uid}</code>")
    await message.answer(f"✅ Код <code>{code}</code> отправлен <code>{uid}</code>", parse_mode="HTML")


@dp.message(Command("stats"))
async def cmd_stats(message: Message):
    """Сводка по площадке для владельца: оборот, комиссия, топ категорий, споры, новые продавцы."""
    if not is_owner(message.from_user.id):
        return
    now = int(time.time())
    day_ago, week_ago = now - 86400, now - 7 * 86400

    def done_orders():
        return [o for o in ESCROW_ORDERS.values() if o.get("status") == "done"]

    all_done = done_orders()
    rev_all = sum(float(o.get("commission") or 0) for o in all_done)
    rev_day = sum(float(o.get("commission") or 0) for o in all_done if o.get("ts", 0) >= day_ago)
    rev_week = sum(float(o.get("commission") or 0) for o in all_done if o.get("ts", 0) >= week_ago)
    turnover_all = sum(float(o.get("price_rub") or 0) for o in all_done)

    cat_counts: dict[str, int] = {}
    for o in all_done:
        cat_counts[o.get("category", "—")] = cat_counts.get(o.get("category", "—"), 0) + 1
    top_cats = sorted(cat_counts.items(), key=lambda x: -x[1])[:5]
    top_cats_text = "\n".join(f"  • {CATEGORY_LABELS.get(c, c)}: {n}" for c, n in top_cats) or "  —"

    open_disputes = sum(1 for o in ESCROW_ORDERS.values() if o.get("disputed") and o.get("status") == "pending_transfer")
    pending_orders = sum(1 for o in ESCROW_ORDERS.values() if o.get("status") == "pending_transfer")
    new_sellers_week = len({it.get("seller_id") for it in MARKET_LISTINGS.values() if it.get("ts", 0) >= week_ago and it.get("seller_id")})
    open_reports = sum(1 for r in SELLER_REPORTS if r.get("status") == "open")

    await message.answer(
        "📊 <b>Статистика RIFT</b>\n\n"
        f"Комиссия площадки: сегодня <b>{rev_day:.0f} ₽</b> · неделя <b>{rev_week:.0f} ₽</b> · всего <b>{rev_all:.0f} ₽</b>\n"
        f"Оборот по бирже (завершённые сделки): <b>{turnover_all:.0f} ₽</b>\n\n"
        f"<b>Топ категорий по сделкам:</b>\n{top_cats_text}\n\n"
        f"⚠️ Открытых споров: <b>{open_disputes}</b>\n"
        f"⏳ Сделок в ожидании передачи: <b>{pending_orders}</b>\n"
        f"🚩 Непросмотренных жалоб на продавцов: <b>{open_reports}</b>\n"
        f"🆕 Новых продавцов за неделю: <b>{new_sellers_week}</b>",
        parse_mode="HTML",
    )


@dp.message(Command("modchat"))
async def cmd_modchat(message: Message):
    """Модератор читает переписку покупатель↔продавец по спорному заказу."""
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Формат: <code>/modchat ORDER_ID</code>", parse_mode="HTML")
        return
    oid = parts[1].strip()
    tid = f"o{oid}"
    t = CHAT_THREADS.get(tid)
    if not t:
        await message.answer("Чат по этому заказу не найден")
        return
    o = ESCROW_ORDERS.get(oid, {})
    buyer_id, seller_id = o.get("buyer_id"), o.get("seller_id")

    def label(from_uid):
        if from_uid == 0:
            return "👮 Модератор"
        if from_uid == buyer_id:
            return f"Покупатель ({USER_NAMES.get(from_uid, from_uid)})"
        if from_uid == seller_id:
            return f"Продавец ({USER_NAMES.get(from_uid, from_uid)})"
        return str(from_uid)

    lines = [f"{label(m.get('from'))}: {m.get('text', '')}" for m in t.get("messages", [])[-40:]]
    text = "\n".join(lines) or "Сообщений пока нет"
    await message.answer(f"💬 <b>Переписка по заказу {html.escape(oid)}:</b>\n\n{html.escape(text)[:3800]}", parse_mode="HTML")


@dp.message(Command("modsay"))
async def cmd_modsay(message: Message):
    """Модератор пишет сообщение от своего имени прямо в чат покупателя и продавца."""
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await message.answer("Формат: <code>/modsay ORDER_ID текст</code>", parse_mode="HTML")
        return
    oid, text = parts[1].strip(), parts[2].strip()
    tid = f"o{oid}"
    t = CHAT_THREADS.get(tid)
    if not t:
        await message.answer("Чат по этому заказу не найден")
        return
    t.setdefault("messages", []).append({"from": 0, "text": f"👮 {text}", "ts": int(time.time()), "system": True})
    await save_data()
    await message.answer("✅ Отправлено в чат по заказу")


@dp.message(Command("reply"))
async def cmd_reply(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3 or not parts[1].isdigit():
        await message.answer("Формат: <code>/reply USER_ID текст</code>\nИли просто ответь реплаем на сообщение «💬 Поддержка».", parse_mode="HTML")
        return
    await support_reply(message.bot, int(parts[1]), parts[2].strip())
    await log_action(message.bot, message.from_user.id, who(message.from_user), f"ответил в поддержке <code>{int(parts[1])}</code>: {html.escape(parts[2].strip()[:80])}")
    await message.answer("✅ Ответ отправлен")


@dp.pre_checkout_query()
async def on_pre_checkout(pre_checkout_query: PreCheckoutQuery):
    await pre_checkout_query.answer(ok=True)


@dp.message(F.successful_payment)
async def on_successful_payment(message: Message):
    sp = message.successful_payment
    uid = message.from_user.id
    stars_paid = int(sp.total_amount or 0)
    rub_add = round(stars_paid * RUB_PER_STAR, 2)
    tx_add(uid, "dep_stars", rub_add, f"{stars_paid} ⭐")
    USER_NAMES[uid] = who(message.from_user)
    new_bal = await add_rub_balance(uid, rub_add)
    await message.answer(
        f"✅ Оплачено <b>{stars_paid} ⭐</b>! Начислено <b>+{rub_add:.2f} ₽</b>.\n"
        f"Текущий баланс: <b>{new_bal:.2f} ₽</b>.",
        parse_mode="HTML",
        reply_markup=main_menu_keyboard(uid),
    )
    await notify_owner(
        message.bot,
        f"⭐ Оплата звёздами от <code>{uid}</code>: {stars_paid} ⭐ -> +{rub_add:.2f} ₽ (баланс: {new_bal:.2f} ₽)",
    )


@dp.callback_query(F.data == "back_main")
async def cb_back_main(callback: CallbackQuery):
    WAITING_INPUT.pop(callback.from_user.id, None)
    try:
        if callback.message.photo:
            raise ValueError("photo message, can't edit as text")
        await callback.message.edit_text(
            get_welcome_text(callback.from_user),
            parse_mode="HTML",
            reply_markup=main_menu_keyboard(callback.from_user.id),
        )
    except Exception:
        try:
            await callback.message.delete()
        except Exception:
            pass
        await show_welcome(callback.message, callback.from_user)
    await callback.answer()


@dp.callback_query(F.data == "menu_rules")
async def cb_menu_rules(callback: CallbackQuery):
    await callback.message.edit_text(
        "📜 <b>Правила магазина</b>\n\n"
        "1. Проверяйте аккаунты сразу после выдачи.\n"
        "2. Пополнение звёздами и USDT зачисляется на ваш личный баланс в ₽.\n"
        f"3. По всем вопросам обращайтесь в поддержку: @{SUPPORT_USERNAME}",
        parse_mode="HTML",
        reply_markup=back_main_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data == "owner_panel")
async def cb_owner_panel(callback: CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer("Только для владельца", show_alert=True)
        return
    WAITING_INPUT.pop(callback.from_user.id, None)
    await callback.message.edit_text(panel_text(True), parse_mode="HTML", reply_markup=panel_keyboard(True))
    await callback.answer()


@dp.callback_query(F.data == "staff_panel")
async def cb_staff_panel(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    WAITING_INPUT.pop(callback.from_user.id, None)
    await callback.message.edit_text(panel_text(False), parse_mode="HTML", reply_markup=panel_keyboard(False))
    await callback.answer()


async def _owner_prompt(callback: CallbackQuery, state: str, text: str):
    if not is_owner(callback.from_user.id):
        await callback.answer("Только для владельца", show_alert=True)
        return
    WAITING_INPUT[callback.from_user.id] = state
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=back_main_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "owner_new_cat")
async def cb_owner_new_cat(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    WAITING_INPUT[callback.from_user.id] = "owner_new_cat"
    await callback.message.edit_text(
        "📁 <b>Новая позиция</b>\n\n"
        "Это группа с ценой по умолчанию. У отдельного аккаунта можно указать свою цену.\n\n"
        "Формат: <code>ключ|Название|Цена_в_рублях|Описание</code>\n"
        "Пример: <code>main|Telegram-аккаунты|60|Выдача за секунды</code>\n\n"
        "⚠️ Ключ должен быть новым — если впишешь ключ уже существующей позиции, бот откажет, а не заменит её.",
        parse_mode="HTML",
        reply_markup=back_main_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data == "owner_give_bal")
async def cb_owner_give_bal(callback: CallbackQuery):
    await _owner_prompt(
        callback, "owner_give_bal",
        "💰 <b>Выдача баланса (в ₽)</b>\n\nФормат: <code>USER_ID СУММА_РУБЛЕЙ</code>\nПример: <code>123456789 500</code>",
    )


def _owner_only(callback: CallbackQuery) -> bool:
    return is_owner(callback.from_user.id)


@dp.callback_query(F.data == "owner_stats")
async def cb_owner_stats(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    await callback.message.edit_text(
        stats_text(), parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("🔄 Обновить", "owner_stats")], [_btn("⬅️ Назад", "owner_panel")]]),
    )
    await callback.answer()


LB_TITLE = {"buyers": "Покупатели", "donors": "Донаты"}


def lb_menu_text_kb(kind: str) -> tuple[str, InlineKeyboardMarkup]:
    fake_items = FAKE_LEADERS.get(kind) or []

    if kind == "buyers":
        merged = []
        for u, recs in PURCHASE_HISTORY.items():
            rr = [r for r in recs if isinstance(r, dict)]
            if rr:
                merged.append({"name": USER_NAMES.get(u, "Покупатель"), "buys": len(rr),
                                "spent": round(sum(float(r.get("price_rub") or 0) for r in rr), 2), "fake": False})
        merged += [{**f, "fake": True} for f in fake_items]
        merged.sort(key=lambda x: (-int(x.get("buys") or 0), -float(x.get("spent") or 0)))
        top_lines = [f"{i + 1}. {'🔧 ' if x['fake'] else ''}{html.escape(x.get('name', ''))} — "
                     f"{int(x.get('buys') or 0)} покупок, {float(x.get('spent') or 0):.0f} ₽" for i, x in enumerate(merged[:10])]
    else:
        merged = [{"name": USER_NAMES.get(u, "Покупатель"), "dep": v, "fake": False} for u, v in DEPOSITED.items() if v > 0]
        merged += [{**f, "fake": True} for f in fake_items]
        merged.sort(key=lambda x: -float(x.get("dep") or 0))
        top_lines = [f"{i + 1}. {'🔧 ' if x['fake'] else ''}{html.escape(x.get('name', ''))} — "
                     f"{float(x.get('dep') or 0):.0f} ₽" for i, x in enumerate(merged[:10])]

    rows = []
    edit_lines = []
    for i, f in enumerate(fake_items):
        if kind == "buyers":
            edit_lines.append(f"{i + 1}. {html.escape(f.get('name', ''))} — {int(f.get('buys') or 0)} покупок, {float(f.get('spent') or 0):.0f} ₽")
        else:
            edit_lines.append(f"{i + 1}. {html.escape(f.get('name', ''))} — {float(f.get('dep') or 0):.0f} ₽")
        rows.append([_btn(f"✏️ №{i + 1}", f"lb_edit:{kind}:{i}"), _btn(f"🗑 №{i + 1}", f"lb_del:{kind}:{i}")])

    text = (
        f"🏆 <b>Лидеры — {LB_TITLE[kind]}</b>\n\n"
        "👀 <b>Сейчас в таблице</b> (топ-10, как видят покупатели):\n"
        + ("\n".join(top_lines) if top_lines else "Пусто.")
        + "\n<i>🔧 — вручную добавленная запись</i>\n\n"
        "✏️/🗑 <b>Твои ручные записи</b> — жми, чтобы изменить или удалить:\n"
        + ("\n".join(edit_lines) if edit_lines else "Пока ни одной ручной записи нет.")
    )
    rows.append([_btn("➕ Добавить запись", f"lb_add:{kind}")])
    other = "donors" if kind == "buyers" else "buyers"
    rows.append([_btn(f"↔️ К разделу «{LB_TITLE[other]}»", f"lb_view:{other}")])
    rows.append([_btn("⬅️ В панель", "owner_panel")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@dp.callback_query(F.data == "lb_menu")
async def cb_lb_menu(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    text, kb = lb_menu_text_kb("buyers")
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()


@dp.callback_query(F.data.startswith("lb_view:"))
async def cb_lb_view(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    kind = callback.data.split(":", 1)[1]
    text, kb = lb_menu_text_kb(kind)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()


@dp.callback_query(F.data.startswith("lb_del:"))
async def cb_lb_del(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    _, kind, idx_s = callback.data.split(":")
    idx = int(idx_s)
    lst = FAKE_LEADERS.get(kind) or []
    if 0 <= idx < len(lst):
        removed = lst.pop(idx)
        await save_data()
        await callback.answer(f"Удалено: {removed.get('name', '')}")
    else:
        await callback.answer("Уже удалено")
    text, kb = lb_menu_text_kb(kind)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)


@dp.callback_query(F.data.startswith("lb_add:"))
async def cb_lb_add(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    kind = callback.data.split(":", 1)[1]
    uid = callback.from_user.id
    WAITING_INPUT[uid] = f"lb_add:{kind}"
    if kind == "buyers":
        hint = "Формат: <code>Имя | кол-во покупок | сумма в ₽</code>\nНапример: <code>Алексей К. | 7 | 4200</code>"
    else:
        hint = "Формат: <code>Имя | сумма в ₽</code>\nНапример: <code>Алексей К. | 3500</code>"
    await callback.message.edit_text(
        f"➕ <b>Новая запись — {LB_TITLE[kind]}</b>\n\n{hint}",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ Отмена", f"lb_view:{kind}")]]),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("lb_edit:"))
async def cb_lb_edit(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    _, kind, idx_s = callback.data.split(":")
    idx = int(idx_s)
    uid = callback.from_user.id
    lst = FAKE_LEADERS.get(kind) or []
    if not (0 <= idx < len(lst)):
        await callback.answer("Запись не найдена (уже удалена?)", show_alert=True)
        text, kb = lb_menu_text_kb(kind)
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
        return
    f = lst[idx]
    WAITING_INPUT[uid] = f"lb_edit:{kind}:{idx}"
    if kind == "buyers":
        hint = "Формат: <code>Имя | кол-во покупок | сумма в ₽</code>"
        current = f"{f.get('name', '')} | {int(f.get('buys') or 0)} | {float(f.get('spent') or 0):.0f}"
    else:
        hint = "Формат: <code>Имя | сумма в ₽</code>"
        current = f"{f.get('name', '')} | {float(f.get('dep') or 0):.0f}"
    await callback.message.edit_text(
        f"✏️ <b>Изменить запись — {LB_TITLE[kind]}</b>\n\n"
        f"Сейчас: <code>{html.escape(current)}</code>\n\n{hint}\nПришли новые данные тем же форматом — заменю.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ Отмена", f"lb_view:{kind}")]]),
    )
    await callback.answer()


@dp.callback_query(F.data == "owner_promos")
async def cb_owner_promos(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    WAITING_INPUT.pop(callback.from_user.id, None)
    rows = [[_btn(f"🗑 {c} • +{p['amount']:.0f} ₽ • {len(p['used'])}/{p['limit'] or '∞'}", f"promo_del:{c}")] for c, p in PROMOS.items()]
    rows += [[_btn("➕ Создать промокод", "promo_new")], [_btn("⬅️ Назад", "owner_panel")]]
    await callback.message.edit_text(
        "🎟 <b>Промокоды</b>\n\nНажми на промокод, чтобы удалить его." if PROMOS else "🎟 <b>Промокоды</b>\n\nПока нет ни одного.",
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@dp.callback_query(F.data == "promo_new")
async def cb_promo_new(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    WAITING_INPUT[callback.from_user.id] = "promo_new"
    await callback.message.edit_text(
        "🎟 <b>Новый промокод</b>\n\nФормат: <code>КОД|сумма|лимит</code>\n"
        "Лимит — сколько человек могут использовать (0 — без лимита). Один человек — один раз.\n"
        "Пример: <code>START|10|100</code>",
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ Отмена", "owner_promos")]]),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("promo_del:"))
async def cb_promo_del(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    PROMOS.pop(callback.data.split(":", 1)[1], None)
    await save_data()
    await callback.answer("Удалён")
    await cb_owner_promos(callback)


@dp.callback_query(F.data == "owner_bcast")
async def cb_owner_bcast(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    WAITING_INPUT[callback.from_user.id] = "bcast"
    await callback.message.edit_text(
        f"📢 <b>Рассылка</b>\n\nОтправь текст сообщения — покажу предпросмотр. Получателей: <b>{len(all_user_ids())}</b>.\n"
        "Можно использовать форматирование Telegram (жирный, ссылки).",
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ Отмена", "owner_panel")]]),
    )
    await callback.answer()


@dp.callback_query(F.data == "bcast_go")
async def cb_bcast_go(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    text = BCAST_PENDING.pop(callback.from_user.id, None)
    if not text:
        await callback.answer("Нет текста рассылки", show_alert=True)
        return
    asyncio.create_task(_run_broadcast(callback.bot, callback.from_user.id, text))
    await callback.message.edit_text("📢 Рассылка запущена. Пришлю отчёт, когда закончится.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ В панель", "owner_panel")]]))
    await callback.answer()


@dp.callback_query(F.data == "bcast_cancel")
async def cb_bcast_cancel(callback: CallbackQuery):
    BCAST_PENDING.pop(callback.from_user.id, None)
    WAITING_INPUT.pop(callback.from_user.id, None)
    await callback.message.edit_text("Рассылка отменена.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ В панель", "owner_panel")]]))
    await callback.answer()


# ───────────────────── Пост «Товар пополнен» в канал ─────────────────────
def restock_add(countries: dict) -> None:
    for (iso, name), c in countries.items():
        e = RESTOCK_PENDING.setdefault(iso or name, {"iso": iso, "name": name, "n": 0})
        e["n"] += c


def stock_batch() -> list[dict]:
    """Весь текущий склад по странам (для поста «по всему складу»)."""
    by: dict[tuple[str, str], int] = {}
    for v in CATALOG.values():
        for a in v.get("accounts", []):
            ci = country_info(a.get("phone", ""))
            by[(ci["iso"], ci["name"])] = by.get((ci["iso"], ci["name"]), 0) + 1
    return [{"iso": i, "name": n, "n": c} for (i, n), c in by.items()]


def restock_text(batch: list[dict]) -> str:
    lines = ["🔴 <b>Новое поступление в RIFT</b>", "", "Появились аккаунты:", ""]
    for e in sorted(batch, key=lambda x: -x["n"]):
        lines.append(f"{flag_emoji(e['iso'])} {html.escape(e['name'])} · <b>{e['n']}</b> шт.")
    total = sum(len(v.get("accounts", [])) for v in CATALOG.values())
    lines += ["", f"Сейчас на складе: <b>{total}</b> шт.", "Забирайте, пока не разобрали."]
    return "\n".join(lines)


def post_target():
    if POST_CHANNEL:
        return int(POST_CHANNEL) if re.fullmatch(r"-?\d+", POST_CHANNEL) else POST_CHANNEL
    return REQ_CHANNEL["id"] if REQ_CHANNEL else None


def shop_url() -> str:
    if not BOT_USERNAME:
        return ""
    return f"https://t.me/{BOT_USERNAME}/{MINIAPP_SHORT}" if MINIAPP_SHORT else f"https://t.me/{BOT_USERNAME}"


async def send_restock_post(bot_instance: Bot, batch: list[dict]) -> str | None:
    """None — отправлено, иначе текст ошибки."""
    global LIVE_POST
    target = post_target()
    if not target:
        return "Канал не выбран. Сначала включи «Подписка на канал» (там выбирается канал) или задай POST_CHANNEL."
    url = shop_url()
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Открыть магазин", url=url)]]) if url else None
    try:
        msg = await bot_instance.send_message(target, restock_text(batch), parse_mode="HTML", reply_markup=kb)
        LIVE_POST = {
            "chat_id": msg.chat.id,
            "message_id": msg.message_id,
            "countries": [{"iso": e["iso"], "name": e["name"]} for e in batch],
        }
        await save_data()
        return None
    except Exception as e:
        return f"Не получилось отправить: {e}\nПроверь, что бот — админ канала с правом публиковать сообщения."


def live_post_text(countries: list[dict]) -> tuple[str, bool]:
    """Пересчитывает текущий остаток по странам поста и возвращает (текст, всё_распродано)."""
    by: dict[str, int] = {}
    for v in CATALOG.values():
        for a in v.get("accounts", []):
            ci = country_info(a.get("phone", ""))
            by[ci["iso"]] = by.get(ci["iso"], 0) + 1
    lines = ["🔴 <b>Новое поступление в RIFT</b>", "", "Появились аккаунты:", ""]
    left_any = False
    for e in countries:
        n = by.get(e["iso"], 0)
        if n <= 0:
            continue
        left_any = True
        lines.append(f"{flag_emoji(e['iso'])} {html.escape(e['name'])} · <b>{n}</b> шт.")
    if not left_any:
        lines = ["🔴 <b>Новое поступление в RIFT</b>", "", "✅ Всё распродано — следите за новыми поступлениями!"]
    else:
        total = sum(len(v.get("accounts", [])) for v in CATALOG.values())
        lines += ["", f"Сейчас на складе: <b>{total}</b> шт.", "Забирайте, пока не разобрали."]
    return "\n".join(lines), not left_any


async def refresh_live_post() -> None:
    """Вызывается после каждой покупки: обновляет последний пост в канале, убирая раскупленное."""
    if not LIVE_POST or not bot:
        return
    try:
        text, _ = live_post_text(LIVE_POST.get("countries") or [])
        url = shop_url()
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Открыть магазин", url=url)]]) if url else None
        await bot.edit_message_text(
            chat_id=LIVE_POST["chat_id"], message_id=LIVE_POST["message_id"],
            text=text, parse_mode="HTML", reply_markup=kb,
        )
    except Exception:
        pass


def _post_kb(has_pending: bool) -> InlineKeyboardMarkup:
    rows = []
    if has_pending:
        rows.append([_btn("✅ Отправить пачку в канал", "post_send")])
        rows.append([_btn("🗑 Сбросить пачку", "post_clear")])
    rows.append([_btn("📦 Пост по всему складу", "post_all")])
    rows.append([_btn("⬅️ Назад", "owner_panel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.callback_query(F.data == "owner_post")
async def cb_owner_post(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    batch = list(RESTOCK_PENDING.values())
    target = "✅ канал выбран" if post_target() else "⚠️ канал не выбран (кнопка «Подписка на канал»)"
    btn = "кнопка откроет мини-апп" if MINIAPP_SHORT else "кнопка откроет бота (для мини-аппа задай MINIAPP_SHORT)"
    if batch:
        text = (f"📨 <b>Пост «Товар пополнен»</b>\n{target}; {btn}\n\n"
                f"Накопилось новых аккаунтов: <b>{sum(e['n'] for e in batch)}</b>. Так будет выглядеть пост:\n"
                f"━━━━━━━━━━\n{restock_text(batch)}")
    else:
        text = (f"📨 <b>Пост «Товар пополнен»</b>\n{target}; {btn}\n\n"
                "Новых аккаунтов в очереди нет. Добавляй аккаунты — они копятся в «пачку», потом отправляешь одним постом. "
                "Или отправь пост по всему складу.")
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=_post_kb(bool(batch)))
    await callback.answer()


async def _do_post(callback: CallbackQuery, batch: list[dict], clear: bool):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    if not batch:
        await callback.answer("Нечего отправлять", show_alert=True)
        return
    err = await send_restock_post(callback.bot, batch)
    if err:
        await callback.answer(err[:190], show_alert=True)
        return
    if clear:
        RESTOCK_PENDING.clear()
        await save_data()
    await callback.message.edit_text(
        "✅ <b>Пост отправлен в канал.</b>", parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ В панель", "owner_panel")]]),
    )
    await callback.answer("Отправлено")


@dp.callback_query(F.data == "post_send")
async def cb_post_send(callback: CallbackQuery):
    await _do_post(callback, list(RESTOCK_PENDING.values()), True)


@dp.callback_query(F.data == "post_all")
async def cb_post_all(callback: CallbackQuery):
    await _do_post(callback, stock_batch(), False)


@dp.callback_query(F.data == "post_clear")
async def cb_post_clear(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    RESTOCK_PENDING.clear()
    await save_data()
    await callback.answer("Пачка сброшена")
    await cb_owner_post(callback)


@dp.callback_query(F.data == "owner_log")
async def cb_owner_log(callback: CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer("Только для владельца", show_alert=True)
        return
    if not ADMIN_LOG:
        body = "Пока нет действий админов."
    else:
        body = "\n\n".join(
            f"<code>{time.strftime('%d.%m %H:%M', time.gmtime(e['ts'] + MSK_OFFSET))}</code> • {html.escape(e['name'])}\n{e['text']}"
            for e in reversed(ADMIN_LOG[-15:])
        )
    await callback.message.edit_text(
        f"📜 <b>Журнал действий админов</b>\n<i>время МСК, последние 15</i>\n\n{body}",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ Назад", "owner_panel")]]),
    )
    await callback.answer()


@dp.callback_query(F.data == "owner_admins")
async def cb_owner_admins(callback: CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer("Только для владельца", show_alert=True)
        return
    adm = ", ".join(f"<code>{x}</code>" for x in sorted(ADMIN_IDS)) or "нет"
    await callback.message.edit_text(
        f"🛡 <b>Админы</b>\n\n{adm}",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="➕ Выдать", callback_data="owner_add_adm"),
                InlineKeyboardButton(text="➖ Снять", callback_data="owner_del_adm"),
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="owner_panel")],
        ]),
    )
    await callback.answer()


@dp.callback_query(F.data == "owner_add_adm")
async def cb_owner_add_adm(callback: CallbackQuery):
    await _owner_prompt(callback, "owner_add_adm", "➕ <b>Выдача админки</b>\n\nОтправь числовой <code>USER_ID</code>:")


@dp.callback_query(F.data == "owner_del_adm")
async def cb_owner_del_adm(callback: CallbackQuery):
    await _owner_prompt(callback, "owner_del_adm", "➖ <b>Снятие админки</b>\n\nОтправь числовой <code>USER_ID</code>:")


@dp.callback_query(F.data == "staff_check_bal")
async def cb_staff_check_bal(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    WAITING_INPUT[callback.from_user.id] = "staff_check_bal"
    await callback.message.edit_text(
        "🔎 <b>Баланс по ID</b>\n\nОтправь числовой <code>USER_ID</code>:",
        parse_mode="HTML",
        reply_markup=back_main_keyboard(),
    )
    await callback.answer()


SB_LABEL = {"0": "✅ Без СБ", "1": "⚠️ С СБ", "n": "❔ без отметки"}


def panel_back_cb(uid: int) -> str:
    return "owner_panel" if is_owner(uid) else "staff_panel"


def to_panel_kb(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить ещё", callback_data="bulk_start")],
        [InlineKeyboardButton(text="⬅️ В панель", callback_data=panel_back_cb(uid))],
    ])


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


async def _deny(callback: CallbackQuery) -> bool:
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return True
    return False


@dp.callback_query(F.data.startswith("staff_add:"))
async def cb_staff_add(callback: CallbackQuery):
    if await _deny(callback):
        return
    parts = callback.data.split(":")
    key, sb = parts[1], (parts[2] if len(parts) > 2 else "n")
    item = CATALOG.get(key)
    if not item:
        await callback.answer("Позиция не найдена", show_alert=True)
        return
    WAITING_INPUT[callback.from_user.id] = f"staff_add:{key}:{sb}"
    await callback.message.edit_text(
        f"➕ <b>{html.escape(item['title'])}</b> • {SB_LABEL.get(sb, '')}  <i>• шаг 3 из 3</i>\n\n"
        "Отправь аккаунты сообщением, <b>каждый с новой строки</b>:\n"
        "<code>+8613812342600:СЕССИЯ:2FA</code>\n\n"
        "По желанию после знака <b>|</b>:\n"
        "• дата регистрации — <code>08.08.2026</code>\n"
        "• <code>prem</code> — Premium\n"
        "• число — своя цена в ₽ (иначе цена позиции)\n"
        "Пример:\n<code>+8613812342600:СЕССИЯ:2FA | 08.08.2026 | 21</code>\n\n"
        "Страна и флаг — по номеру. Дешёвые/дорогие — по цене, само.\n\n"
        "📎 Либо просто пришли файл(ы) <b>.session</b> (по одному за сообщение) — бот сам прочитает сессию, "
        "подключится и определит номер, Premium и примерный возраст аккаунта.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ Отмена", panel_back_cb(callback.from_user.id))]]),
    )
    await callback.answer()


@dp.callback_query(F.data == "owner_publish")
async def cb_owner_publish(callback: CallbackQuery):
    if await _deny(callback):
        return
    uid = callback.from_user.id
    if not any(STAGED_ACCOUNTS.values()):
        await callback.answer("Черновик пуст", show_alert=True)
        return
    total = 0
    countries: dict[tuple[str, str], int] = {}
    titles = []
    for key, accs in STAGED_ACCOUNTS.items():
        item = CATALOG.get(key)
        if not item or not accs:
            continue
        item.setdefault("accounts", []).extend(accs)
        total += len(accs)
        titles.append(item["title"])
        for acc in accs:
            ci = country_info(acc.get("phone", ""))
            countries[(ci["iso"], ci["name"])] = countries.get((ci["iso"], ci["name"]), 0) + 1
    STAGED_ACCOUNTS.clear()
    PENDING_2FA.pop(uid, None)
    restock_add(countries)
    await save_data()
    await log_action(callback.bot, uid, who(callback.from_user), f"выложил из черновика <b>{total}</b> акк. ({html.escape(', '.join(titles))})")
    summary = "  ".join(f"{flag_emoji(i)} {n} ×{c}" for (i, n), c in countries.items())
    kb = InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ В панель", panel_back_cb(uid))]])
    if is_owner(uid):
        kb.inline_keyboard.insert(0, [_btn("📨 Пост в канал «Товар пополнен»", "owner_post")])
    await callback.message.edit_text(
        f"✅ <b>Выложено {total} шт.</b> — теперь видно покупателям в магазине.\n{summary}",
        parse_mode="HTML",
        reply_markup=kb,
    )
    await callback.answer("Выложено!")


def bulk_tally_text(uid: int) -> str:
    bucket = BULK_BATCH.get(str(uid)) or {}
    if not bucket:
        return "Пока пусто — кидай файлы .session или zip с tdata, можно подряд несколько."
    lines = [f"{flag_emoji(iso)} {html.escape(v['name'])} ×{len(v['items'])}" for iso, v in bucket.items()]
    return "Сейчас в партии:\n" + "\n".join(lines)


@dp.callback_query(F.data == "bulk_start")
async def cb_bulk_start(callback: CallbackQuery):
    uid = callback.from_user.id
    if not is_admin(uid):
        await callback.answer("Только для админов", show_alert=True)
        return
    WAITING_INPUT[uid] = "bulk_add"
    await callback.message.edit_text(
        "📥 <b>Массовая загрузка</b>\n\n"
        "Кидай файлы — <code>.session</code> или zip с папкой tdata, можно вперемешку и подряд несколько. "
        "Для каждого аккаунта я сам определю страну, дату регистрации, спамблок, поставлю аватар RIFT и почищу чаты.\n\n"
        "Когда закончишь — жми «Готово» и укажи цены по странам одним сообщением.\n\n"
        + bulk_tally_text(uid),
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Готово — указать цены", callback_data="bulk_done")],
            [InlineKeyboardButton(text="🗑 Сбросить партию", callback_data="bulk_cancel")],
            [InlineKeyboardButton(text="⬅️ В панель", callback_data=panel_back_cb(uid))],
        ]),
    )
    await callback.answer()


@dp.callback_query(F.data == "bulk_cancel")
async def cb_bulk_cancel(callback: CallbackQuery):
    uid = callback.from_user.id
    if not is_admin(uid):
        await callback.answer("Только для админов", show_alert=True)
        return
    BULK_BATCH.pop(str(uid), None)
    WAITING_INPUT.pop(uid, None)
    PENDING_2FA.pop(uid, None)
    await save_data()
    await callback.answer("Партия сброшена")
    await callback.message.edit_text("🗑 Партия сброшена.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ В панель", panel_back_cb(uid))]]))


@dp.callback_query(F.data == "bulk_done")
async def cb_bulk_done(callback: CallbackQuery):
    uid = callback.from_user.id
    if not is_admin(uid):
        await callback.answer("Только для админов", show_alert=True)
        return
    bucket = BULK_BATCH.get(str(uid)) or {}
    if not bucket:
        await callback.answer("Партия пуста — сначала кинь файлы", show_alert=True)
        return
    WAITING_INPUT[uid] = "bulk_prices"
    await callback.message.edit_text(
        "💰 <b>Укажи цены по странам</b>\n\n"
        + bulk_tally_text(uid) +
        "\n\nНапиши одним сообщением цены через запятую, например:\n"
        "<code>Бразилия 100, Украина 400</code>\n\n"
        "Можно не все сразу — что не распознаю, останется ждать следующего сообщения.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ В панель", panel_back_cb(uid))]]),
    )
    await callback.answer()


async def handle_bulk_file(message: Message) -> None:
    uid = message.from_user.id
    doc = message.document
    status = await message.answer("⏳ Читаю файл и подключаюсь к аккаунту…")
    try:
        file = await message.bot.get_file(doc.file_id)
        buf = await message.bot.download_file(file.file_path)
        raw = buf.read() if hasattr(buf, "read") else bytes(buf)
    except Exception:
        await status.edit_text("❌ Не смог скачать файл.")
        return
    if raw[:2] == b"PK":
        await status.edit_text("⏳ Похоже на zip с tdata, конвертирую…")
    session_str, err = await parse_account_file(raw)
    if not session_str:
        await status.edit_text(f"❌ {err}", parse_mode="HTML")
        return
    info = await inspect_session(session_str)
    if info is None:
        if not TG_API_ID or not TG_API_HASH:
            await status.edit_text(
                "⚠️ Не подключился — на Render не заданы переменные <code>TG_API_ID</code> и <code>TG_API_HASH</code> "
                "(без них бот вообще не может читать сессии). Получи их на my.telegram.org → «API development tools» "
                "и добавь в Render: Settings → Environment, потом Manual Deploy. Файл не потерян — пришли его ещё раз, "
                "когда добавишь переменные.",
                parse_mode="HTML",
            )
        else:
            await status.edit_text(
                "⚠️ Сессию прочитал, но подключиться не вышло — она невалидна или отозвана (разлогинен на этом "
                "устройстве, либо аккаунт заблокирован). Попробуй другой файл этого же аккаунта или перезайди и экспортни заново."
            )
        return
    await status.edit_text("⏳ Проверяю спамблок…")
    text, kb = await register_bulk_account(message.bot, uid, session_str, info)
    await status.edit_text(text, parse_mode="HTML", reply_markup=kb)


async def register_bulk_account(bot_instance: Bot, uid: int, session_str: str, info: dict) -> tuple[str, InlineKeyboardMarkup]:
    """Оформляет только что полученный аккаунт (из файла или входа по номеру) в текущую партию «Массовой загрузки»."""
    auto_sb = await check_spamblock(session_str)
    ci = country_info(info["phone"])
    acc: dict = {"id": secrets.token_hex(3), "phone": info["phone"], "secret": session_str, "reg": info["reg"]}
    if info.get("premium"):
        acc["premium"] = True
    if auto_sb is not None:
        acc["sb"] = auto_sb
    bucket = BULK_BATCH.setdefault(str(uid), {})
    group = bucket.setdefault(ci["iso"], {"name": ci["name"], "items": []})
    group["items"].append(acc)
    PENDING_2FA[uid] = ("bulk", ci["iso"], len(group["items"]) - 1)
    await save_data()
    reg_human = datetime.strptime(info["reg"], "%Y-%m-%d").strftime("%d.%m.%Y")
    sb_line = {"True": " • ⚠️ спамблок", "False": " • ✅ чист (спамблок)"}.get(str(acc.get("sb")), "")
    text = (
        f"✅ {flag_emoji(ci['iso'])} {html.escape(ci['name'])} {html.escape(info['phone'])}\n"
        f"Регистрация ≈ <b>{reg_human}</b>" + (" • Premium" if info.get("premium") else "") + sb_line + "\n\n"
        "🔑 Если есть пароль 2FA (для файла) — пришли следующим сообщением.\n\n"
        + bulk_tally_text(uid)
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏭ Без пароля, дальше", callback_data="skip_2fa")],
        [InlineKeyboardButton(text="✅ Готово — указать цены", callback_data="bulk_done")],
        [InlineKeyboardButton(text="⬅️ В панель", callback_data=panel_back_cb(uid))],
    ])
    asyncio.create_task(_brand_clean_bg(bot_instance, uid, session_str, ci["name"], info["phone"]))
    return text, kb


# ───── вход по номеру телефона (бот сам шлёт код входа) ─────

async def _finish_phone_login(message: Message, uid: int, client: TelegramClient, mode: str = "admin") -> None:
    WAITING_INPUT.pop(uid, None)
    PENDING_PHONE_LOGIN.pop(uid, None)
    try:
        me = await client.get_me()
        session_str = client.session.save()
        info = {
            "phone": "+" + re.sub(r"\D", "", str(me.phone or "")),
            "premium": bool(getattr(me, "premium", False)),
            "reg": estimate_reg_date(me.id),
        }
    except Exception as e:
        await message.answer(f"❌ Вошёл, но не смог прочитать аккаунт: {html.escape(str(e)[:200])}")
        return
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass
    if mode == "sell":
        await _register_sell_listing(message, uid, session_str, info)
        return
    if mode == "giftacc":
        await _register_gift_account(message, uid, session_str)
        return
    text, kb = await register_bulk_account(message.bot, uid, session_str, info)
    await message.answer("🎉 <b>Вход выполнен!</b>\n\n" + text, parse_mode="HTML", reply_markup=kb)


async def _register_sell_listing(message: Message, uid: int, session_str: str, info: dict) -> None:
    """Юзер вошёл в свой акк по коду, чтобы выставить его на продажу — осталось спросить цену."""
    auto_sb = await check_spamblock(session_str)
    ci = country_info(info["phone"])
    acc: dict = {"id": secrets.token_hex(3), "phone": info["phone"], "secret": session_str, "reg": info["reg"], "seller_id": uid}
    if info.get("premium"):
        acc["premium"] = True
    if auto_sb is not None:
        acc["sb"] = auto_sb
    PENDING_SELL[uid] = {"acc": acc, "ci": ci}
    WAITING_INPUT[uid] = "sell_price"
    reg_human = datetime.strptime(info["reg"], "%Y-%m-%d").strftime("%d.%m.%Y")
    sb_line = {"True": " • ⚠️ спамблок", "False": " • ✅ чист (спамблок)"}.get(str(acc.get("sb")), "")
    await message.answer(
        f"🎉 <b>Вход выполнен!</b>\n{flag_emoji(ci['iso'])} {html.escape(ci['name'])} {html.escape(info['phone'])}\n"
        f"Регистрация ≈ <b>{reg_human}</b>" + (" • Premium" if info.get("premium") else "") + sb_line + "\n\n"
        f"💰 Укажи цену в ₽, за которую хочешь продать этот аккаунт (одним числом).\n"
        f"Площадка возьмёт {MARKET_FEE_PCT:.0f}% комиссии, остальное зачислится на твой баланс с продаж при продаже.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ Отмена", "phone_cancel")]]),
    )
    asyncio.create_task(_brand_clean_bg(message.bot, uid, session_str, ci["name"], info["phone"]))


async def _register_gift_account(message: Message, uid: int, session_str: str) -> None:
    """Владелец подключил личный акк, на который покупатели будут слать подарки (Stars Gifts)."""
    global GIFT_ACCOUNT_SESSION, GIFT_ACCOUNT_PHONE, GIFT_ACCOUNT_USERNAME
    try:
        client = TelegramClient(StringSession(session_str), TG_API_ID, TG_API_HASH)
        await client.connect()
        me = await client.get_me()
        username = me.username or ""
        phone = "+" + re.sub(r"\D", "", str(me.phone or ""))
        await client.disconnect()
    except Exception as e:
        await message.answer(f"❌ Вошёл, но не смог прочитать аккаунт: {html.escape(str(e)[:200])}")
        return
    GIFT_ACCOUNT_SESSION = session_str
    GIFT_ACCOUNT_PHONE = phone
    GIFT_ACCOUNT_USERNAME = username
    await save_data()
    await start_gift_watcher()
    if not username:
        await message.answer(
            f"⚠️ <b>Вошёл в {phone}, но у аккаунта нет публичного @username.</b>\n\n"
            "Без юзернейма покупатели не смогут открыть твой профиль и отправить подарок — способ «Подарками» в мини-аппе "
            "пока останется скрыт.\n\n"
            "Зайди в Telegram → Настройки → поставь любой @username этому аккаунту, потом вернись в 🎁 Приём подарками "
            "и нажми «🔄 Обновить юзернейм».",
            parse_mode="HTML",
            reply_markup=owner_panel_keyboard(),
        )
        return
    await message.answer(
        f"🎉 <b>Аккаунт для приёма подарков подключён!</b>\n{phone} (@{html.escape(username)})"
        "\n\nТеперь в мини-аппе появится способ пополнения «Подарками» — бот будет сам слушать входящие подарки на этот аккаунт.",
        parse_mode="HTML",
        reply_markup=owner_panel_keyboard(),
    )


def gift_combo_for(target_stars: int) -> tuple[list[int], int]:
    """Минимальный набор подарков из GIFT_DENOMS, сумма которых >= target_stars (точно, если возможно)."""
    denoms = sorted(GIFT_DENOMS)
    if target_stars <= 0 or not denoms:
        return [], 0
    cap = target_stars + max(denoms)
    INF = 10 ** 9
    best = [INF] * (cap + 1)
    choice = [0] * (cap + 1)
    best[0] = 0
    for s in range(1, cap + 1):
        for d in denoms:
            if d <= s and best[s - d] + 1 < best[s]:
                best[s] = best[s - d] + 1
                choice[s] = d
    for s in range(target_stars, cap + 1):
        if best[s] < INF:
            combo = []
            x = s
            while x > 0:
                combo.append(choice[x])
                x -= choice[x]
            return sorted(combo, reverse=True), s
    return [], 0


async def start_gift_watcher() -> None:
    global _gift_client
    if not GIFT_ACCOUNT_SESSION or not TG_API_ID or not TG_API_HASH:
        return
    await stop_gift_watcher()
    try:
        client = TelegramClient(StringSession(GIFT_ACCOUNT_SESSION), TG_API_ID, TG_API_HASH)
        await client.connect()
        if not await client.is_user_authorized():
            print("gift watcher: сессия не авторизована")
            return

        @client.on(events.NewMessage(incoming=True))
        async def _on_gift_msg(event):
            try:
                await _handle_incoming_gift(event)
            except Exception as e:
                print(f"gift parse error: {e}")

        _gift_client = client
        print("gift watcher: запущен")
    except Exception as e:
        print(f"gift watcher start error: {e}")


async def stop_gift_watcher() -> None:
    global _gift_client
    if _gift_client:
        try:
            await _gift_client.disconnect()
        except Exception:
            pass
        _gift_client = None


async def _handle_incoming_gift(event) -> None:
    """Best-effort разбор входящего подарка (Stars Gift) в личку аккаунта владельца.
    Схема TL для подарков может отличаться по версии Telethon — если не получилось
    распознать сумму звёзд или код, владельцу прилетает уведомление для ручной проверки."""
    msg = event.message
    action = getattr(msg, "action", None)
    if action is None or "gift" not in type(action).__name__.lower():
        return
    text = (getattr(msg, "message", "") or getattr(action, "message", "") or "")
    text = str(text).strip()
    stars = None
    for src in (action, getattr(action, "gift", None)):
        if src is None:
            continue
        for attr in ("stars", "convert_stars", "amount", "price"):
            v = getattr(src, attr, None)
            if isinstance(v, int) and v > 0:
                stars = v
                break
        if stars:
            break
    m = re.search(r"\b([A-F0-9]{6})\b", text.upper())
    code = m.group(1) if m else None
    rec = PENDING_GIFT_DEPOSITS.get(code) if code else None
    sender_id = getattr(event, "sender_id", None)
    if not rec or rec.get("status") != "pending":
        if bot:
            await notify_owner(bot, f"🎁 Пришёл подарок от <code>{sender_id}</code>"
                                     + (f", похоже на {stars}⭐" if stars else "")
                                     + f", но код в сообщении не найден/не распознан (текст: {html.escape(text)[:200] or '—'}). Начисли вручную через 🎁 Приём подарками.")
        return
    if stars is None:
        if bot:
            await notify_owner(bot, f"🎁 Код {code} найден (от <code>{sender_id}</code>), но не получилось определить стоимость в звёздах — начисли вручную.")
        return
    rec["stars_got"] = rec.get("stars_got", 0) + stars
    if rec["stars_got"] >= rec["target_stars"]:
        await _credit_gift_deposit(code)
    else:
        await save_data()


async def _credit_gift_deposit(code: str, force: bool = False) -> None:
    rec = PENDING_GIFT_DEPOSITS.get(code)
    if not rec or rec.get("status") != "pending":
        return
    uid = rec["uid"]
    stars_got = rec.get("stars_got", 0) or (rec["target_stars"] if force else 0)
    rub = round(stars_got * RUB_PER_STAR, 2)
    rec["status"] = "done"
    rec["stars_got"] = stars_got
    await add_rub_balance(uid, rub)
    tx_add(uid, "deposit_gift", rub, f"Подарками ({stars_got}⭐)")
    await save_data()
    if bot:
        try:
            await bot.send_message(uid, f"✅ Зачислено {rub:.2f} ₽ за подарки на {stars_got}⭐ (код {code}).")
        except Exception:
            pass
        await notify_owner(bot, f"🎁 Подарками зачислено {rub:.2f} ₽ (uid {uid}, код {code})")


@dp.callback_query(F.data == "phone_login_start")
async def cb_phone_login_start(callback: CallbackQuery):
    if await _deny(callback):
        return
    uid = callback.from_user.id
    if not TG_API_ID or not TG_API_HASH:
        await callback.answer("На Render не заданы TG_API_ID/TG_API_HASH", show_alert=True)
        return
    old = PENDING_PHONE_LOGIN.pop(uid, None)
    if old and old.get("client"):
        try:
            await old["client"].disconnect()
        except Exception:
            pass
    WAITING_INPUT[uid] = "phone_add"
    await callback.message.edit_text(
        "📱 <b>Вход по номеру телефона</b>\n\n"
        "Напиши номер в международном формате, например:\n<code>+79991234567</code>\n\n"
        "Бот запросит у Telegram код входа — его можно будет запрашивать заново сколько угодно раз, пока не зайдёшь.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ Отмена", "phone_cancel")]]),
    )
    await callback.answer()


@dp.callback_query(F.data == "gift_acc_menu")
async def cb_gift_acc_menu(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    pend = [(c, r) for c, r in PENDING_GIFT_DEPOSITS.items() if r.get("status") == "pending"]
    lines = ["🎁 <b>Приём пополнений подарками (Stars Gifts)</b>", ""]
    if GIFT_ACCOUNT_SESSION:
        lines.append(f"Подключён аккаунт: <b>{html.escape(GIFT_ACCOUNT_PHONE)}</b>" + (f" (@{html.escape(GIFT_ACCOUNT_USERNAME)})" if GIFT_ACCOUNT_USERNAME else " — ⚠️ БЕЗ юзернейма, способ скрыт в мини-аппе!"))
        lines.append("Бот сам слушает входящие подарки на этот аккаунт и пытается их распознать по коду в сообщении к подарку.")
    else:
        lines.append("Аккаунт не подключён — автопополнение подарками не работает, в мини-аппе метод скрыт.")
    if pend:
        lines.append(f"\n⏳ Ждут подтверждения: <b>{len(pend)}</b>")
    rows = [[InlineKeyboardButton(
        text="🔌 Отключить" if GIFT_ACCOUNT_SESSION else "📱 Подключить аккаунт",
        callback_data="gift_acc_disconnect" if GIFT_ACCOUNT_SESSION else "gift_acc_start",
    )]]
    if GIFT_ACCOUNT_SESSION and not GIFT_ACCOUNT_USERNAME:
        rows.append([InlineKeyboardButton(text="🔄 Обновить юзернейм", callback_data="gift_acc_refresh")])
    for code, rec in pend[:15]:
        rows.append([InlineKeyboardButton(
            text=f"✅ {code} • {rec.get('stars_got',0)}/{rec['target_stars']}⭐ • uid {rec['uid']}",
            callback_data=f"gift_dep_ok:{code}",
        )])
    rows.append([InlineKeyboardButton(text="⬅️ В панель", callback_data=panel_back_cb(callback.from_user.id))])
    await callback.message.edit_text("\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


@dp.callback_query(F.data == "gift_acc_start")
async def cb_gift_acc_start(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    uid = callback.from_user.id
    if not TG_API_ID or not TG_API_HASH:
        await callback.answer("На Render не заданы TG_API_ID/TG_API_HASH", show_alert=True)
        return
    old = PENDING_PHONE_LOGIN.pop(uid, None)
    if old and old.get("client"):
        try:
            await old["client"].disconnect()
        except Exception:
            pass
    WAITING_INPUT[uid] = "giftacc_phone"
    await callback.message.edit_text(
        "🎁 <b>Подключение аккаунта для приёма подарков</b>\n\n"
        "Это ТВОЙ личный аккаунт, куда покупатели будут слать подарки (Stars Gifts). "
        "Бот войдёт в него по коду (без файла сессии) и будет слушать входящие подарки.\n\n"
        "Напиши номер телефона этого аккаунта, например:\n<code>+79991234567</code>",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ Отмена", "phone_cancel")]]),
    )
    await callback.answer()


@dp.callback_query(F.data == "gift_acc_disconnect")
async def cb_gift_acc_disconnect(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    global GIFT_ACCOUNT_SESSION, GIFT_ACCOUNT_PHONE, GIFT_ACCOUNT_USERNAME
    await stop_gift_watcher()
    GIFT_ACCOUNT_SESSION = ""
    GIFT_ACCOUNT_PHONE = ""
    GIFT_ACCOUNT_USERNAME = ""
    await save_data()
    await callback.answer("Отключено")
    await cb_gift_acc_menu(callback)


@dp.callback_query(F.data == "gift_acc_refresh")
async def cb_gift_acc_refresh(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    global GIFT_ACCOUNT_USERNAME, GIFT_ACCOUNT_PHONE
    if not GIFT_ACCOUNT_SESSION:
        await callback.answer("Аккаунт не подключён", show_alert=True)
        return
    try:
        client = TelegramClient(StringSession(GIFT_ACCOUNT_SESSION), TG_API_ID, TG_API_HASH)
        await client.connect()
        me = await client.get_me()
        GIFT_ACCOUNT_USERNAME = me.username or ""
        GIFT_ACCOUNT_PHONE = "+" + re.sub(r"\D", "", str(me.phone or ""))
        await client.disconnect()
        await save_data()
    except Exception as e:
        await callback.answer(f"Ошибка: {str(e)[:150]}", show_alert=True)
        return
    await callback.answer("Юзернейм обновлён: @" + GIFT_ACCOUNT_USERNAME if GIFT_ACCOUNT_USERNAME else "Юзернейма всё ещё нет")
    await cb_gift_acc_menu(callback)


@dp.callback_query(F.data.startswith("gift_dep_ok:"))
async def cb_gift_dep_ok(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    code = callback.data.split(":", 1)[1]
    rec = PENDING_GIFT_DEPOSITS.get(code)
    if not rec or rec.get("status") != "pending":
        await callback.answer("Заявка не найдена или уже обработана", show_alert=True)
        return
    await _credit_gift_deposit(code, force=True)
    await callback.answer("Зачислено вручную ✅")
    await cb_gift_acc_menu(callback)


@dp.callback_query(F.data == "sell_start")
async def cb_sell_start(callback: CallbackQuery):
    uid = callback.from_user.id
    if not TG_API_ID or not TG_API_HASH:
        await callback.answer("Продажа временно недоступна — владелец ещё не настроил бота", show_alert=True)
        return
    old = PENDING_PHONE_LOGIN.pop(uid, None)
    if old and old.get("client"):
        try:
            await old["client"].disconnect()
        except Exception:
            pass
    WAITING_INPUT[uid] = "sell_phone"
    await callback.message.edit_text(
        "📤 <b>Продать аккаунт</b>\n\n"
        f"Это биржа — ты сам выставляешь свои аккаунты, площадка берёт {MARKET_FEE_PCT:.0f}% комиссии с продажи, остальное идёт на твой «баланс с продаж».\n\n"
        "Никаких файлов сессий/tdata присылать не нужно — бот сам зайдёт на аккаунт по коду.\n\n"
        "Напиши номер телефона аккаунта в международном формате, например:\n<code>+79991234567</code>",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ Отмена", "phone_cancel")]]),
    )
    await callback.answer()


@dp.callback_query(F.data == "phone_resend")
async def cb_phone_resend(callback: CallbackQuery):
    uid = callback.from_user.id
    st = PENDING_PHONE_LOGIN.get(uid)
    if not st or not st.get("client"):
        await callback.answer("Сессия входа устарела, начни заново", show_alert=True)
        return
    try:
        sent = await st["client"].send_code_request(st["phone"])
        st["hash"] = sent.phone_code_hash
        await callback.answer("✅ Код запрошен ещё раз")
    except FloodWaitError as e:
        await callback.answer(f"Telegram просит подождать {e.seconds} сек. перед новым запросом.", show_alert=True)
    except Exception as e:
        await callback.answer(f"Не вышло: {str(e)[:150]}", show_alert=True)


@dp.callback_query(F.data == "phone_cancel")
async def cb_phone_cancel(callback: CallbackQuery):
    uid = callback.from_user.id
    st = PENDING_PHONE_LOGIN.pop(uid, None)
    WAITING_INPUT.pop(uid, None)
    PENDING_SELL.pop(uid, None)
    if st and st.get("client"):
        try:
            await st["client"].disconnect()
        except Exception:
            pass
    await callback.message.edit_text(
        "Отменено.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ В меню", "back_main")]]),
    )
    await callback.answer()


# ───── позиции: список, цена, очистка, удаление ─────

@dp.callback_query(F.data == "pos_list")
async def cb_pos_list(callback: CallbackQuery):
    if await _deny(callback):
        return
    uid = callback.from_user.id
    WAITING_INPUT.pop(uid, None)
    rows = [
        [_btn(f"{'🟢' if v.get('accounts') else '🔴'} {v['title']} • {v['price_rub']:.0f} ₽ • {len(v.get('accounts', []))} шт.", f"pos_view:{k}")]
        for k, v in sorted(CATALOG.items(), key=lambda kv: float(kv[1]["price_rub"]))
    ]
    rows.append([_btn("📁 Новая позиция", "owner_new_cat")])
    rows.append([_btn("⬅️ Назад", panel_back_cb(uid))])
    text = "📦 <b>Позиции</b>\n\nНажми на позицию — можно добавить аккаунты, изменить цену, очистить или удалить." if CATALOG \
        else "📦 <b>Позиции</b>\n\nПозиций нет. Создай первую кнопкой ниже."
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


async def _show_pos(callback: CallbackQuery, key: str):
    item = CATALOG.get(key)
    if not item:
        await callback.answer("Позиция не найдена", show_alert=True)
        return
    desc = f"\n📝 {html.escape(item['description'])}" if item.get("description") else ""
    await callback.message.edit_text(
        f"📦 <b>{html.escape(item['title'])}</b>\n━━━━━━━━━━━━━━━\n"
        f"💰 Цена по умолчанию: <b>{item['price_rub']:.0f} ₽</b>\n"
        f"📊 Аккаунтов: <b>{len(item.get('accounts', []))}</b>\n"
        f"🔑 Ключ: <code>{html.escape(key)}</code>{desc}",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [_btn("➕ Добавить аккаунты", f"pos_add:{key}")],
            [_btn("✏️ Изменить цену", f"pos_price:{key}")],
            [_btn("🧹 Очистить аккаунты", f"pos_clear:{key}"), _btn("❌ Удалить позицию", f"pos_del:{key}")],
            [_btn("⬅️ К позициям", "pos_list")],
        ]),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("pos_view:"))
async def cb_pos_view(callback: CallbackQuery):
    if await _deny(callback):
        return
    WAITING_INPUT.pop(callback.from_user.id, None)
    await _show_pos(callback, callback.data.split(":", 1)[1])


@dp.callback_query(F.data.startswith("pos_add:"))
async def cb_pos_add(callback: CallbackQuery):
    if await _deny(callback):
        return
    key = callback.data.split(":", 1)[1]
    item = CATALOG.get(key)
    if not item:
        await callback.answer("Позиция не найдена", show_alert=True)
        return
    await callback.message.edit_text(
        f"➕ <b>{html.escape(item['title'])}</b>\n\nКакие аккаунты добавляешь?\n"
        "✅ <b>Без СБ</b> — чистые\n⚠️ <b>С СБ</b> — со спамблоком",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [_btn("✅ Без СБ", f"staff_add:{key}:0"), _btn("⚠️ С СБ", f"staff_add:{key}:1")],
            [_btn("❔ Не указывать", f"staff_add:{key}:n")],
            [_btn("⬅️ Назад", f"pos_view:{key}")],
        ]),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("pos_price:"))
async def cb_pos_price(callback: CallbackQuery):
    if await _deny(callback):
        return
    key = callback.data.split(":", 1)[1]
    item = CATALOG.get(key)
    if not item:
        await callback.answer("Позиция не найдена", show_alert=True)
        return
    WAITING_INPUT[callback.from_user.id] = f"pos_price:{key}"
    await callback.message.edit_text(
        f"✏️ <b>{html.escape(item['title'])}</b>\n\nСейчас: <b>{item['price_rub']:.0f} ₽</b>\nОтправь новую цену числом:",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ Отмена", f"pos_view:{key}")]]),
    )
    await callback.answer()


async def _confirm(callback: CallbackQuery, key: str, kind: str):
    item = CATALOG.get(key)
    if not item:
        await callback.answer("Позиция не найдена", show_alert=True)
        return
    cnt = len(item.get("accounts", []))
    what = (f"Удалить позицию <b>{html.escape(item['title'])}</b> вместе с <b>{cnt}</b> аккаунтами?"
            if kind == "del" else f"Удалить все <b>{cnt}</b> аккаунтов из <b>{html.escape(item['title'])}</b>? Позиция останется.")
    await callback.message.edit_text(
        f"⚠️ {what}\n\n<b>Отменить это нельзя.</b>",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [_btn("🗑 Да, удалить", f"pos_{kind}_yes:{key}")],
            [_btn("⬅️ Нет, назад", f"pos_view:{key}")],
        ]),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("pos_del:"))
async def cb_pos_del(callback: CallbackQuery):
    if await _deny(callback):
        return
    await _confirm(callback, callback.data.split(":", 1)[1], "del")


@dp.callback_query(F.data.startswith("pos_clear:"))
async def cb_pos_clear(callback: CallbackQuery):
    if await _deny(callback):
        return
    await _confirm(callback, callback.data.split(":", 1)[1], "clear")


async def _after_delete(callback: CallbackQuery, text: str):
    uid = callback.from_user.id
    await save_data()
    await callback.message.edit_text(
        text, parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("📦 К позициям", "pos_list")], [_btn("⬅️ В панель", panel_back_cb(uid))]]),
    )
    await log_action(callback.bot, uid, who(callback.from_user), text)
    await callback.answer("Готово")


@dp.callback_query(F.data.startswith("pos_del_yes:"))
async def cb_pos_del_yes(callback: CallbackQuery):
    if await _deny(callback):
        return
    item = CATALOG.pop(callback.data.split(":", 1)[1], None)
    if not item:
        await callback.answer("Уже удалена", show_alert=True)
        return
    await _after_delete(callback, f"🗑 Позиция <b>{html.escape(item['title'])}</b> удалена (аккаунтов: {len(item.get('accounts', []))}).")


@dp.callback_query(F.data.startswith("pos_clear_yes:"))
async def cb_pos_clear_yes(callback: CallbackQuery):
    if await _deny(callback):
        return
    item = CATALOG.get(callback.data.split(":", 1)[1])
    if not item:
        await callback.answer("Позиция не найдена", show_alert=True)
        return
    n = len(item.get("accounts", []))
    item["accounts"] = []
    await _after_delete(callback, f"🧹 В позиции <b>{html.escape(item['title'])}</b> удалено аккаунтов: {n}.")


@dp.callback_query(F.data == "menu_catalog")
async def cb_menu_catalog(callback: CallbackQuery):
    WAITING_INPUT.pop(callback.from_user.id, None)
    if not any(len(v.get("accounts", [])) > 0 for v in CATALOG.values()):
        await callback.message.edit_text(
            "🛒 <b>Каталог</b>\n\nСейчас в наличии нет позиций.",
            parse_mode="HTML",
            reply_markup=back_main_keyboard(),
        )
        await callback.answer()
        return
    await callback.message.edit_text(
        "🛒 <b>Каталог</b>\n\nОт дешёвых к дорогим. Выберите позицию:",
        parse_mode="HTML",
        reply_markup=catalog_items_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("item_view:"))
async def cb_item_view(callback: CallbackQuery):
    key = callback.data.split(":", 1)[1]
    item = CATALOG.get(key)
    if not item or not item.get("accounts"):
        await callback.answer("Нет в наличии", show_alert=True)
        return
    await callback.message.edit_text(
        f"📦 <b>{item['title']}</b>\n\n"
        f"{item.get('description', '')}\n\n"
        f"💰 <b>Цена:</b> {item['price_rub']:.2f} ₽\n"
        f"📊 <b>В наличии:</b> {len(item['accounts'])} шт.",
        parse_mode="HTML",
        reply_markup=item_view_keyboard(key),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("buy_acc:"))
async def cb_buy_acc(callback: CallbackQuery):
    uid = callback.from_user.id
    if not check_rate_limit(uid, "buy", 1.2):
        await callback.answer("Не так быстро", show_alert=True)
        return
    key = callback.data.split(":", 1)[1]
    rec, err = await do_purchase(uid, key)
    if err:
        await callback.answer(err, show_alert=True)
        return

    two_fa_line = f"\n🔐 <b>2FA:</b> <code>{rec['two_fa']}</code>" if rec["two_fa"] else ""
    await callback.message.edit_text(
        f"✅ <b>Аккаунт выдан!</b>\n\n"
        f"<b>Заказ:</b> <code>{rec['order_id']}</code>\n"
        f"<b>Позиция:</b> {rec['title']}\n"
        f"<b>Номер:</b> <code>{rec['phone']}</code>{two_fa_line}\n\n"
        "Нажми <b>«Получить / запросить код входа»</b> для входа.\n"
        "Отзыв можно оставить в мини-приложении → «Мои заказы».",
        parse_mode="HTML",
        reply_markup=issued_account_keyboard(),
    )
    await callback.answer("Выдано!")

    uname = f"@{callback.from_user.username}" if callback.from_user.username else "без юзернейма"
    await notify_owner(
        callback.bot,
        f"🛒 <b>Покупка!</b>\n"
        f"Юзер: {uname} (<code>{uid}</code>)\n"
        f"Заказ: <code>{rec['order_id']}</code>\n"
        f"Позиция: {rec['title']} — <b>{rec['price_rub']:.2f} ₽</b>\n"
        f"Номер: <code>{rec['phone']}</code>\n"
        f"Остаток: <b>{rec['left']} шт.</b>",
    )


@dp.callback_query(F.data == "req_code")
async def cb_req_code(callback: CallbackQuery):
    uid = callback.from_user.id
    if not check_rate_limit(uid, "code", 2.0):
        await callback.answer("Подожди пару секунд", show_alert=True)
        return
    acc = LAST_ISSUED_ACCOUNT.get(uid)
    if not acc:
        await callback.answer("Нет выданного аккаунта", show_alert=True)
        return

    code = await fetch_tg_login_code(acc.get("session_string", ""))
    if code:
        acc["code"] = code
        await save_data()
        await callback.message.answer(
            f"🔑 <b>Код входа для</b> <code>{acc['phone']}</code>: <code>{code}</code>",
            parse_mode="HTML",
        )
        await callback.answer("Код получен!")
        return

    await callback.message.answer(f"⏳ Запрос кода по номеру <code>{acc['phone']}</code> отправлен.", parse_mode="HTML")
    await callback.answer("Запрос отправлен")
    await notify_owner(
        callback.bot,
        f"📩 Запрос кода от <code>{uid}</code> по номеру <code>{acc['phone']}</code>.\n"
        f"Отправь: <code>/code {uid} КОД</code>",
    )


@dp.callback_query(F.data == "menu_profile")
async def cb_menu_profile(callback: CallbackQuery):
    uid = callback.from_user.id
    role = "Владелец" if is_owner(uid) else ("Админ" if is_admin(uid) else "Покупатель")
    await callback.message.edit_text(
        f"👤 <b>Профиль</b>\n\n"
        f"Роль: <b>{role}</b>\n"
        f"ID: <code>{uid}</code>\n"
        f"Баланс: <b>{get_rub_balance(uid):.2f} ₽</b>\n"
        f"Покупок: <b>{len(PURCHASE_HISTORY.get(uid, []))}</b>",
        parse_mode="HTML",
        reply_markup=main_menu_keyboard(uid),
    )
    await callback.answer()


@dp.callback_query(F.data == "menu_deposit")
async def cb_menu_deposit(callback: CallbackQuery):
    uid = callback.from_user.id
    await callback.message.edit_text(
        f"💳 <b>Пополнение баланса (в ₽)</b>\n\n"
        f"Ваш баланс: <b>{get_rub_balance(uid):.2f} ₽</b>\n"
        f"Курсы: 1 ⭐ = {RUB_PER_STAR} ₽ • 1 USDT = {RUB_PER_USDT} ₽",
        parse_mode="HTML",
        reply_markup=deposit_choice_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("dep_method:"))
async def cb_dep_method(callback: CallbackQuery):
    m = callback.data.split(":", 1)[1]
    WAITING_INPUT[callback.from_user.id] = f"dep_amt:{m}"
    if m == "stars":
        text = (
            f"⭐ <b>Пополнение звёздами (в ₽)</b>\n\n"
            f"Курс: <b>1 ⭐ = {RUB_PER_STAR} ₽</b>\n"
            f"Напиши целое число звёзд для выставления счёта:"
        )
    else:
        text = (
            f"💎 <b>Пополнение USDT (в ₽)</b>\n\n"
            f"Курс: <b>1 USDT = {RUB_PER_USDT} ₽</b>\n"
            f"Кошелёк (TON, принимает USDT-джеттон): <code>{CRYPTO_WALLET}</code>\n\n"
            f"Напиши сумму в USDT — пришлю точную сумму для автоматического зачисления:"
        )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=back_main_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "sub_check")
async def cb_sub_check(callback: CallbackQuery):
    if await is_subscribed(callback.from_user.id, force=True):
        await callback.answer("Подписка подтверждена ✅")
        try:
            await callback.message.delete()
        except Exception:
            pass
        await globals()["show_welcome"](callback.message, callback.from_user)   # start.py может подменить на версию с баннером
    else:
        await callback.answer("Подписка не найдена. Подпишись на канал и нажми ещё раз.", show_alert=True)


def sub_menu() -> tuple[str, InlineKeyboardMarkup]:
    ch = REQ_CHANNEL
    if not ch:
        text = ("📣 <b>Обязательная подписка</b>\n\nСейчас <b>выключена</b> — канал не установлен.\n\n"
                "Чтобы включить: «Установить канал». Бот должен быть <b>администратором</b> этого канала.")
        rows = [[_btn("➕ Установить канал", "sub_set")]]
    else:
        text = (f"📣 <b>Обязательная подписка</b>\n\nКанал: <b>{html.escape(ch['title'])}</b>\nID: <code>{ch['id']}</code>\n"
                f"Ссылка: {html.escape(ch.get('link') or '—')}\n\n"
                "Пока человек не подпишется, бот и мини-апп для него закрыты. Владелец и админы проходят без проверки.")
        rows = [[_btn("🔄 Заменить канал", "sub_set")], [_btn("🔗 Изменить ссылку", "sub_link")], [_btn("🗑 Убрать канал", "sub_del")]]
    rows.append([_btn("⬅️ Назад", "owner_panel")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@dp.callback_query(F.data == "owner_sub")
async def cb_owner_sub(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    WAITING_INPUT.pop(callback.from_user.id, None)
    text, kb = sub_menu()
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()


@dp.callback_query(F.data == "health_check")
async def cb_health_check(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    await callback.answer("Проверяю сессии, это может занять пару минут…", show_alert=True)
    checked, removed = await health_check_all(callback.bot, notify_always=True)
    await callback.message.edit_text(panel_text(True), parse_mode="HTML", reply_markup=panel_keyboard(True))


@dp.callback_query(F.data == "maint_toggle")
async def cb_maint_toggle(callback: CallbackQuery):
    global MAINTENANCE
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    MAINTENANCE = not MAINTENANCE
    await save_data()
    await callback.message.edit_text(panel_text(True), parse_mode="HTML", reply_markup=panel_keyboard(True))
    await callback.answer("🛠 Технические работы включены — бот доступен только тебе." if MAINTENANCE else "✅ Технические работы выключены, бот снова доступен всем.", show_alert=True)


@dp.callback_query(F.data == "card_req_set")
async def cb_card_req_set(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    WAITING_INPUT[callback.from_user.id] = "set_card_req"
    await callback.message.edit_text(
        "💳 <b>Реквизиты для оплаты по СБП/карте</b>\n\n"
        "Пришли текст, который увидит покупатель перед переводом — номер карты и банк "
        "(например: <code>2200 1234 5678 9012 (Т-Банк, Иван И.)</code>).",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ Отмена", "owner_panel")]]),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("card_dep:"))
async def cb_card_dep(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    _, did, action = callback.data.split(":")
    rec = CARD_DEPOSITS.get(did)
    if not rec:
        await callback.answer("Заявка не найдена (возможно, уже обработана)", show_alert=True)
        return
    if rec.get("status") != "pending":
        await callback.answer("Эта заявка уже обработана", show_alert=True)
        return
    buyer_uid = int(rec["uid"])
    amount = float(rec["amount_rub"])
    if action == "ok":
        rec["status"] = "confirmed"
        USER_RUB_BALANCE[buyer_uid] = round(get_rub_balance(buyer_uid) + amount, 2)
        tx_add(buyer_uid, "deposit_card", amount, "Пополнение по СБП/карте")
        DEPOSITED[buyer_uid] = round(DEPOSITED.get(buyer_uid, 0) + amount, 2)
        await save_data()
        await callback.message.edit_text(callback.message.html_text + "\n\n✅ <b>Подтверждено</b>", parse_mode="HTML")
        if bot:
            try:
                await bot.send_message(buyer_uid, f"✅ Баланс пополнен на {amount:.2f} ₽ (СБП/карта).")
            except Exception:
                pass
        await callback.answer("Зачислено ✅")
    else:
        rec["status"] = "rejected"
        await save_data()
        await callback.message.edit_text(callback.message.html_text + "\n\n❌ <b>Отклонено</b>", parse_mode="HTML")
        if bot:
            try:
                await bot.send_message(buyer_uid, f"❌ Платёж на {amount:.2f} ₽ не подтверждён. Если перевод был — напиши в поддержку.")
            except Exception:
                pass
        await callback.answer("Отклонено")


@dp.callback_query(F.data.startswith("wdec:"))
async def cb_withdraw_dec(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    _, wid, action = callback.data.split(":")
    rec = WITHDRAW_REQUESTS.get(wid)
    if not rec:
        await callback.answer("Заявка не найдена", show_alert=True)
        return
    if rec.get("status") != "pending":
        await callback.answer("Эта заявка уже обработана", show_alert=True)
        return
    seller_uid = int(rec["uid"])
    amount = float(rec["amount"])
    if action == "ok":
        rec["status"] = "paid"
        await save_data()
        await callback.message.edit_text(callback.message.html_text + "\n\n✅ <b>Оплачено</b>", parse_mode="HTML")
        if bot:
            try:
                await bot.send_message(seller_uid, f"✅ Вывод {amount:.0f} ₽ выплачен.")
            except Exception:
                pass
        await callback.answer("Отмечено как оплачено ✅")
    else:
        rec["status"] = "declined"
        USER_RUB_BALANCE[seller_uid] = round(get_rub_balance(seller_uid) + amount, 2)
        await save_data()
        await callback.message.edit_text(callback.message.html_text + "\n\n❌ <b>Отклонено, деньги возвращены на баланс</b>", parse_mode="HTML")
        if bot:
            try:
                await bot.send_message(seller_uid, f"❌ Заявка на вывод {amount:.0f} ₽ отклонена, сумма возвращена на баланс.")
            except Exception:
                pass
        await callback.answer("Отклонено")


@dp.callback_query(F.data.startswith("mdp:"))
async def cb_market_dispute(callback: CallbackQuery):
    global PLATFORM_REVENUE_RUB
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    _, oid, action = callback.data.split(":")
    o = ESCROW_ORDERS.get(oid)
    if not o:
        await callback.answer("Заказ не найден", show_alert=True)
        return
    if o.get("status") != "pending_transfer":
        await callback.answer("Уже решено", show_alert=True)
        return
    price = float(o["price_rub"])
    buyer_id = int(o["buyer_id"])
    seller_id = int(o["seller_id"])
    if action == "refund":
        USER_RUB_BALANCE[buyer_id] = round(get_rub_balance(buyer_id) + price, 2)
        o["status"] = "refunded"
        await save_data()
        await callback.message.edit_text(callback.message.html_text + "\n\n💸 <b>Деньги возвращены покупателю</b>", parse_mode="HTML")
        if bot:
            for who, txt in ((buyer_id, f"💸 Спор решён в твою пользу: {price:.0f} ₽ возвращены на баланс."),
                              (seller_id, f"⚠️ Спор по заказу «{html.escape(o['title'])}» решён в пользу покупателя, деньги возвращены.")):
                try:
                    await bot.send_message(who, txt, parse_mode="HTML")
                except Exception:
                    pass
        await callback.answer("Возвращено покупателю")
    else:
        seller_cut = round(price * (1 - MARKET_FEE_PCT / 100), 2)
        commission = round(price - seller_cut, 2)
        USER_RUB_BALANCE[seller_id] = round(get_rub_balance(seller_id) + seller_cut, 2)
        PLATFORM_REVENUE_RUB = round(PLATFORM_REVENUE_RUB + commission, 2)
        USER_RUB_BALANCE[OWNER_ID] = round(get_rub_balance(OWNER_ID) + commission, 2)
        o["status"] = "done"
        o["seller_cut"] = seller_cut
        o["commission"] = commission
        await save_data()
        await callback.message.edit_text(callback.message.html_text + "\n\n✅ <b>Деньги отданы продавцу</b>", parse_mode="HTML")
        if bot:
            for who, txt in ((seller_id, f"✅ Спор решён в твою пользу: {seller_cut:.0f} ₽ зачислены на баланс."),
                              (buyer_id, f"⚠️ Спор по заказу «{html.escape(o['title'])}» решён в пользу продавца.")):
                try:
                    await bot.send_message(who, txt, parse_mode="HTML")
                except Exception:
                    pass
        await callback.answer("Отдано продавцу")


@dp.callback_query(F.data.startswith("mdj:"))
async def cb_mod_join_chat(callback: CallbackQuery):
    """Владелец/модератор подключается к спорному чату: в переписку покупателя и продавца падает системное сообщение."""
    if not is_admin(callback.from_user.id):
        await callback.answer("Только для владельца/модератора", show_alert=True)
        return
    oid = callback.data.split(":", 1)[1]
    o = ESCROW_ORDERS.get(oid)
    if not o:
        await callback.answer("Заказ не найден", show_alert=True)
        return
    tid = ensure_chat_thread(int(o["buyer_id"]), int(o["seller_id"]), order_id=oid, title=o.get("title", ""))
    mod_name = display_name(callback.from_user)
    CHAT_THREADS[tid].setdefault("messages", []).append({
        "from": 0, "text": f"👮 Модератор {mod_name} подключился к чату и разбирает спор по этому заказу.",
        "ts": int(time.time()), "system": True,
    })
    CHAT_THREADS[tid]["mod_id"] = callback.from_user.id
    await save_data()
    await callback.answer("Подключено — сообщение отправлено в чат")
    await callback.message.answer(
        f"✅ Ты подключён к переписке по заказу «{html.escape(o.get('title', ''))}».\n\n"
        f"Прочитать переписку: <code>/modchat {oid}</code>\nОтветить от имени модератора: <code>/modsay {oid} текст</code>",
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "sub_set")
async def cb_sub_set(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    WAITING_INPUT[callback.from_user.id] = "set_channel"
    await callback.message.edit_text(
        "📣 <b>Установка канала</b>\n\n1️⃣ Добавь бота в канал <b>администратором</b>.\n"
        "2️⃣ Перешли сюда <b>любое сообщение из этого канала</b> (или отправь @username / ID вида <code>-100…</code>).\n\n"
        "Подойдёт любой канал, в том числе закрытый.",
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ Отмена", "owner_sub")]]),
    )
    await callback.answer()


@dp.callback_query(F.data == "sub_link")
async def cb_sub_link(callback: CallbackQuery):
    if not _owner_only(callback) or not REQ_CHANNEL:
        await callback.answer("Сначала установи канал", show_alert=True)
        return
    PENDING_CHANNEL[callback.from_user.id] = dict(REQ_CHANNEL)
    WAITING_INPUT[callback.from_user.id] = "set_channel_link"
    await callback.message.edit_text(
        "🔗 Отправь ссылку на канал вида <code>https://t.me/...</code> — её увидят люди на экране подписки.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn(f"Использовать {DEFAULT_CHANNEL_LINK[:30]}…", "sub_link_default")], [_btn("⬅️ Отмена", "owner_sub")]]),
    )
    await callback.answer()


async def _finish_channel(uid: int, link: str) -> str:
    global REQ_CHANNEL
    pend = PENDING_CHANNEL.pop(uid, None)
    WAITING_INPUT.pop(uid, None)
    if not pend:
        return "Нет данных канала, начни заново."
    pend["link"] = link
    REQ_CHANNEL = pend
    SUB_CACHE.clear()
    await save_data()
    return f"✅ Обязательная подписка включена: <b>{html.escape(pend['title'])}</b>"


@dp.callback_query(F.data == "sub_link_default")
async def cb_sub_link_default(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    text = await _finish_channel(callback.from_user.id, DEFAULT_CHANNEL_LINK)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("📣 К подписке", "owner_sub")]]))
    await callback.answer()


@dp.callback_query(F.data == "sub_del")
async def cb_sub_del(callback: CallbackQuery):
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    await callback.message.edit_text(
        "⚠️ Убрать обязательную подписку? Бот и мини-апп станут доступны всем. Потом канал можно поставить снова — любой.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("🗑 Да, убрать", "sub_del_yes")], [_btn("⬅️ Нет", "owner_sub")]]),
    )
    await callback.answer()


@dp.callback_query(F.data == "sub_del_yes")
async def cb_sub_del_yes(callback: CallbackQuery):
    global REQ_CHANNEL
    if not _owner_only(callback):
        await callback.answer("Только для владельца", show_alert=True)
        return
    REQ_CHANNEL = None
    SUB_CACHE.clear()
    await save_data()
    await callback.message.edit_text("✅ Обязательная подписка выключена.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("📣 К подписке", "owner_sub")]]))
    await callback.answer()


@dp.message(lambda m: m.from_user is not None and WAITING_INPUT.get(m.from_user.id) == "set_card_req")
async def on_card_req_input(message: Message):
    global CARD_REQUISITES
    uid = message.from_user.id
    if not is_owner(uid):
        return
    txt = (message.text or "").strip()
    if not txt:
        await message.answer("Пришли текстом реквизиты.")
        return
    CARD_REQUISITES = txt[:300]
    WAITING_INPUT.pop(uid, None)
    await save_data()
    await message.answer(
        f"✅ Реквизиты сохранены:\n<code>{html.escape(CARD_REQUISITES)}</code>\n\nТеперь в мини-аппе появится оплата по СБП/карте.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("⬅️ В панель", "owner_panel")]]),
    )


@dp.message(lambda m: m.from_user is not None and WAITING_INPUT.get(m.from_user.id) in ("set_channel", "set_channel_link"))
async def on_channel_input(message: Message):
    uid = message.from_user.id
    if not is_owner(uid):
        return
    if WAITING_INPUT.get(uid) == "set_channel":
        chat = None
        fo = getattr(message, "forward_origin", None)
        if fo is not None and getattr(fo, "chat", None):
            chat = fo.chat
        elif getattr(message, "forward_from_chat", None):
            chat = message.forward_from_chat
        ref = None
        if chat is None:
            t = (message.text or "").strip()
            if t.startswith("@"):
                ref = t
            elif re.fullmatch(r"-?\d{6,}", t):
                ref = int(t)
            else:
                await message.answer("Перешли сюда любое сообщение из канала или отправь @username / ID канала.")
                return
        try:
            info = await message.bot.get_chat(chat.id if chat else ref)
            me = await message.bot.get_me()
            cm = await message.bot.get_chat_member(info.id, me.id)
        except Exception as e:
            await message.answer(f"Не получилось найти канал: {html.escape(str(e))}\nПроверь, что бот добавлен в канал админом.", parse_mode="HTML")
            return
        if cm.status not in ("administrator", "creator"):
            await message.answer("Бот есть в канале, но он не администратор. Сделай его админом и пришли сообщение ещё раз.")
            return
        link = f"https://t.me/{info.username}" if getattr(info, "username", None) else ""
        PENDING_CHANNEL[uid] = {"id": info.id, "title": info.title or "Канал", "link": link}
        if link:
            await message.answer(await _finish_channel(uid, link), parse_mode="HTML",
                                 reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("📣 К подписке", "owner_sub")]]))
            return
        WAITING_INPUT[uid] = "set_channel_link"
        await message.answer(
            f"Канал <b>{html.escape(info.title or '')}</b> найден ✅\nОн закрытый — отправь ссылку-приглашение (<code>https://t.me/+…</code>).",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn(f"Использовать {DEFAULT_CHANNEL_LINK[:30]}…", "sub_link_default")], [_btn("⬅️ Отмена", "owner_sub")]]),
        )
        return
    t = (message.text or "").strip()
    if not t.startswith("https://t.me/"):
        await message.answer("Нужна ссылка вида https://t.me/…")
        return
    await message.answer(await _finish_channel(uid, t), parse_mode="HTML",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("📣 К подписке", "owner_sub")]]))


async def parse_account_file(raw: bytes) -> tuple[str | None, str]:
    """Возвращает (session_str, "") либо (None, текст_ошибки). Понимает .session (SQLite) и zip с tdata."""
    if raw[:2] == b"PK":   # сигнатура zip — пробуем как tdata (Telegram Desktop)
        session_str = await tdata_zip_to_string(raw)
        if not session_str:
            return None, (
                "Не смог прочитать tdata из архива. Проверь, что в zip сама папка tdata "
                "(внутри должен быть файл <code>key_datas</code>), и что на сервере установлен пакет "
                "<code>opentele</code>."
            )
        return session_str, ""
    session_str = session_file_to_string(raw)
    if not session_str:
        return None, "Не разобрал файл — пришли .session (Telethon) или .zip с папкой tdata."
    return session_str, ""


@dp.message(F.document)
async def handle_session_file(message: Message):
    uid = message.from_user.id
    wait = WAITING_INPUT.get(uid, "")
    if wait == "bulk_add" and is_admin(uid):
        await handle_bulk_file(message)
        return
    if not (wait.startswith("staff_add:") and is_admin(uid)):
        return
    _, key, *rest = wait.split(":")
    sb_mode = rest[0] if rest else "n"
    item = CATALOG.get(key)
    if not item:
        WAITING_INPUT.pop(uid, None)
        return
    doc = message.document
    status = await message.answer("⏳ Читаю файл и подключаюсь к аккаунту…")
    try:
        file = await message.bot.get_file(doc.file_id)
        buf = await message.bot.download_file(file.file_path)
        raw = buf.read() if hasattr(buf, "read") else bytes(buf)
    except Exception:
        await status.edit_text("❌ Не смог скачать файл.")
        return
    if raw[:2] == b"PK":
        await status.edit_text("⏳ Похоже на zip с tdata, конвертирую…")
    session_str, err = await parse_account_file(raw)
    if not session_str:
        await status.edit_text(f"❌ {err}", parse_mode="HTML")
        return
    info = await inspect_session(session_str)
    if info is None:
        if not TG_API_ID or not TG_API_HASH:
            await status.edit_text(
                "⚠️ Не подключился — на Render не заданы переменные <code>TG_API_ID</code> и <code>TG_API_HASH</code> "
                "(без них бот вообще не может читать сессии). Получи их на my.telegram.org → «API development tools» "
                "и добавь в Render: Settings → Environment, потом Manual Deploy. Файл не потерян — пришли его ещё раз, "
                "когда добавишь переменные.",
                parse_mode="HTML",
            )
        else:
            await status.edit_text(
                "⚠️ Сессию прочитал, но подключиться не вышло — она невалидна или отозвана (разлогинен на этом "
                "устройстве, либо аккаунт заблокирован). Попробуй другой файл этого же аккаунта или перезайди и экспортни заново."
            )
        return
    acc: dict = {"id": secrets.token_hex(3), "phone": info["phone"], "secret": session_str, "reg": info["reg"]}
    if info.get("premium"):
        acc["premium"] = True
    if sb_mode in ("0", "1"):
        acc["sb"] = sb_mode == "1"
    else:
        auto_sb = await check_spamblock(session_str)
        if auto_sb is not None:
            acc["sb"] = auto_sb
    staged = STAGED_ACCOUNTS.setdefault(key, [])
    staged.append(acc)
    PENDING_2FA[uid] = ("staged", key, len(staged) - 1)
    await save_data()
    total_staged = sum(len(v) for v in STAGED_ACCOUNTS.values())
    ci = country_info(info["phone"])
    reg_human = datetime.strptime(info["reg"], "%Y-%m-%d").strftime("%d.%m.%Y")
    await log_action(message.bot, uid, who(message.from_user), f"добавил в черновик 1 акк. из файла сессии в «{html.escape(item['title'])}»")
    sb_line = {"True": " • ⚠️ спамблок", "False": " • ✅ чист (спамблок)"}.get(str(acc.get("sb")), "")
    await status.edit_text(
        f"📝 Добавлено в <b>черновик</b> из файла: {flag_emoji(ci['iso'])} {html.escape(ci['name'])} {html.escape(info['phone'])}\n"
        f"Регистрация ≈ <b>{reg_human}</b>" + (" • Premium" if info.get("premium") else "") + sb_line + "\n\n"
        "🔑 Если у аккаунта есть пароль 2FA — пришли его следующим сообщением (просто текстом).\n"
        f"Покупателям пока не видно. В черновике всего: <b>{total_staged} шт.</b>",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⏭ Без пароля, дальше", callback_data="skip_2fa")],
            [InlineKeyboardButton(text=f"📤 Выложить всё ({total_staged} шт.)", callback_data="owner_publish")],
            [InlineKeyboardButton(text="⬅️ В панель", callback_data=panel_back_cb(uid))],
        ]),
    )
    asyncio.create_task(_brand_clean_bg(message.bot, uid, session_str, ci["name"], info["phone"]))


async def _brand_clean_bg(bot_instance: Bot, uid: int, session_str: str, country_name: str, phone: str) -> None:
    """Фоном: переименовать акк в название страны, поставить аву RIFT, почистить все чаты."""
    try:
        res = await brand_and_clean_account(session_str, country_name)
    except Exception:
        return
    parts = []
    if res.get("renamed"):
        parts.append(f"имя → «{country_name}»")
    if res.get("avatar"):
        parts.append("ава → RIFT")
    if res.get("cleaned"):
        parts.append(f"удалено чатов: {res['cleaned']}")
    if parts:
        try:
            await bot_instance.send_message(uid, f"🧹 Аккаунт {html.escape(phone)} подготовлен: " + ", ".join(parts))
        except Exception:
            pass


@dp.callback_query(F.data == "skip_2fa")
async def cb_skip_2fa(callback: CallbackQuery):
    PENDING_2FA.pop(callback.from_user.id, None)
    await callback.answer("Ок, без пароля")


@dp.message(F.text)
async def handle_text_inputs(message: Message):
    uid = message.from_user.id
    txt = (message.text or "").strip()

    # пароль 2FA для аккаунта, только что добавленного файлом сессии
    if uid in PENDING_2FA and txt and not txt.startswith("/"):
        tag, a, idx = PENDING_2FA.pop(uid)
        if tag == "staged":
            staged = STAGED_ACCOUNTS.get(a) or []
            if 0 <= idx < len(staged):
                session_part, _ = _parse_account_secret(staged[idx].get("secret", ""))
                staged[idx]["secret"] = f"{session_part}:{txt}"
                await save_data()
                await message.answer("✅ Пароль 2FA сохранён для этого аккаунта.")
        elif tag == "bulk":
            items = (BULK_BATCH.get(str(uid), {}).get(a) or {}).get("items") or []
            if 0 <= idx < len(items):
                session_part, _ = _parse_account_secret(items[idx].get("secret", ""))
                items[idx]["secret"] = f"{session_part}:{txt}"
                await save_data()
                await message.answer("✅ Пароль 2FA сохранён для этого аккаунта.")
        return

    # ответ админа реплаем на уведомление «💬 Поддержка»
    if is_admin(uid) and message.reply_to_message and txt and not txt.startswith("/"):
        m = re.search(r"ID:\s*(\d{5,})", message.reply_to_message.text or "")
        if m:
            await support_reply(message.bot, int(m.group(1)), txt)
            await log_action(message.bot, uid, who(message.from_user), f"ответил в поддержке <code>{m.group(1)}</code>: {html.escape(txt[:80])}")
            await message.answer("✅ Ответ отправлен в чат поддержки")
            return

    wait = WAITING_INPUT.get(uid)
    if not wait:
        return

    if wait == "dep_amt:stars":
        if not txt.isdigit() or int(txt) <= 0:
            await message.answer("Введи целое число звёзд больше нуля.")
            return
        stars_cnt = int(txt)
        WAITING_INPUT.pop(uid, None)
        rub_preview = round(stars_cnt * RUB_PER_STAR, 2)
        await message.bot.send_invoice(
            chat_id=uid,
            title=f"Пополнение баланса ({rub_preview:.2f} ₽)",
            description=f"Зачисление {rub_preview:.2f} ₽ на баланс за {stars_cnt} ⭐",
            payload=f"rub_stars:{uid}:{stars_cnt}",
            currency="XTR",
            prices=[LabeledPrice(label=f"{stars_cnt} ⭐", amount=stars_cnt)],
        )
        return

    if wait == "dep_amt:usdt":
        try:
            usdt_amt = float(txt.replace(",", "."))
        except ValueError:
            await message.answer("Введи сумму в USDT больше нуля.")
            return
        if usdt_amt <= 0:
            await message.answer("Сумма в USDT должна быть больше нуля.")
            return
        WAITING_INPUT.pop(uid, None)
        if usdt_amt < MIN_USDT:
            await message.answer(f"Минимум {MIN_USDT} USDT.")
            WAITING_INPUT[uid] = "dep_amt:usdt"
            return
        exact = usdt_amount_for(uid, usdt_amt)
        rub_est = round(float(exact) * RUB_PER_USDT, 2)
        await save_data()
        await message.answer(
            f"💎 <b>Пополнение USDT</b>\n\n"
            f"Переведи <b>ровно {exact} USDT</b> (~<b>{rub_est:.2f} ₽</b>) на кошелёк:\n<code>{CRYPTO_WALLET}</code>\n\n"
            f"⚠️ <b>Сумма должна совпадать до 6-го знака</b> — по ней бот поймёт, что это твой перевод.\n\n"
            "Зачисление автоматическое — обычно в течение минуты после подтверждения сети.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ В меню", callback_data="back_main")],
            ]),
        )
        return

    if wait in ("phone_add", "sell_phone", "giftacc_phone") and (is_admin(uid) or wait in ("sell_phone", "giftacc_phone")):
        if wait == "giftacc_phone" and not is_owner(uid):
            WAITING_INPUT.pop(uid, None)
            return
        mode = "admin" if wait == "phone_add" else ("giftacc" if wait == "giftacc_phone" else "sell")
        phone = re.sub(r"[^\d+]", "", txt)
        if not phone.startswith("+"):
            phone = "+" + phone
        if len(phone) < 8:
            await message.answer("Номер должен быть в международном формате, например <code>+79991234567</code>.", parse_mode="HTML")
            return
        old = PENDING_PHONE_LOGIN.pop(uid, None)
        if old and old.get("client"):
            try:
                await old["client"].disconnect()
            except Exception:
                pass
        client = TelegramClient(StringSession(), TG_API_ID, TG_API_HASH)
        try:
            await client.connect()
            sent = await client.send_code_request(phone)
        except PhoneNumberInvalidError:
            await message.answer("❌ Telegram говорит, что номер невалидный. Проверь формат и попробуй ещё раз.")
            try:
                await client.disconnect()
            except Exception:
                pass
            return
        except FloodWaitError as e:
            await message.answer(f"⏳ Telegram просит подождать {e.seconds} сек. перед запросом кода для этого номера.")
            try:
                await client.disconnect()
            except Exception:
                pass
            return
        except Exception as e:
            await message.answer(f"❌ Не получилось запросить код: {html.escape(str(e)[:200])}")
            try:
                await client.disconnect()
            except Exception:
                pass
            return
        PENDING_PHONE_LOGIN[uid] = {"client": client, "phone": phone, "hash": sent.phone_code_hash, "mode": mode}
        WAITING_INPUT[uid] = "phone_code"
        await message.answer(
            f"✅ Код отправлен на <b>{html.escape(phone)}</b> (придёт в Telegram на другом устройстве, либо СМС).\n"
            "Введи код сюда одним сообщением. Запрашивать код заново можно сколько угодно раз.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔁 Запросить код ещё раз", callback_data="phone_resend")],
                [InlineKeyboardButton(text="⬅️ Отмена", callback_data="phone_cancel")],
            ]),
        )
        return

    if wait == "phone_code" and (is_admin(uid) or (PENDING_PHONE_LOGIN.get(uid) or {}).get("mode") in ("sell", "giftacc")):
        st = PENDING_PHONE_LOGIN.get(uid)
        if not st or not st.get("client"):
            WAITING_INPUT.pop(uid, None)
            await message.answer("⚠️ Сессия входа устарела (бот перезапускался?). Начни заново.")
            return
        mode = st.get("mode", "admin")
        code = re.sub(r"\D", "", txt)
        retry_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔁 Запросить код ещё раз", callback_data="phone_resend")],
            [InlineKeyboardButton(text="⬅️ Отмена", callback_data="phone_cancel")],
        ])
        try:
            await st["client"].sign_in(phone=st["phone"], code=code, phone_code_hash=st["hash"])
        except SessionPasswordNeededError:
            WAITING_INPUT[uid] = "phone_2fa"
            await message.answer("🔑 На аккаунте включён пароль (2FA). Введи его сюда одним сообщением.",
                                  reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Отмена", callback_data="phone_cancel")]]))
            return
        except PhoneCodeInvalidError:
            await message.answer("❌ Неверный код. Введи ещё раз, либо запроси новый кнопкой ниже.", reply_markup=retry_kb)
            return
        except PhoneCodeExpiredError:
            await message.answer("❌ Код устарел. Запроси новый кнопкой ниже.", reply_markup=retry_kb)
            return
        except Exception as e:
            await message.answer(f"❌ Ошибка входа: {html.escape(str(e)[:200])}", reply_markup=retry_kb)
            return
        await _finish_phone_login(message, uid, st["client"], mode=mode)
        return

    if wait == "phone_2fa" and (is_admin(uid) or (PENDING_PHONE_LOGIN.get(uid) or {}).get("mode") in ("sell", "giftacc")):
        st = PENDING_PHONE_LOGIN.get(uid)
        if not st or not st.get("client"):
            WAITING_INPUT.pop(uid, None)
            await message.answer("⚠️ Сессия входа устарела. Начни заново.")
            return
        mode = st.get("mode", "admin")
        try:
            await st["client"].sign_in(password=txt)
        except Exception as e:
            await message.answer(
                f"❌ Не подошло: {html.escape(str(e)[:200])}. Попробуй ввести пароль ещё раз.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Отмена", callback_data="phone_cancel")]]),
            )
            return
        await _finish_phone_login(message, uid, st["client"], mode=mode)
        return

    if wait == "sell_price":
        st = PENDING_SELL.get(uid)
        if not st:
            WAITING_INPUT.pop(uid, None)
            await message.answer("⚠️ Сессия добавления устарела, начни заново кнопкой «Продать аккаунт».")
            return
        t = txt.replace(",", ".").replace(" ", "").strip()
        try:
            price = float(t)
            assert price > 0
        except Exception:
            await message.answer("Нужно положительное число, например <code>350</code>.", parse_mode="HTML")
            return
        WAITING_INPUT.pop(uid, None)
        PENDING_SELL.pop(uid, None)
        acc = st["acc"]
        ci = st["ci"]
        acc["price_rub"] = round(price, 2)
        key = ensure_market_position(ci["iso"], ci["name"], price)
        CATALOG[key].setdefault("accounts", []).append(acc)
        ensure_account_ids()
        await save_data()
        await log_action(message.bot, uid, who(message.from_user), f"выставил на продажу акк {html.escape(acc.get('phone',''))} за {price:.0f} ₽")
        cut = round(price * (1 - MARKET_FEE_PCT / 100), 2)
        await message.answer(
            f"✅ <b>Аккаунт выставлен на продажу!</b>\n"
            f"Цена: <b>{price:.0f} ₽</b> • Комиссия площадки: {MARKET_FEE_PCT:.0f}%\n"
            f"При продаже тебе зачислится ~<b>{cut:.0f} ₽</b> на баланс с продаж.\n\n"
            "Если сам завершишь сессию бота в Telegram (Настройки → Устройства), аккаунт автоматически снимется с продажи.",
            parse_mode="HTML",
            reply_markup=main_menu_keyboard(uid),
        )
        asyncio.create_task(refresh_live_post())
        return

    if wait == "staff_check_bal" and is_admin(uid):
        if not txt.isdigit():
            await message.answer("Нужен числовой ID.")
            return
        WAITING_INPUT.pop(uid, None)
        target_id = int(txt)
        await log_action(message.bot, uid, who(message.from_user), f"смотрел баланс <code>{target_id}</code>")
        await message.answer(
            f"💰 Баланс пользователя <code>{target_id}</code>: <b>{get_rub_balance(target_id):.2f} ₽</b>",
            parse_mode="HTML",
            reply_markup=main_menu_keyboard(uid),
        )
        return

    if (wait.startswith("lb_add:") or wait.startswith("lb_edit:")) and is_owner(uid):
        wparts = wait.split(":")
        is_edit = wparts[0] == "lb_edit"
        kind = wparts[1]
        edit_idx = int(wparts[2]) if is_edit else None
        parts = [p.strip() for p in txt.split("|")]
        try:
            if kind == "buyers":
                name, buys_raw, spent_raw = parts[0], parts[1], parts[2]
                buys = int(float(buys_raw.replace(",", ".")))
                spent = float(spent_raw.replace(",", "."))
                assert name and buys > 0 and spent >= 0
                entry = {"name": name, "buys": buys, "spent": spent}
            else:
                name, dep_raw = parts[0], parts[1]
                dep = float(dep_raw.replace(",", "."))
                assert name and dep > 0
                entry = {"name": name, "dep": dep}
        except (IndexError, ValueError, AssertionError):
            hint = "<code>Имя | кол-во покупок | сумма в ₽</code>" if kind == "buyers" else "<code>Имя | сумма в ₽</code>"
            await message.answer(f"❌ Не разобрал. Формат: {hint}", parse_mode="HTML")
            return
        WAITING_INPUT.pop(uid, None)
        lst = FAKE_LEADERS.setdefault(kind, [])
        if is_edit:
            if 0 <= edit_idx < len(lst):
                lst[edit_idx] = entry
                msg = "✅ Запись изменена."
            else:
                lst.append(entry)
                msg = "⚠️ Старая запись уже была удалена — добавил как новую."
        else:
            lst.append(entry)
            msg = "✅ Запись добавлена."
        await save_data()
        text, kb = lb_menu_text_kb(kind)
        await message.answer(f"{msg}\n\n{text}", parse_mode="HTML", reply_markup=kb)
        return

    if wait == "bulk_prices" and is_admin(uid):
        bucket = BULK_BATCH.get(str(uid)) or {}
        if not bucket:
            WAITING_INPUT.pop(uid, None)
            await message.answer("Партия уже пуста.")
            return
        matched, unmatched = [], []
        for part in txt.replace("\n", ",").split(","):
            part = part.strip()
            if not part:
                continue
            m = re.match(r"^(.+?)\s+([\d.,]+)\s*$", part)
            if not m:
                unmatched.append(part)
                continue
            name_raw, price_raw = m.group(1).strip(), m.group(2).replace(",", ".")
            try:
                price = float(price_raw)
                assert price > 0
            except (ValueError, AssertionError):
                unmatched.append(part)
                continue
            iso = find_iso_by_name(name_raw)
            if not iso or iso not in bucket:
                unmatched.append(part)
                continue
            matched.append((iso, price))

        if not matched:
            await message.answer(
                "❌ Не распознал ни одной пары «страна цена». Проверь названия (как они есть в списке стран бота) "
                "и формат: <code>Бразилия 100, Украина 400</code>.\n\n" + bulk_tally_text(uid),
                parse_mode="HTML",
            )
            return

        moved_total = 0
        done_titles = []
        for iso, price in matched:
            group = bucket.get(iso)
            if not group or not group["items"]:
                continue
            key = ensure_position_key(iso, group["name"], price)
            staged = STAGED_ACCOUNTS.setdefault(key, [])
            staged.extend(group["items"])
            moved_total += len(group["items"])
            done_titles.append(f"{flag_emoji(iso)} {group['name']} — {price:.0f} ₽ ×{len(group['items'])}")
            del bucket[iso]

        if not bucket:
            BULK_BATCH.pop(str(uid), None)
            WAITING_INPUT.pop(uid, None)
            PENDING_2FA.pop(uid, None)
        await save_data()
        await log_action(message.bot, uid, who(message.from_user), f"массовая загрузка: оценил и в черновик <b>{moved_total}</b> акк.")

        text = f"✅ В черновик добавлено: <b>{moved_total} шт.</b>\n" + "\n".join(done_titles)
        if unmatched:
            text += "\n\n⚠️ Не распознал: " + html.escape(", ".join(unmatched))
        if bucket:
            text += "\n\n" + bulk_tally_text(uid) + "\n\nЕщё остались без цены — напиши цены для них тоже."
        else:
            text += "\n\nВся партия разобрана."
        total_staged = sum(len(v) for v in STAGED_ACCOUNTS.values())
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"📤 Выложить всё ({total_staged} шт.)", callback_data="owner_publish")],
            [InlineKeyboardButton(text="⬅️ В панель", callback_data=panel_back_cb(uid))],
        ])
        await message.answer(text, parse_mode="HTML", reply_markup=kb)
        return

    if wait.startswith("staff_add:") and is_admin(uid):
        _, key, *rest = wait.split(":")
        sb_mode = rest[0] if rest else "n"
        item = CATALOG.get(key)
        if not item:
            WAITING_INPUT.pop(uid, None)
            return
        added, notes, countries = 0, [], {}
        staged = STAGED_ACCOUNTS.setdefault(key, [])
        for line in txt.splitlines():
            if not line.strip():
                continue
            acc, warn = parse_account_line(line)
            notes.extend(warn)
            if not acc:
                continue
            if "sb" not in acc and sb_mode in ("0", "1"):
                acc["sb"] = sb_mode == "1"
            staged.append(acc)
            added += 1
            ci = country_info(acc["phone"])
            countries[(ci["iso"], ci["name"])] = countries.get((ci["iso"], ci["name"]), 0) + 1
        WAITING_INPUT.pop(uid, None)
        await save_data()
        summary = "  ".join(f"{flag_emoji(i)} {n} ×{c}" for (i, n), c in countries.items())
        await log_action(message.bot, uid, who(message.from_user), f"добавил в черновик <b>{added}</b> акк. в «{html.escape(item['title'])}» ({SB_LABEL.get(sb_mode, '')})")
        total_staged = sum(len(v) for v in STAGED_ACCOUNTS.values())
        text = (
            f"📝 Добавлено в <b>черновик</b>: <b>{added} шт.</b> в <b>{html.escape(item['title'])}</b>.\n{summary}\n\n"
            "Покупателям пока не видно.\n"
            f"Всего в черновике: <b>{total_staged} шт.</b> Жми «Выложить», когда закончишь добавлять все позиции."
        )
        if notes:
            text += "\n⚠️ " + html.escape("; ".join(notes[:5]))
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="➕ Добавить ещё", callback_data="bulk_start")],
            [InlineKeyboardButton(text=f"📤 Выложить всё ({total_staged} шт.)", callback_data="owner_publish")],
            [InlineKeyboardButton(text="⬅️ В панель", callback_data=panel_back_cb(uid))],
        ])
        await message.answer(text, parse_mode="HTML", reply_markup=kb)
        return

    if wait.startswith("pos_price:") and is_admin(uid):
        key = wait.split(":", 1)[1]
        item = CATALOG.get(key)
        try:
            price = float(txt.replace(",", "."))
            assert price > 0
        except (ValueError, AssertionError):
            await message.answer("Нужна цена числом больше нуля, например 60")
            return
        WAITING_INPUT.pop(uid, None)
        if item:
            old_price = item["price_rub"]
            item["price_rub"] = price
            await save_data()
            await log_action(message.bot, uid, who(message.from_user), f"изменил цену «{html.escape(item['title'])}»: {old_price:.0f} → {price:.0f} ₽")
            await message.answer(
                f"✅ Цена <b>{html.escape(item['title'])}</b> теперь <b>{price:.0f} ₽</b>.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("📦 К позиции", f"pos_view:{key}")]]),
            )
        return

    if wait == "owner_new_cat" and is_admin(uid):
        parts = [p.strip() for p in txt.split("|", 3)]
        if len(parts) < 3:
            await message.answer("Формат: <code>ключ|Название|Цена_в_рублях|Описание</code>", parse_mode="HTML")
            return
        key, title, price_raw = parts[0], parts[1], parts[2]
        desc = parts[3] if len(parts) > 3 else ""
        if key in CATALOG:
            existing = CATALOG[key]
            await message.answer(
                f"❌ Ключ <code>{html.escape(key)}</code> уже занят позицией «{html.escape(existing['title'])}». "
                f"Придумай другой ключ, либо удали старую позицию через «Позиции / удаление», если хотел заменить её.",
                parse_mode="HTML",
            )
            return
        try:
            price_rub = float(price_raw.replace(",", "."))
        except ValueError:
            await message.answer("Цена должна быть числом.")
            return
        WAITING_INPUT.pop(uid, None)
        await log_action(message.bot, uid, who(message.from_user), f"создал позицию «{html.escape(title)}» ({price_rub:.0f} ₽)")
        CATALOG[key] = {
            "title": title,
            "price_rub": price_rub,
            "description": desc,
            "accounts": [],
        }
        await save_data()
        await message.answer(
            f"✅ Позиция <b>{title}</b> (<code>{key}</code>) сохранена — {price_rub:.0f} ₽.",
            parse_mode="HTML",
            reply_markup=main_menu_keyboard(uid),
        )
        return

    if not is_owner(uid):
        return

    if wait == "promo_new":
        parts = [p.strip() for p in txt.split("|")]
        try:
            code = re.sub(r"[^A-Za-z0-9_-]", "", parts[0]).upper()
            amount = float(parts[1].replace(",", "."))
            limit = int(parts[2]) if len(parts) > 2 and parts[2] else 0
            assert code and amount > 0 and limit >= 0
        except Exception:
            await message.answer("Формат: <code>КОД|сумма|лимит</code>, например <code>START|10|100</code>", parse_mode="HTML")
            return
        WAITING_INPUT.pop(uid, None)
        PROMOS[code] = {"amount": amount, "limit": limit, "used": [], "active": True}
        await save_data()
        await message.answer(
            f"✅ Промокод <code>{code}</code> создан: +{amount:.0f} ₽, лимит {limit or '∞'}.",
            parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("🎟 К промокодам", "owner_promos")]]),
        )
        return

    if wait == "bcast":
        WAITING_INPUT.pop(uid, None)
        BCAST_PENDING[uid] = message.html_text
        await message.answer(
            f"📢 <b>Предпросмотр</b>\n\n{message.html_text}\n\n━━━━━━━━━━\nПолучателей: <b>{len(all_user_ids())}</b>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("✅ Отправить всем", "bcast_go")], [_btn("❌ Отмена", "bcast_cancel")]]),
        )
        return

    if wait == "owner_give_bal":
        parts = txt.split()
        if len(parts) != 2 or not parts[0].isdigit():
            await message.answer("Формат: <code>USER_ID СУММА_РУБЛЕЙ</code>", parse_mode="HTML")
            return
        target_id = int(parts[0])
        try:
            rub_amt = float(parts[1].replace(",", "."))
        except ValueError:
            await message.answer("Сумма должна быть числом.")
            return
        WAITING_INPUT.pop(uid, None)
        tx_add(target_id, "gift", rub_amt, "от магазина")
        new_bal = await add_rub_balance(target_id, rub_amt)
        await message.answer(
            f"✅ Выдано <b>{rub_amt:.2f} ₽</b> пользователю <code>{target_id}</code>. Баланс: <b>{new_bal:.2f} ₽</b>.",
            parse_mode="HTML",
            reply_markup=main_menu_keyboard(uid),
        )
        return

    if wait in ("owner_add_adm", "owner_del_adm"):
        if not txt.isdigit():
            await message.answer("Нужен числовой USER_ID.")
            return
        WAITING_INPUT.pop(uid, None)
        adm_id = int(txt)
        if wait == "owner_add_adm":
            ADMIN_IDS.add(adm_id)
            msg = f"✅ Пользователь <code>{adm_id}</code> назначен админом."
        else:
            ADMIN_IDS.discard(adm_id)
            msg = f"✅ Админка у <code>{adm_id}</code> снята."
        await save_data()
        await message.answer(msg, parse_mode="HTML", reply_markup=main_menu_keyboard(uid))


# ───────────────────────── HTTP API для мини-аппа ─────────────────────────

def _cors_response(payload: dict, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers=CORS_HEADERS)


def auth_user(request: web.Request) -> dict | None:
    """Пользователь берётся ТОЛЬКО из подписанных Telegram данных — подделать id нельзя.
    Два пути: мини-апп внутри Telegram (X-Init-Data) или веб-версия сайта в браузере (X-Web-Token,
    выданный после входа через Telegram Login Widget)."""
    user = verify_init_data(request.headers.get("X-Init-Data", ""))
    if user:
        USER_NAMES[int(user["id"])] = display_name(user)
        LAST_SEEN[int(user["id"])] = time.time()
        return user
    uid = verify_web_token(request.headers.get("X-Web-Token", ""))
    if uid is not None:
        prof = WEB_USER_PROFILES.get(uid)
        if prof:
            LAST_SEEN[uid] = time.time()
            return prof
    return None


def _unauth() -> web.Response:
    return _cors_response({"ok": False, "error": "Откройте приложение через Telegram"}, status=401)


async def _json(request: web.Request) -> dict:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


async def api_options(request: web.Request) -> web.Response:
    return web.Response(status=204, headers=CORS_HEADERS)


async def api_health(request: web.Request) -> web.Response:
    return web.Response(text="ok", headers=CORS_HEADERS)


async def api_public_config(request: web.Request) -> web.Response:
    """Публичные данные без авторизации — нужны до входа, чтобы отрисовать кнопку «Войти через Telegram» на веб-версии."""
    return _cors_response({"ok": True, "bot_username": BOT_USERNAME})


async def api_web_login(request: web.Request) -> web.Response:
    """Вход на веб-версию сайта (вне Telegram) через Telegram Login Widget.
    Фронт шлёт объект, который виджет вернул в onTelegramAuth(user), мы проверяем подпись
    и выдаём самодостаточный токен — его фронт кладёт в localStorage и шлёт заголовком дальше."""
    data = await _json(request)
    user = verify_telegram_login_widget(data)
    if not user:
        return _cors_response({"ok": False, "error": "Не удалось подтвердить вход через Telegram"}, status=401)
    uid = int(user["id"])
    profile = {
        "id": uid,
        "username": str(user.get("username") or ""),
        "first_name": str(user.get("first_name") or ""),
        "photo_url": str(user.get("photo_url") or ""),
    }
    WEB_USER_PROFILES[uid] = profile
    USER_NAMES[uid] = display_name(profile)
    KNOWN_USERS.add(uid)
    await save_data()
    return _cors_response({"ok": True, "token": make_web_token(uid), "user": profile})


async def api_state(request: web.Request) -> web.Response:
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    sp = str(user.get("_sp") or "")
    ref = int(sp[4:]) if sp.startswith("ref_") and sp[4:].isdigit() else None
    await register_user(uid, display_name(user), ref)
    return _cors_response(build_state_payload(uid))


async def api_buy(request: web.Request) -> web.Response:
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    item_key = str(data.get("item_key") or "").strip()
    if not item_key:
        return _cors_response({"ok": False, "error": "Не указана позиция"}, status=400)
    if not check_rate_limit(uid, "api_buy", 1.2):
        return _cors_response({"ok": False, "error": "Слишком частые запросы"}, status=429)

    acc_ids_raw = data.get("acc_ids")
    if isinstance(acc_ids_raw, list) and len(acc_ids_raw) >= 2:
        acc_ids = [str(x).strip() for x in acc_ids_raw if str(x).strip()]
        recs, err, discount_pct = await do_purchase_multi(uid, item_key, acc_ids)
        if err:
            return _cors_response({"ok": False, "error": err}, status=400)
        if bot:
            total = sum(r["price_rub"] for r in recs)
            await notify_owner(
                bot,
                f"🛒 <b>MiniApp покупка ×{len(recs)}</b>{f' (скидка {discount_pct:.0f}%)' if discount_pct else ''}\n"
                f"{html.escape(display_name(user))} (<code>{uid}</code>)\n"
                f"{html.escape(recs[0]['title'])} — <b>{total:.2f} ₽</b>",
            )
        return _cors_response({
            "ok": True,
            "orders": [{"order_id": r["order_id"], "phone": r["phone"], "two_fa": r["two_fa"]} for r in recs],
            "order_id": recs[0]["order_id"], "phone": recs[0]["phone"], "two_fa": recs[0]["two_fa"],
            "discount_pct": discount_pct, "balance_rub": get_rub_balance(uid),
        })

    acc_id = str(data.get("acc_id") or "").strip() or None
    rec, err = await do_purchase(uid, item_key, acc_id)
    if err:
        return _cors_response({"ok": False, "error": err}, status=400)

    if bot:
        await notify_owner(
            bot,
            f"🛒 <b>MiniApp покупка</b>\n{html.escape(display_name(user))} (<code>{uid}</code>)\n"
            f"{html.escape(rec['title'])} — <b>{rec['price_rub']:.2f} ₽</b>\n"
            f"<code>{rec['order_id']}</code> • <code>{rec['phone']}</code>\nОстаток: {rec['left']} шт.",
        )
    return _cors_response({"ok": True, "order_id": rec["order_id"], "phone": rec["phone"],
                           "two_fa": rec["two_fa"], "balance_rub": get_rub_balance(uid)})


async def api_deposit(request: web.Request) -> web.Response:
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    method = str(data.get("method") or "").strip().lower()
    try:
        amount = float(str(data.get("amount") or "0").replace(",", "."))
    except (ValueError, TypeError):
        amount = 0.0
    if amount <= 0 or method not in ("usdt", "card", "gift"):
        return _cors_response({"ok": False, "error": "Проверьте сумму и способ оплаты"}, status=400)
    if not check_rate_limit(uid, "api_dep", 1.0):
        return _cors_response({"ok": False, "error": "Подождите секунду и попробуйте снова"}, status=429)

    if method == "card":
        if not CARD_REQUISITES:
            return _cors_response({"ok": False, "error": "Оплата по СБП/карте пока не настроена"}, status=400)
        if amount < 1:
            return _cors_response({"ok": False, "error": "Минимум 1 ₽"}, status=400)
        existing = next((i for i, d in CARD_DEPOSITS.items() if d.get("uid") == uid and d.get("status") == "pending"), None)
        if existing:
            return _cors_response({"ok": True, "deposit_id": existing, "requisites": CARD_REQUISITES, "already": True})
        did = secrets.token_hex(4)
        CARD_DEPOSITS[did] = {"uid": uid, "amount_rub": round(amount, 2), "ts": time.time(), "status": "pending"}
        await save_data()
        if bot:
            try:
                await bot.send_message(
                    OWNER_ID,
                    f"💳 Заявка на пополнение по СБП/карте\n"
                    f"От: <code>{uid}</code> ({html.escape(display_name(user))})\n"
                    f"Сумма: <b>{amount:.2f} ₽</b>\n\nПроверь перевод и подтверди:",
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"card_dep:{did}:ok"),
                        InlineKeyboardButton(text="❌ Отклонить", callback_data=f"card_dep:{did}:no"),
                    ]]),
                )
            except Exception:
                pass
        return _cors_response({"ok": True, "deposit_id": did, "requisites": CARD_REQUISITES})

    if method == "gift":
        if not GIFT_ACCOUNT_SESSION or not GIFT_ACCOUNT_USERNAME:
            return _cors_response({"ok": False, "error": "Пополнение подарками сейчас недоступно"}, status=400)
        stars_target = max(1, int(round(amount)))
        combo, total_stars = gift_combo_for(stars_target)
        if not combo:
            return _cors_response({"ok": False, "error": "Не удалось подобрать подарки на эту сумму"}, status=400)
        code = secrets.token_hex(3).upper()
        PENDING_GIFT_DEPOSITS[code] = {
            "uid": uid, "target_stars": stars_target, "combo": combo, "total_stars": total_stars,
            "stars_got": 0, "rub": round(total_stars * RUB_PER_STAR, 2), "ts": int(time.time()), "status": "pending",
        }
        await save_data()
        return _cors_response({
            "ok": True, "code": code, "username": GIFT_ACCOUNT_USERNAME,
            "combo": combo, "total_stars": total_stars, "rub": round(total_stars * RUB_PER_STAR, 2),
        })

    if amount < MIN_USDT:
        return _cors_response({"ok": False, "error": f"Минимум {MIN_USDT} USDT"}, status=400)
    exact = usdt_amount_for(uid, amount)
    await save_data()
    return _cors_response({
        "ok": True,
        "wallet": CRYPTO_WALLET,
        "exact_amount": exact,
        "estimated_rub": round(float(exact) * RUB_PER_USDT, 2),
    })


async def api_code(request: web.Request) -> web.Response:
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    order_id = str(data.get("order_id") or "").strip()
    if not check_rate_limit(uid, "api_code", 2.0):
        return _cors_response({"ok": False, "error": "Слишком частые запросы кода"}, status=429)

    target = None
    for rec in reversed(PURCHASE_HISTORY.get(uid, [])):
        if isinstance(rec, dict) and (not order_id or rec.get("order_id") == order_id):
            target = rec
            break
    if not target:
        return _cors_response({"ok": False, "error": "Заказ не найден"}, status=404)

    if target.get("code"):
        return _cors_response({"ok": True, "code": target["code"]})

    fetched = await fetch_tg_login_code(target.get("session_string", ""))
    if fetched:
        target["code"] = fetched
        await save_data()
        return _cors_response({"ok": True, "code": fetched})

    if bot and not target.get("code_requested"):   # владельцу — только первый запрос, дальше идёт опрос
        target["code_requested"] = True
        await save_data()
        await notify_owner(
            bot,
            f"📩 MiniApp запрос кода от <code>{uid}</code> (<code>{target.get('phone')}</code>).\n"
            f"Отправь: <code>/code {uid} КОД</code>",
        )
    return _cors_response({"ok": False, "error": "Запрос отправлен, код скоро придёт"})


async def api_review(request: web.Request) -> web.Response:
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    order_id = str(data.get("order_id") or "").strip()
    text = str(data.get("text") or "").strip()[:500]
    try:
        rating = int(data.get("rating") or 0)
    except (ValueError, TypeError):
        rating = 0
    if rating < 1 or rating > 5:
        return _cors_response({"ok": False, "error": "Поставьте оценку от 1 до 5"}, status=400)
    if not check_rate_limit(uid, "api_review", 2.0):
        return _cors_response({"ok": False, "error": "Подождите пару секунд"}, status=429)

    rec = next((r for r in PURCHASE_HISTORY.get(uid, []) if isinstance(r, dict) and r.get("order_id") == order_id), None)
    if not rec:
        return _cors_response({"ok": False, "error": "Отзыв можно оставить только после покупки"}, status=403)
    if rec.get("reviewed"):
        return _cors_response({"ok": False, "error": "Вы уже оставили отзыв на этот заказ"}, status=400)

    rec["reviewed"] = True
    REVIEWS.insert(0, {
        "id": secrets.token_hex(4),
        "user_id": uid,
        "order_id": order_id,
        "name": display_name(user),
        "rating": rating,
        "text": text,
        "ts": int(time.time()),
    })
    await save_data()
    if bot:
        await notify_owner(
            bot,
            f"⭐ <b>Новый отзыв</b> {'★' * rating}{'☆' * (5 - rating)}\n"
            f"{html.escape(display_name(user))} (<code>{uid}</code>)\n{html.escape(text) or 'без комментария'}",
        )
    return _cors_response({"ok": True, "reviews": reviews_payload(uid)})


async def api_seller_review(request: web.Request) -> web.Response:
    """Отзыв покупателя о КОНКРЕТНОМ продавце после покупки его биржевого аккаунта."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    order_id = str(data.get("order_id") or "").strip()
    text = str(data.get("text") or "").strip()[:500]
    try:
        rating = int(data.get("rating") or 0)
    except (ValueError, TypeError):
        rating = 0
    if rating < 1 or rating > 5:
        return _cors_response({"ok": False, "error": "Поставьте оценку от 1 до 5"}, status=400)
    if not check_rate_limit(uid, "api_seller_review", 2.0):
        return _cors_response({"ok": False, "error": "Подождите пару секунд"}, status=429)
    rec = next((r for r in PURCHASE_HISTORY.get(uid, []) if isinstance(r, dict) and r.get("order_id") == order_id), None)
    market_order = None
    if not rec:
        market_order = ESCROW_ORDERS.get(order_id)
        if not market_order or market_order.get("buyer_id") != uid:
            return _cors_response({"ok": False, "error": "Заказ не найден"}, status=404)
        if market_order.get("status") != "done":
            return _cors_response({"ok": False, "error": "Сначала подтвердите получение предмета"}, status=400)
        if market_order.get("reviewed"):
            return _cors_response({"ok": False, "error": "Вы уже оставили отзыв продавцу по этому заказу"}, status=400)
        seller_id = market_order.get("seller_id")
    else:
        seller_id = rec.get("seller_id")
    if not seller_id:
        return _cors_response({"ok": False, "error": "У этого заказа нет продавца (это товар площадки)"}, status=400)
    if rec is not None and rec.get("seller_reviewed"):
        return _cors_response({"ok": False, "error": "Вы уже оставили отзыв продавцу по этому заказу"}, status=400)
    if rec is not None:
        rec["seller_reviewed"] = True
    else:
        market_order["reviewed"] = True
    SELLER_REVIEWS.setdefault(str(seller_id), []).insert(0, {
        "id": secrets.token_hex(4),
        "order_id": order_id,
        "from_id": uid,
        "from_name": display_name(user),
        "rating": rating,
        "text": text,
        "ts": int(time.time()),
    })
    await save_data()
    if bot:
        try:
            await bot.send_message(
                int(seller_id),
                f"⭐ <b>Новый отзыв о тебе как о продавце</b> {'★' * rating}{'☆' * (5 - rating)}\n"
                f"{html.escape(display_name(user))}\n{html.escape(text) or 'без комментария'}",
                parse_mode="HTML",
            )
        except Exception:
            pass
    return _cors_response({"ok": True, "seller_rating": seller_rating(int(seller_id))})


async def api_seller_info(request: web.Request) -> web.Response:
    """Публичный профиль продавца: имя, рейтинг, список отзывов о нём (для карточки аккаунта/заказа в мини-аппе)."""
    user = auth_user(request)
    if not user:
        return _unauth()
    data = await _json(request)
    try:
        seller_id = int(data.get("seller_id") or 0)
    except (ValueError, TypeError):
        seller_id = 0
    if not seller_id:
        return _cors_response({"ok": False, "error": "Не указан продавец"}, status=400)
    sp = seller_public(seller_id, int(user["id"]))
    if sp:
        sp["is_blocked"] = seller_id in BLOCKED_SELLERS.get(int(user["id"]), [])
    revs = SELLER_REVIEWS.get(str(seller_id), [])[:60]
    return _cors_response({"ok": True, "seller": sp, "reviews": revs})


async def api_seller_report(request: web.Request) -> web.Response:
    """Жалоба на продавца (не привязана к конкретному заказу) — уходит владельцу на ручной разбор."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    try:
        seller_id = int(data.get("seller_id") or 0)
    except (ValueError, TypeError):
        seller_id = 0
    reason = str(data.get("reason") or "").strip()[:500]
    if not seller_id:
        return _cors_response({"ok": False, "error": "Не указан продавец"}, status=400)
    if not reason:
        return _cors_response({"ok": False, "error": "Опиши, в чём проблема"}, status=400)
    if not check_rate_limit(uid, "api_seller_report", 5.0):
        return _cors_response({"ok": False, "error": "Не так быстро"}, status=429)
    rep = {"id": secrets.token_hex(5), "reporter_id": uid, "seller_id": seller_id, "reason": reason, "ts": int(time.time()), "status": "open"}
    SELLER_REPORTS.append(rep)
    await save_data()
    if bot:
        try:
            await notify_staff(
                bot,
                f"🚩 <b>Жалоба на продавца</b>\nОт: <code>{uid}</code> ({html.escape(USER_NAMES.get(uid, 'Пользователь'))})\n"
                f"На: <code>{seller_id}</code> ({html.escape(USER_NAMES.get(seller_id, 'Продавец'))})\n\n{html.escape(reason)}",
            )
        except Exception:
            pass
    return _cors_response({"ok": True})


async def api_seller_block(request: web.Request) -> web.Response:
    """Заблокировать/разблокировать продавца — его лоты перестают показываться только тому, кто заблокировал."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    try:
        seller_id = int(data.get("seller_id") or 0)
    except (ValueError, TypeError):
        seller_id = 0
    if not seller_id:
        return _cors_response({"ok": False, "error": "Не указан продавец"}, status=400)
    if seller_id == uid:
        return _cors_response({"ok": False, "error": "Нельзя заблокировать самого себя"}, status=400)
    blocked = BLOCKED_SELLERS.setdefault(uid, [])
    if seller_id in blocked:
        blocked.remove(seller_id)
        is_blocked = False
    else:
        blocked.append(seller_id)
        is_blocked = True
    await save_data()
    return _cors_response({"ok": True, "is_blocked": is_blocked})


async def api_seller_follow(request: web.Request) -> web.Response:
    """Подписаться/отписаться от продавца — подписчик получает пуш о каждом новом его лоте."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    try:
        seller_id = int(data.get("seller_id") or 0)
    except (ValueError, TypeError):
        seller_id = 0
    if not seller_id:
        return _cors_response({"ok": False, "error": "Не указан продавец"}, status=400)
    if seller_id == uid:
        return _cors_response({"ok": False, "error": "Нельзя подписаться на самого себя"}, status=400)
    follows = SELLER_FOLLOWS.setdefault(uid, [])
    if seller_id in follows:
        follows.remove(seller_id)
        is_following = False
    else:
        follows.append(seller_id)
        is_following = True
    await save_data()
    return _cors_response({"ok": True, "is_following": is_following})


async def api_market_view(request: web.Request) -> web.Response:
    """Засчитать просмотр лота (раз в день с одного юзера на один лот — чтобы не крутить счётчик открытием/закрытием)."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    lid = str(data.get("listing_id") or "").strip()
    it = MARKET_LISTINGS.get(lid)
    if not it:
        return _cors_response({"ok": False, "error": "Лот не найден"}, status=404)
    today = int(time.time() // 86400)
    day, seen = VIEW_SEEN.get(uid, (today, set()))
    if day != today:
        seen = set()
    if lid not in seen and it.get("seller_id") != uid:
        seen.add(lid)
        VIEW_SEEN[uid] = (today, seen)
        it["views"] = int(it.get("views") or 0) + 1
        await save_data()
    return _cors_response({"ok": True, "views": int(it.get("views") or 0)})


async def api_favorite_toggle(request: web.Request) -> web.Response:
    """Добавить/убрать лот из избранного."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    lid = str(data.get("listing_id") or "").strip()
    if not lid or lid not in MARKET_LISTINGS:
        return _cors_response({"ok": False, "error": "Лот не найден"}, status=404)
    favs = FAVORITES.setdefault(uid, [])
    if lid in favs:
        favs.remove(lid)
        is_fav = False
    else:
        favs.append(lid)
        is_fav = True
    await save_data()
    return _cors_response({"ok": True, "is_favorite": is_fav})


async def api_withdraw(request: web.Request) -> web.Response:
    """Заявка на вывод с единого баланса — деньги резервируются сразу, владелец подтверждает оплату вручную."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    try:
        amount = round(float(data.get("amount") or 0), 2)
    except (ValueError, TypeError):
        amount = 0.0
    requisites = str(data.get("requisites") or "").strip()[:300]
    if amount <= 0:
        return _cors_response({"ok": False, "error": "Укажите сумму"}, status=400)
    if not requisites:
        return _cors_response({"ok": False, "error": "Укажите реквизиты для получения (карта/кошелёк)"}, status=400)
    if amount > get_rub_balance(uid):
        return _cors_response({"ok": False, "error": "Недостаточно средств на балансе"}, status=400)
    USER_RUB_BALANCE[uid] = round(get_rub_balance(uid) - amount, 2)
    tx_add(uid, "withdraw_request", -amount, "Заявка на вывод")
    wid = secrets.token_hex(4)
    WITHDRAW_REQUESTS[wid] = {
        "uid": uid, "amount": amount, "requisites": requisites,
        "ts": int(time.time()), "status": "pending",
    }
    await save_data()
    if bot:
        try:
            await bot.send_message(
                OWNER_ID,
                f"💸 <b>Заявка на вывод</b> #{wid}\n"
                f"От: {html.escape(display_name(user))} (<code>{uid}</code>)\n"
                f"Сумма: <b>{amount:.0f} ₽</b>\nРеквизиты: <code>{html.escape(requisites)}</code>",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="✅ Оплачено", callback_data=f"wdec:{wid}:ok"),
                    InlineKeyboardButton(text="❌ Отклонить", callback_data=f"wdec:{wid}:no"),
                ]]),
            )
        except Exception:
            pass
    return _cors_response({"ok": True, "balance_rub": get_rub_balance(uid)})


async def api_market_sell(request: web.Request) -> web.Response:
    """Выставить лот на бирже (NFT-подарок / юзернейм / канал-группа / услуга) — делается целиком в мини-аппе, без бота."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    category = str(data.get("category") or "").strip().lower()
    if category not in CATEGORY_LABELS or category == "accounts_tg":
        return _cors_response({"ok": False, "error": "Неверная категория"}, status=400)
    title = str(data.get("title") or "").strip()[:80]
    description = str(data.get("description") or "").strip()[:500]
    try:
        price = round(float(str(data.get("price_rub") or "0").replace(",", ".")), 2)
    except (ValueError, TypeError):
        price = 0.0
    if not title:
        return _cors_response({"ok": False, "error": "Укажите название лота"}, status=400)
    if price <= 0:
        return _cors_response({"ok": False, "error": "Укажите цену больше 0"}, status=400)
    if not check_rate_limit(uid, "api_market_sell", LISTING_MIN_GAP_SEC):
        return _cors_response({"ok": False, "error": f"Не так быстро — подожди {LISTING_MIN_GAP_SEC:.0f} сек. между новыми лотами"}, status=429)
    if count_active_listings(uid) >= MAX_ACTIVE_LISTINGS_PER_SELLER:
        return _cors_response({"ok": False, "error": f"Можно держать не больше {MAX_ACTIVE_LISTINGS_PER_SELLER} активных лотов одновременно — сними старые или дождись продажи"}, status=400)
    raw_images = data.get("images")
    if not isinstance(raw_images, list):
        single = str(data.get("image") or "").strip()
        raw_images = [single] if single else []
    images: list[str] = []
    for im in raw_images[:10]:
        im = str(im or "").strip()
        if not im:
            continue
        if not im.startswith("data:image/") or len(im) > 400_000:
            return _cors_response({"ok": False, "error": "Одно из фото слишком большое или некорректное"}, status=400)
        images.append(im)
    lid = secrets.token_hex(5)
    MARKET_LISTINGS[lid] = {
        "category": category, "title": title, "description": description,
        "price_rub": price, "seller_id": uid, "seller_name": display_name(user),
        "ts": int(time.time()), "active": True, "images": images,
        "auto_reply": str(data.get("auto_reply") or "").strip()[:300],
    }
    USER_NAMES.setdefault(uid, display_name(user))
    await save_data()
    asyncio.create_task(notify_followers(MARKET_LISTINGS[lid]))
    return _cors_response({"ok": True, "listing": listing_view(lid, MARKET_LISTINGS[lid])})


async def api_market_search(request: web.Request) -> web.Response:
    """Поиск/фильтр по бирже: категория, текст, диапазон цены, сортировка — для вкладок NFT/юзернеймы/каналы/услуги."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    category = str(data.get("category") or "").strip().lower() or None
    query = str(data.get("query") or "").strip() or None
    sort_by = str(data.get("sort_by") or "new").strip().lower()
    if sort_by not in ("new", "price_asc", "price_desc"):
        sort_by = "new"
    try:
        min_price = float(data["min_price"]) if data.get("min_price") not in (None, "") else None
    except (ValueError, TypeError):
        min_price = None
    try:
        max_price = float(data["max_price"]) if data.get("max_price") not in (None, "") else None
    except (ValueError, TypeError):
        max_price = None
    items = market_listings_public(category=category, viewer_uid=uid, query=query, min_price=min_price, max_price=max_price, sort_by=sort_by)
    return _cors_response({"ok": True, "listings": items})


async def api_market_delist(request: web.Request) -> web.Response:
    """Снять свой лот с продажи."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    lid = str(data.get("listing_id") or "").strip()
    it = MARKET_LISTINGS.get(lid)
    if not it or it.get("seller_id") != uid:
        return _cors_response({"ok": False, "error": "Лот не найден"}, status=404)
    it["active"] = False
    await save_data()
    return _cors_response({"ok": True})


async def api_market_set_autoreply(request: web.Request) -> web.Response:
    """Задать свой автоответ для конкретного лота — перекрывает общий автоответ профиля в чатах по этому лоту."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    lid = str(data.get("listing_id") or "").strip()
    it = MARKET_LISTINGS.get(lid)
    if not it or it.get("seller_id") != uid:
        return _cors_response({"ok": False, "error": "Лот не найден"}, status=404)
    it["auto_reply"] = str(data.get("text") or "").strip()[:300]
    await save_data()
    return _cors_response({"ok": True, "auto_reply": it["auto_reply"]})


async def api_market_buy(request: web.Request) -> web.Response:
    """Покупка лота биржи: деньги уходят в эскроу, продавец передаёт предмет вручную, покупатель подтверждает получение."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    lid = str(data.get("listing_id") or "").strip()
    it = MARKET_LISTINGS.get(lid)
    if not it or not it.get("active"):
        return _cors_response({"ok": False, "error": "Лот не найден или уже продан"}, status=404)
    seller_id = int(it["seller_id"])
    if seller_id == uid:
        return _cors_response({"ok": False, "error": "Нельзя купить собственный лот"}, status=400)
    if not check_rate_limit(uid, "api_market_buy", 1.5):
        return _cors_response({"ok": False, "error": "Подождите секунду"}, status=429)
    price = float(it["price_rub"])
    if get_rub_balance(uid) < price:
        return _cors_response({"ok": False, "error": "Недостаточно средств на балансе"}, status=400)
    it["active"] = False   # лот снимается с витрины сразу при покупке
    USER_RUB_BALANCE[uid] = round(get_rub_balance(uid) - price, 2)
    tx_add(uid, "market_buy", -price, f"Покупка лота: {it['title']}")
    oid = secrets.token_hex(5)
    ESCROW_ORDERS[oid] = {
        "listing_id": lid, "category": it["category"], "title": it["title"],
        "price_rub": price, "seller_id": seller_id, "buyer_id": uid,
        "ts": int(time.time()), "status": "pending_transfer", "reviewed": False,
    }
    await save_data()
    if bot:
        try:
            await bot.send_message(
                seller_id,
                f"🛒 <b>Твой лот купили!</b>\n«{html.escape(it['title'])}» — <b>{price:.0f} ₽</b>\n\n"
                f"Передай предмет покупателю {html.escape(display_name(user))} (<code>{uid}</code>) вручную "
                f"(через передачу подарка/юзернейма/прав в Telegram), затем попроси его подтвердить получение в приложении — "
                f"после этого деньги зачислятся тебе на баланс с продаж.",
                parse_mode="HTML",
            )
        except Exception:
            pass
        try:
            await bot.send_message(
                uid,
                f"✅ Заказ оформлен: «{html.escape(it['title'])}» — {price:.0f} ₽\n"
                f"Деньги зарезервированы. Продавец свяжется с тобой и передаст предмет вручную — "
                f"как только получишь, подтверди получение в разделе «Заказы», и отзыв продавцу будет доступен.",
                parse_mode="HTML",
            )
        except Exception:
            pass
    return _cors_response({"ok": True, "order_id": oid, "balance_rub": get_rub_balance(uid)})


async def api_market_mark_sent(request: web.Request) -> web.Response:
    """Продавец отмечает, что передал предмет — средний шаг статус-степпера для покупателя."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    oid = str(data.get("order_id") or "").strip()
    o = ESCROW_ORDERS.get(oid)
    if not o or o.get("seller_id") != uid:
        return _cors_response({"ok": False, "error": "Заказ не найден"}, status=404)
    if o.get("status") != "pending_transfer":
        return _cors_response({"ok": False, "error": "По этому заказу уже нечего отмечать"}, status=400)
    o["seller_sent"] = True
    await save_data()
    if bot:
        try:
            await bot.send_message(
                int(o["buyer_id"]),
                f"📦 Продавец отметил, что передал «{html.escape(o.get('title',''))}». Проверь и подтверди получение в приложении.",
                parse_mode="HTML",
            )
        except Exception:
            pass
    return _cors_response({"ok": True})


async def api_market_confirm(request: web.Request) -> web.Response:
    """Покупатель подтверждает получение предмета — деньги выходят из эскроу: продавцу (минус комиссия), площадке — комиссия."""
    global PLATFORM_REVENUE_RUB
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    oid = str(data.get("order_id") or "").strip()
    o = ESCROW_ORDERS.get(oid)
    if not o or o.get("buyer_id") != uid:
        return _cors_response({"ok": False, "error": "Заказ не найден"}, status=404)
    if o.get("status") == "done":
        return _cors_response({"ok": True, "already": True})
    price = float(o["price_rub"])
    seller_id = int(o["seller_id"])
    seller_cut = round(price * (1 - MARKET_FEE_PCT / 100), 2)
    commission = round(price - seller_cut, 2)
    USER_RUB_BALANCE[seller_id] = round(get_rub_balance(seller_id) + seller_cut, 2)
    PLATFORM_REVENUE_RUB = round(PLATFORM_REVENUE_RUB + commission, 2)
    USER_RUB_BALANCE[OWNER_ID] = round(get_rub_balance(OWNER_ID) + commission, 2)
    o["status"] = "done"
    o["seller_cut"] = seller_cut
    o["commission"] = commission
    await save_data()
    if bot:
        try:
            await bot.send_message(
                seller_id,
                f"💰 Покупатель подтвердил получение «{html.escape(o['title'])}».\n"
                f"Комиссия площадки {MARKET_FEE_PCT:.0f}% → тебе зачислено <b>{seller_cut:.0f} ₽</b> на баланс.",
                parse_mode="HTML",
            )
        except Exception:
            pass
    return _cors_response({"ok": True})


async def api_market_dispute(request: web.Request) -> web.Response:
    """Покупатель открывает спор: продавец игнорирует / передал не тот товар. Эскроу замораживается до решения площадки."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    oid = str(data.get("order_id") or "").strip()
    reason = str(data.get("reason") or "").strip()[:500]
    o = ESCROW_ORDERS.get(oid)
    if not o or o.get("buyer_id") != uid:
        return _cors_response({"ok": False, "error": "Заказ не найден"}, status=404)
    if o.get("status") != "pending_transfer":
        return _cors_response({"ok": False, "error": "По этому заказу спор уже недоступен"}, status=400)
    if o.get("disputed"):
        return _cors_response({"ok": True, "already": True})
    o["disputed"] = True
    o["dispute_reason"] = reason or "не указана"
    await save_data()
    if bot and OWNER_ID:
        try:
            await bot.send_message(
                OWNER_ID,
                f"⚠️ <b>Спор по заказу биржи</b>\n«{html.escape(o['title'])}» — {float(o['price_rub']):.0f} ₽\n"
                f"Покупатель: <code>{uid}</code>\nПродавец: <code>{o['seller_id']}</code>\n"
                f"Причина: {html.escape(o['dispute_reason'])}\n\nДеньги в эскроу заморожены до решения.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="💸 Вернуть покупателю", callback_data=f"mdp:{oid}:refund"),
                    InlineKeyboardButton(text="✅ Отдать продавцу", callback_data=f"mdp:{oid}:release"),
                ], [
                    InlineKeyboardButton(text="👮 Подключиться к чату", callback_data=f"mdj:{oid}"),
                ]]),
            )
        except Exception:
            pass
    return _cors_response({"ok": True})


async def api_chat_list(request: web.Request) -> web.Response:
    """Список чатов покупатель↔продавец текущего пользователя."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    out = []
    for tid, t in CHAT_THREADS.items():
        users = t.get("users", [])
        if uid not in users:
            continue
        other = next((x for x in users if x != uid), uid)
        msgs = t.get("messages", [])
        last = msgs[-1] if msgs else None
        read_ts = t.get("read", {}).get(str(uid), 0)
        unread = sum(1 for m in msgs if m.get("ts", 0) > read_ts and m.get("from") != uid)
        out.append({
            "thread_id": tid,
            "other": {"id": other, "name": USER_NAMES.get(other, "Пользователь")},
            "title": t.get("title") or "",
            "last_text": (last or {}).get("text", ""),
            "last_ts": (last or {}).get("ts", 0),
            "unread": unread,
        })
    out.sort(key=lambda x: -x["last_ts"])
    return _cors_response({"ok": True, "threads": out})


async def api_chat_messages(request: web.Request) -> web.Response:
    """История одного чата + отметка прочитанным."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    tid = str(data.get("thread_id") or "").strip()
    t = CHAT_THREADS.get(tid)
    if not t or uid not in t.get("users", []):
        return _cors_response({"ok": False, "error": "Чат не найден"}, status=404)
    t.setdefault("read", {})[str(uid)] = int(time.time())
    await save_data()
    other = next((x for x in t["users"] if x != uid), uid)
    return _cors_response({
        "ok": True,
        "messages": t.get("messages", []),
        "other": {"id": other, "name": USER_NAMES.get(other, "Пользователь")},
        "order": chat_order_summary(t.get("order_id"), uid),
    })


def _chat_other_for_order(uid: int, order_id: str) -> int | None:
    """Находит собеседника (вторую сторону сделки) по order_id, без отправки сообщения."""
    o = ESCROW_ORDERS.get(str(order_id))
    if o:
        return o["seller_id"] if o.get("buyer_id") == uid else o.get("buyer_id")
    rec = next((r for r in PURCHASE_HISTORY.get(uid, []) if isinstance(r, dict) and r.get("order_id") == order_id), None)
    return rec.get("seller_id") if rec else None


async def api_chat_open(request: web.Request) -> web.Response:
    """Открыть/завести чат по order_id или to_user_id — БЕЗ отправки сообщения-заглушки."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    tid = str(data.get("thread_id") or "").strip()
    if not tid:
        order_id = data.get("order_id")
        to_user = data.get("to_user_id")
        if order_id:
            other = _chat_other_for_order(uid, str(order_id))
            if not other:
                return _cors_response({"ok": False, "error": "Нельзя открыть чат по этому заказу"}, status=400)
            tid = ensure_chat_thread(uid, int(other), order_id=str(order_id))
        elif to_user:
            tid = ensure_chat_thread(uid, int(to_user))
        else:
            return _cors_response({"ok": False, "error": "Не указан собеседник"}, status=400)
    t = CHAT_THREADS.get(tid)
    if not t or uid not in t.get("users", []):
        return _cors_response({"ok": False, "error": "Чат не найден"}, status=404)
    other = next((x for x in t["users"] if x != uid), uid)
    return _cors_response({
        "ok": True,
        "thread_id": tid,
        "messages": t.get("messages", []),
        "other": {"id": other, "name": USER_NAMES.get(other, "Пользователь")},
        "order": chat_order_summary(t.get("order_id"), uid),
    })


async def api_chat_send(request: web.Request) -> web.Response:
    """Отправка сообщения — заводит чат по order_id/to_user_id, если его ещё нет."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    text = str(data.get("text") or "").strip()[:1000]
    if not text:
        return _cors_response({"ok": False, "error": "Пустое сообщение"}, status=400)
    if not check_rate_limit(uid, "api_chat_send", 1.0):
        return _cors_response({"ok": False, "error": "Не так быстро"}, status=429)
    tid = str(data.get("thread_id") or "").strip()
    if not tid:
        order_id = data.get("order_id")
        to_user = data.get("to_user_id")
        other = None
        if order_id:
            other = _chat_other_for_order(uid, str(order_id))
            if not other:
                return _cors_response({"ok": False, "error": "Нельзя начать чат по этому заказу"}, status=400)
            tid = ensure_chat_thread(uid, int(other), order_id=str(order_id))
        elif to_user:
            tid = ensure_chat_thread(uid, int(to_user))
        else:
            return _cors_response({"ok": False, "error": "Не указан собеседник"}, status=400)
    t = CHAT_THREADS.get(tid)
    if not t or uid not in t.get("users", []):
        return _cors_response({"ok": False, "error": "Чат не найден"}, status=404)
    msg = {"from": uid, "text": text, "ts": int(time.time())}
    t["messages"].append(msg)
    t.setdefault("read", {})[str(uid)] = msg["ts"]
    USER_NAMES.setdefault(uid, display_name(user))
    other = next((x for x in t["users"] if x != uid), uid)
    auto_msg = None
    away_text = AUTO_REPLY.get(other)
    if away_text:
        last_seen = LAST_SEEN.get(other, 0)
        inactive_min = (time.time() - last_seen) / 60 if last_seen else 10 ** 9
        cooldown_ok = time.time() - AUTO_REPLY_SENT.get(tid, 0) > AUTO_REPLY_COOLDOWN_MIN * 60
        if inactive_min >= AUTO_REPLY_AFTER_MIN and cooldown_ok:
            auto_msg = {"from": other, "text": away_text, "ts": int(time.time()) + 1, "auto": True}
            t["messages"].append(auto_msg)
            AUTO_REPLY_SENT[tid] = time.time()
    await save_data()
    if bot:
        try:
            btn = app_btn("💬 Открыть чат", "chats")
            await bot.send_message(
                other,
                f"💬 Новое сообщение от <b>{html.escape(display_name(user))}</b> — открой приложение, вкладка «Чаты», чтобы ответить.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[btn]]) if btn else None,
            )
        except Exception:
            pass
    return _cors_response({"ok": True, "thread_id": tid, "message": msg, "auto_reply": auto_msg})


async def api_autoreply_set(request: web.Request) -> web.Response:
    """Сохранить/очистить свой автоответ (текст, который уходит в чат, если долго не заходишь и тебе написали)."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    text = str(data.get("text") or "").strip()[:300]
    if text:
        AUTO_REPLY[uid] = text
    else:
        AUTO_REPLY.pop(uid, None)
    await save_data()
    return _cors_response({"ok": True, "auto_reply_text": AUTO_REPLY.get(uid, "")})


async def api_support_send(request: web.Request) -> web.Response:
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    text = str(data.get("text") or "").strip()[:1000]
    if not text:
        return _cors_response({"ok": False, "error": "Пустое сообщение"}, status=400)
    if not check_rate_limit(uid, "api_support", 1.0):
        return _cors_response({"ok": False, "error": "Не так быстро"}, status=429)

    SUPPORT.setdefault(uid, []).append({"from": "user", "text": text, "ts": int(time.time())})
    del SUPPORT[uid][:-200]
    await save_data()
    if bot:
        await notify_staff(
            bot,
            f"💬 <b>Поддержка</b> • {html.escape(display_name(user))}\n"
            f"ID: <code>{uid}</code>\n\n{html.escape(text)}\n\n"
            "<i>Ответь реплаем на это сообщение.</i>",
        )
    return _cors_response({"ok": True, "messages": SUPPORT[uid]})


async def api_support_messages(request: web.Request) -> web.Response:
    user = auth_user(request)
    if not user:
        return _unauth()
    return _cors_response({"ok": True, "messages": SUPPORT.get(int(user["id"]), [])})


async def api_review_edit(request: web.Request) -> web.Response:
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    rev = next((r for r in REVIEWS if r.get("id") == str(data.get("review_id") or "")), None)
    if not rev or rev.get("user_id") != uid:
        return _cors_response({"ok": False, "error": "Редактировать можно только свой отзыв"}, status=403)
    try:
        rating = int(data.get("rating") or 0)
    except (ValueError, TypeError):
        rating = 0
    if rating < 1 or rating > 5:
        return _cors_response({"ok": False, "error": "Поставьте оценку от 1 до 5"}, status=400)
    rev["rating"] = rating
    rev["text"] = str(data.get("text") or "").strip()[:500]
    rev["edited"] = True
    await save_data()
    return _cors_response({"ok": True, "reviews": reviews_payload(uid)})


async def api_review_delete(request: web.Request) -> web.Response:
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    if not is_admin(uid):
        return _cors_response({"ok": False, "error": "Удалять отзывы может только владелец или админ"}, status=403)
    data = await _json(request)
    rev = next((r for r in REVIEWS if r.get("id") == str(data.get("review_id") or "")), None)
    if not rev:
        return _cors_response({"ok": False, "error": "Отзыв не найден"}, status=404)
    REVIEWS.remove(rev)
    await save_data()
    await log_action(bot, uid, display_name(user), f"удалил отзыв {html.escape(rev['name'])} ({rev['rating']}★): {html.escape(rev['text'][:60]) or 'без текста'}")
    return _cors_response({"ok": True, "reviews": reviews_payload(uid)})


async def api_order_finish(request: web.Request) -> web.Response:
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    rec = next((r for r in PURCHASE_HISTORY.get(uid, []) if isinstance(r, dict) and r.get("order_id") == str(data.get("order_id") or "")), None)
    if not rec:
        return _cors_response({"ok": False, "error": "Заказ не найден"}, status=404)
    rec["finished"] = True
    await save_data()
    return _cors_response({"ok": True})


async def api_refund(request: web.Request) -> web.Response:
    """Гарантия «аккаунт не рабочий»: в течение GUARANTEE_HOURS с покупки — сначала пробуем выдать замену
    из той же позиции (если есть в наличии), а если нечем заменить — возвращаем деньги на баланс.
    Сломанный аккаунт обратно в продажу НЕ возвращается."""
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    data = await _json(request)
    order_id = str(data.get("order_id") or "").strip()
    rec = next((r for r in PURCHASE_HISTORY.get(uid, []) if isinstance(r, dict) and r.get("order_id") == order_id), None)
    if not rec:
        return _cors_response({"ok": False, "error": "Заказ не найден"}, status=404)
    if not GUARANTEE_HOURS:
        return _cors_response({"ok": False, "error": "Гарантия не действует"}, status=403)
    if rec.get("refunded"):
        return _cors_response({"ok": False, "error": "По этому заказу уже оформлена гарантия"}, status=400)
    age_h = (time.time() - float(rec.get("ts", 0))) / 3600
    if age_h > GUARANTEE_HOURS:
        return _cors_response({"ok": False, "error": f"Гарантия истекла (действует {GUARANTEE_HOURS} ч. с покупки)"}, status=403)

    price = float(rec.get("price_rub") or 0)
    rec["refunded"] = True
    rec["finished"] = True
    key = rec.get("key")

    new_rec = None
    if key and CATALOG.get(key, {}).get("accounts"):
        new_rec, _err = await do_purchase(uid, key, None, charge=False)

    if new_rec:
        await save_data()
        await log_action(bot, uid, display_name(user), f"гарантия: заказ {order_id} заменён на {new_rec['order_id']} (бесплатно)")
        return _cors_response({
            "ok": True, "replaced": True,
            "order_id": new_rec["order_id"], "phone": new_rec["phone"], "two_fa": new_rec["two_fa"],
            "balance_rub": get_rub_balance(uid),
        })

    USER_RUB_BALANCE[uid] = round(get_rub_balance(uid) + price, 2)
    tx_add(uid, "refund", price, rec.get("title", ""))
    await save_data()
    await log_action(bot, uid, display_name(user), f"гарантия: возврат {price:.2f} ₽ по заказу {order_id} (замены в наличии не нашлось)")
    return _cors_response({"ok": True, "replaced": False, "balance_rub": get_rub_balance(uid)})


async def api_promo(request: web.Request) -> web.Response:
    user = auth_user(request)
    if not user:
        return _unauth()
    uid = int(user["id"])
    if not check_rate_limit(uid, "promo", 2.0):
        return _cors_response({"ok": False, "error": "Не так быстро"}, status=429)
    data = await _json(request)
    code = str(data.get("code") or "").strip().upper()
    p = PROMOS.get(code)
    if not p or not p.get("active", True):
        return _cors_response({"ok": False, "error": "Промокод не найден"}, status=404)
    if uid in p["used"]:
        return _cors_response({"ok": False, "error": "Вы уже использовали этот промокод"}, status=400)
    if p.get("limit") and len(p["used"]) >= p["limit"]:
        return _cors_response({"ok": False, "error": "Промокод закончился"}, status=400)
    p["used"].append(uid)                         # отмечаем до await — повторно не пройдёт
    tx_add(uid, "promo", p["amount"], code)
    new_bal = await add_rub_balance(uid, p["amount"])
    return _cors_response({"ok": True, "amount": p["amount"], "balance_rub": new_bal})


def gated(handler):
    """Техработы — доступ только владельцу. Если включена обязательная подписка — неподписанным отвечает need_sub."""
    async def wrapper(request: web.Request) -> web.Response:
        user = verify_init_data(request.headers.get("X-Init-Data", ""))
        if MAINTENANCE and (not user or not is_owner(int(user["id"]))):
            return _cors_response({"ok": False, "maintenance": True, "error": "Ведутся технические работы, загляните позже"}, status=503)
        if REQ_CHANNEL and user and not await is_subscribed(int(user["id"])):
            return _cors_response({"ok": False, "need_sub": True, "error": "Подпишитесь на канал", "channel": channel_public()}, status=403)
        return await handler(request)
    return wrapper


async def start_http_server() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/", api_health)
    routes_get = {"/api/state": api_state, "/api/support/messages": api_support_messages, "/api/chat/list": api_chat_list, "/api/public_config": api_public_config}
    routes_post = {
        "/api/buy": api_buy,
        "/api/deposit": api_deposit,
        "/api/code": api_code,
        "/api/review": api_review,
        "/api/review/edit": api_review_edit,
        "/api/review/delete": api_review_delete,
        "/api/order/finish": api_order_finish,
        "/api/refund": api_refund,
        "/api/promo": api_promo,
        "/api/support/send": api_support_send,
        "/api/seller/review": api_seller_review,
        "/api/withdraw": api_withdraw,
        "/api/chat/list": api_chat_list,
        "/api/chat/open": api_chat_open,
        "/api/chat/messages": api_chat_messages,
        "/api/chat/send": api_chat_send,
        "/api/seller/info": api_seller_info,
        "/api/web/login": api_web_login,
        "/api/seller/report": api_seller_report,
        "/api/seller/block": api_seller_block,
        "/api/favorite/toggle": api_favorite_toggle,
        "/api/market/sell": api_market_sell,
        "/api/market/delist": api_market_delist,
        "/api/market/set_autoreply": api_market_set_autoreply,
        "/api/market/buy": api_market_buy,
        "/api/market/confirm": api_market_confirm,
        "/api/market/mark_sent": api_market_mark_sent,
        "/api/market/dispute": api_market_dispute,
        "/api/market/search": api_market_search,
        "/api/seller/follow": api_seller_follow,
        "/api/autoreply/set": api_autoreply_set,
        "/api/market/view": api_market_view,
    }
    for path in {*routes_get, *routes_post}:
        app.router.add_options(path, api_options)
    for path, h in routes_get.items():
        app.router.add_get(path, gated(h))
    for path, h in routes_post.items():
        app.router.add_post(path, gated(h))

    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "10000"))
    await web.TCPSite(runner, "0.0.0.0", port).start()
    return runner


async def main() -> None:
    global BOT_USERNAME
    await init_db()
    await load_data()
    if bot:
        try:
            BOT_USERNAME = (await bot.get_me()).username or ""
        except Exception as e:
            print(f"get_me error: {e}")
    runner = await start_http_server()
    usdt_task = asyncio.create_task(usdt_poll_loop(bot))
    health_task = asyncio.create_task(health_check_loop(bot))
    if GIFT_ACCOUNT_SESSION:
        try:
            await start_gift_watcher()
        except Exception as e:
            print(f"gift watcher init error: {e}")
    try:
        if bot:
            await dp.start_polling(bot)
    finally:
        usdt_task.cancel()
        health_task.cancel()
        await stop_gift_watcher()
        await runner.cleanup()
        if DB_POOL:
            await DB_POOL.close()


if __name__ == "__main__":
    asyncio.run(main())
