import asyncio
import copy
import time
import weakref
from colorama import Fore
from html import escape
from logging import getLogger
from threading import Lock

from playerokapi.dispatcher import NewDealEvent
from playerokapi.enums import EventTypes
from playerokapi.errors import GraphQLError
from playerokapi.models import DealDirection, DealStatus
from settings import Settings as sett
from utils import item_matches_binding
from core import deals


logger = getLogger("universal.fulfillment")
SCAN_INTERVAL = 600
RETRY_INTERVAL = 300
REQUEST_PAUSE = 0.5
TRIES = 3 # столько раз отдаём сделку плагину, если он её не взял, потом пишем продавцу
CLOSED = ("SENT", "CONFIRMED", "CONFIRMED_AUTOMATICALLY", "ROLLED_BACK")
_warned = set()
_routers = weakref.WeakSet() # приём сделок из роутеров 2.0, остальным плагинам — события 1.x


def handlers():
    from core.modules import get_modules

    registered, unknown = {}, []
    for module in list(get_modules()):
        if not getattr(module, "enabled", False):
            continue
        for router in getattr(module, "playerok_routers", ()):
            fn = getattr(router, "fulfillment", None)
            if fn:
                registered[module._dir_name] = fn
                _routers.add(fn)
        for handler in (module.playerok_event_handlers or {}).get(EventTypes.NEW_DEAL, []):
            if getattr(handler, "matches_item", None):
                registered[module._dir_name] = handler
            elif not getattr(handler, "observer", False):
                unknown.append(module._dir_name)
    return registered, unknown


def warn_unknown():
    registered, unknown = handlers()
    for name in unknown:
        if registered and name not in _warned:
            _warned.add(name)
            logger.warning(
                f"{Fore.LIGHTYELLOW_EX}Модуль «{name}» получает все новые сделки и не сообщает, какие товары выдаёт. "
                f"Если он выдаёт тот же товар, что и другой плагин, покупатель получит товар дважды"
            )


def has_piece(item):
    return any(isinstance(d, dict) and d.get("piece") and item_matches_binding(item, d)
               for d in sett.get("auto_deliveries") or [])


def match_kind(fn, item):
    # чем товар подошёл плагину: проверяем его же правилом, убирая из товара название, потом id и slug
    bare = copy.copy(item)
    bare.name = ""
    if not fn.matches_item(bare):
        return "по фразе в названии"
    bare.id = bare.slug = ""
    return "по категории" if fn.matches_item(bare) else "по ссылке"


def matching(item):
    return [name for name, fn in handlers()[0].items() if fn.matches_item(item)]


def select(item):
    registered, _ = handlers()
    names = matching(item)
    notes = {}
    if len(names) > 1:
        notes = {name: match_kind(registered[name], item) for name in names}
        states = {name: status(registered[name], "") for name in names}
        active = [name for name in names if states[name] and states[name][1]]
        linked = [name for name in names if notes[name] == "по ссылке"]
        # товар привязали ссылкой к одному плагину, у остальных совпала старая фраза или вся категория
        if len(linked) == 1 and (linked[0] in active or not active):
            names = linked
        notes = {name: note + ("" if name in active else ", не активен") for name, note in notes.items()}
    if names and has_piece(item):
        names.append("поштучная авто-выдача")
    if len(names) > 1:
        return None, "Товар подходит сразу нескольким исполнителям: " + ", ".join(
            name + (f" ({notes[name]})" if name in notes else "") for name in sorted(names))
    return ((names[0], registered[names[0]]) if names else None), None


def status(fn, deal_id):
    # (знает ли плагин сделку, можно ли ему её отдать); None — плагин ещё не готов
    if hasattr(fn, "recovery"):
        result = fn.recovery(deal_id)
        return None if result is None else (bool(result[0]), bool(result[1]))
    known = getattr(fn, "known_order", None)
    return bool(known and known(deal_id)), True


def needs_review(created, boundary):
    date, start = deals.parse_date(created), deals.parse_date(boundary)
    return not date or not start or date <= start


def name_of(value):
    return getattr(value, "name", value)


def is_v2(fn) -> bool:
    return fn in _routers


def plugin_event(fn, bot, deal, chat, event=None):
    # плагин получает объекты того API, на котором написан
    if fn in _routers:
        return event if event is not None else NewDealEvent(deal=deal, chat=chat, client=bot.client)
    from core.legacy import legacy_deal_event, legacy_event
    return legacy_event(event) if event is not None else legacy_deal_event(deal, chat)


