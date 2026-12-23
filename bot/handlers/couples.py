"""Lightweight, database-backed couple proposals and divorce commands."""
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Couple, CoupleProposal, User
from bot.services.couple_service import format_user_mention, make_couple_rows

router = Router()


def _proposal_keyboard(proposal_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="💍 Accept", callback_data=f"couple:accept:{proposal_id}"),
        InlineKeyboardButton(text="❌ Reject", callback_data=f"couple:reject:{proposal_id}"),
    ]])


@router.message(Command("propose", "marry"))
async def propose_couple(
    message: Message,
    db_session: AsyncSession,
    db_user=None,
    **kwargs,
):
    """Start a proposal by replying to another human user's message."""
    if db_user is None or message.from_user is None:
        await message.reply("Open Alexa with /start before sending a couple proposal.")
        return
    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply("Reply to another player's message with /propose or /marry.")
        return

    telegram_target = message.reply_to_message.from_user
    if telegram_target.is_bot or telegram_target.id == db_user.id:
        await message.reply("Choose another human player for your proposal.")
        return
    target = await db_session.get(User, telegram_target.id)
    if target is None:
        target = User(
            id=telegram_target.id,
            telegram_id=telegram_target.id,
            username=telegram_target.username,
            first_name=telegram_target.first_name or "User",
            last_name=telegram_target.last_name,
            is_bot=telegram_target.is_bot,
        )
        db_session.add(target)
        await db_session.flush()

    member_ids = [int(db_user.id), int(target.id)]
    active = await db_session.scalar(
        select(Couple).where(Couple.user_id.in_(member_ids)).limit(1)
    )
    if active is not None:
        await message.reply("One of you is already in a couple. End the current relationship before proposing again.")
        return

    pending = await db_session.scalar(
        select(CoupleProposal).where(
            CoupleProposal.status == "pending",
            or_(
                CoupleProposal.proposer_id.in_(member_ids),
                CoupleProposal.target_id.in_(member_ids),
            ),
        ).order_by(CoupleProposal.id.desc()).limit(1)
    )
    if pending is not None:
        if pending.proposer_id == db_user.id and pending.target_id == target.id:
            await message.reply(
                f"💌 {format_user_mention(db_user)} has already proposed to "
                f"{format_user_mention(target)}. They can choose below:",
                parse_mode="HTML",
                reply_markup=_proposal_keyboard(pending.id),
            )
        else:
            await message.reply("One of you already has a pending couple proposal.")
        return

    proposal = CoupleProposal(
        proposer_id=db_user.id,
        target_id=target.id,
        status="pending",
    )
    db_session.add(proposal)
    await db_session.flush()
    await message.reply(
        f"💌 {format_user_mention(db_user)} sent a couple proposal to "
        f"{format_user_mention(target)}. Only the invited player can respond.",
        parse_mode="HTML",
        reply_markup=_proposal_keyboard(proposal.id),
    )


@router.callback_query(F.data.startswith("couple:"))
async def respond_to_couple_proposal(
    callback: CallbackQuery,
    db_session: AsyncSession = None,
    **kwargs,
):
    if db_session is None:
        await callback.answer("Database is unavailable. Try again later.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 3 or parts[1] not in {"accept", "reject"} or not parts[2].isdigit():
        await callback.answer("This proposal button is invalid.", show_alert=True)
        return

    proposal = await db_session.get(CoupleProposal, int(parts[2]))
    if proposal is None or proposal.status != "pending":
        await callback.answer("This proposal is no longer pending.", show_alert=True)
        return
    if callback.from_user.id != proposal.target_id:
        await callback.answer("Only the invited player can accept or reject this proposal.", show_alert=True)
        return

    now = datetime.now(timezone.utc)
    if parts[1] == "reject":
        proposal.status = "rejected"
        proposal.responded_at = now
        if callback.message:
            await callback.message.edit_text("❌ Couple proposal declined.")
        await callback.answer("Proposal rejected.")
        return

    member_ids = [proposal.proposer_id, proposal.target_id]
    active = await db_session.scalar(
        select(Couple).where(Couple.user_id.in_(member_ids)).limit(1)
    )
    if active is not None:
        proposal.status = "conflict"
        proposal.responded_at = now
        if callback.message:
            await callback.message.edit_text("This proposal can no longer be accepted because one player is already paired.")
        await callback.answer("One player is already in a couple.", show_alert=True)
        return

    try:
        async with db_session.begin_nested():
            db_session.add_all(make_couple_rows(proposal.proposer_id, proposal.target_id))
            await db_session.flush()
    except IntegrityError:
        proposal.status = "conflict"
        proposal.responded_at = now
        if callback.message:
            await callback.message.edit_text("This proposal can no longer be accepted because one player is already paired.")
        await callback.answer("One player is already in a couple.", show_alert=True)
        return

    proposal.status = "accepted"
    proposal.responded_at = now
    if callback.message:
        proposer = await db_session.get(User, proposal.proposer_id)
        target = await db_session.get(User, proposal.target_id)
        if proposer and target:
            await callback.message.edit_text(
                f"💍 {format_user_mention(proposer)} and {format_user_mention(target)} are now a couple!",
                parse_mode="HTML",
            )
        else:
            await callback.message.edit_text("💍 Couple relationship accepted!")
    await callback.answer("Proposal accepted!")


@router.message(Command("divorce"))
async def divorce_couple(message: Message, db_session: AsyncSession, db_user=None, **kwargs):
    if db_user is None:
        await message.reply("Open Alexa with /start before using /divorce.")
        return

    relationship = await db_session.get(Couple, db_user.id)
    if relationship is None:
        relationship = await db_session.scalar(
            select(Couple).where(Couple.partner_id == db_user.id).limit(1)
        )
    if relationship is None:
        await message.reply("You are not currently in a couple.")
        return

    partner_id = relationship.partner_id if relationship.user_id == db_user.id else relationship.user_id
    await db_session.execute(
        delete(Couple).where(Couple.user_id.in_([db_user.id, partner_id]))
    )
    await message.reply("💔 Your couple relationship has ended.")
