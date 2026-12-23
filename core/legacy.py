import re

from playerokapi import parser
from playerokapi._compat import to_legacy
from playerokapi.listener import events as legacy_events


# плагины на PlayerokAPI 1.x получают объекты 1.x: собираем их старым парсером из моделей 2.0
_MICROS = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3})000Z$")


def _plain(value):
    # Playerok отдаёт даты с миллисекундами, а pydantic пишет микросекунды — плагинам 1.x возвращаем как было
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, str):
        return _MICROS.sub(r"\1Z", value)
    return value


def _raw(model):
    return _plain(model.model_dump(mode="json", by_alias=True)) if model is not None else None


def legacy_item(item):
    return parser.item_by_typename(_raw(item))


def legacy_deal_event(deal, chat=None):
    old = parser.item_deal(_raw(deal))
    return legacy_events.NewDealEvent(old, parser.chat(_raw(chat)) if chat is not None else old.chat)


def legacy_event(event):
    old = to_legacy(event)
    # товар сделки ядро уже загрузило целиком — так его получали и хендлеры 1.x, которые шли после бота
    if getattr(event, "_item_loaded", False) and getattr(old, "deal", None) is not None:
        old.deal.item = legacy_item(event.deal.item)
    return old
