import os
import re
import sys
import html
import stat
import shutil
import zipfile
import rarfile
import importlib
import traceback
import subprocess
import threading
import uuid
from uuid import UUID
from colorama import Fore, Style
from dataclasses import dataclass, field
from datetime import date
from logging import getLogger

from __init__ import ACCENT_COLOR
from core.handlers import (
    register_bot_event_handlers,
    register_playerok_event_handlers,
    register_playerok_routers,
    remove_bot_event_handlers,
    remove_playerok_event_handlers,
    remove_playerok_routers,
    call_bot_event,
    catch_up_init_events
)
from data import Data as data, SYSTEM_DATA
from core.configs import TEMP_DIR
from core.utils import install_requirements
from core import bootreport


logger = getLogger("universal.modules")

MODULES_DIR = "modules"
MODULES_TEMP_DIR = os.path.join(TEMP_DIR, "modules")
MODULES_BACKUP_DIR = os.path.join(TEMP_DIR, "modules_backup")
MODULE_CHECK_TIMEOUT = 60
REQUIREMENTS_TIMEOUT = 300
MODULE_EXTENSIONS = (".zip", ".rar")
MAX_MODULE_SIZE = 50 * 1024 * 1024
MAX_UNPACKED_SIZE = 300 * 1024 * 1024
MAX_NESTING = 5

JUNK_NAMES = {"__MACOSX", "__pycache__", ".git", ".idea", ".vscode", ".DS_Store", "Thumbs.db"}
_RAR_TOOL_ERRORS = tuple(e for e in (getattr(rarfile, "RarCannotExec", None),) if e)

LEGACY_API_DEADLINE: date | None = None # после этой даты плагины на PlayerokAPI 1.x (PLAYEROK_EVENT_HANDLERS) не загружаются


class ModuleImportError(Exception):
    """Ошибка импорта модуля с готовым к отправке пользователю текстом."""


@dataclass
class ModuleMeta:
    prefix: str
    version: str
    name: str
    description: str
    authors: str
    links: str
    group_access: bool = False # плагин разметил свои экраны с секретами и готов работать в доверенных группах

@dataclass
class Module:
    uuid: UUID
    enabled: bool
    meta: ModuleMeta
    bot_event_handlers: dict
    playerok_event_handlers: dict
    telegram_bot_routers: list
    _dir_name: str
    playerok_routers: list = field(default_factory=list)
    playerok_container: object = None


loaded_modules: list[Module] = []


def get_modules():
    """
    Возвращает загруженные модули.

    :return: Загруженные модули
    :rtype: `list` of `core.modules.Module`
    """
    return loaded_modules


def set_modules(modules: list[Module]):
    """
    Устанавливает загруженные модули.

    :param modules: Новые загруженные модули
    :type modules: `list` of `core.modules.Module`
    """
    global loaded_modules
    loaded_modules = modules


def get_module_by_uuid(module_uuid: UUID) -> Module | None:
    """ 
    Получает модуль по UUID.
    
    :param module_uuid: UUID модуля.
    :type module_uuid: `uuid.UUID`

    :return: Объект модуля.
    :rtype: `core.modules.Module` or `None`
    """
    try: return [module for module in loaded_modules if module.uuid == module_uuid][0]
    except: return None


class ModuleNotLoaded(Exception):
    def __init__(self, module_uuid):
        super().__init__(f"модуль {module_uuid} не найден — возможно, его удалили или бот уже перезапускался")


def _require_module(module_uuid: UUID) -> Module:
    module = get_module_by_uuid(module_uuid)
    if module is None:
        raise ModuleNotLoaded(module_uuid)
    return module


