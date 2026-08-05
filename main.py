import asyncio
import json
import logging
import os

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    ChatJoinRequest,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest

BOT_TOKEN = "8913991390:AAFSpCFdPfhTOJy5SxXOrLSHQy4ICBtDbkM"
ADMIN_ID = 8135915671

DATA_DIR = "data"
USERS_FILE = os.path.join(DATA_DIR, "users.json")
MOVIES_FILE = os.path.join(DATA_DIR, "movies.json")
CHANNELS_FILE = os.path.join(DATA_DIR, "channels.json")
JOIN_REQUESTS_FILE = os.path.join(DATA_DIR, "join_requests.json")

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)


# ---------------------------------------------------------------------------
# Storage helpers (plain JSON files, no external DB needed)
# ---------------------------------------------------------------------------

def _ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)


def _load(path, default):
    _ensure_data_dir()
    if not os.path.exists(path):
        _save(path, default)
        return default
    with open(path, "r", encoding="utf-8") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return default


def _save(path, data):
    _ensure_data_dir()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_users():
    return _load(USERS_FILE, [])


def add_user(user_id: int):
    users = get_users()
    if user_id not in users:
        users.append(user_id)
        _save(USERS_FILE, users)


def get_movies():
    return _load(MOVIES_FILE, {})


def save_movie(code: str, file_id: str, caption: str = ""):
    movies = get_movies()
    movies[code.upper()] = {"file_id": file_id, "caption": caption}
    _save(MOVIES_FILE, movies)


def delete_movie(code: str):
    movies = get_movies()
    if code.upper() in movies:
        del movies[code.upper()]
        _save(MOVIES_FILE, movies)
        return True
    return False


def get_join_requests():
    return _load(JOIN_REQUESTS_FILE, {})


def record_join_request(chat_id: str, user_id: int):
    requests = get_join_requests()
    key = str(chat_id)
    users = requests.setdefault(key, [])
    if user_id not in users:
        users.append(user_id)
        _save(JOIN_REQUESTS_FILE, requests)


def has_join_request(chat_id: str, user_id: int) -> bool:
    requests = get_join_requests()
    return user_id in requests.get(str(chat_id), [])


def get_channels():
    return _load(CHANNELS_FILE, [])


def save_channels(channels):
    _save(CHANNELS_FILE, channels)


def add_channel(entry: dict):
    channels = get_channels()
    channels.append(entry)
    save_channels(channels)


def delete_channel(index: int):
    channels = get_channels()
    if 0 <= index < len(channels):
        channels.pop(index)
        save_channels(channels)
        return True
    return False


# ---------------------------------------------------------------------------
# FSM states
# ---------------------------------------------------------------------------

class AdminForm(StatesGroup):
    add_movie_code = State()
    add_movie_file = State()
    broadcast_message = State()
    add_channel_type = State()
    add_channel_title = State()
    add_channel_url = State()
    add_channel_chatid = State()
    delete_movie_code = State()


# ---------------------------------------------------------------------------
# Force-subscribe logic
# ---------------------------------------------------------------------------

async def get_not_subscribed(user_id: int) -> list:
    not_subscribed = []
    for ch in get_channels():
        if ch.get("type") == "weak":
            continue
        if has_join_request(ch["chat_id"], user_id):
            continue
        try:
            member = await bot.get_chat_member(chat_id=ch["chat_id"], user_id=user_id)
            if member.status in ("left", "kicked"):
                not_subscribed.append(ch)
        except TelegramBadRequest:
            not_subscribed.append(ch)
    return not_subscribed


def build_subscribe_keyboard(missing_channels) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for ch in missing_channels:
        builder.row(InlineKeyboardButton(text=ch["title"], url=ch["url"]))
    for ch in get_channels():
        if ch.get("type") == "weak" and ch not in missing_channels:
            builder.row(InlineKeyboardButton(text=ch["title"], url=ch["url"]))
    builder.row(InlineKeyboardButton(text="✅ Tekshirish", callback_data="check_sub"))
    return builder.as_markup()


