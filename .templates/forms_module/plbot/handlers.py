import re
import time
from logging import getLogger
from typing import TYPE_CHECKING
from colorama import Fore
from threading import Event

from playerokapi import NewMessageEvent, Router
from core.utils import run_loop
from core.schedule import Schedule

from ..meta import PREFIX, NAME
from ..data import Data as data
from ..data import SCHEDULE
from ..settings import Settings as sett
from ..settings import DATA
from plbot.playerokbot import get_playerok_bot

if TYPE_CHECKING:
    from plbot.playerokbot import PlayerokBot


logger = getLogger(f"{NAME}.playerok")
playerok_router = Router(name=NAME)
# время прошлых запусков лежит в module_data/schedule.json и переживает перезапуск бота
schedule = Schedule(SCHEDULE.path)
stop_event = Event()

CLEAN_NEW_FORMS = f"{NAME}.clean_new_forms"
NEW_FORM_TTL = 24 * 60 * 60


def msg(message_name: str, **kwargs) -> str | None:
    return get_playerok_bot().msg(message_name, "messages", DATA, **kwargs)


def log_states() -> bool:
    return sett.get("config")["playerok"]["bot"]["log_states"]


def is_fullname_valid(fullname: str) -> bool:
    pattern = r'^[А-Яа-яЁё]+ [А-Яа-яЁё]+ [А-Яа-яЁё]+$'
    return bool(re.match(pattern, fullname.strip()))


def is_age_valid(age: str) -> bool:
    return age.isdigit()


def is_hobby_valid(hobby: str) -> bool:
    pattern = r'^[А-Яа-яЁё\s\-]+$'
    return bool(re.match(pattern, hobby.strip()))


def update_new_form(username: str, **fields) -> bool:
    # внутри edit только правка словаря: без await и долгих вызовов, файл на это время занят
    with data.edit("new_forms") as new_forms:
        if username not in new_forms:
            return False
        new_forms[username].update(fields)
    return True


async def handle_cmds(plbot: 'PlayerokBot', event: NewMessageEvent):
    username = event.message.user.username
    if event.message.text.lower() == "!мояанкета":
        form = data.get("forms").get(username)
        if not form:
            await plbot.send_message_async(event.chat.id, msg("cmd_myform_error", reason="Ваша анкета не была найдена.\nИспользуйте команду !заполнить, чтобы заполнить анкету."))
            return
        await plbot.send_message_async(event.chat.id, msg("cmd_myform", fullname=form["fullname"], age=form["age"], hobby=form["hobby"]))
    elif event.message.text.lower() == "!заполнить":
        with data.edit("new_forms") as new_forms:
            new_forms[username] = {
                "fullname": "",
                "age": "",
                "hobby": "",
                "state": "waiting_for_fullname",
                "started": time.time()
            }
        await plbot.send_message_async(event.chat.id, msg("cmd_writein"))


async def handle_new_form_waiting_for_fullname(plbot: 'PlayerokBot', event: NewMessageEvent):
    username = event.message.user.username
    fullname = event.message.text.strip()
    if not is_fullname_valid(fullname):
        await plbot.send_message_async(event.chat.id, msg("entering_fullname_error"))
        return
    fullname = " ".join([f"{part[0].upper()}{part[1:]}" for part in fullname.split(" ")])
    if not update_new_form(username, fullname=fullname, state="waiting_for_age"):
        return
    if log_states():
        logger.info(f"{PREFIX} {Fore.LIGHTWHITE_EX}{username} {Fore.WHITE}указал в анкете ФИО: {Fore.LIGHTWHITE_EX}{fullname}")
    await plbot.send_message_async(event.chat.id, msg("enter_age"))


async def handle_new_form_waiting_for_age(plbot: 'PlayerokBot', event: NewMessageEvent):
    username = event.message.user.username
    age = event.message.text.strip()
    if not is_age_valid(age):
        await plbot.send_message_async(event.chat.id, msg("entering_age_error"))
        return
    if not update_new_form(username, age=int(age), state="waiting_for_hobby"):
        return
    if log_states():
        logger.info(f"{PREFIX} {Fore.LIGHTWHITE_EX}{username} {Fore.WHITE}указал в анкете возраст: {Fore.LIGHTWHITE_EX}{age}")
    await plbot.send_message_async(event.chat.id, msg("enter_hobby"))


async def handle_new_form_waiting_for_hobby(plbot: 'PlayerokBot', event: NewMessageEvent):
    username = event.message.user.username
    hobby = event.message.text.strip()
    if not is_hobby_valid(hobby):
        await plbot.send_message_async(event.chat.id, msg("entering_hobby_error"))
        return
    with data.edit("new_forms") as new_forms:
        new_form = new_forms.pop(username, None)
    if not new_form:
        return
    form = {
        "fullname": new_form["fullname"],
        "age": new_form["age"],
        "hobby": hobby
    }
    with data.edit("forms") as forms:
        forms[username] = form
    if log_states():
        logger.info(f"{PREFIX} {Fore.LIGHTWHITE_EX}{username} {Fore.WHITE}указал в анкете хобби: {Fore.LIGHTWHITE_EX}{hobby}")
    await plbot.send_message_async(event.chat.id, msg("form_filled_out", fullname=form["fullname"], age=form["age"], hobby=form["hobby"]))
    

async def handle_new_form(plbot: 'PlayerokBot', event: NewMessageEvent):
    new_form = data.get("new_forms").get(event.message.user.username)
    if not new_form:
        return
    if new_form["state"] == "waiting_for_fullname":
        await handle_new_form_waiting_for_fullname(plbot, event)
    elif new_form["state"] == "waiting_for_age":
        await handle_new_form_waiting_for_age(plbot, event)
    elif new_form["state"] == "waiting_for_hobby":
        await handle_new_form_waiting_for_hobby(plbot, event)


def clean_new_forms():
    if not schedule.is_due(CLEAN_NEW_FORMS, 60 * 60):
        return
    with data.edit("new_forms") as new_forms:
        for username in [u for u, f in new_forms.items() if time.time() - f.get("started", 0) > NEW_FORM_TTL]:
            del new_forms[username]
    schedule.mark_run(CLEAN_NEW_FORMS)


async def run_cycles(_):
    from .. import get_module
    global stop_event

    if not get_module().enabled:
        return
    
    # run_loop сам переживает ошибки и останавливается сразу по stop_event
    stop_event = Event()
    run_loop(f"{NAME}-clean-new-forms", clean_new_forms, 60, stop_event)


async def stop_cycles(_):
    stop_event.set()


# свои сообщения в события не приходят, фото без подписи (text is None) отсекаем фильтром
@playerok_router.new_message(lambda event: event.message.text is not None and event.message.user is not None)
async def on_new_message(event: NewMessageEvent, plbot: 'PlayerokBot'):
    await handle_new_form(plbot, event)
    await handle_cmds(plbot, event)