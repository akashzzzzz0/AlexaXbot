"""Alexa Autopilot Pro product information and staged rollout entry point."""
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

router = Router(name="autopilot_pro")

PRICE_STARS = 400
PRICE_PERIOD = "month"

AUTOPILOT_INFO = (
    "🤖 <b>ALEXA AUTOPILOT PRO</b>\n"
    "Your group's all-in-one protection and management suite.\n\n"
    "✨ <b>What's included in the Pro package</b>\n"
    "• 🛡️ <b>Anti-Raid Protection</b> — detect unusual join bursts and provide emergency group protection.\n"
    "• 🚪 <b>Smart Join Requests</b> — manage pending requests and approval flow.\n"
    "• 🔗 <b>Smart Link Shield</b> — detect ordinary links, hidden text links, button URLs and caption links; remove violations and apply configurable temporary mutes.\n"
    "• ⚖️ <b>Auto Moderation</b> — configurable group safety rules and automatic actions.\n"
    "• 👥 <b>Member Manager</b> — member controls and management tools.\n"
    "• 🤖 <b>AI Presence & Group Memory</b> — context-aware group assistance and useful group context.\n"
    "• 👑 <b>Smart Admin Mode</b> — assistance when admins are unavailable, with admin control retained.\n"
    "• 📊 <b>Analytics & Activity Logs</b> — group activity insights and moderation records.\n"
    "• ⚙️ <b>Automation</b> — reduce repetitive group-management work.\n\n"
    "💳 <b>Price:</b> ⭐ 400 Telegram Stars / month\n\n"
    "🚧 <b>Staged rollout:</b> Autopilot features are being added and tested one by one. "
    "Checkout will open only after the paid package is ready, so you won't be charged for unfinished features.\n\n"
    "👑 <b>Owner access:</b> The configured ALEXA bot owner can use Autopilot in their own groups without a subscription."
)


def autopilot_info_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛠️ Feature rollout in progress", callback_data="autopilot:status")],
        [InlineKeyboardButton(text="◀️ Back to Alexa", callback_data="autopilot:close")],
    ])


async def show_autopilot_info(target):
    await target.answer(AUTOPILOT_INFO, parse_mode="HTML", reply_markup=autopilot_info_keyboard())


@router.message(Command("autopilot"))
async def autopilot_command(message: Message):
    if message.chat.type != "private":
        await message.reply("Open ALEXA in a private chat and use /autopilot to view Autopilot Pro.")
        return
    await show_autopilot_info(message)


@router.callback_query(F.data == "autopilot:open")
async def autopilot_open(callback: CallbackQuery):
    if not callback.message or callback.message.chat.type != "private":
        await callback.answer("Open ALEXA in a private chat to view Autopilot Pro.", show_alert=True)
        return
    try:
        await callback.message.edit_text(
            AUTOPILOT_INFO,
            parse_mode="HTML",
            reply_markup=autopilot_info_keyboard(),
        )
    except Exception:
        await show_autopilot_info(callback.message)
    await callback.answer()


@router.callback_query(F.data == "autopilot:status")
async def autopilot_status(callback: CallbackQuery):
    await callback.answer(
        "Autopilot Pro is being built and tested feature by feature. No payment is taken yet.",
        show_alert=True,
    )


@router.callback_query(F.data == "autopilot:close")
async def autopilot_close(callback: CallbackQuery):
    if callback.message:
        await callback.message.edit_text(
            "🤖 <b>ALEXA AUTOPILOT PRO</b>\nUse /start to return to the main welcome screen.",
            parse_mode="HTML",
        )
    await callback.answer()
