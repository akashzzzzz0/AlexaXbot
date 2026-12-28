from datetime import datetime
from typing import Optional
from sqlalchemy import (
    BigInteger, Boolean, Column, DateTime, Float, ForeignKey, JSON,
    Integer, String, Text, Index, UniqueConstraint, func, text
)
from sqlalchemy.orm import DeclarativeBase, relationship
from sqlalchemy.dialects.postgresql import ARRAY


class Base(DeclarativeBase):
    pass


class DMBroadcastJob(Base):
    """Durable owner-triggered private-message broadcast job."""
    __tablename__ = "dm_broadcast_jobs"
    __table_args__ = (Index("ix_dm_broadcast_jobs_status_id", "status", "id"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_id = Column(BigInteger, nullable=False)
    source_chat_id = Column(BigInteger, nullable=False)
    source_message_id = Column(BigInteger, nullable=False)
    status = Column(String(16), default="queued", nullable=False)
    retry_count = Column(Integer, default=0, nullable=False)
    resume_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)


class DMBroadcastRecipient(Base):
    """One durable delivery record per recipient in a broadcast."""
    __tablename__ = "dm_broadcast_recipients"
    __table_args__ = (
        UniqueConstraint("job_id", "user_id", name="uq_dm_broadcast_job_user"),
        Index("ix_dm_broadcast_recipients_job_status_id", "job_id", "status", "id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(Integer, ForeignKey("dm_broadcast_jobs.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(BigInteger, nullable=False)
    status = Column(String(16), default="pending", nullable=False)
    attempts = Column(Integer, default=0, nullable=False)
    last_error = Column(String(512), nullable=True)
    sent_at = Column(DateTime(timezone=True), nullable=True)


class PaidBroadcastCampaign(Base):
    """Owner-reviewed paid broadcast with durable queue links for each channel."""
    __tablename__ = "paid_broadcast_campaigns"
    id = Column(Integer, primary_key=True, autoincrement=True)
    advertiser_id = Column(BigInteger, nullable=False, index=True)
    owner_id = Column(BigInteger, nullable=False)
    package = Column(String(16), nullable=False)
    source_chat_id = Column(BigInteger, nullable=False)
    source_message_id = Column(BigInteger, nullable=False)
    payment_charge_id = Column(String(128), nullable=True, unique=True, index=True)
    status = Column(String(16), default="pending", nullable=False, index=True)
    group_job_id = Column(Integer, nullable=True, index=True)
    dm_job_id = Column(Integer, nullable=True, index=True)
    completion_notified = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)


class PaidAdsDMOptOut(Base):
    """A user's explicit preference to exclude them from paid DM advertising."""
    __tablename__ = "paid_ads_dm_opt_outs"
    user_id = Column(BigInteger, primary_key=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class GroupBroadcastJob(Base):
    """Independent durable queue for approved group advertising campaigns."""
    __tablename__ = "group_broadcast_jobs"
    __table_args__ = (Index("ix_group_broadcast_jobs_status_id", "status", "id"),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    campaign_id = Column(Integer, ForeignKey("paid_broadcast_campaigns.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_id = Column(BigInteger, nullable=False)
    source_chat_id = Column(BigInteger, nullable=False)
    source_message_id = Column(BigInteger, nullable=False)
    status = Column(String(16), default="queued", nullable=False)
    retry_count = Column(Integer, default=0, nullable=False)
    resume_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)


class GroupBroadcastRecipient(Base):
    """One durable delivery record per opted-in group."""
    __tablename__ = "group_broadcast_recipients"
    __table_args__ = (
        UniqueConstraint("job_id", "chat_id", name="uq_group_broadcast_job_chat"),
        Index("ix_group_broadcast_recipients_job_status_id", "job_id", "status", "id"),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(Integer, ForeignKey("group_broadcast_jobs.id", ondelete="CASCADE"), nullable=False)
    chat_id = Column(BigInteger, nullable=False)
    status = Column(String(16), default="pending", nullable=False)
    attempts = Column(Integer, default=0, nullable=False)
    last_error = Column(String(512), nullable=True)
    sent_at = Column(DateTime(timezone=True), nullable=True)


class SponsorButton(Base):
    """Owner-managed sponsor URL displayed in /start until its expiry."""
    __tablename__ = "sponsor_buttons"
    id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String(64), nullable=False)
    url = Column(String(512), nullable=False)
    expiry = Column(DateTime(timezone=True), nullable=False, index=True)


class WelcomeSponsorAd(Base):
    """Owner-managed welcome-message sponsor placement with durable expiry alerts."""
    __tablename__ = "welcome_sponsor_ads"

    id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String(64), nullable=False)
    url = Column(String(512), nullable=False)
    client_username = Column(String(64), nullable=True)
    advertiser_user_id = Column(BigInteger, nullable=True, index=True)
    status = Column(String(16), default="pending", nullable=False, index=True)
    expiry = Column(DateTime(timezone=True), nullable=True, index=True)
    expiry_notified = Column(Boolean, default=False, nullable=False)
    payment_charge_id = Column(String(128), nullable=True, unique=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class GlobalSetting(Base):
    """Small persistent key/value settings shared across all bot chats."""
    __tablename__ = "global_settings"

    key = Column(String(64), primary_key=True)
    value = Column(String(256), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class GlobalWelcomeConfig(Base):
    """Owner-managed welcome template and optional inline button shared by every group."""
    __tablename__ = "global_welcome_config"

    id = Column(Integer, primary_key=True, default=1)
    message_text = Column(Text, nullable=True)
    message_entities = Column(JSON, nullable=True)
    button_text = Column(String(64), nullable=True)
    button_url = Column(String(512), nullable=True)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class User(Base):
    __tablename__ = "users"

    id = Column(BigInteger, primary_key=True)
    telegram_id = Column(BigInteger, nullable=True, index=True)
    username = Column(String(64), nullable=True, index=True)
    first_name = Column(String(256), nullable=False)
    last_name = Column(String(256), nullable=True)
    language = Column(String(8), default="en", nullable=False)
    is_bot = Column(Boolean, default=False)
    is_banned = Column(Boolean, default=False)
    dm_started = Column(Boolean, default=False, nullable=False)
    has_added_bot_to_group = Column(Boolean, default=False, nullable=False)
    is_premium = Column(Boolean, default=False)
    is_vip = Column(Boolean, default=False, nullable=False)
    vip_expiry = Column(DateTime(timezone=True), nullable=True)
    game_premium_until = Column(DateTime(timezone=True), nullable=True, default=None)
    free_companion_used = Column(Integer, default=0, nullable=False)
    total_stars_spent = Column(Integer, default=0, nullable=False)
    total_coins_spent = Column(BigInteger, default=0, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    last_seen = Column(DateTime(timezone=True), server_default=func.now())

    wallet = relationship("Wallet", back_populates="user", uselist=False)
    economy = relationship("Economy", back_populates="user", uselist=False)
    reputation = relationship("Reputation", back_populates="user", uselist=False)
    achievements = relationship("UserAchievement", back_populates="user")
    missions = relationship("UserMission", back_populates="user")
    duel_stats = relationship("DuelStats", back_populates="user", uselist=False)
    game_stats = relationship("GameStats", back_populates="user", uselist=False)
    referrals_made = relationship("Referral", foreign_keys="Referral.referrer_id", back_populates="referrer")




class ShopStarPayment(Base):
    """Idempotency record for a completed Telegram Stars shop purchase."""
    __tablename__ = "shop_star_payments"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    item_key = Column(String(96), nullable=False)
    stars = Column(Integer, nullable=False)
    telegram_payment_charge_id = Column(String(128), nullable=False, unique=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

class DailyAIUsage(Base):
    """Rolling 24-hour free private AI message allowance, independent of legacy trial fields."""
    __tablename__ = "daily_ai_usage"

    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    used_count = Column(Integer, nullable=False, default=0)
    window_started_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class Group(Base):
    __tablename__ = "groups"

    id = Column(BigInteger, primary_key=True)
    # Telegram may replace a basic-group ID with a supergroup ID. Keep the
    # original database key (and every related member/settings row) intact,
    # while storing the current Telegram delivery target separately.
    telegram_chat_id = Column(BigInteger, nullable=True, index=True)
    title = Column(String(256), nullable=False)
    username = Column(String(64), nullable=True, index=True)
    invite_link = Column(String(512), nullable=True)
    type = Column(String(32), nullable=False, default="group")
    language = Column(String(8), default="en", nullable=False)
    is_active = Column(Boolean, default=True)
    member_count = Column(Integer, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    settings = relationship("GroupSettings", back_populates="group", uselist=False)
    security = relationship("SecuritySettings", back_populates="group", uselist=False)
    welcome = relationship("WelcomeSettings", back_populates="group", uselist=False)
    members = relationship("GroupMember", back_populates="group")
    warnings = relationship("Warning", back_populates="group")
    notes = relationship("UserNote", back_populates="group")
    logs = relationship("ActionLog", back_populates="group")
    stats = relationship("GroupStats", back_populates="group", uselist=False)


class GroupMember(Base):
    __tablename__ = "group_members"
    __table_args__ = (
        UniqueConstraint("group_id", "user_id"),
        Index("ix_group_members_group_user", "group_id", "user_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role = Column(String(32), default="member")
    custom_role = Column(String(64), nullable=True)
    joined_at = Column(DateTime(timezone=True), server_default=func.now())
    is_muted = Column(Boolean, default=False)
    mute_until = Column(DateTime(timezone=True), nullable=True)
    is_banned = Column(Boolean, default=False)
    ban_reason = Column(Text, nullable=True)
    warn_count = Column(Integer, default=0)
    message_count = Column(Integer, default=0)
    xp = Column(Integer, default=0)
    level = Column(Integer, default=1)
    coins_earned = Column(Integer, default=0)
    last_activity = Column(DateTime(timezone=True), server_default=func.now())
    is_trusted = Column(Boolean, default=False)
    approved_sticker = Column(Boolean, default=False, nullable=False)
    is_whitelisted = Column(Boolean, default=False)
    is_blacklisted = Column(Boolean, default=False)

    group = relationship("Group", back_populates="members")
    user = relationship("User")


class GroupMemberJoin(Base):
    """Last verified join transition observed from Telegram chat_member updates."""
    __tablename__ = "group_member_joins"
    __table_args__ = (
        UniqueConstraint("group_id", "user_id", name="uq_group_member_joins_group_user"),
        Index("ix_group_member_joins_group_user", "group_id", "user_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    joined_at = Column(DateTime(timezone=True), nullable=False)


class GroupSettings(Base):
    __tablename__ = "group_settings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), unique=True)
    log_channel_id = Column(BigInteger, nullable=True)
    log_join = Column(Boolean, default=True)
    log_leave = Column(Boolean, default=True)
    log_delete = Column(Boolean, default=True)
    log_edit = Column(Boolean, default=True)
    log_ban = Column(Boolean, default=True)
    log_mute = Column(Boolean, default=True)
    log_warn = Column(Boolean, default=True)
    log_promote = Column(Boolean, default=True)
    log_demote = Column(Boolean, default=True)
    log_settings = Column(Boolean, default=True)
    economy_enabled = Column(Boolean, default=True)
    games_enabled = Column(Boolean, default=True)
    xp_enabled = Column(Boolean, default=True)
    reputation_enabled = Column(Boolean, default=True)
    silent_actions = Column(Boolean, default=False)
    silent_service_messages = Column(Boolean, default=False, nullable=False)
    auto_delete_seconds = Column(Integer, default=0, nullable=False)
    max_warns = Column(Integer, default=3)
    warn_action = Column(String(16), default="mute")
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    group = relationship("Group", back_populates="settings")


class SecuritySettings(Base):
    __tablename__ = "security_settings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), unique=True)

    anti_spam = Column(Boolean, default=False)
    anti_flood = Column(Boolean, default=False)
    flood_limit = Column(Integer, default=5)
    flood_window = Column(Integer, default=10)
    flood_action = Column(String(16), default="mute")

    anti_raid = Column(Boolean, default=False)
    anti_raid_threshold = Column(Integer, default=10)
    anti_raid_window = Column(Integer, default=60)

    anti_bot = Column(Boolean, default=False)
    anti_fake = Column(Boolean, default=False)
    anti_advertisement = Column(Boolean, default=False)
    anti_link = Column(Boolean, default=False)
    anti_mention_spam = Column(Boolean, default=False)
    anti_mention_limit = Column(Integer, default=5)
    anti_username_spam = Column(Boolean, default=False)
    anti_forward_spam = Column(Boolean, default=False)
    anti_emoji_spam = Column(Boolean, default=False)
    anti_emoji_limit = Column(Integer, default=10)
    anti_hashtag_spam = Column(Boolean, default=False)
    anti_phone = Column(Boolean, default=False)
    anti_scam = Column(Boolean, default=False)
    anti_crypto_scam = Column(Boolean, default=False)
    anti_nsfw = Column(Boolean, default=False)
    anti_invite = Column(Boolean, default=False)
    anti_channel_promo = Column(Boolean, default=False)
    anti_mass_join = Column(Boolean, default=False)
    anti_mass_leave = Column(Boolean, default=False)

    spam_action = Column(String(16), default="delete")
    link_action = Column(String(16), default="delete")
    bot_action = Column(String(16), default="kick")

    captcha_enabled = Column(Boolean, default=False)
    captcha_type = Column(String(16), default="button")
    captcha_timeout = Column(Integer, default=60)

    quarantine_mode = Column(Boolean, default=False)
    emergency_mode = Column(Boolean, default=False)
    join_rate_limit = Column(Integer, default=0)

    lock_text = Column(Boolean, default=False)
    lock_links = Column(Boolean, default=False)
    lock_photos = Column(Boolean, default=False)
    lock_videos = Column(Boolean, default=False)
    lock_gifs = Column(Boolean, default=False)
    lock_audio = Column(Boolean, default=False)
    lock_voice = Column(Boolean, default=False)
    lock_documents = Column(Boolean, default=False)
    lock_polls = Column(Boolean, default=False)
    lock_games = Column(Boolean, default=False)
    lock_bots = Column(Boolean, default=False)
    lock_forwards = Column(Boolean, default=False)
    lock_contacts = Column(Boolean, default=False)
    lock_locations = Column(Boolean, default=False)
    lock_stickers = Column(Boolean, default=False)
    lock_inline = Column(Boolean, default=False)
    lock_mentions = Column(Boolean, default=False)
    lock_hashtags = Column(Boolean, default=False)

    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    group = relationship("Group", back_populates="security")


class BioLinkProtectionSetting(Base):
    """Independent per-group switch for checking links in joining members' bios."""
    __tablename__ = "bio_link_protection_settings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), unique=True, nullable=False)
    enabled = Column(Boolean, default=False, nullable=False)


class BioLinkProtectionConfig(Base):
    """Per-group action and mute duration for bio-link protection."""
    __tablename__ = "bio_link_protection_configs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), unique=True, nullable=False)
    action = Column(String(16), default="mute", nullable=False)
    mute_duration = Column(Integer, default=3600, nullable=False)


class WelcomeSettings(Base):
    __tablename__ = "welcome_settings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), unique=True)
    enabled = Column(Boolean, default=True)
    message = Column(Text, nullable=True)
    media_type = Column(String(16), nullable=True)
    media_file_id = Column(String(256), nullable=True)
    button_text = Column(String(64), nullable=True)
    button_url = Column(String(256), nullable=True)
    delete_after = Column(Integer, default=0)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    group = relationship("Group", back_populates="welcome")


class GoodbyeSettings(Base):
    __tablename__ = "goodbye_settings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), unique=True, nullable=False)
    enabled = Column(Boolean, default=False, nullable=False)
    message = Column(Text, nullable=True)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class Wallet(Base):
    __tablename__ = "wallets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    balance = Column(BigInteger, default=0)
    bank_balance = Column(BigInteger, default=0)
    total_earned = Column(BigInteger, default=0)
    total_spent = Column(BigInteger, default=0)
    last_daily = Column(DateTime(timezone=True), nullable=True)
    last_weekly = Column(DateTime(timezone=True), nullable=True)
    last_monthly = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    user = relationship("User", back_populates="wallet")
    transactions = relationship("Transaction", back_populates="wallet")


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (
        Index("ix_transactions_wallet_id", "wallet_id"),
        Index("ix_transactions_created_at", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    wallet_id = Column(Integer, ForeignKey("wallets.id", ondelete="CASCADE"))
    amount = Column(BigInteger, nullable=False)
    type = Column(String(32), nullable=False)
    description = Column(Text, nullable=True)
    reference_id = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    wallet = relationship("Wallet", back_populates="transactions")


class Economy(Base):
    __tablename__ = "economy"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    xp = Column(BigInteger, default=0)
    level = Column(Integer, default=1)
    total_xp = Column(BigInteger, default=0)
    streak_days = Column(Integer, default=0)
    last_streak_date = Column(DateTime(timezone=True), nullable=True)
    referral_count = Column(Integer, default=0)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    user = relationship("User", back_populates="economy")


class Reputation(Base):
    __tablename__ = "reputation"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    positive = Column(Integer, default=0)
    negative = Column(Integer, default=0)
    last_given = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    user = relationship("User", back_populates="reputation")


class Warning(Base):
    __tablename__ = "warnings"
    __table_args__ = (
        Index("ix_warnings_group_user", "group_id", "user_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"))
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    admin_id = Column(BigInteger, ForeignKey("users.id"), nullable=True)
    reason = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    group = relationship("Group", back_populates="warnings")
    user = relationship("User", foreign_keys=[user_id])
    admin = relationship("User", foreign_keys=[admin_id])


class UserNote(Base):
    __tablename__ = "user_notes"
    __table_args__ = (
        Index("ix_user_notes_group_user", "group_id", "user_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"))
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    admin_id = Column(BigInteger, ForeignKey("users.id"), nullable=True)
    note = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    group = relationship("Group", back_populates="notes")
    user = relationship("User", foreign_keys=[user_id])
    admin = relationship("User", foreign_keys=[admin_id])


class ActionLog(Base):
    __tablename__ = "action_logs"
    __table_args__ = (
        Index("ix_action_logs_group_id", "group_id"),
        Index("ix_action_logs_created_at", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"))
    user_id = Column(BigInteger, nullable=True)
    admin_id = Column(BigInteger, nullable=True)
    action = Column(String(64), nullable=False)
    details = Column(JSON, nullable=True)
    message_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    group = relationship("Group", back_populates="logs")


class Achievement(Base):
    __tablename__ = "achievements"

    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(String(64), unique=True, nullable=False, index=True)
    category = Column(String(32), nullable=False)
    name_key = Column(String(128), nullable=False)
    description_key = Column(String(256), nullable=False)
    icon = Column(String(8), nullable=True)
    points = Column(Integer, default=10)
    reward_coins = Column(Integer, default=0)
    reward_xp = Column(Integer, default=0)
    requirement_type = Column(String(32), nullable=False)
    requirement_value = Column(Integer, default=1)

    user_achievements = relationship("UserAchievement", back_populates="achievement")


class UserAchievement(Base):
    __tablename__ = "user_achievements"
    __table_args__ = (
        UniqueConstraint("user_id", "achievement_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    achievement_id = Column(Integer, ForeignKey("achievements.id", ondelete="CASCADE"))
    earned_at = Column(DateTime(timezone=True), server_default=func.now())
    progress = Column(Integer, default=0)

    user = relationship("User", back_populates="achievements")
    achievement = relationship("Achievement", back_populates="user_achievements")


class Mission(Base):
    __tablename__ = "missions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(String(64), unique=True, nullable=False, index=True)
    type = Column(String(16), nullable=False)
    name_key = Column(String(128), nullable=False)
    description_key = Column(String(256), nullable=False)
    icon = Column(String(8), nullable=True)
    reward_coins = Column(Integer, default=0)
    reward_xp = Column(Integer, default=0)
    requirement_type = Column(String(32), nullable=False)
    requirement_value = Column(Integer, default=1)
    is_active = Column(Boolean, default=True)

    user_missions = relationship("UserMission", back_populates="mission")


class UserMission(Base):
    __tablename__ = "user_missions"
    __table_args__ = (
        UniqueConstraint("user_id", "mission_id", "period"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    mission_id = Column(Integer, ForeignKey("missions.id", ondelete="CASCADE"))
    period = Column(String(32), nullable=False)
    progress = Column(Integer, default=0)
    completed = Column(Boolean, default=False)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User", back_populates="missions")
    mission = relationship("Mission", back_populates="user_missions")


class DuelStats(Base):
    __tablename__ = "duel_stats"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    wins = Column(Integer, default=0)
    losses = Column(Integer, default=0)
    draws = Column(Integer, default=0)
    coins_won = Column(BigInteger, default=0)
    coins_lost = Column(BigInteger, default=0)
    win_streak = Column(Integer, default=0)
    best_streak = Column(Integer, default=0)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    user = relationship("User", back_populates="duel_stats")


class Duel(Base):
    __tablename__ = "duels"
    __table_args__ = (
        Index("ix_duels_group_id", "group_id"),
        Index("ix_duels_created_at", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, nullable=False)
    challenger_id = Column(BigInteger, ForeignKey("users.id"), nullable=False)
    opponent_id = Column(BigInteger, ForeignKey("users.id"), nullable=True)
    wager = Column(BigInteger, default=0)
    game_type = Column(String(32), default="dice")
    status = Column(String(16), default="pending")
    winner_id = Column(BigInteger, nullable=True)
    challenger_score = Column(Float, nullable=True)
    opponent_score = Column(Float, nullable=True)
    message_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    completed_at = Column(DateTime(timezone=True), nullable=True)

    challenger = relationship("User", foreign_keys=[challenger_id])
    opponent = relationship("User", foreign_keys=[opponent_id])


class GameStats(Base):
    __tablename__ = "game_stats"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    total_games = Column(Integer, default=0)
    total_wins = Column(Integer, default=0)
    total_losses = Column(Integer, default=0)
    total_coins_bet = Column(BigInteger, default=0)
    total_coins_won = Column(BigInteger, default=0)
    dice_wins = Column(Integer, default=0)
    quiz_wins = Column(Integer, default=0)
    wheel_wins = Column(Integer, default=0)
    rps_wins = Column(Integer, default=0)
    mines_wins = Column(Integer, default=0)
    card_wins = Column(Integer, default=0)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    user = relationship("User", back_populates="game_stats")


class GameMatch(Base):
    __tablename__ = "game_matches"
    __table_args__ = (
        Index("ix_game_matches_group_id", "group_id"),
        Index("ix_game_matches_created_at", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, nullable=False)
    game_type = Column(String(32), nullable=False)
    player1_id = Column(BigInteger, ForeignKey("users.id"), nullable=False)
    player2_id = Column(BigInteger, ForeignKey("users.id"), nullable=True)
    wager = Column(BigInteger, default=0)
    winner_id = Column(BigInteger, nullable=True)
    data = Column(JSON, nullable=True)
    status = Column(String(16), default="active")
    message_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    completed_at = Column(DateTime(timezone=True), nullable=True)

    player1 = relationship("User", foreign_keys=[player1_id])
    player2 = relationship("User", foreign_keys=[player2_id])


class Tournament(Base):
    __tablename__ = "tournaments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, nullable=False, index=True)
    name = Column(String(128), nullable=False)
    game_type = Column(String(32), nullable=False)
    type = Column(String(16), default="scheduled")
    status = Column(String(16), default="pending")
    max_players = Column(Integer, default=8)
    entry_fee = Column(BigInteger, default=0)
    prize_pool = Column(BigInteger, default=0)
    data = Column(JSON, nullable=True)
    starts_at = Column(DateTime(timezone=True), nullable=True)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    participants = relationship("TournamentParticipant", back_populates="tournament")


class TournamentParticipant(Base):
    __tablename__ = "tournament_participants"
    __table_args__ = (
        UniqueConstraint("tournament_id", "user_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    tournament_id = Column(Integer, ForeignKey("tournaments.id", ondelete="CASCADE"))
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    score = Column(Integer, default=0)
    placement = Column(Integer, nullable=True)
    joined_at = Column(DateTime(timezone=True), server_default=func.now())

    tournament = relationship("Tournament", back_populates="participants")
    user = relationship("User")


class Referral(Base):
    __tablename__ = "referrals"
    __table_args__ = (
        UniqueConstraint("referrer_id", "referred_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    referrer_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    referred_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    reward_given = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    referrer = relationship("User", foreign_keys=[referrer_id], back_populates="referrals_made")
    referred = relationship("User", foreign_keys=[referred_id])


class GroupStats(Base):
    __tablename__ = "group_stats"

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), unique=True)
    total_messages = Column(BigInteger, default=0)
    total_joins = Column(Integer, default=0)
    total_leaves = Column(Integer, default=0)
    total_bans = Column(Integer, default=0)
    peak_members = Column(Integer, default=0)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    group = relationship("Group", back_populates="stats")


class ScheduledPost(Base):
    __tablename__ = "scheduled_posts"
    __table_args__ = (
        Index("ix_scheduled_posts_group_id", "group_id"),
        Index("ix_scheduled_posts_scheduled_at", "scheduled_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, nullable=False)
    content = Column(Text, nullable=True)
    media_type = Column(String(16), nullable=True)
    media_file_id = Column(String(256), nullable=True)
    scheduled_at = Column(DateTime(timezone=True), nullable=False)
    is_recurring = Column(Boolean, default=False)
    recurrence_pattern = Column(String(64), nullable=True)
    is_sent = Column(Boolean, default=False)
    created_by = Column(BigInteger, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class ShopItem(Base):
    __tablename__ = "shop_items"

    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(String(64), unique=True, nullable=False)
    name_key = Column(String(128), nullable=False)
    description_key = Column(String(256), nullable=True)
    category = Column(String(32), nullable=False)
    price = Column(Integer, nullable=False)
    icon = Column(String(8), nullable=True)
    is_active = Column(Boolean, default=True)

    purchases = relationship("UserShopItem", back_populates="item")


class UserShopItem(Base):
    __tablename__ = "user_shop_items"
    __table_args__ = (
        UniqueConstraint("user_id", "item_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    item_id = Column(Integer, ForeignKey("shop_items.id", ondelete="CASCADE"))
    quantity = Column(Integer, default=1)
    is_equipped = Column(Boolean, default=False)
    purchased_at = Column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User")
    item = relationship("ShopItem", back_populates="purchases")


class GroupRule(Base):
    __tablename__ = "group_rules"
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True)
    rules = Column(Text, nullable=False, default="Be respectful. No spam, scams, or harassment.")
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class GroupFilter(Base):
    __tablename__ = "group_filters"
    __table_args__ = (UniqueConstraint("group_id", "keyword"),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), nullable=False, index=True)
    keyword = Column(String(128), nullable=False)
    response = Column(Text, nullable=False)
    response_type = Column(String(16), nullable=False, default="text")
    target_user_id = Column(BigInteger, nullable=True)
    target_username = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class SavedMessage(Base):
    __tablename__ = "saved_messages"
    __table_args__ = (UniqueConstraint("group_id", "name"),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(64), nullable=False)
    content = Column(Text, nullable=False)
    created_by = Column(BigInteger, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class GroupDisabledCommand(Base):
    __tablename__ = "group_disabled_commands"
    __table_args__ = (UniqueConstraint("group_id", "command"),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), nullable=False, index=True)
    command = Column(String(64), nullable=False)
    disabled_by = Column(BigInteger, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class GroupBlocklist(Base):
    __tablename__ = "group_blocklist"
    __table_args__ = (UniqueConstraint("group_id", "value"),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), nullable=False, index=True)
    value = Column(String(128), nullable=False)
    added_by = Column(BigInteger, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class GameProfile(Base):
    __tablename__ = "game_profiles"

    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    kills = Column(Integer, default=0, nullable=False)
    successful_robs = Column(Integer, default=0, nullable=False)
    deaths = Column(Integer, default=0, nullable=False)
    revives = Column(Integer, default=0, nullable=False)
    protection_until = Column(DateTime(timezone=True), nullable=True)
    dead_until = Column(DateTime(timezone=True), nullable=True)
    equipped_title = Column(String(64), nullable=True)
    equipped_badge = Column(String(64), nullable=True)
    equipped_emoji_id = Column(String(32), nullable=True)
    owned_emojis = Column(JSON, default=list, nullable=False)
    owned_titles = Column(JSON, default=list, nullable=False)
    owned_badges = Column(JSON, default=list, nullable=False)
    owned_items = Column(JSON, default=list, nullable=False)
    phoenix_feathers = Column(Integer, default=0, nullable=False)
    shadow_blade_charges = Column(Integer, default=0, nullable=False)
    ghost_cloak_charges = Column(Integer, default=0, nullable=False)
    last_kill_at = Column(DateTime(timezone=True), nullable=True)
    last_rob_at = Column(DateTime(timezone=True), nullable=True)
    user = relationship("User")


class Couple(Base):
    """One reciprocal row per member in an active couple relationship."""
    __tablename__ = "couples"

    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    partner_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class CoupleProposal(Base):
    """A lightweight, database-backed proposal awaiting its target's response."""
    __tablename__ = "couple_proposals"
    __table_args__ = (Index("ix_couple_proposals_target_status", "target_id", "status"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    proposer_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    target_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(16), default="pending", nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    responded_at = Column(DateTime(timezone=True), nullable=True)


class CaptchaChallenge(Base):
    __tablename__ = "captcha_challenges"
    __table_args__ = (
        Index("ix_captcha_group_user", "group_id", "user_id"),
        Index(
            "uq_captcha_one_unsolved_per_member_group",
            "group_id", "user_id", unique=True,
            sqlite_where=text("is_solved = 0"),
            postgresql_where=text("is_solved = FALSE"),
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, nullable=False)
    user_id = Column(BigInteger, nullable=False)
    challenge_type = Column(String(16), nullable=False)
    answer = Column(String(64), nullable=True)
    message_id = Column(BigInteger, nullable=True)
    is_solved = Column(Boolean, default=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class CommunityShieldGroup(Base):
    """Per-group opt-in state for the Community Shield network."""
    __tablename__ = "community_shield_groups"

    group_id = Column(BigInteger, primary_key=True)
    enabled = Column(Boolean, default=False, nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class CommunityShieldReport(Base):
    """One evidence-based report per participating group and target user."""
    __tablename__ = "community_shield_reports"
    __table_args__ = (
        UniqueConstraint("group_id", "target_user_id", name="uq_shield_group_target"),
        Index("ix_shield_target_user", "target_user_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, nullable=False, index=True)
    target_user_id = Column(BigInteger, nullable=False, index=True)
    reporter_user_id = Column(BigInteger, nullable=False)
    reason = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ScamReview(Base):
    """A group-scoped scam concern awaiting human admin review."""
    __tablename__ = "scam_reviews"

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, nullable=False, index=True)
    target_user_id = Column(BigInteger, nullable=False, index=True)
    reporter_user_id = Column(BigInteger, nullable=False)
    reason = Column(Text, nullable=False)
    evidence = Column(Text, nullable=True)
    status = Column(String(16), nullable=False, default="pending", index=True)
    resolved_by = Column(BigInteger, nullable=True)
    resolution_note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    resolved_at = Column(DateTime(timezone=True), nullable=True)



class MysteryRewardClaim(Base):
    """One mystery reward claim per user per UTC day."""
    __tablename__ = "mystery_reward_claims"
    __table_args__ = (UniqueConstraint("user_id", "day_key"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    day_key = Column(String(10), nullable=False)
    reward_amount = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class EmpireGuild(Base):
    """A group empire with persistent progression independent of Wars seasons."""
    __tablename__ = "empire_guilds"

    group_id = Column(BigInteger, primary_key=True)
    title = Column(String(256), nullable=False)
    level = Column(Integer, default=1, nullable=False)
    xp = Column(Integer, default=0, nullable=False)
    registered_by = Column(BigInteger, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class EmpireContribution(Base):
    """Limit each user to one empire contribution per group per UTC day."""
    __tablename__ = "empire_contributions"
    __table_args__ = (UniqueConstraint("group_id", "user_id", "day_key"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, ForeignKey("empire_guilds.group_id", ondelete="CASCADE"), nullable=False)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    day_key = Column(String(10), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class EliteProfile(Base):
    """Free-to-earn Elite Club progression for a Telegram user."""
    __tablename__ = "elite_profiles"

    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    xp = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class EliteBadge(Base):
    """Collectible VIP badges earned from vaults and milestones."""
    __tablename__ = "elite_badges"
    __table_args__ = (UniqueConstraint("user_id", "badge_code"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    badge_code = Column(String(32), nullable=False)
    earned_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class VaultClaim(Base):
    """One legendary vault opening per user per UTC day."""
    __tablename__ = "ultra_vault_claims"
    __table_args__ = (UniqueConstraint("user_id", "day_key"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    day_key = Column(String(10), nullable=False)
    reward_type = Column(String(16), nullable=False)
    reward_amount = Column(Integer, default=0, nullable=False)
    badge_code = Column(String(32), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ArenaProfile(Base):
    """Global World Arena profile keyed by Telegram user ID."""
    __tablename__ = "arena_profiles"

    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    xp = Column(Integer, default=0, nullable=False)
    total_games = Column(Integer, default=0, nullable=False)
    wins = Column(Integer, default=0, nullable=False)
    badges = Column(JSON, default=list, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class ArenaScoreEvent(Base):
    """Append-only, idempotent ledger for XP earned in each group or private chat."""
    __tablename__ = "arena_score_events"
    __table_args__ = (
        UniqueConstraint("event_key", name="uq_arena_score_event_key"),
        Index("ix_arena_score_user", "user_id"),
        Index("ix_arena_score_group", "group_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_key = Column(String(128), nullable=False)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    group_id = Column(BigInteger, nullable=True)
    mode = Column(String(24), nullable=False)
    xp_delta = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ArenaGroup(Base):
    """Per-group World Arena switch; new groups are enabled by default."""
    __tablename__ = "arena_groups"

    group_id = Column(BigInteger, primary_key=True)
    title = Column(String(256), nullable=False)
    enabled = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class ArenaSession(Base):
    """Single-player quiz or daily-mission session."""
    __tablename__ = "arena_sessions"

    id = Column(String(32), primary_key=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    group_id = Column(BigInteger, nullable=True, index=True)
    challenge_type = Column(String(16), nullable=False, default="quiz")
    prompt = Column(Text, nullable=False)
    options = Column(JSON, nullable=False)
    correct_index = Column(Integer, nullable=False)
    day_key = Column(String(10), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    resolved = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ArenaDailyClaim(Base):
    """One daily mission attempt per Telegram user per UTC day."""
    __tablename__ = "arena_daily_claims"
    __table_args__ = (UniqueConstraint("user_id", "day_key", name="uq_arena_daily_user_day"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    day_key = Column(String(10), nullable=False)
    completed = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ArenaBattle(Base):
    """Head-to-head question battle between two users in a Telegram group."""
    __tablename__ = "arena_battles"

    id = Column(String(32), primary_key=True)
    challenger_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    opponent_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    group_id = Column(BigInteger, nullable=False, index=True)
    prompt = Column(Text, nullable=False)
    options = Column(JSON, nullable=False)
    correct_index = Column(Integer, nullable=False)
    challenger_answer = Column(Integer, nullable=True)
    opponent_answer = Column(Integer, nullable=True)
    challenger_answered_at = Column(DateTime(timezone=True), nullable=True)
    opponent_answered_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    resolved = Column(Boolean, default=False, nullable=False)
    winner_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class InboxMessage(Base):
    """A private message received from a user, visible only in the owner inbox."""
    __tablename__ = "inbox_messages"
    __table_args__ = (
        Index("ix_inbox_user_created", "user_id", "created_at"),
        Index("ix_inbox_unread", "is_read"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    telegram_message_id = Column(BigInteger, nullable=False)
    content_type = Column(String(32), nullable=False, default="text")
    preview = Column(Text, nullable=True)
    is_read = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)



class GroupInboxMessage(Base):
    """Recent group messages received by ALEXA for the owner-only Group Inbox."""
    __tablename__ = "group_inbox_messages"
    __table_args__ = (
        Index("ix_group_inbox_chat_created", "chat_id", "created_at"),
        UniqueConstraint("chat_id", "telegram_message_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    chat_id = Column(BigInteger, nullable=False, index=True)
    telegram_message_id = Column(BigInteger, nullable=False)
    sender_id = Column(BigInteger, nullable=True)
    sender_name = Column(String(256), nullable=True)
    sender_username = Column(String(64), nullable=True)
    content_type = Column(String(32), nullable=False, default="text")
    preview = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class GroupPromotionOptIn(Base):
    """Per-group consent for receiving cross-group promotion posts."""
    __tablename__ = "group_promotion_opt_ins"

    group_id = Column(BigInteger, ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True)
    enabled = Column(Boolean, default=True, nullable=False)
    enabled_by = Column(BigInteger, nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class GroupPromotionRequest(Base):
    """A verified group waiting for owner approval and promotion."""
    __tablename__ = "group_promotion_requests"
    __table_args__ = (
        Index("ix_group_promotion_status_requested", "status", "requested_at"),
        Index("ix_group_promotion_group_status", "group_id", "status"),
        Index(
            "uq_group_promotion_open_group",
            "group_id", unique=True,
            sqlite_where=text("status IN ('pending', 'approved')"),
            postgresql_where=text("status IN ('pending', 'approved')"),
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    group_id = Column(BigInteger, nullable=False, index=True)
    group_title = Column(String(256), nullable=False)
    group_link = Column(String(512), nullable=False)
    status = Column(String(16), nullable=False, default="pending", index=True)
    requested_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    promoted_at = Column(DateTime(timezone=True), nullable=True)


class DailyGroupMessageStat(Base):
    """Per-group message count by India-local calendar date."""
    __tablename__ = "daily_group_message_stats"
    __table_args__ = (
        UniqueConstraint("group_id", "day_key", name="uq_daily_group_message_day"),
        Index("ix_daily_group_message_day", "day_key"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, nullable=False, index=True)
    day_key = Column(String(10), nullable=False)
    message_count = Column(Integer, default=0, nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class SpeedTypeEvent(Base):
    """Per-group spoiler-based typing challenge and its reward schedule."""
    __tablename__ = "speed_type_events"
    __table_args__ = (
        Index("ix_speed_type_events_chat_status", "chat_id", "status"),
        Index(
            "uq_speed_type_one_active_event_per_chat",
            "chat_id", unique=True,
            sqlite_where=text("status = 'active'"),
            postgresql_where=text("status = 'active'"),
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    chat_id = Column(BigInteger, nullable=False, index=True)
    chat_title = Column(String(256), nullable=False)
    challenge_text = Column(Text, nullable=False)
    prize_first = Column(Integer, default=500, nullable=False)
    prize_second = Column(Integer, default=250, nullable=False)
    prize_third = Column(Integer, default=100, nullable=False)
    starts_at = Column(DateTime(timezone=True), nullable=False)
    ends_at = Column(DateTime(timezone=True), nullable=False)
    status = Column(String(16), default="active", nullable=False)
    created_by = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class SpeedTypeSubmission(Base):
    """One rewarded, correct typing entry per member and event."""
    __tablename__ = "speed_type_submissions"
    __table_args__ = (
        UniqueConstraint("event_id", "user_id", name="uq_speed_type_event_user"),
        Index("ix_speed_type_submissions_event_place", "event_id", "placement"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_id = Column(Integer, ForeignKey("speed_type_events.id", ondelete="CASCADE"), nullable=False)
    chat_id = Column(BigInteger, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    telegram_id = Column(BigInteger, nullable=False)
    winner_name = Column(String(256), nullable=False)
    elapsed_ms = Column(Integer, nullable=False)
    placement = Column(Integer, nullable=False)
    reward = Column(Integer, nullable=False)
    submitted_at = Column(DateTime(timezone=True), nullable=False)


class SpeedTypeStreak(Base):
    """Consecutive first-place typing-event wins per member and group."""
    __tablename__ = "speed_type_streaks"
    __table_args__ = (
        UniqueConstraint("chat_id", "user_id", name="uq_speed_type_streak_chat_user"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    chat_id = Column(BigInteger, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    streak_count = Column(Integer, default=0, nullable=False)


class GuessNumberEvent(Base):
    """Persistent per-group Guess the Number events and their winners."""
    __tablename__ = "guess_number_events"
    __table_args__ = (
        Index("ix_guess_number_events_chat_status", "chat_id", "status"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    chat_id = Column(BigInteger, nullable=False, index=True)
    chat_title = Column(String(256), nullable=False)
    secret_number = Column(Integer, nullable=False)
    prize = Column(Integer, nullable=False)
    starts_at = Column(DateTime(timezone=True), nullable=False)
    ends_at = Column(DateTime(timezone=True), nullable=False)
    status = Column(String(16), default="active", nullable=False)
    created_by = Column(BigInteger, nullable=True)
    winner_user_id = Column(BigInteger, nullable=True)
    winner_telegram_id = Column(BigInteger, nullable=True)
    winner_name = Column(String(256), nullable=True)
    winning_guess = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class GuessPhraseEvent(Base):
    """Persistent per-group guess-the-rest-of-the-name events."""
    __tablename__ = "guess_phrase_events"
    __table_args__ = (
        Index("ix_guess_phrase_events_chat_status", "chat_id", "status"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    chat_id = Column(BigInteger, nullable=False, index=True)
    chat_title = Column(String(256), nullable=False)
    title = Column(String(256), nullable=False)
    prefix = Column(String(256), nullable=False)
    answer = Column(String(256), nullable=False)
    prize = Column(Integer, nullable=False)
    starts_at = Column(DateTime(timezone=True), nullable=False)
    ends_at = Column(DateTime(timezone=True), nullable=False)
    status = Column(String(16), default="active", nullable=False)
    created_by = Column(BigInteger, nullable=True)
    winner_user_id = Column(BigInteger, nullable=True)
    winner_telegram_id = Column(BigInteger, nullable=True)
    winner_name = Column(String(256), nullable=True)
    winning_answer = Column(String(256), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class IntroProfile(Base):
    """A member's self-managed public introduction card."""
    __tablename__ = "intro_profiles"

    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    nickname = Column(String(128), nullable=False)
    about = Column(Text, nullable=True)
    hobbies = Column(Text, nullable=True)
    interests = Column(Text, nullable=True)
    languages = Column(Text, nullable=True)
    favourite = Column(Text, nullable=True)
    photo_file_id = Column(String(512), nullable=True)
    field_entities = Column(JSON, default=dict, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class ProtectionReminder(Base):
    """Persistent DM reminders for a player's 24-hour coin-game protection."""
    __tablename__ = "protection_reminders"
    __table_args__ = (UniqueConstraint("user_id", "protection_until", "minutes_before", name="uq_protection_reminder_window"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    protection_until = Column(DateTime(timezone=True), nullable=False, index=True)
    minutes_before = Column(Integer, nullable=False)
    remind_at = Column(DateTime(timezone=True), nullable=False, index=True)
    sent_at = Column(DateTime(timezone=True), nullable=True)


class PaidAdSubmission(Base):
    """Pending paid/owner-free sponsor button awaiting owner review."""
    __tablename__ = "paid_ad_submissions"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    title = Column(String(64), nullable=False)
    url = Column(String(512), nullable=False)
    status = Column(String(16), default="pending", nullable=False, index=True)
    payment_charge_id = Column(String(128), nullable=True, unique=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    approved_at = Column(DateTime(timezone=True), nullable=True)
