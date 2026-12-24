"""Categorized, low-overhead Alexa Shop."""
import secrets
from datetime import datetime, timedelta, timezone
from html import escape
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice, Message
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from bot.database.models import GameProfile
from bot.services.economy_service import deduct_coins
from bot.services.user_service import get_or_create_wallet
from bot.utils.helpers import format_money

router = Router()
EMOJIS = {
 "royal_crown":("Royal Crown","6215389350344005342","👑",250000),
 "mystery_gift":("Mystery Gift","6229015181335204499","🎁",350000),
 "golden_box":("Golden Box","6226691857431139282","🎁",500000),
 "vip_letters":("VIP Letters","6221996616363022467","🔠",750000),
 "shadow_fox":("Shadow Fox","6238033375706224561","🦊",1000000),
 "sweet_lollipop":("Sweet Lollipop","6237870772539364990","🍭",1500000),
 "seductive_lips":("Seductive Lips","5348397171685227530","🫦",2000000),
 "target_pin":("Target Pin","5348238494118477015","📍",2500000),
 "pink_plushie":("Pink Plushie","5348493271578475946","📍",3000000),
 "red_demon_bear":("Red Demon Bear","5348312719743286240","🧸",4000000),
 "pink_racing_helmet":("Pink Racing Helmet","5348191743399458572","🎁",5500000),
 "golden_crescent_chain":("Golden Crescent Chain","5348581576106079365","🎁",7500000),
 "white_royal_cat":("White Royal Cat","5348526544690115921","🐈‍⬛",10000000),
 "pink_royal_cobra":("Pink Royal Cobra","5348464349268702259","🐍",13500000),
 "golden_royal_crest":("Golden Royal Crest","5348378097735467106","💐",18000000),
 "mystic_green_eye":("Mystic Green Eye","6264961759795221684","👁",25000000),
}
TITLES={"gangster":("Gangster",2000),"mafia":("Mafia Boss",5000),"king":("King",15000),"queen":("Queen",15000),"don":("Don/Billionaire 💎",50000),
 "warlord":("Warlord",100000),"dragon_lord":("Dragon Lord",250000),"god_of_war":("God of War",500000),"immortal_emperor":("Immortal Emperor",1000000)}
BADGES={"fighter":("Fighter Badge ⚔️",3000),"rich":("Rich Badge 💰",10000),"legend":("Legend Badge 🔥",25000),"serial_killer":("Serial Killer 🩸",75000),"phantom_thief":("Phantom Thief 🦹",75000),"billionaire":("Billionaire 💎",500000)}
ITEMS={"phoenix":("Phoenix Feather",35000,1,"phoenix_feathers"),"shadow_blade":("Shadow Blade",40000,5,"shadow_blade_charges"),
 "ghost_cloak":("Ghost Cloak",30000,3,"ghost_cloak_charges"),"aegis":("Aegis Mega-Shield",50000,1,"shield")}
STAR_SHIELDS={7:50,30:150}

async def _game_profile(session:AsyncSession,user_id:int)->GameProfile:
 row=await session.get(GameProfile,user_id)
 if row is None:
  candidate=GameProfile(user_id=user_id)
  try:
   async with session.begin_nested():
    session.add(candidate); await session.flush()
   row=candidate
  except IntegrityError:
   row=await session.get(GameProfile,user_id)
 from bot.handlers.alexa_games import _refresh_life
 was_dead = (row.deaths or 0) > 0
 is_dead = await _refresh_life(row)
 if was_dead and not is_dead:
  await session.flush()
 return row

def _main_keyboard(uid):
 return InlineKeyboardMarkup(inline_keyboard=[
  [InlineKeyboardButton(text="✨ Animated Emojis",callback_data=f"shop_cat:emojis:{uid}")],
  [InlineKeyboardButton(text="👑 Titles",callback_data=f"shop_cat:titles:{uid}")],
  [InlineKeyboardButton(text="🏅 Badges",callback_data=f"shop_cat:badges:{uid}")],
  [InlineKeyboardButton(text="⚡ Legendary Items",callback_data=f"shop_cat:items:{uid}")],
 ])
def _back(uid):
 return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Back to Shop",callback_data=f"shop_home:{uid}")]])