async def show_subscribe_prompt(message: Message):
    channels = get_channels()
    telegram_missing = await get_not_subscribed(message.from_user.id)
    weak_channels = [c for c in channels if c.get("type") == "weak"]

    builder = InlineKeyboardBuilder()
    for ch in telegram_missing:
        builder.row(InlineKeyboardButton(text=ch["title"], url=ch["url"]))
    for ch in weak_channels:
        builder.row(InlineKeyboardButton(text=ch["title"], url=ch["url"]))
    builder.row(InlineKeyboardButton(text="✅ Tekshirish", callback_data="check_sub"))

    await message.answer(
        "Botdan foydalanish uchun quyidagi kanal/sahifalarga obuna bo'ling, "
        "so'ng \"✅ Tekshirish\" tugmasini bosing:",
        reply_markup=builder.as_markup(),
    )


async def is_fully_subscribed(user_id: int) -> bool:
    return len(await get_not_subscribed(user_id)) == 0


# ---------------------------------------------------------------------------
# Admin panel keyboard
# ---------------------------------------------------------------------------

def admin_menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text="🎬 Kino qo'shish", callback_data="admin_add_movie"))
    builder.row(InlineKeyboardButton(text="🗑 Kino o'chirish", callback_data="admin_del_movie"))
    builder.row(InlineKeyboardButton(text="📢 Xabar yuborish", callback_data="admin_broadcast"))
    builder.row(InlineKeyboardButton(text="📊 Statistika", callback_data="admin_stats"))
    builder.row(InlineKeyboardButton(text="📡 Kanallar", callback_data="admin_channels"))
    return builder.as_markup()


def channels_list_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for i, ch in enumerate(get_channels()):
        label = f"❌ {ch['title']} ({ch.get('type')})"
        builder.row(InlineKeyboardButton(text=label, callback_data=f"delch_{i}"))
    builder.row(InlineKeyboardButton(text="➕ Kanal qo'shish", callback_data="addch"))
    builder.row(InlineKeyboardButton(text="⬅️ Orqaga", callback_data="admin_back"))
    return builder.as_markup()


def channel_type_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="Telegram kanal", callback_data="chtype_telegram"),
        InlineKeyboardButton(text="Boshqa havola", callback_data="chtype_weak"),
    )
    return builder.as_markup()


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


# ---------------------------------------------------------------------------
# /start and code handling
# ---------------------------------------------------------------------------

@router.chat_join_request()
async def handle_chat_join_request(update: ChatJoinRequest):
    record_join_request(str(update.chat.id), update.from_user.id)


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    add_user(message.from_user.id)

    if not get_channels():
        await message.answer(
            "Assalomu alaykum! Kino kodini yuboring, men sizga kinoni topib beraman."
        )
        return

    if await is_fully_subscribed(message.from_user.id):
        await message.answer(
            "Assalomu alaykum! Kino kodini yuboring, men sizga kinoni topib beraman."
        )
    else:
        await show_subscribe_prompt(message)


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    await message.answer("Admin panel:", reply_markup=admin_menu_keyboard())


@router.callback_query(F.data == "check_sub")
async def cb_check_sub(callback: CallbackQuery):
    if not get_channels() or await is_fully_subscribed(callback.from_user.id):
        await callback.message.edit_text(
            "✅ Obuna tasdiqlandi! Endi kino kodini yuboring."
        )
        await callback.answer()
    else:
        await callback.answer(
            "Siz hali barcha kanal/sahifalarga obuna bo'lmadingiz.", show_alert=True
        )