async def _enable_module(module: Module) -> None:
    global loaded_modules

    if module.enabled: # повторное включение удвоило бы хендлеры — покупатель получал бы всё дважды
        return
    container = _routers_container(module) if module.playerok_routers else None # раньше хендлеров: сломается — модуль не включится наполовину
    register_bot_event_handlers(module.bot_event_handlers)
    register_playerok_event_handlers(module.playerok_event_handlers)
    if container is not None:
        register_playerok_routers([container])

    module.enabled = True
    loaded_modules[loaded_modules.index(module)] = module

    handlers = module.bot_event_handlers.get("ON_MODULE_ENABLED", [])
    for handler in handlers:
        await call_bot_event("ON_MODULE_ENABLED", [module], handler)

    if module.enabled: # мог выключиться сам на проверке лицензии
        await catch_up_init_events(module.bot_event_handlers)


async def enable_module(module_uuid: UUID) -> bool:
    """
    Включает модуль и добавляет его хендлеры.

    :param module_uuid: UUID модуля.
    :type module_uuid: `uuid.UUID`

    :return: True, если модуль был включен. False, если не был включен.
    :rtype: `bool`
    """
    try:
        module = _require_module(module_uuid)
        await _enable_module(module)
        logger.info(f"Модуль {Fore.LIGHTWHITE_EX}{module.meta.name} {Fore.WHITE}включен")
        
        return True
    except Exception as e:
        logger.error(f"{Fore.LIGHTRED_EX}Ошибка при включении модуля {module_uuid}: {Fore.WHITE}{e}")
        return False


async def _disable_module(module: Module) -> None:
    global loaded_modules

    if not module.enabled:
        return
    remove_bot_event_handlers(module.bot_event_handlers)
    remove_playerok_event_handlers(module.playerok_event_handlers)
    if module.playerok_container is not None:
        remove_playerok_routers([module.playerok_container])

    module.enabled = False
    loaded_modules[loaded_modules.index(module)] = module

    handlers = module.bot_event_handlers.get("ON_MODULE_DISABLED", [])
    for handler in handlers:
        await call_bot_event("ON_MODULE_DISABLED", [module], handler)


async def disable_module(module_uuid: UUID) -> bool:
    """ 
    Выключает модуль и удаляет его хендлеры.
    
    :param module_uuid: UUID модуля.
    :type module_uuid: `uuid.UUID`

    :return: True, если модуль был выключен. False, если не был выключен.
    :rtype: `bool`
    """
    try:
        module = _require_module(module_uuid)
        await _disable_module(module)
        logger.info(f"Модуль {Fore.LIGHTWHITE_EX}{module.meta.name} {Fore.WHITE}выключен")
        
        return True
    except Exception as e:
        logger.error(f"{Fore.LIGHTRED_EX}Ошибка при выключении модуля {module_uuid}: {Fore.WHITE}{e}")
        return False


async def reload_module(module_uuid: str):
    """
    Перезагружает модуль (отгружает и импортирует снова).
    
    :param module_uuid: UUID модуля.
    :type module_uuid: `uuid.UUID`

    :return: True, если модуль был перезагружен. False, если не был перезагружен.
    :rtype: `bool`
    """
    try:
        module = _require_module(module_uuid)
        was_enabled = module.enabled
        await _disable_module(module) # старая версия гасит свои циклы до того, как появится новый код
        try:
            imported = _reimport(module._dir_name)
        except Exception:
            if was_enabled: # новый код не импортировался — возвращаем прежнюю версию
                await _enable_module(module)
            raise

        old_tg_routers = module.telegram_bot_routers
        module.meta = _meta_of(imported)
        module.bot_event_handlers = getattr(imported, "BOT_EVENT_HANDLERS", None) or {}
        module.playerok_event_handlers = getattr(imported, "PLAYEROK_EVENT_HANDLERS", None) or {}
        module.telegram_bot_routers = getattr(imported, "TELEGRAM_BOT_ROUTERS", None) or []
        module.playerok_routers = _playerok_routers_of(imported)
        module.playerok_container = None
        _reattach_telegram_routers(module, old_tg_routers)
        if was_enabled:
            await _enable_module(module)

        logger.info(f"Модуль {Fore.LIGHTWHITE_EX}{module.meta.name} {Fore.WHITE}перезагружен")
        return True
    except Exception as e:
        logger.error(f"{Fore.LIGHTRED_EX}Ошибка при перезагрузке модуля {module_uuid}: {Fore.WHITE}{e}")
        logger.debug(traceback.format_exc())
        return False


