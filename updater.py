import os
import time
import requests
import zipfile
import io
import shutil
import asyncio
import threading
from colorama import Fore
from logging import getLogger
from packaging.version import Version, InvalidVersion

from tgbot.telegrambot import (
    get_telegram_bot as tgbot, 
    get_telegram_bot_loop as tgbot_loop
)
from tgbot.templates import (
    new_release_text, 
    new_release_kb
)
from tgbot.helpful import broadcast
from settings import Settings as sett

from __init__ import VERSION
from core.utils import restart
from core.bootreport import set_marker


REPO = "alleexxeeyy/playerok-universal"
logger = getLogger("universal.updater")

latest_release = None

UPDATE_DIR = ".temp_update"
BACKUP_DIR = ".update_backup"
# настройки, данные и модули пользователя обновление не трогает, даже если такие папки появятся в архиве
KEEP = {"bot_settings", "bot_data", "modules", "modules_off", "modules_clients", "logs", ".git", ".private.git", ".claude", UPDATE_DIR, BACKUP_DIR}
_install_lock = threading.Lock()
_notified_tag = None

releases_cache = []
releases_cache_at = 0.0
RELEASES_TTL = 300


def get_cached_releases(force=False):
    """Список релизов с GitHub с кэшем — для экрана истории обновлений."""
    global releases_cache, releases_cache_at

    if not force and releases_cache and time.time() - releases_cache_at < RELEASES_TTL:
        return releases_cache

    releases_cache = get_releases()
    releases_cache_at = time.time()
    return releases_cache



def get_releases():
    response = requests.get(f"https://api.github.com/repos/{REPO}/releases", timeout=5)
    response.raise_for_status()
    
    if response.status_code != 200:
        raise Exception(f"Ошибка запроса к GitHub API: {response.status_code}")
    
    return response.json()


def release_version(release: dict) -> Version | None:
    try: return Version(str(release.get("tag_name")))
    except (InvalidVersion, TypeError): return None


def get_latest_release(releases):
    # черновики, тестовые сборки и теги не по формату версии не ставим
    latest = None
    latest_rel = None
    
    for rel in releases:
        version = release_version(rel)
        if version is None or version.is_prerelease or rel.get("draft") or rel.get("prerelease"):
            continue
        if latest is None or version > latest:
            latest = version
            latest_rel = rel
    
    return latest_rel


def download_update(release_info: dict) -> bytes:
    zip_url = release_info['zipball_url']
    zip_response = requests.get(zip_url, timeout=(10, 180))
    
    if zip_response.status_code != 200:
        raise Exception(f"Ошибка при скачивании архива обновления: {zip_response.status_code}")
    if not zip_response.content:
        raise Exception("Архив обновления пустой")
    
    return zip_response.content


def _archive_files(archive_root: str) -> list[str]:
    files = []
    for root, dirs, names in os.walk(archive_root):
        rel_root = os.path.relpath(root, archive_root)
        dirs[:] = [d for d in dirs if d != "__pycache__" and not (rel_root == "." and d.lower() in KEEP)] # на Windows Modules и modules — одна папка
        files += [os.path.normpath(os.path.join(rel_root, name)) for name in names if not (rel_root == "." and name.lower() in KEEP)]
    return files


def _stale_code_files(new_files: list[str]) -> list[str]:
    # .py, которых нет в новой версии: иначе старый файл подхватится при импорте пакета и сломает запуск
    new = {os.path.normcase(f) for f in new_files} # на Windows регистр в именах не различается
    code_dirs = {f.split(os.sep)[0] for f in new_files if os.sep in f and f.endswith(".py")}
    stale = []
    for top in sorted(code_dirs):
        for root, dirs, names in os.walk(top):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            stale += [rel for rel in (os.path.normpath(os.path.join(root, n)) for n in names if n.endswith(".py")) if os.path.normcase(rel) not in new]
    return stale


def _rollback(done: list[tuple[str, str | None]]) -> bool:
    ok = True
    for rel, backup in reversed(done):
        try:
            if backup:
                os.makedirs(os.path.dirname(rel) or ".", exist_ok=True)
                shutil.copy2(backup, rel)
            elif os.path.isfile(rel):
                os.remove(rel)
        except Exception as e:
            ok = False
            logger.error(f"{Fore.LIGHTRED_EX}Не удалось вернуть файл {rel}: {Fore.WHITE}{e}")
    return ok