# ---------------------------------------------------------------------------
# Admin: channels management
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "admin_back")
async def cb_admin_back(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return
    await state.clear()
    await callback.message.edit_text("Admin panel:", reply_markup=admin_menu_keyboard())
    await callback.answer()


@router.callback_query(F.data == "admin_channels")
async def cb_admin_channels(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return
    channels = get_channels()
    text = "Kanallar ro'yxati (o'chirish uchun bosing):" if channels else "Hozircha kanal yo'q."
    await callback.message.edit_text(text, reply_markup=channels_list_keyboard())
    await callback.answer()


@router.callback_query(F.data.startswith("delch_"))
async def cb_delete_channel(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return
    index = int(callback.data.split("_", 1)[1])
    delete_channel(index)
    await callback.message.edit_text(
        "Kanallar ro'yxati (o'chirish uchun bosing):", reply_markup=channels_list_keyboard()
    )
    await callback.answer("O'chirildi.")


@router.callback_query(F.data == "addch")
async def cb_add_channel(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return
    await state.set_state(AdminForm.add_channel_type)
    await callback.message.edit_text("Kanal turini tanlang:", reply_markup=channel_type_keyboard())
    await callback.answer()


@router.callback_query(F.data.in_({"chtype_telegram", "chtype_weak"}), StateFilter(AdminForm.add_channel_type))
async def cb_channel_type_chosen(callback: CallbackQuery, state: FSMContext):
    ch_type = "telegram" if callback.data == "chtype_telegram" else "weak"
    await state.update_data(type=ch_type)
    await state.set_state(AdminForm.add_channel_title)
    await callback.message.edit_text("Kanal/sahifa nomini kiriting (tugmada ko'rinadigan matn):")
    await callback.answer()


@router.message(StateFilter(AdminForm.add_channel_title))
async def admin_channel_title(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.update_data(title=message.text.strip())
    await state.set_state(AdminForm.add_channel_url)
    await message.answer("Endi havolani kiriting (masalan https://t.me/kanal yoki https://instagram.com/sahifa):")


@router.message(StateFilter(AdminForm.add_channel_url))
async def admin_channel_url(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.update_data(url=message.text.strip())
    data = await state.get_data()
    if data["type"] == "weak":
        add_channel({"type": "weak", "title": data["title"], "url": data["url"]})
        await state.clear()
        await message.answer("Qo'shildi (tekshiruvsiz, faqat tugma sifatida).", reply_markup=admin_menu_keyboard())
    else:
        await state.set_state(AdminForm.add_channel_chatid)
        await message.answer(
            "Endi kanalning chat_id raqamini yuboring (masalan -1001234567890).\n"
            "Botni o'sha kanalga admin qilib qo'shganingizga ishonch hosil qiling."
        )


@router.message(StateFilter(AdminForm.add_channel_chatid))
async def admin_channel_chatid(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    chat_id_text = message.text.strip()
    if chat_id_text.lstrip("-").isdigit() and not chat_id_text.startswith("-"):
        chat_id_text = "-" + chat_id_text

    try:
        chat = await bot.get_chat(chat_id_text)
    except TelegramBadRequest:
        await message.answer(
            "Bu chat_id topilmadi. To'g'ri raqamni qayta yuboring "
            "(masalan -1001234567890):"
        )
        return

    try:
        bot_member = await bot.get_chat_member(chat_id_text, bot.id)
        if bot_member.status not in ("administrator", "creator"):
            await message.answer(
                f"Botni \"{chat.title}\" kanaliga admin qilib qo'shing, "
                "keyin chat_id ni qayta yuboring:"
            )
            return
    except TelegramBadRequest:
        await message.answer(
            f"Botni \"{chat.title}\" kanaliga admin qilib qo'shing, "
            "keyin chat_id ni qayta yuboring:"
        )
        return

    data = await state.get_data()
    add_channel({
        "type": "telegram",
        "title": data["title"],
        "url": data["url"],
        "chat_id": chat_id_text,
    })
    await state.clear()
    await message.answer(
        f"Kanal qo'shildi: {chat.title} ({chat_id_text})",
        reply_markup=admin_menu_keyboard(),
    )


# ---------------------------------------------------------------------------
# Admin: movies management
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "admin_add_movie")
async def cb_admin_add_movie(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return
    await state.set_state(AdminForm.add_movie_code)
    await callback.message.edit_text("Kino uchun kod kiriting (masalan: 1234):")
    await callback.answer()


@router.message(StateFilter(AdminForm.add_movie_code))
async def admin_movie_code(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.update_data(code=message.text.strip())
    await state.set_state(AdminForm.add_movie_file)
    await message.answer("Endi shu kodga mos videoni yuboring.")


@router.message(StateFilter(AdminForm.add_movie_file), F.video)
async def admin_movie_file(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    data = await state.get_data()
    code = data["code"]
    caption = message.caption or ""
    save_movie(code, message.video.file_id, caption)
    await state.clear()
    await message.answer(f"Kino saqlandi. Kod: {code.upper()}", reply_markup=admin_menu_keyboard())


@router.message(StateFilter(AdminForm.add_movie_file))
async def admin_movie_file_wrong(message: Message):
    if not is_admin(message.from_user.id):
        return
    await message.answer("Iltimos, video fayl yuboring.")


@router.callback_query(F.data == "admin_del_movie")
async def cb_admin_del_movie(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return
    await state.set_state(AdminForm.delete_movie_code)
    await callback.message.edit_text("O'chirmoqchi bo'lgan kino kodini kiriting:")
    await callback.answer()


@router.message(StateFilter(AdminForm.delete_movie_code))
async def admin_delete_movie(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    ok = delete_movie(message.text.strip())
    await state.clear()
    if ok:
        await message.answer("Kino o'chirildi.", reply_markup=admin_menu_keyboard())
    else:
        await message.answer("Bunday kodli kino topilmadi.", reply_markup=admin_menu_keyboard())


# ---------------------------------------------------------------------------
# Admin: broadcast
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "admin_broadcast")
async def cb_admin_broadcast(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return
    await state.set_state(AdminForm.broadcast_message)
    await callback.message.edit_text("Barcha foydalanuvchilarga yubormoqchi bo'lgan xabaringizni yuboring:")
    await callback.answer()


@router.message(StateFilter(AdminForm.broadcast_message))
async def admin_broadcast_send(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    users = get_users()
    sent, failed = 0, 0
    for user_id in users:
        try:
            await message.copy_to(chat_id=user_id)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)
    await message.answer(
        f"Xabar yuborildi.\nMuvaffaqiyatli: {sent}\nXato: {failed}",
        reply_markup=admin_menu_keyboard(),
    )


# ---------------------------------------------------------------------------
# Admin: stats
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "admin_stats")
async def cb_admin_stats(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return
    text = (
        f"📊 Statistika:\n"
        f"👤 Foydalanuvchilar: {len(get_users())}\n"
        f"🎬 Kinolar: {len(get_movies())}\n"
        f"📡 Kanallar: {len(get_channels())}"
    )
    await callback.message.edit_text(text, reply_markup=admin_menu_keyboard())
    await callback.answer()


# ---------------------------------------------------------------------------
# Movie code lookup (regular users, no FSM state active)
# ---------------------------------------------------------------------------

@router.message(StateFilter(None), F.text)
async def handle_code(message: Message):
    add_user(message.from_user.id)

    if get_channels() and not await is_fully_subscribed(message.from_user.id):
        await show_subscribe_prompt(message)
        return

    code = message.text.strip().upper()
    movies = get_movies()
    movie = movies.get(code)
    if not movie:
        await message.answer("Bunday kodli kino topilmadi. Kodni tekshirib qayta yuboring.")
        return

    await message.answer_video(
        video=movie["file_id"],
        caption=movie.get("caption") or None,
        protect_content=True,
    )


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

async def main():
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