def _category_keyboard(cat,uid,profile):
 rows=[]
 if cat=="emojis":
  owned=set(profile.owned_emojis or [])
  for key,(label,eid,fb,price) in EMOJIS.items():
   action="equip" if eid in owned else "buy"
   text=f"{label} · {'Equip' if action=='equip' else format_money(price)+' Coins'}"
   rows.append([InlineKeyboardButton(text=text,callback_data=f"shop_{action}:emoji:{key}:{uid}")])
 elif cat=="titles":
  owned=set(profile.owned_titles or [])
  for key,(label,price) in TITLES.items():
   rows.append([InlineKeyboardButton(text=f"{label} · {'Equip' if label in owned else format_money(price)+' Coins'}",callback_data=f"shop_{'equip' if label in owned else 'buy'}:title:{key}:{uid}")])
 elif cat=="badges":
  owned=set(profile.owned_badges or [])
  for key,(label,price) in BADGES.items():
   rows.append([InlineKeyboardButton(text=f"{label} · {'Equip' if label in owned else format_money(price)+' Coins'}",callback_data=f"shop_{'equip' if label in owned else 'buy'}:badge:{key}:{uid}")])
 elif cat=="items":
  for key,(label,price,qty,column) in ITEMS.items():
   rows.append([InlineKeyboardButton(text=f"{label} · {format_money(price)} Coins",callback_data=f"shop_buy:item:{key}:{uid}")])
 rows.append([InlineKeyboardButton(text="🔙 Back to Shop",callback_data=f"shop_home:{uid}")])
 return InlineKeyboardMarkup(inline_keyboard=rows)

def _category_text(cat,wallet,profile):
 head={"emojis":"✨ ANIMATED PROFILE EMOJIS","titles":"👑 TITLES","badges":"🏅 BADGES","items":"⚡ LEGENDARY ITEMS"}[cat]
 lines=[f"<b>{head}</b>",f"💰 Wallet: <b>{format_money(wallet.balance or 0)}</b>",""]
 if cat=="emojis":
  for label,eid,fb,price in EMOJIS.values():
   lines.append(f"{label}: <tg-emoji emoji-id=\"{eid}\">{fb}</tg-emoji> — <b>{format_money(price)} Coins</b>")
  lines += ["","Choose an emoji below to purchase or equip it. Owned emojis can be equipped for free."]
 elif cat=="titles":
  lines += [f"{label} — <b>{format_money(price)} Coins</b>" for label,price in TITLES.values()]
 elif cat=="badges":
  lines += [f"{label} — <b>{format_money(price)} Coins</b>" for label,price in BADGES.values()]
 else:
  lines += [f"{label} — <b>{format_money(price)} Coins</b> · {qty} charge(s)" for label,price,qty,col in ITEMS.values()]
 return "\n".join(lines)

async def _show_shop(message:Message,session:AsyncSession,user_id:int):
 wallet=await get_or_create_wallet(session,user_id)
 profile=await _game_profile(session,user_id)
 await message.reply("🛍️ <b>ALEXA SHOP</b>\n\n"+f"💰 Wallet: <b>{format_money(wallet.balance or 0)}</b>\n\nChoose a category:",parse_mode="HTML",reply_markup=_main_keyboard(user_id))

@router.message(Command("shop","items"))
async def open_inline_shop(message:Message,db_session:AsyncSession,db_user=None,**kwargs):
 if db_user is None:await message.reply("Open Alexa with /start before using the shop.");return
 await _show_shop(message,db_session,db_user.id)

def _owner(callback,uid):return bool(callback.from_user and callback.from_user.id==uid)