def install_update(release_info: dict, content: bytes) -> bool:
    if not _install_lock.acquire(blocking=False): # двойное нажатие «Установить» — два потока затёрли бы друг другу файлы
        raise Exception("Обновление уже устанавливается")
    keep_backup = False
    shutil.rmtree(UPDATE_DIR, ignore_errors=True)
    shutil.rmtree(BACKUP_DIR, ignore_errors=True)
    try:
        with zipfile.ZipFile(io.BytesIO(content), 'r') as zip_ref:
            zip_ref.extractall(UPDATE_DIR)

        roots = [d for d in os.listdir(UPDATE_DIR) if os.path.isdir(os.path.join(UPDATE_DIR, d))]
        if len(roots) != 1:
            raise Exception("В архиве нет корневой папки!")
        archive_root = os.path.join(UPDATE_DIR, roots[0])
        if not all(os.path.isfile(os.path.join(archive_root, f)) for f in ("bot.py", "__init__.py")):
            raise Exception("В архиве нет файлов бота")

        files = _archive_files(archive_root)
        stale = _stale_code_files(files)
        removed = set(stale)
        done = [] # что уже заменено — при сбое возвращаем как было, чтобы не остаться с половиной новой версии
        try:
            for rel in files + stale:
                backup = None
                if os.path.isfile(rel):
                    backup = os.path.join(BACKUP_DIR, rel)
                    os.makedirs(os.path.dirname(backup), exist_ok=True)
                    shutil.copy2(rel, backup)
                done.append((rel, backup))
                if rel in removed:
                    os.remove(rel)
                else:
                    os.makedirs(os.path.dirname(rel) or ".", exist_ok=True)
                    shutil.copy2(os.path.join(archive_root, rel), rel)
        except BaseException:
            if not _rollback(done):
                keep_backup = True
                logger.error(f"{Fore.LIGHTRED_EX}Часть файлов вернуть не удалось — их прошлая версия лежит в папке {Fore.WHITE}{os.path.abspath(BACKUP_DIR)}")
            raise
        if stale:
            logger.info(f"Удалены файлы прошлой версии: {Fore.LIGHTWHITE_EX}{', '.join(stale)}")
        return True
    finally:
        shutil.rmtree(UPDATE_DIR, ignore_errors=True)
        if not keep_backup:
            shutil.rmtree(BACKUP_DIR, ignore_errors=True)
        _install_lock.release()


def check_for_updates():
    try:
        global latest_release, _notified_tag
        releases = get_releases()
        latest_release = get_latest_release(releases)
        versions = [release.get("tag_name") for release in releases]
        
        if latest_release is None:
            logger.info("В репозитории нет релизов, которые можно установить")
            return
        _notified_tag = latest_release["tag_name"] # о версии, показанной при запуске, в ТГ отдельно не пишем

        if VERSION not in versions:
            logger.info(f"Вашей версии {Fore.LIGHTWHITE_EX}{VERSION} {Fore.WHITE}нету в релизах репозитория. Последняя версия: {Fore.LIGHTWHITE_EX}{latest_release['tag_name']}")
            return
        
        elif Version(VERSION) == Version(latest_release["tag_name"]):
            logger.info(f"У вас установлена последняя версия: {Fore.LIGHTWHITE_EX}{VERSION}")
            return
        
        elif Version(VERSION) < Version(latest_release["tag_name"]):
            logger.info(f"{Fore.YELLOW}Доступна новая версия: {Fore.LIGHTWHITE_EX}{latest_release['tag_name']}")
            
            config = sett.get("config")
            if not config["updates"]["auto_update"]:
                logger.info(f"{Fore.WHITE}Пропускаю установку обновления, согласно настройкам конфига")
                return
            
            logger.info(f"Загружаю обновление {latest_release['tag_name']}...")
            bytes = download_update(latest_release)
            if not bytes:
                return
            
            logger.info(f"Устанавливаю обновление {latest_release['tag_name']}...")
            if install_update(latest_release, bytes):
                logger.info(f"{Fore.YELLOW}Обновление {Fore.LIGHTWHITE_EX}{latest_release['tag_name']} {Fore.YELLOW}было успешно установлено.")
                set_marker("update")
                restart()
    except Exception as e:
        logger.error(f"{Fore.LIGHTRED_EX}Ошибка при обновлении: {Fore.WHITE}{e}")


def _mark_notified(future, tag: str):
    global _notified_tag
    try:
        if future.result():
            _notified_tag = tag
    except Exception as e:
        logger.debug(f"Не удалось разослать уведомление о релизе {tag}: {e}")


async def check_new_releases_task(interval=180):
    global latest_release, _notified_tag
    while True:
        await asyncio.sleep(interval)
        try:
            release = get_latest_release(await asyncio.to_thread(get_releases))
            if release is None or Version(VERSION) >= release_version(release):
                continue
            tag = release["tag_name"]
            if tag == _notified_tag: # о релизе пишем один раз, а не после каждой проверки
                continue

            latest_release = release

            config = sett.get("config")
            if not config["updates"]["notify"]:
                _notified_tag = tag
                continue

            future = asyncio.run_coroutine_threadsafe(
                broadcast(tgbot().bot, config["telegram"]["bot"]["signed_users"], new_release_text(release), new_release_kb()),
                tgbot_loop()
            )
            future.add_done_callback(lambda f, tag=tag: _mark_notified(f, tag)) # не дошло ни до кого — попробуем при следующей проверке
        except Exception as e:
            logger.debug(f"Не удалось проверить новые релизы: {e}")
