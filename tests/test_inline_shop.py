from pathlib import Path

from bot.database.models import GameProfile
from bot.handlers.inline_shop import BADGES, STAR_SHIELDS, TITLES, _category_keyboard


def test_inline_shop_catalog_prices_and_equipped_columns():
    assert TITLES == {
        "gangster": ("Gangster", 2000),
        "mafia": ("Mafia Boss", 5000),
        "king": ("King/Queen 👑", 15000),
        "don": ("Don/Billionaire 💎", 50000),
    }
    assert BADGES == {
        "fighter": ("Fighter Badge ⚔️", 3000),
        "rich": ("Rich Badge 💰", 10000),
        "legend": ("Legend Badge 🔥", 25000),
    }
    assert STAR_SHIELDS == {7: 50, 30: 150}
    assert {"equipped_title", "equipped_badge"} <= set(GameProfile.__table__.c.keys())


def test_shop_shield_keyboard_preserves_coin_and_stars_options():
    keyboard = _category_keyboard("shield", 123)
    callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert "is:buy:shield24:24h:123" in callbacks
    assert "is:stars:7:123" in callbacks
    assert "is:stars:30:123" in callbacks


def test_shop_commands_use_chat_keyboard_and_no_webapp_launcher():
    economy = Path("bot/handlers/economy.py").read_text(encoding="utf-8")
    inline_shop = Path("bot/handlers/inline_shop.py").read_text(encoding="utf-8")
    router_init = Path("bot/handlers/__init__.py").read_text(encoding="utf-8")
    admin_api = Path("bot/admin_api.py").read_text(encoding="utf-8")
    assert "WebAppInfo" not in economy
    assert "_visual_shop_markup" not in economy
    assert 'Command("items")' in inline_shop
    assert "router.include_router(inline_shop.router)" in router_init
    assert 'app.router.add_get("/shop", shop_app_handler)' not in admin_api
    assert router_init.index("router.include_router(inline_shop.router)") < router_init.index("router.include_router(alexa_games.router)")



def test_shop_is_rebranded_to_alexa():
    source = Path("bot/handlers/inline_shop.py").read_text(encoding="utf-8")
    assert "ALEXA SHOP" in source
    assert "BAKA COIN SHOP" not in source
