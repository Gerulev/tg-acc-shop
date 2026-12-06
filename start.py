"""
Запуск бота с красивым стартом: баннер + текст, без кнопок Рулетка / Лидеры / Поддержка.
bot.py НЕ меняется — этот файл подключает его и подменяет приветствие и меню.

Render -> Settings -> Start Command:  python start.py
Рядом с этим файлом в репозитории должен лежать banner.jpg
"""
import asyncio
import os

from aiogram import Bot
from aiogram.filters import CommandObject
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

import bot as shop  # твой bot.py

BANNER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "banner.jpg")
HIDDEN_PAGES = {"roulette", "leaders", "help"}  # какие страницы/кнопки скрывать
HIDDEN_LABELS = ("рулетк", "лидер", "поддержк", "помощ")
_banner_file_id = ""


def _is_hidden_button(btn: InlineKeyboardButton) -> bool:
    txt = (btn.text or "").strip().lower()
    if any(w in txt for w in HIDDEN_LABELS):
        return True
    cb = (btn.callback_data or "").strip().lower()
    if any(f"page:{p}" in cb or f"menu:{p}" in cb or cb == p for p in HIDDEN_PAGES):
        return True
    return False


def _filter_markup(markup):
    if not isinstance(markup, InlineKeyboardMarkup):
        return markup
    new_rows = []
    for row in markup.inline_keyboard:
        kept = [btn for btn in row if not _is_hidden_button(btn)]
        if kept:
            new_rows.append(kept)
    return InlineKeyboardMarkup(inline_keyboard=new_rows)


# ───── 1. безопасно убираем кнопки из меню и разметки ─────
_orig_app_btn = getattr(shop, "app_btn", None)

if callable(_orig_app_btn):
    def _app_btn(text, page, *args, **kwargs):
        if page in HIDDEN_PAGES:
            return None
        return _orig_app_btn(text, page, *args, **kwargs)

    shop.app_btn = _app_btn

_orig_send_message = Bot.send_message


async def _clean_send_message(self, chat_id, text, **kwargs):
    if "reply_markup" in kwargs:
        kwargs["reply_markup"] = _filter_markup(kwargs["reply_markup"])
    return await _orig_send_message(self, chat_id, text, **kwargs)


Bot.send_message = _clean_send_message

_orig_send_photo = Bot.send_photo


async def _clean_send_photo(self, chat_id, photo, **kwargs):
    if "reply_markup" in kwargs:
        kwargs["reply_markup"] = _filter_markup(kwargs["reply_markup"])
    return await _orig_send_photo(self, chat_id, photo, **kwargs)


Bot.send_photo = _clean_send_photo

_orig_edit_reply_markup = Bot.edit_message_reply_markup


async def _clean_edit_reply_markup(self, **kwargs):
    if "reply_markup" in kwargs:
        kwargs["reply_markup"] = _filter_markup(kwargs["reply_markup"])
    return await _orig_edit_reply_markup(self, **kwargs)


Bot.edit_message_reply_markup = _clean_edit_reply_markup


# ───── 2. приветствие: баннер + текст + меню ─────
def _user_label(user) -> str:
    fmt = getattr(shop, "_format_user_label", None)
    if callable(fmt):
        return fmt(user)
    if not user:
        return "друг"
    return f"@{user.username}" if getattr(user, "username", None) else (getattr(user, "first_name", None) or "друг")


def welcome_caption(user=None) -> str:
    sold_count = getattr(shop, "TOTAL_SOLD_COUNT", 0)
    return (
        f"🩸 <b>Привет, {_user_label(user)} — это DarkHub</b>\n"
        "Магазин аккаунтов Telegram: быстро, надёжно, по честной цене.\n\n"
        "<b>Что у нас есть:</b>\n"
        "<blockquote>🔴 Номера разных стран и дат регистрации\n"
        "🔴 Без СБ и со СБ — выбираешь сам\n"
        "🔴 Номер, пароль и код входа — сразу после оплаты</blockquote>\n"
        "🔒 Перед покупкой загляни в FAQ — там всё про вход и гарантию.\n\n"
        f"📊 <b>Продано аккаунтов:</b> {sold_count}"
    )


async def send_welcome(msg: Message, user) -> None:
    global _banner_file_id
    kb = None
    if callable(getattr(shop, "main_menu_keyboard", None)):
        kb = _filter_markup(shop.main_menu_keyboard(user.id))
    try:
        photo = _banner_file_id or FSInputFile(BANNER_PATH)
        sent = await msg.answer_photo(
            photo,
            caption=welcome_caption(user),
            parse_mode="HTML",
            reply_markup=kb,
        )
        if sent.photo:
            _banner_file_id = sent.photo[-1].file_id
    except Exception as e:
        print(f"welcome banner error: {e}")
        _banner_file_id = ""
        await msg.answer(welcome_caption(user), parse_mode="HTML", reply_markup=kb)


async def new_cmd_start(message: Message, command: CommandObject):
    waiting = getattr(shop, "WAITING_INPUT", None)
    if isinstance(waiting, dict):
        waiting.pop(message.from_user.id, None)
    arg = (command.args or "") if command else ""
    ref = int(arg[4:]) if arg.startswith("ref_") and arg[4:].isdigit() else None
    reg = getattr(shop, "register_user", None)
    who_fn = getattr(shop, "who", None)
    if callable(reg):
        who_val = who_fn(message.from_user) if callable(who_fn) else (message.from_user.full_name or str(message.from_user.id))
        await reg(message.from_user.id, who_val, ref)
    await send_welcome(message, message.from_user)


async def new_back_main(callback: CallbackQuery):
    waiting = getattr(shop, "WAITING_INPUT", None)
    if isinstance(waiting, dict):
        waiting.pop(callback.from_user.id, None)
    try:
        await callback.message.delete()
    except Exception:
        pass
    await send_welcome(callback.message, callback.from_user)
    await callback.answer()


def _swap(observer, old, new) -> bool:
    if not observer or not callable(old):
        return False
    for h in observer.handlers:
        if h.callback is old:
            h.callback = new
            return True
    return False


dp = getattr(shop, "dp", None)
if dp:
    print(
        "start.py: /start подменён"
        if _swap(dp.message, getattr(shop, "cmd_start", None), new_cmd_start)
        else "start.py: ВНИМАНИЕ — /start не найден"
    )
    print(
        "start.py: «В меню» подменено"
        if _swap(dp.callback_query, getattr(shop, "cb_back_main", None), new_back_main)
        else "start.py: ВНИМАНИЕ — «В меню» не найдено"
    )

if hasattr(shop, "show_welcome"):
    shop.show_welcome = send_welcome


# ───── 3. сообщение с фото нельзя править как текст — удаляем и шлём новое ─────
_orig_edit_text = Message.edit_text


async def _smart_edit_text(self, text, **kwargs):
    if "reply_markup" in kwargs:
        kwargs["reply_markup"] = _filter_markup(kwargs["reply_markup"])
    if getattr(self, "photo", None):
        try:
            await self.delete()
        except Exception:
            pass
        kwargs.pop("inline_message_id", None)
        return await self.answer(text, **kwargs)
    return await _orig_edit_text(self, text, **kwargs)


Message.edit_text = _smart_edit_text


if __name__ == "__main__":
    asyncio.run(shop.main())