def _module_keys(stem: str) -> list[str]:
    name = f"{MODULES_DIR}.{stem}"
    return [key for key in list(sys.modules) if key == name or key.startswith(name + ".")]


def _reimport(stem: str):
    # подмодули тоже: иначе у модулей-пакетов «перезагрузка» оставляла старый код хендлеров
    old = {key: sys.modules.pop(key) for key in _module_keys(stem)}
    importlib.invalidate_caches()
    try:
        imported = importlib.import_module(f"{MODULES_DIR}.{stem}")
        _playerok_routers_of(imported)
        _meta_of(imported)
        return imported
    except BaseException:
        for key in _module_keys(stem):
            sys.modules.pop(key, None)
        sys.modules.update(old)
        raise


def _reattach_telegram_routers(module: Module, old_routers: list):
    # роутеры ТГ — объекты нового импорта: старые вынимаем вместе с обёртками, иначе кнопки плагина шли бы в старый код
    try:
        from tgbot.telegrambot import get_telegram_bot
        tgbot = get_telegram_bot()
    except Exception:
        tgbot = None
    if tgbot is not None: # ТГ-бот ещё не поднят — подключит роутеры сам при запуске
        tgbot.replace_module_routers(module, old_routers)


IGNORED_NAMES = {"__pycache__", "__init__.py"}


def _meta_of(module) -> ModuleMeta:
    return ModuleMeta(
        module.PREFIX,
        module.VERSION,
        module.NAME,
        module.DESCRIPTION,
        module.AUTHORS,
        module.LINKS,
        bool(getattr(module, "GROUP_ACCESS", False))
    )


def _import_module_object(stem: str) -> Module:
    module = importlib.import_module(f"{MODULES_DIR}.{stem}")
    return Module(
        uuid.uuid4(),
        enabled=False,
        meta=_meta_of(module),
        bot_event_handlers=getattr(module, "BOT_EVENT_HANDLERS", None) or {},
        playerok_event_handlers=getattr(module, "PLAYEROK_EVENT_HANDLERS", None) or {},
        telegram_bot_routers=getattr(module, "TELEGRAM_BOT_ROUTERS", None) or [],
        _dir_name=stem,
        playerok_routers=_playerok_routers_of(module)
    )


def _playerok_routers_of(module) -> list:
    routers = getattr(module, "PLAYEROK_ROUTERS", None) or []
    if not isinstance(routers, (list, tuple)):
        routers = [routers] # PLAYEROK_ROUTERS = router — прощаем, как и в aiogram-роутерах
    if not routers:
        return [] # старым плагинам код 2.0 не нужен
    from playerokapi.dispatcher import Router
    wrong = [r for r in routers if not isinstance(r, Router)]
    if wrong:
        raise TypeError(f"PLAYEROK_ROUTERS должен быть списком playerokapi.Router, а в нём: {', '.join(type(r).__name__ for r in wrong)}")
    return list(routers)


def _routers_container(module: Module):
    # роутеры модуля — под общим роутером: фильтр чёрного списка и отключение модуля разом, сами роутеры плагина не трогаем
    if module.playerok_container is None:
        from playerokapi.dispatcher import Router

        container = Router(name=f"module:{module._dir_name}")
        container.filter(lambda event: not event.__dict__.get("_blacklisted", False))
        for router in module.playerok_routers:
            if router.parent is not None:
                router.parent.remove_router(router)
            container.include_router(router)
        module.playerok_container = container
    return module.playerok_container


def _on_legacy_api(module: Module) -> bool:
    # сделки ядро раздаёт через NEW_DEAL — плагин с matches_item / observer уже написан под ядро 2.0
    if not module.playerok_event_handlers or module.playerok_routers:
        return False
    handlers = [handler for group in module.playerok_event_handlers.values() for handler in group]
    return not any(getattr(handler, "matches_item", None) or getattr(handler, "observer", False) for handler in handlers)


