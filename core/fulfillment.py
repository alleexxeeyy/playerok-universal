import asyncio
import logging
import time
from html import escape
from pathlib import Path
from threading import Lock

from playerokapi.enums import EventTypes, ItemDealDirections, ItemDealStatuses
from playerokapi.listener.events import NewDealEvent
from settings import Settings as sett
from utils import item_matches_binding
from core.recovery import DealQueue, needs_review


logger = logging.getLogger("universal.fulfillment")
SCAN_INTERVAL = 600
REQUEST_PAUSE = 0.5


def handlers():
    from core.modules import get_modules

    registered, unknown = {}, []
    for module in list(get_modules()):
        if not getattr(module, "enabled", False):
            continue
        for router in getattr(module, "playerok_routers", ()):
            handler = getattr(router, "fulfillment", None)
            if handler:
                registered[module._dir_name] = handler
        for handler in (module.playerok_event_handlers or {}).get(EventTypes.NEW_DEAL, []):
            if getattr(handler, "matches_item", None):
                registered[module._dir_name] = handler
            elif not getattr(handler, "observer", False):
                unknown.append(module._dir_name)
    return registered, unknown


def has_piece(item):
    return any(isinstance(d, dict) and d.get("piece") and item_matches_binding(item, d)
               for d in sett.get("auto_deliveries") or [])


def select(item):
    registered, unknown = handlers()
    matches = {name: fn for name, fn in registered.items() if fn.matches_item(item)}
    if not matches:
        return None, None
    names = list(matches)
    if has_piece(item):
        names.append("поштучная выдача")
    if len(names) > 1:
        return None, "Товар подходит сразу нескольким исполнителям — " + ", ".join(sorted(names))
    if unknown:
        return None, "Нельзя проверить привязки старых модулей — " + ", ".join(sorted(unknown))
    return next(iter(matches.items())), None


async def notify_owner(text, kb=None):
    from core.access import get_signed_users
    from core.plugin_api import _on_loop
    from tgbot.helpful import broadcast
    from tgbot.telegrambot import get_telegram_bot, get_telegram_bot_loop

    tg = get_telegram_bot()
    loop = get_telegram_bot_loop()
    if not tg or not loop or not loop.is_running():
        return False
    return await _on_loop(loop, broadcast, tg.bot, get_signed_users(), text, kb)