def deal_link(deal_id):
    return f'<a href="https://playerok.com/deal/{escape(deal_id)}">сделке</a>'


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
    def __init__(self, bot):
        self.bot = bot
        self.lock = Lock()
        self.busy = set()
        self.later = {} # сделка → когда снова проверять
        self.account_id = None
        self.plugins = None
        self.cursor = None
        self.next_scan = 0

    def seller(self):
        seller = self.bot.account_id
        if not seller:
            raise ValueError("Нет аккаунта Playerok")
        return str(seller)

    def stopped(self, seller):
        return self.bot.stop_event.is_set() or self.seller() != seller

    def start(self):
        seller = self.seller()
        for name, fn in handlers()[0].items():
            if hasattr(fn, "recovery"):
                deals.boundary(seller, name)
        deals.clean()
        warn_unknown()

    async def load(self, deal_id):
        deal = await self.bot.call(self.bot.client.get_deal(deal_id))
        if not deal or deal.id != deal_id:
            raise ValueError("Playerok не вернул сделку")
        return deal

    async def item(self, deal):
        if not deal.item or not deal.item.id:
            raise ValueError("Нет товара сделки")
        try:
            item = await self.bot.call(self.bot.client.get_item(deal.item.id))
        except GraphQLError as e:
            if e.code != "NOT_FOUND":
                raise
            # при покупке Playerok копирует товар, и по id копия не открывается — берём её из самой сделки
            item = (await self.load(deal.id)).item
        if not item or item.id != deal.item.id or not item.name:
            raise ValueError("Не удалось загрузить товар сделки")
        return item

    def can_issue(self, deal, plugin, item_id, chat_id) -> bool:
        # перед обращением к поставщику: сделка та же, не возвращена, жалобы нет, и товар по ней выдаёт этот плагин
        seller = self.seller()
        if name_of(deal.direction) != "OUT" or not deal.item or deal.item.id != item_id:
            return False
        if not deal.chat or not deal.chat.id or str(deal.chat.id) != str(chat_id):
            return False
        if name_of(deal.status) == "ROLLED_BACK" or deal.has_problem:
            return False
        if not deal.user or deal.user.id == seller or self.bot.is_blacklisted_deal(deal):
            return False
        return deals.claim(seller, deal.id, plugin)

    async def warn(self, seller, deal, reason, retry=True):
        await self.stop(seller, deal.id, reason, item=deal.item.id if deal.item else "", retry=retry,
                        title=getattr(deal.item, "name", None) or "", buyer=getattr(deal.user, "username", None) or "")

    async def stop(self, seller, deal_id, reason, item="", **about):
        from tgbot.callback_handlers.recovery import retry_keyboard

        logger.warning(f"{Fore.LIGHTYELLOW_EX}Выдача по сделке {deal_id} остановлена: {Fore.WHITE}{reason}")
        row = await asyncio.to_thread(deals.add, seller, deal_id, item=item, state="conflict", reason=reason, **about)
        if row["state"] in ("done", "skipped"):
            return
        if row["state"] == "conflict" and not row.get("retry"):
            about["retry"] = False
        if row["state"] != "conflict" or row.get("reason") != reason:
            if not await asyncio.to_thread(deals.change, seller, deal_id, row["state"], "conflict", reason=reason, **about):
                return
            row.update(about, notified=False)
        if row["notified"]:
            return
        about = [f"<b>{label}:</b> {escape(str(row[key]))}" for key, label in (("title", "📦 Товар"), ("buyer", "👤 Покупатель")) if row.get(key)]
        if row.get("retry"):
            advice, kb = "Исправьте причину и нажмите «Проверить снова» или выдайте товар вручную", retry_keyboard(row["token"])
        else:
            advice, kb = "Проверьте заказ: если товар не ушёл, выдайте его вручную", None
        blocks = [f"⚠️ Выдача по {deal_link(deal_id)} остановлена", "\n".join(about), f"{escape(reason)}.", advice]
        if await notify_owner("\n\n".join(filter(None, blocks)), kb):
            await asyncio.to_thread(deals.mark_notified, seller, deal_id)

    async def route(self, event):
        # до хендлеров решаем, какой плагин выдаёт товар. Сам плагин зовём в issue(), после хендлера бота, как в 1.x
        try:
            registered, _ = handlers()
            deal = event.deal
            seller = self.seller()
            if not registered or name_of(deal.direction) == "IN" or not deal.user or deal.user.id == seller:
                return
            try:
                deal.item = await self.item(deal)
                event._item_loaded = True
                selected, problem = select(deal.item)
            except Exception as e:
                # плагину сделку отдаст обход, остальные хендлеры работают как обычно
                logger.warning(f"{Fore.LIGHTYELLOW_EX}Не удалось проверить товар сделки {deal.id}, проверю позже: {Fore.WHITE}{e}")
                chat = str(event.chat.id) if event.chat and event.chat.id else ""
                await asyncio.to_thread(deals.add, seller, deal.id, item=getattr(deal.item, "id", None) or "", chat=chat)
                return
            if problem:
                event._delivery_reserved = True
                await self.warn(seller, deal, problem)
                return
            if selected and len(matching(deal.item)) > 1 and not (status(selected[1], "") or (False, False))[1]:
                event._confirm_later = True # плагин ещё не готов: автоподтверждение закрыло бы сделку без товара
            event._fulfillment = selected
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при проверке выдачи по сделке {event.deal.id}: {Fore.WHITE}{e}")
            logger.debug("Ошибка при проверке выдачи", exc_info=True)

    async def issue(self, event):
        selected = getattr(event, "_fulfillment", None)
        if not selected:
            return
        name, fn = selected
        if hasattr(fn, "recovery"):
            await self.deliver(self.seller(), name, fn, event.deal, event.chat, live=True, event=event)
        else:
            try:
                await self.run(fn, plugin_event(fn, self.bot, event.deal, event.chat, event)) # плагин без своей истории — как в 1.x
            finally:
                # если его выключат, сделку не должен взять другой плагин
                await asyncio.to_thread(deals.add, self.seller(), event.deal.id, plugin=name, item=event.deal.item.id, state="done")

    async def run(self, fn, event):
        if fn in _routers:
            # плагин 2.0 — в loop движка: к нему привязан event.client, а обход сделок идёт в своём потоке
            return await self.bot.call(fn(self.bot, event))
        return await fn(self.bot, event)

    async def deliver(self, seller, name, fn, deal, chat, new=False, live=False, event=None):
        key = seller, deal.id
        with self.lock:
            if key in self.busy:
                return
            self.busy.add(key)
        try:
            await self._deliver(seller, name, fn, deal, chat, new, live, event)
        finally:
            with self.lock:
                self.busy.discard(key)

    async def _deliver(self, seller, name, fn, deal, chat, new, live, event):
        row = await asyncio.to_thread(deals.get, seller, deal.id)
        if row is None:
            state = "waiting"
            if new and needs_review(getattr(deal, "created_at", None), await asyncio.to_thread(deals.boundary, seller, name)):
                state = "review"
            row = await asyncio.to_thread(deals.add, seller, deal.id, plugin=name, item=deal.item.id,
                                          chat=str(chat.id) if chat and chat.id else "", state=state)
        elif row.get("state") == "lookup":
            if not await asyncio.to_thread(deals.change, seller, deal.id, "lookup", "waiting", plugin=name, item=deal.item.id):
                return
            row.update(plugin=name, item=deal.item.id, state="waiting", notified=False)
        state = row.get("state")
        if state not in ("waiting", "review", "approved"):
            return
        if live and row.get("tries") and self.later.get(deal.id, 0) > time.monotonic():
            return # плагин уже отказался — повтор события не торопит следующую попытку
        if row.get("plugin") != name:
            await self.warn(seller, deal, f"После оплаты товар перешёл от плагина {row.get('plugin')} к плагину {name}")
            return
        if row.get("item") not in ("", deal.item.id):
            await self.warn(seller, deal, "В сделке сменился товар")
            return
        result = await asyncio.to_thread(status, fn, deal.id)
        if result is None:
            return
        known, licensed = result
        if known:
            await asyncio.to_thread(deals.change, seller, deal.id, state, "done")
            return
        for other, handler in handlers()[0].items():
            result = other != name and await asyncio.to_thread(status, handler, deal.id)
            if result and result[0]:
                await self.warn(seller, deal, f"Заказ уже есть в истории плагина {other}", retry=False)
                return
        if state == "review":
            if not row.get("notified"):
                await self.ask(seller, name, deal, row["token"])
            return
        if not licensed or self.stopped(seller):
            return
        if self.bot.is_blacklisted_deal(deal, chat):
            await asyncio.to_thread(deals.change, seller, deal.id, state, "skipped")
            return
        failed = False
        try:
            await self.run(fn, plugin_event(fn, self.bot, deal, chat, event))
        except Exception as e:
            failed = True
            logger.error(f"{Fore.LIGHTRED_EX}Плагин {name} не принял сделку {deal.id}: {Fore.WHITE}{e}")
            logger.debug("Ошибка плагина при выдаче", exc_info=True)
        # плагин мог упасть уже после того, как записал заказ, или отказаться без ошибки — смотрим, знает ли он сделку
        result = await asyncio.to_thread(status, fn, deal.id)
        blind = not hasattr(fn, "recovery") and not hasattr(fn, "known_order")
        if result and result[0] or blind and not failed:
            await asyncio.to_thread(deals.change, seller, deal.id, state, "done")
            return
        # плагин без истории не скажет, выдал ли он товар, — второй раз сделку ему не отдаём
        tries = TRIES if blind else int(row.get("tries") or 0) + 1
        if tries >= TRIES:
            await self.warn(seller, deal, f"Плагин {name} не взял заказ, причина — в консоли бота")
            return
        await asyncio.to_thread(deals.change, seller, deal.id, state, state, tries=tries)
        self.later[deal.id] = time.monotonic() + RETRY_INTERVAL

    async def ask(self, seller, name, deal, token):
        from tgbot.callback_handlers.recovery import review_keyboard

        text = (f"⚠️ Оплаченная сделка без истории выдачи: {deal_link(deal.id)}\n\n"
                f"<b>📦 Товар:</b> {escape(deal.item.name or '-')}\n<b>🧩 Плагин:</b> {escape(name)}\n\n"
                "Сделка создана до того, как плагин начал работать с ботом, и плагин её не знает. "
                "Если товар ещё не выдан, передайте сделку плагину")
        if await notify_owner(text, review_keyboard(token)):
            await asyncio.to_thread(deals.mark_notified, seller, deal.id)

    async def decide(self, token, approve):
        seller = self.seller()
        deal_id, row = await asyncio.to_thread(deals.find, seller, token)
        state = row.get("state") if row else None
        if state != "review" and not (approve and state == "conflict" and row.get("retry")):
            return False, "Заявка уже обработана или сменился аккаунт"
        fields = {}
        if approve:
            deal = await self.load(deal_id)
            if name_of(deal.status) != "PAID" or deal.has_problem or name_of(deal.direction) != "OUT":
                return False, "Сделка закрыта или по ней открыта жалоба"
            if row.get("chat") and (not deal.chat or str(deal.chat.id) != row["chat"]):
                return False, "Изменился чат сделки"
            if not deal.item or state == "review" and deal.item.id != row.get("item"):
                return False, "Изменился товар сделки"
            selected, problem = select(await self.item(deal))
            if state == "conflict":
                if problem:
                    return False, problem
                if not selected:
                    return False, "Товар не выдаёт ни один плагин. Проверьте привязки и включённые плагины"
                result = await asyncio.to_thread(status, selected[1], deal_id)
                if not result or not result[1]:
                    return False, f"Плагин {selected[0]} не активен. Проверьте его лицензию"
                fields = {"plugin": selected[0], "item": deal.item.id, "reason": "", "tries": 0}
            elif problem or not selected or selected[0] != row.get("plugin"):
                return False, "Товар больше не выдаёт этот плагин. Проверьте привязки и включённые плагины"
            if self.bot.is_blacklisted_deal(deal):
                return False, "Покупатель в чёрном списке"
        if seller != self.seller() or not await asyncio.to_thread(deals.change, seller, deal_id, state, "approved" if approve else "skipped", **fields):
            return False, "Заявка уже обработана или сменился аккаунт"
        self.later.pop(deal_id, None)
        return True, "Плагин выдаст товар в течение минуты" if approve else "Сделка пропущена"

    async def check(self, seller, deal_id, registered):
        if self.later.get(deal_id, 0) > time.monotonic():
            return
        try:
            await self._check(seller, deal_id, registered)
        except Exception as e:
            self.later[deal_id] = time.monotonic() + RETRY_INTERVAL
            logger.warning(f"{Fore.LIGHTYELLOW_EX}Не удалось проверить сделку {deal_id}, повторю позже: {Fore.WHITE}{e}")
            logger.debug("Ошибка при проверке сделки", exc_info=True)

    async def _check(self, seller, deal_id, registered):
        row = await asyncio.to_thread(deals.get, seller, deal_id)
        if row:
            state = row.get("state")
            if state in ("done", "skipped") or state in ("review", "conflict") and row.get("notified"):
                return
            if state == "conflict":
                self.later[deal_id] = time.monotonic() + RETRY_INTERVAL
                await self.stop(seller, deal_id, row.get("reason") or "Причина не записана", row.get("item") or "")
                return
            if state in ("waiting", "approved"):
                # без запросов к Playerok, пока плагин выключен, не готов или без лицензии
                fn = registered.get(row.get("plugin"))
                result = fn and await asyncio.to_thread(status, fn, deal_id)
                if not result or not result[1]:
                    return
                if result[0]:
                    await asyncio.to_thread(deals.change, seller, deal_id, state, "done")
                    return
        else:
            for fn in registered.values():
                result = await asyncio.to_thread(status, fn, deal_id)
                if result and result[0]:
                    self.later[deal_id] = float("inf")
                    return
        self.later[deal_id] = time.monotonic() + RETRY_INTERVAL
        await asyncio.sleep(REQUEST_PAUSE)
        deal = await self.load(deal_id)
        if await self.recover(seller, deal, row) is False:
            self.later[deal_id] = float("inf")

    async def recover(self, seller, deal, row):
        # False — сделка не для плагинов, больше её не проверяем
        if name_of(deal.direction) != "OUT" or not deal.user or deal.user.id == seller:
            return False
        if name_of(deal.status) in CLOSED:
            missed = row and row.get("state") in ("waiting", "approved")
            if row and row.get("state") == "lookup" and name_of(deal.status) != "ROLLED_BACK":
                missed = any(select(await self.item(deal)))
            if missed and name_of(deal.status) != "ROLLED_BACK":
                # плагин сделку так и не взял, а её уже закрыли (например, автоподтверждение) — товар мог не уйти
                await self.warn(seller, deal, "Сделку закрыли до того, как плагин выдал товар", retry=False)
                return
            if row:
                await asyncio.to_thread(deals.change, seller, deal.id, row.get("state"), "skipped")
            return False
        if name_of(deal.status) != "PAID" or deal.has_problem or not deal.user.username:
            return
        if row and row.get("chat") and deal.chat and row["chat"] != str(deal.chat.id):
            await self.warn(seller, deal, "Изменился чат сделки", retry=False)
            return
        deal.item = await self.item(deal)
        selected, problem = select(deal.item)
        if problem:
            # сделку из lookup бот уже обработал сам: поштучный товар мог уйти покупателю
            await self.warn(seller, deal, problem, retry=not (row and row.get("state") == "lookup" and has_piece(deal.item)))
            return
        if not selected:
            if row and row.get("state") in ("waiting", "approved"):
                await self.warn(seller, deal, f"Товар больше не выдаёт плагин {row.get('plugin')}")
                return
            if row:
                await asyncio.to_thread(deals.change, seller, deal.id, row.get("state"), "skipped")
            return False
        name, fn = selected
        if not row and not hasattr(fn, "recovery"):
            return False
        await self.deliver(seller, name, fn, deal, deal.chat, new=row is None)

    async def scan(self):
        registered, _ = handlers()
        seller = self.seller()
        if seller != self.account_id:
            self.account_id, self.cursor, self.next_scan, self.plugins = seller, None, 0, None
        recovery = {name: fn for name, fn in registered.items() if hasattr(fn, "recovery")}
        if set(registered) != self.plugins:
            # включили или выключили плагин: сделки «не для плагинов» смотрим заново, а у выключенного сбрасываем границу —
            # что оплачено, пока он был выключен, решает продавец
            self.plugins = set(registered)
            self.later = {deal_id: at for deal_id, at in self.later.items() if at != float("inf")}
            await asyncio.to_thread(deals.keep_plugins, seller, recovery)
            for name in recovery:
                await asyncio.to_thread(deals.boundary, seller, name)
        warn_unknown()
        for deal_id in await asyncio.to_thread(deals.pending, seller):
            if self.stopped(seller):
                return
            await self.check(seller, deal_id, registered)
        if not recovery or self.next_scan > time.monotonic():
            return
        cursors = set()
        while not self.stopped(seller):
            page = await self.bot.call(self.bot.client.get_deals(statuses=[DealStatus.PAID], direction=DealDirection.OUT,
                                                                 count=24, after_cursor=self.cursor))
            if not page or not page.page_info:
                return
            for short in page.items:
                if self.stopped(seller):
                    return
                await self.check(seller, short.id, recovery)
            if not page.page_info.has_next_page:
                self.cursor = None
                self.next_scan = time.monotonic() + SCAN_INTERVAL
                await asyncio.to_thread(deals.clean)
                return
            cursor = page.page_info.end_cursor
            if not cursor or cursor == self.cursor or cursor in cursors:
                self.cursor = None
                return
            cursors.add(cursor)
            self.cursor = cursor
            await asyncio.sleep(REQUEST_PAUSE)
