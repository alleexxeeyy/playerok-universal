import textwrap
import pytz
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from playerokapi.models import ItemPriorityStatus, ItemStatus, MyItem, PriorityType

from core.text import esc
from .. import callback_datas as calls


def item_text(item: MyItem):
    name = item.name
    desc = item.description
    image = item.attachments[0].url if item.attachments else None
    image_link = f' <a href="{esc(image)}">(Изображение)</a>' if image else ""
    price = f"{item.raw_price}₽ <s>{item.price}</s>" if item.raw_price and item.raw_price != item.price else f"{item.price}₽"

    game = item.game.name if item.game else "-"
    cat = item.category.name if item.category else "-"
    
    priority = "Бесплатный" if item.priority == PriorityType.DEFAULT else "Премиум"

    status_sym, status_str = "❔", "Неизвестен"
    status = item.status
    if status:
        if status == ItemStatus.PENDING_APPROVAL:
            status_sym = "🟡"
            status_str = "Ожидает принятия"
        elif status == ItemStatus.PENDING_MODERATION:
            status_sym = "🔵"
            status_str = "На модерации"
        elif status == ItemStatus.APPROVED:
            status_sym = "🟢"
            status_str = "Активен"
        elif status == ItemStatus.DECLINED:
            status_sym = "🔴"
            status_str = "Отклонён"
        elif status == ItemStatus.BLOCKED:
            status_sym = "⛔"
            status_str = "Заблокирован"
        elif status == ItemStatus.EXPIRED:
            status_sym = "🟠"
            status_str = "Истёкший"
        elif status == ItemStatus.SOLD:
            status_sym = "⚫"
            status_str = "Продан"
        elif status == ItemStatus.DRAFT:
            status_sym = "⚪"
            status_str = "Черновик"

    data_str = ""
    if item.data_fields:
        data_str = "<b>💾 Данные:</b>"
        for df in item.data_fields:
            data_str += f"\n・ <b>{esc(df.label)}:</b> {esc(df.value)}"


    date = item.created_at.astimezone(pytz.timezone("Europe/Moscow")).strftime("%d.%m %H:%M:%S") if item.created_at else "-"
    
    txt = textwrap.dedent(f"""
        <b>📄🛍️ Страница товара</b>
        \n<b>📂 Категория:</b> {esc(game)} ({esc(cat)})\n<b>💰 Цена:</b> {price}
        \n<b>🏷️ Название:</b> {esc(name)}{image_link}\n<b>📃 Описание:</b> <blockquote>{esc(desc)}</blockquote>
        \n<b>👀 Статус:</b> {status_str}\n<b>🚀 Приоритет:</b> {priority}
        \n{data_str}
        \n<b>📅 Дата создания:</b> {date}
    """)
    return txt


def item_kb(item: MyItem, last_page=0):
    rows = [
        [InlineKeyboardButton(text="🗑️ Удалить", callback_data="confirm_delete_item")],
        [InlineKeyboardButton(text="🛍️ Открыть на сайте", url=f"https://playerok.com/products/{item.slug}")],
        [
        InlineKeyboardButton(text="⬅️ Назад", callback_data=calls.ItemsPagination(page=last_page).pack()),
        InlineKeyboardButton(text="🔄️ Обновить", callback_data=calls.ItemPage(id=item.id).pack())
        ]
    ]
    
    if item.status == ItemStatus.DRAFT:
        rows[0].insert(0, InlineKeyboardButton(
            text="➕ Опубликовать", 
            callback_data="sel_item_pr_status"
        ))
    elif item.status == ItemStatus.SOLD:
        rows[0].insert(0, InlineKeyboardButton(
            text="➕ Выставить повторно", 
            callback_data="sel_item_pr_status"
        ))
    elif item.status == ItemStatus.APPROVED:
        if item.priority == PriorityType.DEFAULT:
            rows[0].insert(0, InlineKeyboardButton(
                text="🚀 Повысить приоритет", 
                callback_data="confirm_raise_item"
            ))
        else:
            rows[0].insert(0, InlineKeyboardButton(
                text="⬆️ Поднять", 
                callback_data="confirm_raise_item"
            ))

    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    return kb


def item_float_text(placeholder):
    txt = textwrap.dedent(f"""
        <b>📄🛍️ Страница товара</b>
        \n{placeholder}
    """)
    return txt


def sel_item_pr_status_kb(item: MyItem, pr_statuses: list[ItemPriorityStatus]):
    free_st = next((st for st in pr_statuses if st.price == 0), None)
    prem_st = next((st for st in pr_statuses if st.price > 0), None)
    
    # премиум товары playerok не даёт выставить с бесплатным статусом — тогда бесплатного в списке нет
    statuses_row = []
    if free_st:
        statuses_row.append(InlineKeyboardButton(
            text=f"🟢 Бесплатный ({free_st.price}₽)",
            callback_data=calls.ConfirmPublishItem(st_id=free_st.id).pack()
        ))
    if prem_st:
        statuses_row.append(InlineKeyboardButton(
            text=f"🚀 Премиум ({prem_st.price}₽)",
            callback_data=calls.ConfirmPublishItem(st_id=prem_st.id).pack()
        ))

    rows = []
    if statuses_row:
        rows.append(statuses_row)
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=calls.ItemPage(id=item.id).pack())])

    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    return kb