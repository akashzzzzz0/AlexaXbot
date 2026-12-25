from pathlib import Path
from types import SimpleNamespace

from bot.database.models import GameProfile
from bot.handlers.inline_shop import BADGES, EMOJIS, ITEMS, TITLES, _category_keyboard, _category_text, _main_keyboard


def test_inline_shop_catalog_prices_and_equipped_columns():
    assert TITLES == {
        "gangster": ("Gangster", 2000),
        "mafia": ("Mafia Boss", 5000),
        "king": ("King", 15000),
        "queen": ("Queen", 15000),
        "don": ("Don/Billionaire 💎", 50000),
        "warlord": ("Warlord", 100000),
        "dragon_lord": ("Dragon Lord", 250000),
        "god_of_war": ("God of War", 500000),
        "immortal_emperor": ("Immortal Emperor", 1000000),
    }
    assert BADGES == {
        "fighter": ("Fighter Badge ⚔️", 3000),
        "rich": ("Rich Badge 💰", 10000),
        "legend": ("Legend Badge 🔥", 25000),
        "serial_killer": ("Serial Killer 🩸", 75000),
        "phantom_thief": ("Phantom Thief 🦹", 75000),
        "billionaire": ("Billionaire 💎", 500000),
    }
    expected_emojis = {
        "royal_crown": ("6215389350344005342", 250000),
        "mystery_gift": ("6229015181335204499", 350000),
        "golden_box": ("6226691857431139282", 500000),
        "vip_letters": ("6221996616363022467", 750000),
        "shadow_fox": ("6238033375706224561", 1000000),
        "sweet_lollipop": ("6237870772539364990", 1500000),
        "seductive_lips": ("5348397171685227530", 2000000),
        "target_pin": ("5348238494118477015", 2500000),
        "pink_plushie": ("5348493271578475946", 3000000),
        "red_demon_bear": ("5348312719743286240", 4000000),
        "pink_racing_helmet": ("5348191743399458572", 5500000),
        "golden_crescent_chain": ("5348581576106079365", 7500000),
        "white_royal_cat": ("5348526544690115921", 10000000),
        "pink_royal_cobra": ("5348464349268702259", 13500000),
        "golden_royal_crest": ("5348378097735467106", 18000000),
        "mystic_green_eye": ("6264961759795221684", 25000000),
    }
    assert {key: (value[1], value[3]) for key, value in EMOJIS.items()} == expected_emojis
    assert {key: value[1] for key, value in ITEMS.items()} == {
        "phoenix": 35000,
        "shadow_blade": 40000,
        "ghost_cloak": 30000,
        "aegis": 50000,
    }
    columns = set(GameProfile.__table__.c.keys())
    assert {
        "equipped_title", "equipped_badge", "equipped_emoji_id",
        "owned_emojis", "owned_titles", "owned_badges",
        "phoenix_feathers", "shadow_blade_charges", "ghost_cloak_charges",
    } <= columns

def test_new_premium_items_are_above_existing_max_and_strictly_ordered():
    premium = [
        EMOJIS[key][3]
        for key in (
            "pink_plushie", "red_demon_bear", "pink_racing_helmet",
            "golden_crescent_chain", "white_royal_cat", "pink_royal_cobra",
            "golden_royal_crest", "mystic_green_eye",
        )
    ]
    assert min(premium) > 2_500_000
    assert premium == sorted(premium)
    assert len(set(premium)) == 8

    wallet = SimpleNamespace(balance=30_000_000)
    profile = SimpleNamespace(owned_emojis=[], owned_titles=[], owned_badges=[])
    rendered = _category_text("emojis", wallet, profile)
    for emoji_id in (
        "5348493271578475946", "5348312719743286240",
        "5348191743399458572", "5348581576106079365",
        "5348526544690115921", "5348464349268702259",
        "5348378097735467106", "6264961759795221684",
    ):
        assert f'<tg-emoji emoji-id="{emoji_id}">' in rendered

def test_shop_main_and_category_keyboards_match_categorized_shop():
    main = _main_keyboard(123)
    main_callbacks = [button.callback_data for row in main.inline_keyboard for button in row]
    assert main_callbacks == [
        "shop_cat:emojis:123",
        "shop_cat:titles:123",
        "shop_cat:badges:123",
        "shop_cat:items:123",
    ]

    profile = SimpleNamespace(owned_emojis=[], owned_titles=[], owned_badges=[])
    keyboard = _category_keyboard("items", 123, profile)
    callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert callbacks == [
        "shop_buy:item:phoenix:123",
        "shop_buy:item:shadow_blade:123",
        "shop_buy:item:ghost_cloak:123",
        "shop_buy:item:aegis:123",
        "shop_home:123",
    ]


def test_emoji_category_renders_all_sixteen_telegram_custom_emojis():
    profile = SimpleNamespace(owned_emojis=[], owned_titles=[], owned_badges=[])
    wallet = SimpleNamespace(balance=987654)
    text = _category_text("emojis", wallet, profile)
    assert text.count("<tg-emoji emoji-id=") == 16
    assert "Wallet: <b>$987.6K</b>" in text
    assert " Coins</b>" not in text
    assert "Owned emojis can be equipped for free." in text


def test_shop_commands_use_chat_keyboard_and_no_webapp_launcher():
    economy = Path("bot/handlers/economy.py").read_text(encoding="utf-8")
    inline_shop = Path("bot/handlers/inline_shop.py").read_text(encoding="utf-8")
    router_init = Path("bot/handlers/__init__.py").read_text(encoding="utf-8")
    admin_api = Path("bot/admin_api.py").read_text(encoding="utf-8")
    assert "WebAppInfo" not in economy
    assert "_visual_shop_markup" not in economy
    assert 'Command("shop","items")' in inline_shop
    assert "router.include_router(inline_shop.router)" in router_init
    assert 'app.router.add_get("/shop", shop_app_handler)' not in admin_api
    assert router_init.index("router.include_router(inline_shop.router)") < router_init.index("router.include_router(alexa_games.router)")


def test_shop_is_rebranded_to_alexa():
    source = Path("bot/handlers/inline_shop.py").read_text(encoding="utf-8")
    assert "ALEXA SHOP" in source
    assert "BAKA COIN SHOP" not in source


def test_balance_suggestion_requires_coin_affordability():
    import asyncio
    from bot.handlers.inline_shop import _balance_suggestion

    class Session:
        async def get(self, model, user_id):
            return SimpleNamespace(
                deaths=0,
                dead_until=None,
                owned_items=[],
                owned_emojis=[],
                owned_titles=[],
                owned_badges=[],
            )

    session = Session()
    assert asyncio.run(_balance_suggestion(session, 123, 100)) == ""
    assert "Fighter Badge" in asyncio.run(_balance_suggestion(session, 123, 3_000))
    assert "Mystic Green Eye" in asyncio.run(_balance_suggestion(session, 123, 25_000_000))