@router.callback_query(F.data.startswith("shop_"))
async def shop_callback(callback:CallbackQuery,db_session:AsyncSession,db_user=None,**kwargs):
 p=(callback.data or "").split(":")
 try: uid=int(p[-1])
 except (ValueError,IndexError):await callback.answer("Invalid shop button.",show_alert=True);return
 if not _owner(callback,uid):await callback.answer("This shop belongs to another player.",show_alert=True);return
 if db_user is None or db_user.id!=uid:await callback.answer("Send /start to initialize your account.",show_alert=True);return
 action=p[0][5:]
 if action=="home":
  wallet=await get_or_create_wallet(db_session,uid)
  await callback.message.edit_text(f"🛍️ <b>ALEXA SHOP</b>\n\n💰 Wallet: <b>{format_money(wallet.balance or 0)}</b>\n\nChoose a category:",parse_mode="HTML",reply_markup=_main_keyboard(uid));await callback.answer();return
 if action=="cat" and len(p)==3:
  cat=p[1]
  if cat not in {"emojis","titles","badges","items"}:await callback.answer("Unknown category.",show_alert=True);return
  wallet=await get_or_create_wallet(db_session,uid); profile=await _game_profile(db_session,uid)
  await callback.message.edit_text(_category_text(cat,wallet,profile),parse_mode="HTML",reply_markup=_category_keyboard(cat,uid,profile));await callback.answer();return
 if action in {"buy","equip"} and len(p)==4:
  kind,key=p[1],p[2]; profile=await _game_profile(db_session,uid)
  purchase_confirmation = None
  if kind=="emoji" and key in EMOJIS:
   label,eid,fb,price=EMOJIS[key]; owned=list(profile.owned_emojis or [])
   if action=="equip":
    if eid not in owned:await callback.answer("You do not own this emoji yet.",show_alert=True);return
    profile.equipped_emoji_id=eid; await callback.answer(f"{label} equipped!")
   else:
    if eid in owned:profile.equipped_emoji_id=eid;await callback.answer(f"{label} equipped for free!")
    else:
     ok,balance=await deduct_coins(db_session,uid,price,"shop_emoji",f"Purchased {label}")
     if not ok:await callback.answer(f"Not enough Coins. Wallet: {format_money(balance)}",show_alert=True);return
     profile.owned_emojis=owned+[eid];profile.equipped_emoji_id=eid;await callback.answer(f"{label} purchased and equipped!")
   purchase_confirmation = '<b>' + label + '</b>: <tg-emoji emoji-id="' + eid + '">' + fb + '</tg-emoji> — equipped successfully.'
  elif kind=="title" and key in TITLES:
   label,price=TITLES[key];owned=list(profile.owned_titles or [])
   if action=="buy" and label not in owned:
    ok,balance=await deduct_coins(db_session,uid,price,"shop_title",f"Purchased {label}")
    if not ok:await callback.answer(f"Not enough Coins. Wallet: {format_money(balance)}",show_alert=True);return
    owned.append(label);profile.owned_titles=owned
   elif label not in owned:await callback.answer("You do not own this title.",show_alert=True);return
   profile.equipped_title=label;await callback.answer(f"{label} equipped!")
  elif kind=="badge" and key in BADGES:
   label,price=BADGES[key];owned=list(profile.owned_badges or [])
   if action=="buy" and label not in owned:
    ok,balance=await deduct_coins(db_session,uid,price,"shop_badge",f"Purchased {label}")
    if not ok:await callback.answer(f"Not enough Coins. Wallet: {format_money(balance)}",show_alert=True);return
    owned.append(label);profile.owned_badges=owned
   elif label not in owned:await callback.answer("You do not own this badge.",show_alert=True);return
   profile.equipped_badge=label;await callback.answer(f"{label} equipped!")
  elif kind=="item" and key in ITEMS and action=="buy":
   label,price,qty,column=ITEMS[key]
   ok,balance=await deduct_coins(db_session,uid,price,"shop_power_item",f"Purchased {label}")
   if not ok:await callback.answer(f"Not enough Coins. Wallet: {format_money(balance)}",show_alert=True);return
   if key=="aegis":
    now=datetime.now(timezone.utc);current=profile.protection_until
    if current and current.tzinfo is None:current=current.replace(tzinfo=timezone.utc)
    profile.protection_until=max(current,now)+timedelta(hours=24) if current and current>now else now+timedelta(hours=24)
    try:
     await callback.bot.send_message(uid,"🛡️ Your Aegis Mega-Shield is active for 24 hours.")
    except Exception:
     pass
   else:setattr(profile,column,int(getattr(profile,column,0) or 0)+qty)
   await callback.answer(f"{label} purchased successfully!")
  else:await callback.answer("This item is unavailable.",show_alert=True);return
  await db_session.flush()
  wallet=await get_or_create_wallet(db_session,uid)
  confirmation = purchase_confirmation or "✅ <b>Shop updated!</b>"
  await callback.message.edit_text(f"{confirmation}\n💰 Remaining wallet: <b>{format_money(wallet.balance or 0)}</b>",parse_mode="HTML",reply_markup=_main_keyboard(uid))
  return
 await callback.answer("This shop action is unavailable.",show_alert=True)
