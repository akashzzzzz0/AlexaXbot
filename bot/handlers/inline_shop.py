"""Categorized, low-overhead Alexa Shop."""
import secrets
from datetime import datetime, timedelta, timezone
from html import escape
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice, Message, PreCheckoutQuery
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from bot.config import settings
from bot.database.models import GameProfile, ShopStarPayment, User
from bot.services.economy_service import deduct_coins
from bot.services.user_service import get_or_create_wallet
from bot.utils.helpers import format_money as _format_money

def format_money(amount: int) -> str:
    """Compact display-only currency formatting; purchase amounts remain integers."""
    value = max(0, int(amount or 0))
    if value < 1_000:
        return f"${value:,}"
    divisor, suffix = (1_000_000_000, "B") if value >= 1_000_000_000 else ((1_000_000, "M") if value >= 1_000_000 else (1_000, "K"))
    whole, remainder = divmod(value, divisor)
    tenths = (remainder * 10) // divisor
    return f"${whole}.{tenths}{suffix}" if tenths else f"${whole}{suffix}"
from bot.services.shop_spending import top_spender_box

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
VIP_TITLES={"vip_gangster":("⚡ Gangster",200000),"vip_mafia_boss":("🔥 Mafia Boss",400000),"vip_royal_emperor":("🔱 Royal Emperor",1000000)}
VIP_BADGES={"vip_star":("🏅 VIP Star",500000),"sultan":("👑 Sultan",700000),"diamond_elite":("💎 Diamond Elite",800000)}
VIP_STARS={"vip_gangster":10,"vip_mafia_boss":15,"vip_star":20,"sultan":25,"diamond_elite":30,"vip_royal_emperor":40}

def stars_for_coins(price:int)->int:
 if price < 400000:return 10
 if price <= 600000:return 20
 if price <= 850000:return 30
 if price <= 1000000:return 40
 return 50

def _all_titles():return {**TITLES,**VIP_TITLES}
def _all_badges():return {**BADGES,**VIP_BADGES}

def _item(kind,key):
 if kind=="emoji" and key in EMOJIS:
  label,eid,fb,coins=EMOJIS[key];return label,coins,stars_for_coins(coins)
 if kind=="title" and key in _all_titles():
  label,coins=_all_titles()[key];return label,coins,VIP_STARS.get(key,stars_for_coins(coins))
 if kind=="badge" and key in _all_badges():
  label,coins=_all_badges()[key];return label,coins,VIP_STARS.get(key,stars_for_coins(coins))
 if kind=="item" and key in ITEMS:
  label,coins,_,_=ITEMS[key];return label,coins,stars_for_coins(coins)
 return None

def _buy_buttons(kind,key,uid,label,coins,stars):
 return [InlineKeyboardButton(text=f"🪙 {format_money(coins)}",callback_data=f"shop_pay:coin:{kind}:{key}:{uid}"),
         InlineKeyboardButton(text=f"⭐ {stars}",callback_data=f"shop_pay:stars:{kind}:{key}:{uid}")]

def _confirmation(name,label):
 return f"🔥 <b>Congratulations, {escape(name or 'User')}!</b>\nYou just unlocked <b>{escape(label)}</b>!\n\n👀 <i>It’s now live on your profile—anyone checking your profile or /bal will see it, including you!</i>\n\n🏆 Check your rank on /topspend!"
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


