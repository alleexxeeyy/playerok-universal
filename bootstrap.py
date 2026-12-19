# только стандартная библиотека: запускается до импорта зависимостей, которые, возможно, ещё не установлены
import os
import re
import sys
import signal
import platform
import importlib
import subprocess
from importlib import metadata


ROOT = os.path.dirname(os.path.abspath(__file__))
REQUIREMENTS = os.path.join(ROOT, "requirements.txt")
PIP_TIMEOUT = 900
SUPERVISED_ENV = "UNIVERSAL_SUPERVISED"
RESTART_CODE = 75 # не менять: его ждёт уже запущенный надзиратель прошлой версии

_LINE_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*([^;]*?)\s*(?:;\s*(.*))?$")
_MARKER_RE = re.compile(r"""^\s*(sys_platform|platform_system|os_name|python_version)\s*(==|!=|>=|<=|>|<)\s*["']([^"']*)["']\s*$""")
_CLAUSE_RE = re.compile(r"^(===|==|!=|~=|>=|<=|>|<)\s*(\S+)$")


def _marker_applies(marker: str) -> bool | None:
    # None — условие не разобрали: такую строку не проверяем, пусть решает pip
    if not marker:
        return True
    values = {"sys_platform": sys.platform, "platform_system": platform.system(), "os_name": os.name}
    for part in re.split(r"\s+and\s+", marker.strip()):
        match = _MARKER_RE.match(part)
        if not match:
            return None
        name, op, value = match.groups()
        if name == "python_version":
            ok = _clause_ok(f"{sys.version_info[0]}.{sys.version_info[1]}", op + value)
        elif op in ("==", "!="):
            ok = (values[name] == value) == (op == "==")
        else:
            return None
        if not ok:
            return False
    return True


def _release(version: str) -> tuple[int, ...]:
    numbers = []
    for part in version.split("."):
        match = re.match(r"\d+", part)
        if not match:
            break
        numbers.append(int(match.group()))
        if match.group() != part:
            break
    return tuple(numbers)


def _compare(a: tuple, b: tuple) -> int:
    size = max(len(a), len(b))
    a, b = a + (0,) * (size - len(a)), b + (0,) * (size - len(b))
    return (a > b) - (a < b)


def _clause_ok(installed: str, clause: str) -> bool:
    match = _CLAUSE_RE.match(clause.strip())
    if not match:
        return True
    op, wanted = match.groups()
    if op == "===":
        return installed == wanted
    if wanted.endswith(".*") and op in ("==", "!="):
        prefix = _release(wanted[:-2])
        equal = _release(installed)[:len(prefix)] == prefix
        return equal if op == "==" else not equal
    cmp = _compare(_release(installed), _release(wanted))
    if op == "~=":
        upper = _release(wanted)[:-1]
        return cmp >= 0 and _release(installed)[:len(upper)] == upper
    return {"==": cmp == 0, "!=": cmp != 0, ">=": cmp >= 0, "<=": cmp <= 0, ">": cmp > 0, "<": cmp < 0}[op]


def _installed_version(name: str) -> str | None:
    for candidate in dict.fromkeys((name, name.replace("-", "_"), name.replace("_", "-"), name.lower())):
        try:
            return metadata.version(candidate)
        except metadata.PackageNotFoundError:
            continue
    return None


def requirement_problem(line: str, absent_only: bool = False) -> str | None:
    line = line.split(" #", 1)[0].strip()
    if not line or line.startswith(("#", "-")):
        return None
    match = _LINE_RE.match(line)
    if not match:
        return None
    name, spec, marker = match.groups()
    if _marker_applies(marker or "") is not True:
        return None
    installed = _installed_version(name)
    if installed is None:
        return f"{name} не установлен"
    if absent_only:
        return None
    for clause in filter(None, (c.strip() for c in (spec or "").split(","))):
        if not _clause_ok(installed, clause):
            return f"{name} {installed}, нужен {spec}"
    return None


def missing_requirements(path: str = REQUIREMENTS, absent_only: bool = False) -> list[str]:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [problem for problem in (requirement_problem(line, absent_only) for line in f) if problem]


def install_requirements(path: str = REQUIREMENTS, timeout: int | None = PIP_TIMEOUT) -> bool:
    if not missing_requirements(path):
        return True
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-r", path], timeout=timeout)
    importlib.invalidate_caches()
    return not missing_requirements(path)


def ensure_requirements(path: str = REQUIREMENTS) -> bool:
    problems = missing_requirements(path)
    if not problems:
        return True
    print(f"Устанавливаю зависимости бота ({'; '.join(problems[:5])}{'...' if len(problems) > 5 else ''}), это может занять пару минут...", flush=True)
    try:
        if install_requirements(path):
            return True
    except Exception as e:
        print(f"Не удалось установить зависимости: {e}", flush=True)
    if not missing_requirements(path, absent_only=True): # всё стоит, только версии другие — например, нет интернета
        print("Продолжаю запуск с уже установленными версиями библиотек", flush=True)
        return True
    print(f"Установите их вручную командой: \"{sys.executable}\" -m pip install -r \"{path}\"", flush=True)
    return False


def supervise() -> int | None:
    # на Windows os.execv не подменяет процесс, а запускает новый рядом: start.bat видит выход и встаёт на pause посреди лога.
    # Поэтому бот работает дочерним процессом, а этот, лёгкий, запускает его заново, когда тот выходит с RESTART_CODE
    if sys.platform != "win32" or os.environ.get(SUPERVISED_ENV):
        return None
    args = [sys.executable] + (getattr(sys, "orig_argv", None) or [sys.executable] + sys.argv)[1:]
    env = dict(os.environ, **{SUPERVISED_ENV: "1"})
    stopping = []
    # Ctrl + C получает и сам бот — надзиратель только запоминает его и ждёт, пока бот закроется
    previous = signal.signal(signal.SIGINT, lambda *args: stopping.append(True))
    try:
        while True:
            try:
                process = subprocess.Popen(args, env=env)
            except OSError:
                return None # не вышло — бот запустится прямо в этом процессе, как раньше
            code = process.wait()
            if code != RESTART_CODE or stopping:
                return code - (1 << 32) if code >= (1 << 31) else code # Windows отдаёт беззнаковый (Ctrl+C — 0xC000013A), sys.exit ждёт int32
    finally:
        signal.signal(signal.SIGINT, previous)
