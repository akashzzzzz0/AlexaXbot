from aiogram.utils.keyboard import InlineKeyboardBuilder

def moderation_menu_kb(_, is_group=False, bio_link_enabled=False):
    b=InlineKeyboardBuilder()
    items=[("🚫 Ban","mod:ban"),("🔓 Unban","mod:unban"),("🔇 Mute","mod:mute"),("🔊 Unmute","mod:unmute"),("👢 Kick","mod:kick"),("⚠️ Warn","mod:warn"),("↩️ Remove warn","mod:unwarn"),("⏱️ Temp ban","mod:tban"),("⏱️ Temp mute","mod:tmute"),("📝 Notes","mod:notes"),("📋 History","mod:history"),("🎭 Roles","mod:roles"),("🚦 Strikes","mod:strike"),("◀️ Home","menu:main")]
    for text,cb in items:
        b.button(text=text,callback_data=cb)
    status = "🟢" if bio_link_enabled else "🔴"
    b.button(text="🔎 Bio+Channel Analyser", callback_data="mod:bio_link_protection")
    b.adjust(2,2,2,2,2,2,2,1); return b.as_markup()
def bio_link_protection_kb(enabled=False, action="warn_mute", mute_duration=86400):
    b = InlineKeyboardBuilder()
    status = "ON" if enabled else "OFF"
    action_label = "Ban" if action in {"warn_ban", "ban"} else "Permanent Mute"
    if mute_duration == -1:
        duration_label = "Permanent Mute"
    elif mute_duration == 3600:
        duration_label = "1 Hour"
    else:
        duration_label = "1 Day"
    b.button(text=f"🔄 Analyser: {status}", callback_data="mod:bio_toggle")
    b.button(text=f"⚡ After 3 Warnings: {action_label}", callback_data="mod:bio_action_toggle")
    b.button(text=f"⏱️ Warning Mute: {duration_label}", callback_data="mod:bio_mute_duration")
    b.button(text="🔙 Back", callback_data="mod:menu")
    b.adjust(1)
    return b.as_markup()


def bio_link_mute_duration_kb(mute_duration=86400):
    b = InlineKeyboardBuilder()
    for value, label in (
        (3600, "1 Hour"),
        (86400, "1 Day"),
        (-1, "Permanent Mute"),
    ):
        prefix = "✅ " if mute_duration == value else ""
        b.button(text=prefix + label, callback_data=f"mod:bio_mute_duration_set:{value}")
    b.button(text="◀️ Back", callback_data="mod:bio_link_protection")
    b.adjust(1)
    return b.as_markup()

def bio_link_action_kb(action="warn_mute", mute_duration=3600):
    b = InlineKeyboardBuilder()
    b.button(
        text=("✅ " if action == "warn_mute" else "") + "3 warnings → 1 hour mute",
        callback_data="mod:bio_action:warn_mute",
    )
    b.button(
        text=("✅ " if action == "warn_ban" else "") + "3 warnings → permanent ban",
        callback_data="mod:bio_action:warn_ban",
    )
    b.button(text="💾 Save Settings", callback_data="mod:bio_settings_save")
    b.button(text="◀️ Back", callback_data="mod:bio_link_protection")
    b.adjust(1)
    return b.as_markup()

def mute_duration_kb(_, user_id=0):
    b=InlineKeyboardBuilder()
    for label,d in [("15m","15m"),("1h","1h"),("6h","6h"),("1d","1d"),("7d","7d"),("Forever","forever")]: b.button(text=label,callback_data=f"mute_duration:{user_id}:{d}")
    b.button(text="Cancel",callback_data="mod:menu"); b.adjust(3,3,1); return b.as_markup()
def ban_duration_kb(_, user_id=0):
    b=InlineKeyboardBuilder()
    for label,d in [("1h","1h"),("1d","1d"),("7d","7d"),("30d","30d"),("Forever","forever")]: b.button(text=label,callback_data=f"ban_duration:{user_id}:{d}")
    b.button(text="Cancel",callback_data="mod:menu"); b.adjust(3,3); return b.as_markup()
def warn_actions_kb(_, user_id=0):
    b=InlineKeyboardBuilder(); b.button(text="🔇 Mute",callback_data=f"warn_action:mute:{user_id}"); b.button(text="👢 Kick",callback_data=f"warn_action:kick:{user_id}"); b.button(text="🚫 Ban",callback_data=f"warn_action:ban:{user_id}"); b.button(text="Cancel",callback_data="mod:menu"); b.adjust(2,2); return b.as_markup()
def notes_kb(_, **kw):
    b=InlineKeyboardBuilder(); b.button(text="📋 View history",callback_data="mod:history"); b.button(text="◀️ Back",callback_data="mod:menu"); b.adjust(2); return b.as_markup()
def warn_kb(_, user_id=0): return warn_actions_kb(_, user_id)
def ban_confirm_kb(_, user_id=0):
    b=InlineKeyboardBuilder(); b.button(text="✅ Confirm ban",callback_data=f"ban_confirm:{user_id}"); b.button(text="❌ Cancel",callback_data="mod:menu"); b.adjust(2); return b.as_markup()