async def _balance_suggestion(session: AsyncSession, user_id: int, coin_balance: int) -> str:
 profile = await _game_profile(session, user_id)
 owned_keys = set(profile.owned_items or [])
 candidates = []
 for key, (label, emoji_id, fallback, price) in EMOJIS.items():
  if f"emoji:{key}" not in owned_keys and emoji_id not in (profile.owned_emojis or []):
   candidates.append((price, f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji> <b>{escape(label)}</b>'))
 for kind, catalog, owned in (("title", _all_titles(), set(profile.owned_titles or [])), ("badge", _all_badges(), set(profile.owned_badges or []))):
  for key, (label, price) in catalog.items():
   if f"{kind}:{key}" not in owned_keys and label not in owned:
    candidates.append((price, escape(label)))
 for key, (label, price, _qty, _column) in ITEMS.items():
  if f"item:{key}" not in owned_keys:
   candidates.append((price, escape(label)))
 affordable = [item for item in candidates if int(coin_balance or 0) >= item[0]]
 if not affordable:
  return ""
 _price, display = max(affordable, key=lambda item: item[0])
 return f"Now you can buy /shop {display}"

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
   text=f"{label} · {'Equip' if action=='equip' else format_money(price)+' / '+str(stars_for_coins(price))+' ⭐'}"
   rows.append([InlineKeyboardButton(text=text,callback_data=f"shop_{action}:emoji:{key}:{uid}")])
 elif cat=="titles":
  owned=set(profile.owned_titles or [])
  for key,(label,price) in _all_titles().items():
   stars=VIP_STARS.get(key,stars_for_coins(price))
   rows.append([InlineKeyboardButton(text=f"{label} · {'Equip' if label in owned else format_money(price)+' / '+str(stars)+' ⭐'}",callback_data=f"shop_{'equip' if label in owned else 'buy'}:title:{key}:{uid}")])
 elif cat=="badges":
  owned=set(profile.owned_badges or [])
  for key,(label,price) in _all_badges().items():
   stars=VIP_STARS.get(key,stars_for_coins(price))
   rows.append([InlineKeyboardButton(text=f"{label} · {'Equip' if label in owned else format_money(price)+' / '+str(stars)+' ⭐'}",callback_data=f"shop_{'equip' if label in owned else 'buy'}:badge:{key}:{uid}")])
 elif cat=="items":
  for key,(label,price,qty,column) in ITEMS.items():
   rows.append([InlineKeyboardButton(text=f"{label} · {format_money(price)} / {stars_for_coins(price)} ⭐",callback_data=f"shop_buy:item:{key}:{uid}")])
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
  lines += [f"{label} — <b>{format_money(price)} / {VIP_STARS.get(key,stars_for_coins(price))} ⭐</b>" for key,(label,price) in _all_titles().items()]
 elif cat=="badges":
  lines += [f"{label} — <b>{format_money(price)} / {VIP_STARS.get(key,stars_for_coins(price))} ⭐</b>" for key,(label,price) in _all_badges().items()]
 else:
  lines += [f"{label} — <b>{format_money(price)} / {stars_for_coins(price)} ⭐</b> · {qty} charge(s)" for label,price,qty,col in ITEMS.values()]
 return "\n".join(lines)

async def _show_shop(message:Message,session:AsyncSession,user_id:int):
 wallet=await get_or_create_wallet(session,user_id)
 profile=await _game_profile(session,user_id)
 box = await top_spender_box(session)
 await message.reply("🛍️ <b>ALEXA SHOP</b>\n\n"+f"💰 Wallet: <b>{format_money(wallet.balance or 0)}</b>\n\nChoose a category:"+box,parse_mode="HTML",reply_markup=_main_keyboard(user_id))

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
  box = await top_spender_box(db_session)
  await callback.message.edit_text(f"🛍️ <b>ALEXA SHOP</b>\n\n💰 Wallet: <b>{format_money(wallet.balance or 0)}</b>\n\nChoose a category:"+box,parse_mode="HTML",reply_markup=_main_keyboard(uid));await callback.answer();return
 if action=="cat" and len(p)==3:
  cat=p[1]
  if cat not in {"emojis","titles","badges","items"}:await callback.answer("Unknown category.",show_alert=True);return
  wallet=await get_or_create_wallet(db_session,uid); profile=await _game_profile(db_session,uid)
  await callback.message.edit_text(_category_text(cat,wallet,profile),parse_mode="HTML",reply_markup=_category_keyboard(cat,uid,profile));await callback.answer();return
 if action=="buy" and len(p)==4:
  kind,key=p[1],p[2];item=_item(kind,key)
  if not item:await callback.answer("This item is unavailable.",show_alert=True);return
  label,coins,stars=item
  markup=InlineKeyboardMarkup(inline_keyboard=[_buy_buttons(kind,key,uid,label,coins,stars)])
  await callback.message.answer(f"Choose payment for <b>{escape(label)}</b>:",parse_mode="HTML",reply_markup=markup)
  await callback.answer();return
 if action=="equip" and len(p)==4:
  kind,key=p[1],p[2];profile=await _game_profile(db_session,uid)
  if kind=="emoji" and key in EMOJIS and EMOJIS[key][1] in (profile.owned_emojis or []):profile.equipped_emoji_id=EMOJIS[key][1]
  elif kind=="title" and key in _all_titles() and _all_titles()[key][0] in (profile.owned_titles or []):profile.equipped_title=_all_titles()[key][0]
  elif kind=="badge" and key in _all_badges() and _all_badges()[key][0] in (profile.owned_badges or []):profile.equipped_badge=_all_badges()[key][0]
  else:await callback.answer("You do not own this item yet.",show_alert=True);return
  await db_session.flush();await callback.answer("Equipped!");return
 if action=="pay" and len(p)==5:
  method,kind,key=p[1],p[2],p[3];item=_item(kind,key)
  if not item:await callback.answer("This item is unavailable.",show_alert=True);return
  label,coins,stars=item;owner=uid==settings.effective_owner_id
  if method=="coin":
   if not owner:
    ok,balance=await deduct_coins(db_session,uid,coins,"shop_purchase",f"Purchased {label}")
    if not ok:await callback.answer(f"Not enough Coins. Wallet: {format_money(balance)}",show_alert=True);return
   await _unlock(db_session,uid,kind,key,coin_spend=coins)
   if kind=="item" and key=="aegis":
    try:await callback.bot.send_message(uid,"🛡️ Your Aegis Mega-Shield is active for 24 hours.")
    except Exception:pass
   await callback.message.answer(_confirmation(callback.from_user.first_name,label),parse_mode="HTML")
   await callback.answer("Unlocked!");return
  if method=="stars":
   if owner:
    await _unlock(db_session,uid,kind,key,star_spend=stars)
    if kind=="item" and key=="aegis":
     try:await callback.bot.send_message(uid,"🛡️ Your Aegis Mega-Shield is active for 24 hours.")
     except Exception:pass
    await callback.message.answer(_confirmation(callback.from_user.first_name,label),parse_mode="HTML")
    await callback.answer("Owner unlock complete.");return
   payload=f"shop:{kind}:{key}:{uid}"
   try:
    await callback.bot.send_invoice(chat_id=uid,title=label[:32],description=f"Unlock {label} in Alexa Shop",payload=payload,provider_token="",currency="XTR",prices=[LabeledPrice(label=label[:32],amount=stars)])
    await callback.answer("Stars invoice sent in your private chat.")
   except Exception:
    await callback.answer("Could not send the Stars invoice. Open Alexa in private and try again.",show_alert=True)
   return
 await callback.answer("This shop action is unavailable.",show_alert=True)

async def _unlock(session,uid,kind,key,coin_spend=0,star_spend=0):
 profile=await _game_profile(session,uid)
 label,coins,stars=_item(kind,key)
 if kind=="emoji":
  eid=EMOJIS[key][1];owned=list(profile.owned_emojis or [])
  if eid not in owned:owned.append(eid)
  profile.owned_emojis=owned;profile.equipped_emoji_id=eid
 elif kind=="title":
  owned=list(profile.owned_titles or [])
  if label not in owned:owned.append(label)
  profile.owned_titles=owned;profile.equipped_title=label
 elif kind=="badge":
  owned=list(profile.owned_badges or [])
  if label not in owned:owned.append(label)
  profile.owned_badges=owned;profile.equipped_badge=label
 elif kind=="item":
  name,price,qty,column=ITEMS[key]
  if key=="aegis":
   now=datetime.now(timezone.utc);current=profile.protection_until
   if current and current.tzinfo is None:current=current.replace(tzinfo=timezone.utc)
   profile.protection_until=max(current,now)+timedelta(hours=24) if current and current>now else now+timedelta(hours=24)
  else:setattr(profile,column,int(getattr(profile,column,0) or 0)+qty)
 item_key=f"{kind}:{key}";owned_items=list(profile.owned_items or [])
 if item_key not in owned_items:owned_items.append(item_key)
 profile.owned_items=owned_items
 user=await session.get(User,uid)
 if user:
  user.total_coins_spent=int(user.total_coins_spent or 0)+coin_spend
  user.total_stars_spent=int(user.total_stars_spent or 0)+star_spend
 await session.flush()
 return label

def _parse_payload(payload):
 try:
  prefix,kind,key,uid=payload.split(":")
  return (kind,key,int(uid)) if prefix=="shop" else None
 except (ValueError,AttributeError):return None

@router.pre_checkout_query(F.invoice_payload.startswith("shop:"))
async def shop_pre_checkout(query:PreCheckoutQuery,**kwargs):
 parsed=_parse_payload(query.invoice_payload)
 if not parsed:
  await query.answer(ok=False,error_message="Invalid shop invoice.");return
 kind,key,uid=parsed;item=_item(kind,key)
 if uid!=query.from_user.id or not item or query.currency!="XTR" or query.total_amount!=item[2]:
  await query.answer(ok=False,error_message="This shop invoice is invalid or expired.");return
 await query.answer(ok=True)

@router.message(F.successful_payment)
async def shop_successful_payment(message:Message,db_session:AsyncSession,**kwargs):
 payment=message.successful_payment;parsed=_parse_payload(payment.invoice_payload)
 if not parsed:return
 kind,key,uid=parsed;item=_item(kind,key)
 if not item or uid!=message.from_user.id or payment.currency!="XTR" or payment.total_amount!=item[2]:return
 charge=payment.telegram_payment_charge_id
 if await db_session.scalar(select(ShopStarPayment.id).where(ShopStarPayment.telegram_payment_charge_id==charge)):return
 try:
  async with db_session.begin_nested():
   db_session.add(ShopStarPayment(user_id=uid,item_key=f"{kind}:{key}",stars=payment.total_amount,telegram_payment_charge_id=charge))
   await db_session.flush()
 except IntegrityError:return
 label=await _unlock(db_session,uid,kind,key,star_spend=payment.total_amount)
 if kind=="item" and key=="aegis":
  await message.answer("🛡️ Your Aegis Mega-Shield is active for 24 hours.")
 await message.answer(_confirmation(message.from_user.first_name,label),parse_mode="HTML")