class Fulfillment:
    def __init__(self, bot, directory="bot_data/recovery"):
        self.bot = bot
        self.directory = directory
        self.queue = None
        self.lock = Lock()
        self.busy = set()
        self.next_scan = 0
        self.cursor = None
        self.account_id = None
        self.blocked = None

    def store(self):
        with self.lock:
            if self.queue is None:
                self.queue = DealQueue(self.directory)
            return self.queue

    def seller(self):
        seller = self.bot.account.id
        if not seller:
            raise ValueError("Нет аккаунта Playerok")
        return str(seller)

    def start(self):
        seller = self.seller()
        registered, _ = handlers()
        for name, fn in registered.items():
            if hasattr(fn, "recovery"):
                status = fn.recovery(None)
                if status is not None:
                    self.store().start(seller, name, status[2])

    def load(self, deal_id):
        deal = self.bot.account.get_deal(deal_id)
        if not deal or deal.id != deal_id:
            raise ValueError("Playerok не подтвердил номер сделки")
        return deal

    def item(self, deal):
        if not deal.item or not deal.item.id:
            raise ValueError("Нет товара сделки")
        item = self.bot.account.get_item(deal.item.id)
        if not item or item.id != deal.item.id or not item.name:
            raise ValueError("Не удалось сверить товар сделки")
        owner = getattr(getattr(item, "user", None), "id", None)
        if owner and owner != self.bot.account.id:
            raise ValueError("Владелец товара не совпадает с аккаунтом")
        return item

    async def warn(self, seller, deal, reason):
        logger.warning("Выдача по сделке %s остановлена. %s", deal.id, reason)
        queue = await asyncio.to_thread(self.store)
        row = await asyncio.to_thread(queue.add, seller, deal.id, "", getattr(deal.item, "id", ""), "conflict")
        state, token, notified = row.state, row.token, row.notified
        if state in ("done", "skipped"):
            return
        if state != "conflict":
            if not await asyncio.to_thread(queue.change, seller, token, state, "conflict"):
                return
            notified = False
        if not notified and await notify_owner(f"⚠️ Выдача по сделке #{escape(deal.id)} остановлена. {escape(reason)}. Проверьте заказ вручную."):
            await asyncio.to_thread(queue.mark_notified, seller, token)

    async def route(self, event, *, scan=False):
        registered, _ = handlers()
        if not registered and not self.queue and not Path(self.directory).exists():
            if not any(isinstance(d, dict) and d.get("piece") for d in sett.get("auto_deliveries") or []):
                return
        event._delivery_reserved = True
        deal_id = event.deal.id
        seller = self.seller()
        key = seller, deal_id
        while True:
            with self.lock:
                if key not in self.busy:
                    self.busy.add(key)
                    break
            if scan or self.bot.stop_event.is_set() or self.seller() != seller:
                return
            await asyncio.sleep(0.05)
        try:
            await self._route(event, seller, scan)
        except Exception:
            logger.exception("Не удалось проверить выдачу по сделке %s", deal_id)
        finally:
            with self.lock:
                self.busy.discard(key)

    def builtin(self, event):
        seller, token = event._delivery_token
        queue = self.store()
        if seller != self.seller():
            return
        deal = self.load(event.deal.id)
        if deal.status in (ItemDealStatuses.SENT, ItemDealStatuses.CONFIRMED,
                           ItemDealStatuses.CONFIRMED_AUTOMATICALLY, ItemDealStatuses.ROLLED_BACK):
            queue.change(seller, token, "lookup", "skipped")
            return
        if not self.can_issue(deal, None, event.deal.item.id) or seller != self.seller():
            return
        if not deal.chat or not event.chat:
            return
        if deal.chat.id != event.chat.id:
            queue.change(seller, token, "lookup", "conflict")
            return
        if queue.bind(seller, token, "builtin", deal.item.id, "issuing"):
            try:
                delivered = self.bot._auto_deliver(NewDealEvent(deal, deal.chat))
            except Exception:
                queue.change(seller, token, "issuing", "conflict")
                raise
            queue.change(seller, token, "issuing", "done" if delivered else "conflict")

    def can_issue(self, deal, handler, item_id, chat_id=None):
        if chat_id and (not deal.chat or str(deal.chat.id) != str(chat_id)):
            return False
        if not deal.item or deal.item.id != item_id or deal.direction != ItemDealDirections.OUT:
            return False
        if deal.status != ItemDealStatuses.PAID or deal.has_problem or not deal.user or not deal.user.username:
            return False
        if deal.user.id == self.seller() or self.bot.is_blacklisted_event(NewDealEvent(deal, deal.chat)):
            return False
        deal.item = self.item(deal)
        selected, problem = select(deal.item)
        if handler is None:
            return not selected and not problem
        return bool(selected and selected[1] is handler and not problem)

    async def _route(self, event, seller, scan):
        deal = event.deal
        if getattr(deal, "direction", None) == ItemDealDirections.IN or getattr(deal.user, "id", None) == seller:
            return
        queue = await asyncio.to_thread(self.store)
        prior = await asyncio.to_thread(queue.get, seller, deal.id)
        if prior and prior.state in ("done", "skipped"):
            return
        chat = getattr(event.chat, "id", None)
        if prior and prior.chat and chat and prior.chat != str(chat):
            await self.warn(seller, deal, "Чат сделки изменился")
            return
        lookup = prior and prior.state == "lookup"
        if scan and deal.status != ItemDealStatuses.PAID:
            if prior and deal.status in (ItemDealStatuses.SENT, ItemDealStatuses.CONFIRMED,
                                        ItemDealStatuses.CONFIRMED_AUTOMATICALLY, ItemDealStatuses.ROLLED_BACK):
                await asyncio.to_thread(queue.change, seller, prior.token, prior.state, "skipped")
            return
        try:
            if not deal.item:
                deal = event.deal = await asyncio.to_thread(self.load, deal.id)
            deal.item = await asyncio.to_thread(self.item, deal)
            event._item_loaded = True
            selected, problem = select(deal.item)
        except Exception:
            if not scan and not prior:
                await asyncio.to_thread(queue.add, seller, deal.id, "", getattr(deal.item, "id", ""), "lookup", chat)
            raise
        if problem:
            await self.warn(seller, deal, problem)
            return
        if prior and prior.state == "conflict":
            if not prior.notified:
                await self.warn(seller, deal, "Проверьте результат предыдущей попытки выдачи")
            return
        if lookup:
            if prior.item and prior.item != deal.item.id:
                await self.warn(seller, deal, "Изменился товар")
                return
            if deal.direction != ItemDealDirections.OUT or deal.status != ItemDealStatuses.PAID or deal.has_problem:
                return
            if not deal.user or not deal.user.username or self.bot.is_blacklisted_event(event) or seller != self.seller():
                return
        if not selected:
            if (scan and not lookup) or (prior and not lookup):
                return
            if not lookup and not has_piece(deal.item):
                event._delivery_reserved = False
                return
            row = prior or await asyncio.to_thread(queue.add, seller, deal.id, "", deal.item.id, "lookup", chat)
            if row.state == "lookup":
                event._delivery_token = (seller, row.token)
                if scan:
                    await asyncio.to_thread(self.builtin, event)
                else:
                    event._delivery_reserved = False
            return
        name, fn = selected
        if prior and not lookup and prior[:2] != (name, deal.item.id):
            await self.warn(seller, deal, "Изменился товар или плагин выдачи")
            return
        if scan and not lookup and not hasattr(fn, "recovery"):
            return
        for other, handler in handlers()[0].items():
            if other != name and hasattr(handler, "known_order") and await asyncio.to_thread(handler.known_order, deal.id):
                await self.warn(seller, deal, f"Заказ уже есть в истории {other}")
                return
        if lookup:
            if not await asyncio.to_thread(queue.bind, seller, prior.token, name, deal.item.id, "waiting" if hasattr(fn, "recovery") else "assigned"):
                return
            prior = await asyncio.to_thread(queue.get, seller, deal.id)
        if not hasattr(fn, "recovery"):
            row = prior or await asyncio.to_thread(queue.add, seller, deal.id, name, deal.item.id, "assigned", chat)
            if row[:2] != (name, deal.item.id) or row.state != "assigned":
                return
            try:
                full = await asyncio.to_thread(self.load, deal.id)
                valid = await asyncio.to_thread(self.can_issue, full, fn, deal.item.id, row.chat)
            except Exception:
                await self.warn(seller, deal, "Не удалось проверить статус перед выдачей")
                return
            if valid and self.seller() == seller:
                await fn(self.bot, NewDealEvent(full, full.chat or event.chat))
            return
        row = prior or await asyncio.to_thread(queue.add, seller, deal.id, name, deal.item.id, "waiting", chat)
        if (row.plugin, row.item) != (name, deal.item.id) or row.state not in ("waiting", "approved", "review"):
            return
        if not scan:
            full = await asyncio.to_thread(self.load, deal.id)
            if not full.item or full.item.id != deal.item.id:
                return
            full.item = deal.item
            deal = full
        await self._receive(queue, seller, name, fn, row, deal, event)

    async def _receive(self, queue, seller, name, fn, row, deal, event):
        state, token, notified = row.state, row.token, row.notified
        if self.seller() != seller or deal.direction != ItemDealDirections.OUT or not deal.user or not deal.user.username:
            return
        if deal.status != ItemDealStatuses.PAID:
            if deal.status in (ItemDealStatuses.SENT, ItemDealStatuses.CONFIRMED,
                               ItemDealStatuses.CONFIRMED_AUTOMATICALLY, ItemDealStatuses.ROLLED_BACK):
                await asyncio.to_thread(queue.change, seller, token, state, "skipped")
            return
        if row.chat and deal.chat and row.chat != str(deal.chat.id):
            await self.warn(seller, deal, "Чат сделки изменился")
            return
        fresh = NewDealEvent(deal, deal.chat or event.chat)
        if deal.user.id == seller or deal.has_problem or self.bot.is_blacklisted_event(fresh):
            return
        status = await asyncio.to_thread(fn.recovery, deal.id)
        if status is None:
            return
        known, licensed, started = status
        if known:
            await asyncio.to_thread(queue.change, seller, token, state, "done")
            return
        boundary = await asyncio.to_thread(queue.start, seller, name, started)
        if state == "waiting" and needs_review(getattr(deal, "created_at", None), boundary):
            if not await asyncio.to_thread(queue.change, seller, token, state, "review"):
                return
            state = "review"
        if state == "review" and not notified:
            from tgbot.callback_handlers.recovery import review_keyboard
            text = (f"⚠️ Сделка <a href=\"https://playerok.com/deal/{escape(deal.id)}\">#{escape(deal.id)}</a> без истории выдачи\n"
                    f"{escape(deal.item.name)} · {escape(name)}\n"
                    "Сделка появилась до перехода или её время неизвестно. Проверьте, не выдавали ли вы товар раньше.")
            if await notify_owner(text, review_keyboard(token)):
                await asyncio.to_thread(queue.mark_notified, seller, token)
        if state not in ("waiting", "approved") or not licensed or not fresh.chat:
            return
        if self.seller() != seller or select(deal.item) != ((name, fn), None):
            return
        if self.bot.stop_event.is_set():
            return
        await fn(self.bot, fresh)
        status = await asyncio.to_thread(fn.recovery, deal.id)
        if status and status[0]:
            await asyncio.to_thread(queue.change, seller, token, state, "done")
            return True

    async def decide(self, token, approve):
        queue = await asyncio.to_thread(self.store)
        seller = self.seller()
        row = await asyncio.to_thread(queue.review, seller, token)
        if not row:
            return False, "Заявка уже обработана или сменился аккаунт"
        deal_id, name, item_id, chat_id = row
        if approve:
            deal = await asyncio.to_thread(self.load, deal_id)
            if deal.status != ItemDealStatuses.PAID or deal.has_problem or deal.direction != ItemDealDirections.OUT:
                return False, "Сделка не оплачена, закрыта или есть жалоба"
            if chat_id and (not deal.chat or str(deal.chat.id) != chat_id):
                return False, "Изменился чат сделки"
            if not deal.item or deal.item.id != item_id:
                return False, "Изменился товар"
            item = await asyncio.to_thread(self.item, deal)
            selected, problem = select(item)
            if problem or not selected or selected[0] != name:
                return False, "Проверьте привязки и включённые плагины"
            if self.bot.is_blacklisted_event(NewDealEvent(deal, deal.chat)):
                return False, "Покупатель в чёрном списке"
        if seller != self.seller() or not await asyncio.to_thread(queue.change, seller, token, "review", "approved" if approve else "skipped"):
            return False, "Заявка уже обработана или сменился аккаунт"
        if not approve:
            return True, "Автовыдача пропущена"
        return True, "Подтверждено. Плагин проверит заказ перед выдачей"

    async def scan(self):
        registered, unknown = handlers()
        recovery = any(hasattr(fn, "recovery") for fn in registered.values())
        if not recovery and not self.queue and not Path(self.directory).exists():
            return
        if unknown and recovery:
            blocked = tuple(sorted(unknown))
            if self.blocked != blocked and await notify_owner("⚠️ Поиск пропущенных сделок приостановлен. Обновите модули без проверки привязок — " + escape(", ".join(blocked))):
                self.blocked = blocked
            return
        self.blocked = None
        seller = self.seller()
        if seller != self.account_id:
            self.account_id, self.cursor, self.next_scan = seller, None, 0
        await asyncio.to_thread(self.start)
        queue = await asyncio.to_thread(self.store)
        seen = set()

        async def process(deal_id):
            if deal_id in seen:
                return
            seen.add(deal_id)
            row = await asyncio.to_thread(queue.get, seller, deal_id)
            if row and (row.state in ("waiting", "approved") and row.plugin not in registered):
                return
            if row and (row.state in ("done", "skipped", "assigned") or (row.state in ("conflict", "review") and row.notified)):
                return
            await asyncio.sleep(REQUEST_PAUSE)
            try:
                deal = await asyncio.to_thread(self.load, deal_id)
                if seller == self.seller():
                    await self.route(NewDealEvent(deal, deal.chat), scan=True)
            except Exception:
                logger.warning("Не удалось проверить сделку %s, повторю при следующем обходе", deal_id, exc_info=True)

        for deal_id in await asyncio.to_thread(queue.pending, seller):
            if self.bot.stop_event.is_set() or seller != self.seller():
                return
            await process(deal_id)
        if not recovery or self.next_scan > time.monotonic():
            return
        cursors = set()
        while not self.bot.stop_event.is_set() and seller == self.seller():
            page = await asyncio.to_thread(self.bot.account.get_deals, statuses=[ItemDealStatuses.PAID],
                                           direction=ItemDealDirections.OUT, count=24, after_cursor=self.cursor)
            if not page or not page.page_info:
                return
            for short in page.deals:
                if self.bot.stop_event.is_set() or seller != self.seller():
                    return
                await process(short.id)
            if not page.page_info.has_next_page:
                self.cursor = None
                self.next_scan = time.monotonic() + SCAN_INTERVAL
                return
            cursor = page.page_info.end_cursor
            if not cursor or cursor == self.cursor or cursor in cursors:
                self.cursor = None
                return
            cursors.add(cursor)
            self.cursor = cursor
            await asyncio.sleep(REQUEST_PAUSE)