def _legacy_api_notice(names: list[str]) -> str:
    when = f"после {LEGACY_API_DEADLINE.strftime('%d.%m.%Y')}" if LEGACY_API_DEADLINE else "в одной из следующих версий бота"
    return (
        f"Плагины на старом API Playerok (1.x): {', '.join(names)}. "
        f"Они перестанут загружаться {when} — попросите разработчика обновить их под PlayerokAPI 2.0."
    )


def load_modules() -> list[Module]:
    """Загружает все модули из папки modules (папки с __init__.py и одиночные .py файлы)."""
    global loaded_modules

    modules = []
    seen_stems = set()
    os.makedirs(MODULES_DIR, exist_ok=True)

    # папки-модули грузим первыми: при коллизии имени (foo/ и foo.py) Python
    # всё равно импортирует пакет, поэтому за ним и закрепляем stem
    names = sorted(os.listdir(MODULES_DIR), key=lambda n: not os.path.isdir(os.path.join(MODULES_DIR, n)))
    for name in names:
        if name in IGNORED_NAMES or name.startswith("pyarmor_runtime_"):
            continue
        module_path = os.path.join(MODULES_DIR, name)

        if os.path.isdir(module_path) and "__init__.py" in os.listdir(module_path):
            stem = name
            requirements = os.path.join(module_path, "requirements.txt")
        elif os.path.isfile(module_path) and name.endswith(".py"):
            stem = name[:-3]
            requirements = os.path.join(MODULES_DIR, stem, "requirements.txt")
        else:
            continue

        if stem in seen_stems:
            logger.warning(
                f"{Fore.LIGHTYELLOW_EX}Пропускаю {name}: модуль с именем "
                f"{Fore.LIGHTWHITE_EX}{stem} {Fore.LIGHTYELLOW_EX}уже загружен"
            )
            continue

        try:
            if os.path.isfile(requirements):
                install_requirements(requirements)
            module = _import_module_object(stem)
            if LEGACY_API_DEADLINE and date.today() > LEGACY_API_DEADLINE and _on_legacy_api(module):
                text = (
                    f"Плагин {module.meta.name} написан под старый API Playerok (1.x), а с "
                    f"{LEGACY_API_DEADLINE.strftime('%d.%m.%Y')} такие плагины не загружаются. Попросите разработчика обновить его."
                )
                logger.error(f"{Fore.LIGHTRED_EX}{text}")
                bootreport.add_error(stem, "load", text, text)
                continue
            modules.append(module)
            seen_stems.add(stem)
        except:
            trace = traceback.format_exc()
            logger.error(
                f"{Fore.LIGHTRED_EX}Ошибка при загрузке модуля {name}: "
                f"{Fore.WHITE}{trace}"
            )
            bootreport.add_error(stem, "load", trace)

    legacy = [module.meta.name for module in modules if _on_legacy_api(module)]
    if legacy:
        notice = _legacy_api_notice(legacy)
        logger.warning(f"{Fore.LIGHTYELLOW_EX}{notice}")
        bootreport.add_note(notice)

    return modules


def _grant_write(path: str):
    try:
        os.chmod(path, os.stat(path).st_mode | stat.S_IRWXU)
    except Exception:
        pass


def _rm_error(func, path, exc):
    _grant_write(os.path.dirname(path))
    _grant_write(path)
    try:
        func(path)
    except Exception:
        pass


def _rmtree(path: str):
    if not os.path.exists(path):
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_rm_error)
    else:
        shutil.rmtree(path, onerror=_rm_error)


def _open_archive(path: str):
    if path.lower().endswith(".zip"):
        primary, fallback = zipfile.ZipFile, rarfile.RarFile
    else:
        primary, fallback = rarfile.RarFile, zipfile.ZipFile

    try:
        return primary(path)
    except Exception as e:
        primary_error = e

    try:
        return fallback(path)
    except Exception:
        pass

    if isinstance(primary_error, _RAR_TOOL_ERRORS):
        raise ModuleImportError(
            "❌ Не удалось открыть RAR — на устройстве нет утилиты <b>unrar</b>. "
            "Пришлите модуль архивом <b>.zip</b>"
        )
    raise ModuleImportError("❌ Не удалось открыть архив — файл битый или это не архив")


