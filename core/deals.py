import secrets
from datetime import datetime, timedelta, timezone

from data import Data as data, SYSTEM_DATA


KEEP = timedelta(days=30)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_date(value) -> datetime | None:
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    except ValueError:
        return None
    if not isinstance(date, datetime) or date.utcoffset() is None:
        return None
    return date


def _account(deals: dict, seller: str) -> dict:
    # файл могут поправить руками — чиним структуру, а не падаем
    account = deals.get(seller)
    if not isinstance(account, dict):
        account = deals[seller] = {}
    for key in ("plugins", "deals"):
        if not isinstance(account.get(key), dict):
            account[key] = {}
    return account


def _saved(seller: str) -> dict:
    deals = data.get("deals", SYSTEM_DATA)
    account = deals.get(seller) if isinstance(deals, dict) else None
    saved = account.get("deals") if isinstance(account, dict) else None
    return saved if isinstance(saved, dict) else {}


def boundary(seller: str, plugin: str) -> str:
    # с этой даты плагин сам видит новые сделки, а что создано раньше и ему неизвестно — решает продавец
    with data.edit("deals", SYSTEM_DATA) as deals:
        return _account(deals, seller)["plugins"].setdefault(plugin, now())


def keep_plugins(seller: str, names):
    # граница выключенного плагина сбрасывается — после включения отсчёт начнётся заново
    with data.edit("deals", SYSTEM_DATA) as deals:
        plugins = _account(deals, seller)["plugins"]
        for name in [name for name in plugins if name not in names]:
            del plugins[name]


def get(seller: str, deal_id: str) -> dict | None:
    deal = _saved(seller).get(deal_id)
    return deal if isinstance(deal, dict) else None


def find(seller: str, token: str) -> tuple[str | None, dict | None]:
    for deal_id, deal in _saved(seller).items():
        if isinstance(deal, dict) and deal.get("token") == token:
            return deal_id, deal
    return None, None


def pending(seller: str) -> list[str]:
    return [
        deal_id for deal_id, deal in _saved(seller).items()
        if isinstance(deal, dict) and (
            deal.get("state") in ("lookup", "waiting", "approved")
            or deal.get("state") in ("review", "conflict") and not deal.get("notified")
        )
    ]


def add(seller: str, deal_id: str, **fields) -> dict:
    with data.edit("deals", SYSTEM_DATA) as deals:
        saved = _account(deals, seller)["deals"]
        if not isinstance(saved.get(deal_id), dict):
            tokens = {deal.get("token") for deal in saved.values() if isinstance(deal, dict)}
            token = secrets.token_hex(4)
            while token in tokens:
                token = secrets.token_hex(4)
            saved[deal_id] = {"plugin": "", "item": "", "chat": "", "state": "lookup",
                              "token": token, "notified": False, "date": now()} | fields
        return dict(saved[deal_id])


def change(seller: str, deal_id: str, before: str, after: str, **fields) -> bool:
    # меняем, только если состояние то же, что мы видели: решение продавца и обход не перетрут друг друга
    with data.edit("deals", SYSTEM_DATA) as deals:
        deal = _account(deals, seller)["deals"].get(deal_id)
        if not isinstance(deal, dict) or deal.get("state") != before:
            return False
        deal.update(fields, state=after, notified=False)
        return True


def mark_notified(seller: str, deal_id: str):
    with data.edit("deals", SYSTEM_DATA) as deals:
        deal = _account(deals, seller)["deals"].get(deal_id)
        if isinstance(deal, dict):
            deal["notified"] = True


def claim(seller: str, deal_id: str, plugin: str) -> bool:
    # товар по сделке выдаёт один плагин: кто первым закрепил, того и сделка
    with data.edit("deals", SYSTEM_DATA) as deals:
        saved = _account(deals, seller)["deals"]
        deal = saved.get(deal_id)
        if not isinstance(deal, dict):
            saved[deal_id] = {"plugin": plugin, "item": "", "chat": "", "state": "done",
                              "token": secrets.token_hex(4), "notified": False, "date": now()}
            return True
        if deal.get("plugin") == plugin:
            return True
        if not deal.get("plugin") and deal.get("state") == "lookup":
            deal["plugin"] = plugin
            return True
        return False


def clean():
    limit = datetime.now(timezone.utc) - KEEP
    with data.edit("deals", SYSTEM_DATA) as deals:
        for account in deals.values():
            saved = account.get("deals") if isinstance(account, dict) else None
            if not isinstance(saved, dict):
                continue
            for deal_id, deal in list(saved.items()):
                if not isinstance(deal, dict):
                    del saved[deal_id]
                    continue
                # незакрытые не удаляем: без записи оплаченная сделка снова ушла бы плагину
                date = parse_date(deal.get("date"))
                if deal.get("state") in ("done", "skipped") and (not date or date < limit):
                    del saved[deal_id]
