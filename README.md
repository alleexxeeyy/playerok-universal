# Playerok Universal
[![telegram](https://img.shields.io/badge/telegram-%D0%BA%D0%B0%D0%BD%D0%B0%D0%BB-blue?style=for-the-badge&logo=telegram)](https://t.me/friedplayerok)
[![plugins](https://img.shields.io/badge/%F0%9F%A7%A9%20%D0%BF%D0%BB%D0%B0%D0%B3%D0%B8%D0%BD%D1%8B-%D0%B1%D0%BE%D1%82%D0%B0-green?style=for-the-badge)](https://t.me/friedshopbot)
[![python](https://img.shields.io/badge/python-3.12.x-yellow?style=for-the-badge&logo=python&link=https%3A%2F%2Fimg.shields.io%2Fbadge%2Ftelegram-%25D0%25BA%25D0%25B0%25D0%25BD%25D0%25B0%25D0%25BB-blue%3Fstyle%3Dfor-the-badge%26logo%3Dtelegram)](https://www.python.org/downloads/release/python-3119/)
[![stars](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fapi.github.com%2Frepos%2Falleexxeeyy%2Fplayerok-universal&query=%24.stargazers_count&style=for-the-badge&label=stars&color=43d433&logo=github)](https://github.com/alleexxeeyy/playerok-universal/stargazers)
[![forks](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fapi.github.com%2Frepos%2Falleexxeeyy%2Fplayerok-universal&query=%24.forks_count&style=for-the-badge&label=forks&color=%236c70e6&logo=github)](https://github.com/alleexxeeyy/playerok-universal/forks)

Многофункциональный бот-помощник для Playerok 🤖🟦

---

## 🗺️ Навигация
- **[Функционал](#-функционал)**
- **[Установка](#%EF%B8%8F-установка)**
  - **[Windows](#-windows)**
  - **[macOS](#-macos)**
  - **[Linux](#%EF%B8%8F-linux-ubuntu)**
  - **[🌐 Cloudflare Workers](#-блокировка-telegram-используйте-cloudflare-workers)**
- **[Для разработчиков](#-для-разработчиков)**
- **[Ссылки](#-полезные-ссылки)**

## ⚙️ Функционал

### 🤖 Полное управление в Telegram боте
- **🎪 Удобное и понятное меню** (разделы сворачиваются нажатием на заголовок)
- **👥 Работа в группах** (доступ участникам закрытой группы, права по разделам)
- **🔕 Отключение запросов доступа** (незнакомцам бот отвечает отказом)
- **💬 Просмотр чатов** (отправка, чтение сообщений...)
- **🖼️ Отправка изображений** в чаты
- **🌟 Просмотр отзывов** (с фильтрами)
- **📋 Управление сделками** (возвраты и подтверждения с защитой от случайного нажатия, проблемы...)
- **🛍️ Управление товарами** (публикация, поднятие...)
- **🛠️ Настройка конфигов**
- **📊 Просмотр статистики** (за 24 часа, неделю, месяц и всё время)
- **👤 Просмотр профиля** (вся подробнейшая информация)
- **🗒️ Просмотр логов** из консоли
- **🔔 Уведомления о событиях** (новые сообщения, продажи...)
- **⚡ Быстрые ответы** (сообщения по нажатию одной кнопки)
- и многое другое...

### ✨ Широкие возможности
- **⚙️ Настройка прямо в Telegram** (в консоли — только токен бота)
- **🩺 Починка без консоли** (бот сам сообщает о проблеме и запускается после исправления)
- **🍪 Сессия Playerok продлевается сама** (куки не устаревают, пока вы не вышли из аккаунта на сайте)
- **⚡ Движок на PlayerokAPI 2.0** (сам переподключается и добирает пропущенные сообщения)
- **🧩 Система модулей** (плагины, подключаемые к боту)
- **🟢 Вечный онлайн на сайте**
- **🎈 Сообщения на события** (приветственное, новая продажа...)
- **❗ Собственные команды**
- **🚀 Авто-выдача товаров** (поштучная и сообщением, без двойной выдачи при сбоях сети)
- **⬆️ Авто-поднятие товаров**
- **♻️ Восстановление товаров** (проданные и истёкшие)
- **☑️ Авто-подтверждение сделок**
- **🔗 Привязка товаров по ссылке** (вместо ключевых фраз)
- **💸 Авто-вывод средств** 
- **🚫 Чёрный список покупателей**
- **🌐 Подключение прокси** 
- и многое другое...

## ⬇️ Установка

### 🔷 Windows
1. Установите **Python версии 3.12.x** (на других версиях работа бота не гарантируется), перейдя по ссылке https://www.python.org/downloads/release/python-31210/ (при установке нажмите на пункт `Add to PATH`).
2. Скачайте [последнюю Release версию](https://github.com/alleexxeeyy/playerok-universal/releases/latest) и распакуйте в любое удобное для вас место.
3. Откройте `install.bat` и дождитесь установки всех необходимых зависимостей, а после закройте окно.
4. Чтобы запустить бота, откройте запускатор `start.bat`.
5. После первого запуска следуйте действиям в консоли.

[Возникли проблемы с установкой? Нажми на меня](https://devfried.com/docs/faq/)

### 🍎 macOS
1. Установите **Python версии 3.12.x** с [официального сайта](https://www.python.org/downloads/release/python-31210/) или через Homebrew:
   ```bash
   brew install python@3.12
   ```
2. Скачайте [последнюю Release версию](https://github.com/alleexxeeyy/playerok-universal/releases/latest) и распакуйте в любое удобное место.
3. Дважды кликните `install_mac.command` — откроется Terminal, дождитесь установки зависимостей.
4. Запустите бота двойным кликом по `start_mac.command`.
5. Следуйте инструкциям в консоли.

### ♨️ Linux (Ubuntu 24)
1. Выполните команду

```bash
bash <(curl -s https://raw.githubusercontent.com/alleexxeeyy/playerok-universal/main/install.sh)
```
2. Следуйте инструкциям установщика. Он автоматически установит все необходимые для работы компоненты.

**🕹️ Команды для управления**

| Команда               | Что делает       |
|-----------------------|-------------------------------------|
| `pluniversal`         | **🕹️ Меню с командами**             |
| `pluniversal setup`   | **⚙️ Первичная настройка**          |
| `pluniversal start`   | **🟢 Запуск бота**                  |
| `pluniversal stop`    | **⛔ Остановка бота**               |
| `pluniversal restart` | **🔄️ Перезапуск бота**              |
| `pluniversal status`  | **📈 Статус бота**                  |
| `pluniversal log`     | **🗒️ Логи бота**         |
| `pluniversal log100`  | **📃 Последние 100 логов**          |
| `pluniversal update`  | **🔵 Обновление бота**              | 
| `pluniversal enable`  | **☑️ Включить авто-запуск бота**  |
| `pluniversal disable` | **❌ Выключить авто-запуск бота** |

## 🌐 Блокировка Telegram? Используйте Cloudflare Workers

Если Telegram заблокирован в вашем регионе (например, сервер в России), бот не сможет подключиться к `api.telegram.org`. Основной вариант — прокси для Telegram. Если прокси нет, можно бесплатно поднять свой прокси-воркер на Cloudflare.

### 🚀 Быстрый старт

1. Зайдите в [Cloudflare Dashboard](https://dash.cloudflare.com/) → **Workers & Pages** → **Create application** → **Create Worker**
2. Назовите воркер, например `tg-proxy`
3. **Полностью удалите** шаблонный код из редактора и вставьте этот:

```js
export default {
  async fetch(request, env) {
    const notFound = () => new Response("Not found", { status: 404 });
    if (!env.SECRET) return notFound();

    const url = new URL(request.url);
    const prefix = `/${env.SECRET}`;
    if (!url.pathname.startsWith(prefix + "/")) return notFound();

    // пропускаем только запросы к Telegram Bot API
    const path = url.pathname.slice(prefix.length);
    if (!/^\/(file\/)?bot[0-9]+:[A-Za-z0-9_-]+\//.test(path)) return notFound();

    const headers = new Headers(request.headers);
    for (const name of ["host", "cf-connecting-ip", "cf-ipcountry", "cf-ray", "cf-visitor", "x-forwarded-proto", "x-real-ip"]) {
      headers.delete(name);
    }

    return fetch(`https://api.telegram.org${path}${url.search}`, {
      method: request.method,
      headers,
      body: request.body,
    });
  },
};
```

4. В настройках воркера откройте **Settings** → **Variables and Secrets** и добавьте секрет с именем `SECRET` (длинная случайная строка из латинских букв и цифр)
5. Нажмите **Deploy** ✅
6. Ваш URL для бота — адрес воркера вместе с секретом: `https://tg-proxy.ваш-поддомен.workers.dev/ВАШ_СЕКРЕТ`

> Через воркер проходит токен бота, поэтому используйте только свой воркер и никому не передавайте URL с секретом.

### 🔧 Как использовать в боте

- **Первый запуск.** Если бот не смог подключиться к Telegram, введите URL воркера прямо в консоли и нажмите **Enter**. На сервере: `pluniversal setup`.
- **Бот уже работает.** «🛜 Соединение» → «🔗 Кастомный URL Telegram API», затем перезагрузите бота.

## 📚 Для разработчиков

Модульная система помогает внедрять в бота дополнительный функционал, сделанный энтузиастами. По сути, это же, что и плагины, но в более удобном формате.
Вы можете создавать свой модуль, опираясь на [шаблонный](.templates/forms_module).

> 💡 Модуль можно подключать не только папкой, но и **одиночным `.py` файлом** — просто положите его в папку `modules/` (или отправьте боту при импорте модуля). Такой файл должен объявлять те же обязательные константы, что и папочный модуль. Это удобно для небольших плагинов без собственных файлов данных. Пример — [шаблонный одиночный модуль](.templates/single_file_module.py).

<details>
  <summary><strong>📌 Основные ивенты</strong></summary>

  ### Ивенты бота (BOT_EVENT_HANDLERS)

  Ивенты, которые выполняются при определённом действии бота.

  | Ивент | Когда вызывается | Передающиеся аргументы |
  |-------|------------------|------------------------|
  | `ON_MODULE_ENABLED` | При включении модуля | `Module` |
  | `ON_MODULE_DISABLED` | При выключении модуля | `Module` |
  | `ON_INIT` | При инициализации бота | `-` |
  | `ON_PLAYEROK_BOT_INIT` | При инициализации (запуске) Playerok бота | `PlayerokBot` |
  | `ON_TELEGRAM_BOT_INIT` | При инициализации (запуске) Telegram бота | `TelegramBot` |

  ### Ивенты Playerok (PLAYEROK_ROUTERS, PlayerokAPI 2.0)

  Хендлеры вешаются декораторами на роутер `playerokapi.Router`, роутеры модуль отдаёт в `PLAYEROK_ROUTERS`.
  Параметры хендлера заполняются по имени: `event`, `plbot` (`PlayerokBot`), `client` (`playerokapi.Client`), `router`, `dispatcher`.

  | Декоратор | Когда вызывается | Событие |
  |-----------|------------------|---------|
  | `@router.chat_initialized()` | Чат инициализирован | `ChatInitializedEvent` |
  | `@router.new_message()` | Новое сообщение в чате | `NewMessageEvent` |
  | `@router.new_deal()` | Создана новая сделка (когда покупатель оплатил товар) | `NewDealEvent` |
  | `@router.new_review()` | Новый отзыв по сделке | `NewReviewEvent` |
  | `@router.deal_confirmed()` | Сделка подтверждена (`event.automatically` — сама или покупателем) | `DealConfirmedEvent` |
  | `@router.deal_rolled_back()` | Продавец оформил возврат сделки | `DealRolledBackEvent` |
  | `@router.deal_has_problem()` | Пользователь сообщил о проблеме в сделке | `DealHasProblemEvent` |
  | `@router.deal_problem_resolved()` | Проблема в сделке решена | `DealProblemResolvedEvent` |
  | `@router.deal_status_changed()` | Статус сделки изменён | `DealStatusChangedEvent` |
  | `@router.item_paid()` | Пользователь оплатил предмет | `ItemPaidEvent` |
  | `@router.item_sent()` | Предмет отправлен (продавец подтвердил выполнение сделки) | `ItemSentEvent` |

  ### Ивенты Playerok на старом API (PLAYEROK_EVENT_HANDLERS)

  > ⚠️ Старый API PlayerokAPI 1.x. Такие плагины пока работают, но бот предупреждает о них и в одной из следующих версий перестанет их загружать. Новые плагины пишите на `PLAYEROK_ROUTERS`.

  | Ивент | Когда вызывается | Передающиеся аргументы |
  |-------|------------------|------------------------|
  | `EventTypes.CHAT_INITIALIZED` | Чат инициализирован | `PlayerokBot`, `ChatInitializedEvent` |
  | `EventTypes.NEW_MESSAGE` | Новое сообщение в чате | `PlayerokBot`, `NewMessageEvent` |
  | `EventTypes.NEW_DEAL` | Создана новая сделка (когда покупатель оплатил товар) | `PlayerokBot`, `NewDealEvent` |
  | `EventTypes.NEW_REVIEW` | Новый отзыв по сделке | `PlayerokBot`, `NewReviewEvent` |
  | `EventTypes.DEAL_CONFIRMED` | Сделка подтверждена | `PlayerokBot`, `DealConfirmedEvent` |
  | `EventTypes.DEAL_ROLLED_BACK` | Продавец оформил возврат сделки | `PlayerokBot`, `DealRolledBackEvent` |
  | `EventTypes.DEAL_HAS_PROBLEM` | Пользователь сообщил о проблеме в сделке | `PlayerokBot`, `DealHasProblemEvent` |
  | `EventTypes.DEAL_PROBLEM_RESOLVED` | Проблема в сделке решена | `PlayerokBot`, `DealProblemResolvedEvent` |
  | `EventTypes.DEAL_STATUS_CHANGED` | Статус сделки изменён | `PlayerokBot`, `DealStatusChangedEvent` |
  | `EventTypes.ITEM_PAID` | Пользователь оплатил предмет | `PlayerokBot`, `ItemPaidEvent` |
  | `EventTypes.ITEM_SENT` | Предмет отправлен (продавец подтвердил выполнение сделки) | `PlayerokBot`, `ItemSentEvent` |

</details>

<details>
  <summary><strong>📁 Строение модуля</strong></summary>  
  
  </br>Модуль - это папка, внутри которой находятся важные компоненты. Вы можете изучить строение модуля, опираясь на [шаблонный модуль](.templates/forms_module), но стоит понимать, что это лишь пример, сделанный нами.

  Обязательные константы хендлеров:
  | Константа | Тип | Описание |
  |-----------|-----|----------|
  | `BOT_EVENT_HANDLERS` | `dict[str, list[Any]]` | В этом словаре задаются хендлеры ивентов бота |
  | `PLAYEROK_ROUTERS` | `list[playerokapi.Router]` | В этом массиве задаются роутеры ивентов Playerok (PlayerokAPI 2.0) |
  | `PLAYEROK_EVENT_HANDLERS` | `dict[EventTypes, list[Any]]` | Хендлеры ивентов Playerok на старом API 1.x — только для старых плагинов |
  | `TELEGRAM_BOT_ROUTERS` | `list[Router]` | В этом массиве задаются роутеры модульного Telegram бота  |

  Обязательные константы метаданных:
  | Константа | Тип | Описание |
  |-----------|-----|----------|
  | `PREFIX` | `str` | Префикс |
  | `VERSION` | `str` | Версия |
  | `NAME` | `str` | Название |
  | `DESCRIPTION` | `str` | Описание |
  | `AUTHORS` | `str` | Авторы |
  | `LINKS` | `str` | Ссылки на авторов |

  Также, если модуль требует дополнительных зависимостей, в нём должен быть файл зависимостей **requirements.txt**, которые будут сами скачиваться при загрузке всех модулей бота.

  #### 🔧 Пример содержимого:
  Обратите внимание, что метаданные были вынесены в отдельный файл `meta.py`, но импортируются в `__init__.py`.
  Это сделано для избежания конфликтов импорта в дальнейшей части кода модуля.

  **`meta.py`**:
  ```python
  from colorama import Fore, Style

  PREFIX = f"{Fore.LIGHTCYAN_EX}[test module]{Fore.WHITE}"
  VERSION = "0.1"
  NAME = "test_module"
  DESCRIPTION = "Тестовый модуль. /test_module в Telegram боте для управления"
  AUTHORS = "@friedfluoride"
  LINKS = "https://t.me/friedfluoride, https://t.me/friedplayerok"
  ```

  **`__init__.py`**:
  ```python
  from core.modules import Module, disable_module

  from .plbot.handlers import on_playerok_bot_init, playerok_router
  from .tgbot import router
  from .tgbot._handlers import on_telegram_bot_init
  from .meta import *
  

  _module: Module = None


  def set_module(module: Module):
      global _module
      _module = module

  def get_module():
      return _module
  
  async def on_module_enabled(module: Module):
      try:
          set_module(module)
          print(f"{PREFIX} Модуль подключен и активен")
      except:
          await disable_module(_module.uuid)
  

  BOT_EVENT_HANDLERS = {
      "ON_MODULE_ENABLED": [on_module_enabled],
      "ON_PLAYEROK_BOT_INIT": [on_playerok_bot_init],
      "ON_TELEGRAM_BOT_INIT": [on_telegram_bot_init]
  }
  PLAYEROK_ROUTERS = [playerok_router]
  TELEGRAM_BOT_ROUTERS = [router]
  ```

  **`plbot/handlers.py`**:
  ```python
  from playerokapi import F, NewDealEvent, NewMessageEvent, Router

  playerok_router = Router(name="test_module")


  @playerok_router.new_message(F.message.text == "!помощь")
  async def on_help(event: NewMessageEvent, plbot):
      await plbot.send_message_async(event.chat.id, "Команды: ...")


  @playerok_router.new_deal()
  async def on_new_deal(event: NewDealEvent, plbot, client):
      deal = await client.get_deal(event.deal.id)
      # ...
  ```

</details>

<details>
  <summary><strong>🔄 Плагины на PlayerokAPI 2.0</strong></summary>

  </br>С версии 2.0 бот получает события Playerok через асинхронный PlayerokAPI 2.0. Плагины на старом API (`PLAYEROK_EVENT_HANDLERS`, `plbot.account`) пока работают без изменений, но бот о них предупреждает. Как переписать плагин — в [MIGRATION.md PlayerokAPI](https://github.com/alleexxeeyy/PlayerokAPI/blob/v2/MIGRATION.md), а здесь — что важно именно в боте.

  - **Где выполняются хендлеры.** Хендлеры из `PLAYEROK_ROUTERS` работают в потоке событий Playerok, там же, где WebSocket. Не блокируйте его: никаких `time.sleep` и долгих синхронных вызовов — `await asyncio.sleep(...)`, тяжёлое синхронное — через `await asyncio.to_thread(...)`.
  - **Запросы к Playerok.** В хендлерах — только асинхронно: `await client.get_deal(...)`, `await plbot.client.get_chat(...)`. Отправка сообщения с водяным знаком и настройками бота — `await plbot.send_message_async(chat_id, text)`. Синхронный `plbot.account` и `plbot.send_message` в хендлерах 2.0 не используйте: пока идёт такой запрос, поток событий стоит, а если в этот момент клиент 2.0 сам ждёт ответа Playerok, вызов упадёт с `RuntimeError` — то работает, то нет.
  - **Из других мест.** Из Telegram бота и любого другого async-кода — `await plbot.call(plbot.client.get_deal(deal_id))`. Из обычных потоков — `plbot.sync_client.get_deal(deal_id)` (те же методы, без await).
  - **Лимит запросов.** Все запросы бота и плагинов к Playerok — и старого API, и нового — идут по одному, общей очередью; при 429 ждут все. Отдельный клиент в плагине не создавайте — пользуйтесь `plbot.client`.
  - **Чем события отличаются от 1.x.** Свои сообщения в события не приходят. Фото без подписи приходит с `event.message.text is None` и картинками в `event.message.images`. Даты — `datetime`, енумы — `DealStatus`, `ItemStatus` и т.п. Бот дополняет `event.deal.item` только для старых хендлеров — в 2.0 запросите предмет сами.
  - **Порядок.** Сначала событие получают хендлеры бота и старых плагинов, потом роутеры плагинов 2.0 в порядке загрузки модулей.
  - **Проверка версии.** Плагин 2.0 на старом боте событий не получит. Проверить можно так: `import playerokapi; playerokapi.__version__.startswith("2")`.

</details>

<details>
  <summary><strong>🛠️ Полезные инструменты</strong></summary>  
  
  ### 📝 Настроенные врапперы файлов конфигурации и файлов данных
  Вместо того, чтобы лишний раз мучаться с файлами конфигурациями, написанием кода для управлениями ими, мы подготовили для вас готовое решение.
  У бота есть уже настроенные классы в файлах [`settings.py`](settings.py) и [`data.py`](data.py)

  #### Как это работает?
  Допустим, вы хотите создать файл конфигурации в своём модуле, для этого вам нужно будет создать файл `settings.py` в корне папки модуля.
  Содержимое `settings.py` должно быть примерно следующим:
  ```python
  import os
  from settings import (
      Settings as sett,
      SettingsFile
  )


  CONFIG = SettingsFile(
      name="config", #  название файла конфигурации
      path=os.path.join(os.path.dirname(__file__), "module_settings", "config.json"), #  путь к файлу конфигурации (в данном случае относительно папки модуля)
      need_restore=True, #  нужно ли восстанавливать конфиг
      default={
          "bool_param": True,
          "str_param": "qwerty",
          "int_param": 123
      } #  стандартное содержимое файла
  )

  DATA = [CONFIG]


  class Settings:
    
      @staticmethod
      def get(name: str) -> dict:
          return sett.get(name, DATA)

      @staticmethod
      def set(name: str, new: list | dict) -> bool:
          return sett.set(name, new, DATA)

      @staticmethod
      def edit(name: str):
          return sett.edit(name, DATA)
  ```

  Файл конфигурации задаётся с помощью датакласса `SettingsFile`, который в свою очередь, передаётся в массив `DATA`.
  
  Далее, получить данные из конфига или изменить их можно вот так:
  ```python
  from .settings import Settings as sett

  config = sett.get("config") #  получаем конфиг
  print(config["bool_param"]) # -> True
  print(config["str_param"]) #  -> qwerty

  with sett.edit("config") as config: #  меняем конфиг, при выходе из блока он запишется в файл
      config["bool_param"] = False
      config["int_param"] += 1
  ```

  `get` отдаёт данные из памяти бота, без чтения файла, поэтому его можно звать хоть на каждое сообщение. Если файл поправили руками, бот подхватит изменения примерно за секунду. Каждый `get` возвращает свою копию: поменяли её, а в файл это не попало — так и задумано.

  Менять данные лучше через `edit`: внутри блока файл занят только вашим кодом, поэтому два хендлера одновременно не затрут изменения друг друга (например, оба выдали покупателям по ключу из одного списка). `set` перезаписывает файл целиком тем, что вы передали, и возвращает `True` или `False`, если записать не удалось.

  Что важно:
  - **Внутри `edit` — только правка словаря.** Никаких `await`, запросов к Playerok и `time.sleep`: пока блок не закончился, все остальные, кто меняет этот файл, ждут. Сначала получите всё нужное, потом короткий `edit`.
  - **Не держите копию конфига в глобальной переменной** и не сверяйте её с файлом в цикле. Такая копия устаревает, как только пользователь меняет настройку в Telegram, а её запись обратно в файл откатывает его изменения. Берите `sett.get("config")` прямо там, где нужно значение.
  - Если в блоке `edit` возникла ошибка, изменения не запишутся.
  - Внутри одного `edit` нельзя открыть ещё один — бот выдаст `RuntimeError`.
  - Если файл повреждён (например, пропущена запятая после ручной правки), бот продолжает работать с последними целыми данными, файл не трогает и пишет об этом в Telegram.

  Описание аргументов датакласса `SettingsFile`:
  | Аргумент | Описание |
  |----------|----------|
  | `name` | Название файла конфигурации, которое будем использовать при получении и записи |
  | `path` | Путь к файлу конфигурации |
  | `need_restore` | Нужно ли восстанавливать конфиг? Допустим, в стандартное значение конфига у вас добавились новые данные, а в уже созданном **ранее** файле конфигурации они отсутствуют. Если параметр включен, скрипт будет сверять текущие данные конфига со стандартными указанными, и если в текущих данных не будет того или иного ключа, который есть в стандартном значении, он автоматически добавится в конфиг. Так же, если тип значения ключа стандартного конфига не соответствует существующему (например, в файле **строковый** тип, а в стандартном значении **числовой**), также этот ключ в текущем конфиге будет заменён на стандартное значение |
  | `default` | Стандартное значение файла конфигурации |


  </br>Точно также устроен и файл данных, но он нужен для хранения информации, собранной самим скриптом, а не указанной пользователей.
  Например, вы хотите создать файл данных в своём модуле, для этого вам нужно будет создать файл `data.py` в корне папки модуля.
  
  Содержимое `data.py` должно быть примерно следующим:
  ```python
  import os
  from data import (
      Data as data,
      DataFile
  )


  LATEST_EVENTS_TIMES = DataFile(
      name="new_forms", #  название файла данных
      path=os.path.join(os.path.dirname(__file__), "module_data", "new_forms.json"), #  путь к файлу данных (в данном случае относительно папки модуля)
      default={} #  стандартное содержимое файла
  )

  DATA = [LATEST_EVENTS_TIMES]


  class Data:

      @staticmethod
      def get(name: str) -> dict:
          return data.get(name, DATA)

      @staticmethod
      def set(name: str, new: list | dict) -> bool:
          return data.set(name, new, DATA)

      @staticmethod
      def edit(name: str):
          return data.edit(name, DATA)
  ```

  Здесь всё аналогично файлу конфигурации, только служит для другой задачи. Те же правила: `get` для чтения, `edit` для изменений.


  ### ⏰ Время событий и фоновые задачи
  Если модулю нужно делать что-то раз в N секунд (чистить старые записи, проверять заказы), не пишите свой `while True` с `time.sleep` — возьмите `run_loop` из [`core/utils.py`](core/utils.py). Ошибка внутри задачи не убьёт поток: бот выведет её в консоль один раз и повторит с растущей паузой (5, 10, … 60 сек.). Остановка по `stop_event` срабатывает сразу, без ожидания конца паузы.

  А чтобы задача не запускалась заново после каждого перезапуска бота, время прошлого запуска храните в `Schedule` из [`core/schedule.py`](core/schedule.py). Это обычный файл данных модуля, время в нём хранится в секундах (`time.time()`).
  ```python
  from threading import Event
  from core.utils import run_loop
  from core.schedule import Schedule

  from ..data import Data as data, SCHEDULE #  SCHEDULE — DataFile с путём module_data/schedule.json

  schedule = Schedule(SCHEDULE.path)
  stop_event = Event()


  def clean_old_orders():
      if not schedule.is_due("my_module.clean", 60 * 60): #  прошёл ли час с прошлого раза
          return
      with data.edit("orders") as orders:
          ...
      schedule.mark_run("my_module.clean")


  async def on_module_enabled(module):
      global stop_event
      stop_event = Event()
      run_loop("my_module-clean", clean_old_orders, 60, stop_event) #  проверять раз в минуту


  async def on_module_disabled(module):
      stop_event.set()
  ```

  Ещё у `Schedule` есть `last_run(key)` и `next_run(key, interval)` — удобно, чтобы показать время в Telegram. Полный пример — в [шаблонном модуле](.templates/forms_module/plbot/handlers.py).

  > 💡 Старый способ (`get`, поменять, `set`) продолжает работать. Просто с ним два одновременных изменения одного файла могут затереть друг друга.


  ### 🔌 Удобное управление состояниями модуля
  Используя методы из `core/modules.py`, можно удобно включать/выключать/перезагружать текущий модуль.
  Для того, чтобы это сделать, нужно прежде всего получить UUID текущего запущенного модуля, который генерируется при его инициализации.
  
  Например, в файле `__init__.py` можно делать так:
  ```python
  # import ...


  _module: Module = None


  async def set_module(module: Module):
      global _module
      _module = module

  def get_module():
      return _module
  

  BOT_EVENT_HANDLERS = {
      "ON_MODULE_ENABLED": [set_module],
      # ...
  }
  # ...
  ```

  А потом в любом удобном месте управлять модулем:
  ```python
  from core.modules import enable_module, disable_module, reload_module

  from . import get_module


  await disable_module(get_module().uuid) #  выключает модуль
  await enable_module(get_module().uuid) #  включает модуль
  await reload_module(get_module().uuid) #  перезагружает модуль
  ```

</details>

<details>
  <summary><strong>❗ Примечания</strong></summary>

  </br>Функционал Telegram бота написан на библиотеке aiogram 3, система внедрения пользовательского функционала Telegram бота работает на основе роутеров, которые сливаются с основным, главным роутером бота.
  И так, как они сливаются воедино, могут возникнуть осложнения, если, например Callback данные имеют идентичное название. Поэтому, после написания функционала Telegram бота для модуля, лучше переименуйте
  эти данные уникальным образом, чтобы они не совпадали с названиями основного бота или дополнительных подключаемых модулей.

</details>


## 🔗 Ссылки
- **Разработчик:** [@alleexxeeyy](https://github.com/alleexxeeyy)
- **Новости:** [@friedplayerok](https://t.me/friedplayerok)
- **Плагины**: [@friedshopbot](https://t.me/friedshopbot)