def _member_parts(name: str) -> list[str] | None:
    name = (name or "").replace("\\", "/")
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        return None

    parts = [p for p in name.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        return None
    if any(p in JUNK_NAMES or p.startswith("._") for p in parts):
        return None
    return parts


def _extract_archive(path: str, dest: str):
    with _open_archive(path) as archive:
        try:
            infos = archive.infolist()
        except Exception:
            raise ModuleImportError("❌ Не удалось прочитать архив — файл битый или защищён паролем")

        total = 0
        files = 0

        for info in infos:
            try:
                is_dir = info.is_dir()
            except Exception:
                is_dir = str(getattr(info, "filename", "")).endswith("/")
            if is_dir:
                continue

            parts = _member_parts(getattr(info, "filename", ""))
            if not parts:
                continue

            target = os.path.join(dest, *parts)
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with archive.open(info) as src, open(target, "wb") as out:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_UNPACKED_SIZE:
                            raise ModuleImportError(
                                f"❌ Содержимое архива слишком большое "
                                f"(максимум {MAX_UNPACKED_SIZE // 1024 // 1024} МБ в распакованном виде)"
                            )
                        out.write(chunk)
            except ModuleImportError:
                raise
            except Exception as e:
                if isinstance(e, _RAR_TOOL_ERRORS):
                    raise ModuleImportError(
                        "❌ Не удалось распаковать RAR — на устройстве нет утилиты <b>unrar</b>. "
                        "Пришлите модуль архивом <b>.zip</b>"
                    )
                raise ModuleImportError(
                    f"❌ Не удалось распаковать архив: <blockquote>{html.escape(str(e))}</blockquote>"
                )
            files += 1

        if not files:
            raise ModuleImportError("❌ В архиве нет файлов")


def _find_module_roots(path: str, depth: int = 0) -> list[str]:
    if os.path.isfile(os.path.join(path, "__init__.py")):
        return [path]

    dirs = sorted(
        os.path.join(path, name) for name in os.listdir(path)
        if os.path.isdir(os.path.join(path, name))
    )
    roots = [d for d in dirs if os.path.isfile(os.path.join(d, "__init__.py"))]

    if not roots and len(dirs) == 1 and depth < MAX_NESTING:
        return _find_module_roots(dirs[0], depth + 1)
    return roots


def _safe_module_name(source: str) -> str:
    name = os.path.splitext(os.path.basename(source.replace("\\", "/").rstrip("/")))[0]
    name = re.sub(r"[^0-9A-Za-z_]+", "_", name).strip("_")

    stripped = re.sub(r"_[vV]?\d+(?:_\d+)+$", "", name)
    if stripped:
        name = stripped

    if not name:
        return f"module_{uuid.uuid4().hex[:8]}"
    if name[0].isdigit():
        return f"module_{name}"
    return name


def prepare_module_import_dir(user_id: int | str) -> str:
    """
    Готовит чистую папку под присланный пользователем архив с модулем.

    :param user_id: ID пользователя Telegram, который прислал архив.
    :type user_id: `int` or `str`

    :return: Путь к папке.
    :rtype: `str`
    """
    path = os.path.join(MODULES_TEMP_DIR, str(user_id))
    _rmtree(path)
    os.makedirs(path, exist_ok=True)
    return path


def clear_module_import_dir(user_id: int | str):
    """
    Удаляет папку с присланным пользователем архивом.

    :param user_id: ID пользователя Telegram, который прислал архив.
    :type user_id: `int` or `str`
    """
    _rmtree(os.path.join(MODULES_TEMP_DIR, str(user_id)))


MODULE_DATA_DIRS = ("module_data", "module_settings")


def module_name_exists(name: str) -> bool:
    return os.path.isdir(os.path.join(MODULES_DIR, name)) or os.path.isfile(os.path.join(MODULES_DIR, f"{name}.py"))


def _free_module_name(base: str) -> str:
    n = 2
    while True:
        candidate = f"{base}_{n}"
        if not module_name_exists(candidate):
            return candidate
        n += 1


def _remove_stray_py(name: str):
    stray_py = os.path.join(MODULES_DIR, f"{name}.py")
    if os.path.isfile(stray_py):
        try:
            os.remove(stray_py)
        except Exception:
            raise ModuleImportError(
                f"❌ Не удалось заменить старую версию модуля <b>{name}</b> — файл занят или нет прав на запись"
            )


def stage_archive_modules(path: str, stage: str) -> list[dict]:
    if not path.lower().endswith(MODULE_EXTENSIONS):
        raise ModuleImportError("❌ Нужен архив в формате <b>.zip</b> или <b>.rar</b>")

    os.makedirs(MODULES_DIR, exist_ok=True)
    _rmtree(stage)
    os.makedirs(stage, exist_ok=True)

    _extract_archive(path, stage)

    roots = _find_module_roots(stage)
    if not roots:
        raise ModuleImportError(
            "❌ В архиве не найден модуль — внутри должна быть папка с файлом <code>__init__.py</code>"
        )

    found = []
    used = set()
    for root in roots:
        base = _safe_module_name(path if root == stage else root)
        name, n = base, 2
        while name in used:
            name = f"{base}_{n}"
            n += 1
        used.add(name)
        found.append({"name": name, "source": root, "is_py": False, "exists": module_name_exists(name)})
    return found


def stage_single_py_module(path: str, stage: str) -> list[dict]:
    if not path.lower().endswith(".py"):
        raise ModuleImportError("❌ Нужен файл в формате <b>.py</b>")

    os.makedirs(MODULES_DIR, exist_ok=True)
    _rmtree(stage)
    os.makedirs(stage, exist_ok=True)

    name = _safe_module_name(path)
    dst = os.path.join(stage, f"{name}.py")
    shutil.move(path, dst)
    return [{"name": name, "source": dst, "is_py": True, "exists": module_name_exists(name)}]


def _place_folder_replace(source: str, name: str) -> str:
    dest = os.path.join(MODULES_DIR, name)
    _remove_stray_py(name)
    if not os.path.exists(dest):
        shutil.move(source, dest)
        return name

    backup = os.path.join(MODULES_DIR, f".{name}.bak_import")
    _rmtree(backup)
    os.rename(dest, backup)
    try:
        shutil.move(source, dest)
    except Exception:
        _rmtree(dest)
        os.rename(backup, dest)
        raise ModuleImportError(
            f"❌ Не удалось заменить модуль <b>{name}</b> — старая версия восстановлена"
        )
    _rmtree(backup)
    return name


def _place_folder_merge(source: str, name: str) -> str:
    dest = os.path.join(MODULES_DIR, name)
    _remove_stray_py(name)
    os.makedirs(dest, exist_ok=True)
    try:
        for root, _, files in os.walk(source):
            for file in files:
                src_file = os.path.join(root, file)
                rel = os.path.relpath(src_file, source)
                if rel.replace("\\", "/").split("/")[0] in MODULE_DATA_DIRS:
                    continue
                dst_file = os.path.join(dest, rel)
                os.makedirs(os.path.dirname(dst_file), exist_ok=True)
                shutil.copy2(src_file, dst_file)
    except Exception:
        raise ModuleImportError(
            f"❌ Не удалось обновить модуль <b>{name}</b> — файл занят или нет прав на запись"
        )
    return name


def _place_py(source: str, name: str, wipe_folder: bool) -> str:
    dest = os.path.join(MODULES_DIR, f"{name}.py")
    if wipe_folder:
        _rmtree(os.path.join(MODULES_DIR, name))
    if os.path.isfile(dest):
        try:
            os.remove(dest)
        except Exception:
            raise ModuleImportError(
                f"❌ Не удалось заменить старую версию модуля <b>{name}</b> — файл занят или нет прав на запись"
            )
    shutil.move(source, dest)
    return name


def install_staged_module(mod: dict, action: str) -> str:
    name, source, is_py = mod["name"], mod["source"], mod["is_py"]

    if action == "duplicate":
        name = _free_module_name(name)
        return _place_py(source, name, True) if is_py else _place_folder_replace(source, name)

    if module_name_exists(name):
        # бэкап последней рабочей версии не перетираем — иначе откат вернул бы прошлую сломанную
        if not has_module_backup(name):
            backup_module(name, with_data=action != "merge")
    else:
        drop_module_backup(name)
        set_module_disabled(name, False)

    if is_py:
        return _place_py(source, name, action != "merge")

    if action == "merge":
        return _place_folder_merge(source, name)
    return _place_folder_replace(source, name)


def _module_paths(name: str) -> list[str]:
    paths = (os.path.join(MODULES_DIR, name), os.path.join(MODULES_DIR, f"{name}.py"))
    return [path for path in paths if os.path.exists(path)]


def backup_module(name: str, with_data: bool = True):
    # при слиянии данные модуля не трогаются — их не копируем, чтобы откат не вернул устаревшие
    ignore = ("__pycache__",) if with_data else ("__pycache__", *MODULE_DATA_DIRS)
    dest = os.path.join(MODULES_BACKUP_DIR, name)
    _rmtree(dest)
    os.makedirs(dest, exist_ok=True)
    for path in _module_paths(name):
        target = os.path.join(dest, os.path.basename(path))
        if os.path.isdir(path):
            shutil.copytree(path, target, ignore=shutil.ignore_patterns(*ignore))
        else:
            shutil.copy2(path, target)


def has_module_backup(name: str) -> bool:
    return os.path.isdir(os.path.join(MODULES_BACKUP_DIR, name))


def drop_module_backup(name: str):
    _rmtree(os.path.join(MODULES_BACKUP_DIR, name))


def remove_module(name: str):
    _rmtree(os.path.join(MODULES_DIR, name))
    py = os.path.join(MODULES_DIR, f"{name}.py")
    if os.path.isfile(py):
        os.remove(py)
    set_module_disabled(name, False)


def restore_module_backup(name: str):
    backup = os.path.join(MODULES_BACKUP_DIR, name)
    if not os.path.isdir(backup):
        raise ModuleImportError(f"❌ Прежняя версия модуля <b>{name}</b> не сохранилась — установите её заново")
    # текущую версию сначала отодвигаем целиком: если что-то пойдёт не так, модуль не останется без файлов
    aside = os.path.join(MODULES_BACKUP_DIR, f".{name}.rollback")
    _rmtree(aside)
    os.makedirs(aside, exist_ok=True)
    try:
        for path in _module_paths(name):
            shutil.move(path, os.path.join(aside, os.path.basename(path)))
    except Exception:
        for item in os.listdir(aside):
            shutil.move(os.path.join(aside, item), os.path.join(MODULES_DIR, item))
        raise ModuleImportError(f"❌ Не удалось откатить модуль <b>{name}</b> — файлы заняты или нет прав на запись")

    for item in os.listdir(backup):
        target = os.path.join(MODULES_DIR, item)
        shutil.move(os.path.join(backup, item), target)
        current = os.path.join(aside, item)
        if os.path.isdir(target) and os.path.isdir(current):
            for data_dir in MODULE_DATA_DIRS: # данные, накопленные живым ботом, сохраняем
                if not os.path.exists(os.path.join(target, data_dir)) and os.path.exists(os.path.join(current, data_dir)):
                    shutil.move(os.path.join(current, data_dir), os.path.join(target, data_dir))
    _rmtree(aside)
    _rmtree(backup)


# импортируем в отдельном процессе: ошибку видно сразу, а живой бот не задет кодом нового модуля
_CHECK_SCRIPT = (
    "import os, sys, importlib, traceback\n"
    "sys.path.insert(0, os.getcwd())\n"
    "name = sys.argv[1]\n"
    "try:\n"
    "    module = importlib.import_module(f'modules.{name}')\n"
    "    for field in ('PREFIX', 'VERSION', 'NAME', 'DESCRIPTION', 'AUTHORS', 'LINKS'):\n"
    "        if not hasattr(module, field):\n"
    "            raise AttributeError(f\"module 'modules.{name}' has no attribute '{field}'\")\n"
    "except BaseException:\n"
    "    traceback.print_exc()\n"
    "    sys.stderr.flush()\n"
    "    os._exit(1)\n"
    "os._exit(0)\n"
)


def check_module_import(name: str, timeout: int = MODULE_CHECK_TIMEOUT) -> tuple[str, str]:
    requirements = os.path.join(MODULES_DIR, name, "requirements.txt")
    if os.path.isfile(requirements):
        install_requirements(requirements, timeout=REQUIREMENTS_TIMEOUT) # без сети pip иначе висит бесконечно

    try:
        result = subprocess.run(
            [sys.executable, "-c", _CHECK_SCRIPT, name],
            cwd=os.getcwd(),
            capture_output=True,
            stdin=subprocess.DEVNULL, # input() в модуле не должен ждать консоль бота
            timeout=timeout,
            env=dict(os.environ, PYTHONIOENCODING="utf-8")
        )
    except subprocess.TimeoutExpired:
        return "timeout", ""
    except Exception as e:
        logger.error(f"Не удалось проверить модуль {name}: {e}")
        return "timeout", ""

    if result.returncode == 0:
        return "ok", ""
    output = result.stderr.decode("utf-8", "replace")
    start = output.rfind("Traceback (most recent call last):")
    return "error", (output[start:] if start != -1 else output[-4000:]).strip()


def check_installed_modules(names: list[str]) -> list[dict]:
    results = []
    for name in names:
        status, trace = check_module_import(name)
        if status == "ok": # при таймауте бэкап держим — после перезагрузки откат ещё может понадобиться
            drop_module_backup(name)
        results.append({
            "name": name,
            "status": status,
            "trace": trace,
            "has_backup": has_module_backup(name)
        })
    return results


def get_disabled_modules() -> list[str]:
    return list(data.get("disabled_modules", SYSTEM_DATA) or [])


def set_module_disabled(name: str, disabled: bool):
    # только по воле юзера: самовыключение плагина по лицензии сюда не пишется
    with data.edit("disabled_modules", SYSTEM_DATA) as names:
        if disabled and name not in names:
            names.append(name)
        elif not disabled:
            names[:] = [n for n in names if n != name]


async def connect_modules(modules: list[Module]):
    """
    Подключает загруженные модули.
    
    :param modules: Загруженные модули
    :type modules: `list` of `core.modules.Module`
    """
    global loaded_modules

    disabled = get_disabled_modules()
    for module in modules:
        if module._dir_name in disabled:
            logger.info(f"Модуль {Fore.LIGHTWHITE_EX}{module.meta.name} {Fore.WHITE}выключен в настройках — не подключаю")
            continue
        try:
            await _enable_module(module)
        except Exception as e:
            trace = traceback.format_exc()
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при подключении модуля {module.meta.name}: {Fore.WHITE}{trace}")
            bootreport.add_error(module._dir_name, "start", trace)
    
    _log_modules_table(modules, disabled)


def _log_modules_table(modules: list[Module], disabled: list[str]):
    from core.console import log_table

    rows = []
    for module in modules:
        name = re.sub(r"\s*(?:\x1b\[[0-9;]*m)*·.*$", "", module.meta.prefix or "") or module.meta.name # имя в цвете модуля
        if module.enabled:
            status = f"{Fore.GREEN}● подключён"
        elif module._dir_name in disabled:
            status = f"{Fore.LIGHTBLACK_EX}○ выключен вами"
        else:
            status = f"{Fore.LIGHTRED_EX}■ выключился при запуске"
        rows.append([f"{Style.BRIGHT}{name}", module.meta.version, status])
    for error in bootreport.get_errors():
        if error["stage"] == "load":
            rows.append([f"{Style.BRIGHT}{error['module']}", "—", f"{Fore.LIGHTRED_EX}■ ошибка загрузки"])

    if rows:
        log_table(logger, f"🔌 Модули · {len(rows)}", ["Модуль", "Версия", "Статус"], rows)