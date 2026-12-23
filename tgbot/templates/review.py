import textwrap
import pytz
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from datetime import datetime, timedelta

from playerokapi.models import Review, ReviewStatus

from core.text import esc
from .. import callback_datas as calls


def review_text(review: Review):
    username = review.creator.username if review.creator else "-"
    rating = "⭐" * (review.rating or 5)
    
    text = f"<blockquote>{esc(review.text)}</blockquote>" if review.text else "<i>Без текста</i>"
    item = review.deal.item if review.deal else None
    
    item_name, item_price = "-", "-"
    if item:
        item_name = item.name
        item_price = f"{item.raw_price}₽ <s>{item.price}</s>" if item.raw_price and item.raw_price != item.price else f"{item.price}₽"

    status_str = "Неизвестен"
    status = review.status
    if status:
        if status == ReviewStatus.APPROVED:
            status_str = "Активен"
        elif status == ReviewStatus.DELETED:
            status_str = "Удалён"


    now = datetime.now().astimezone(pytz.timezone("Europe/Moscow"))
    date = "-"
    if review.created_at:
        dt = review.created_at.astimezone(pytz.timezone("Europe/Moscow"))
        date = dt.strftime("%H:%M:%S" if now - dt <= timedelta(days=1) else "%d.%m %H:%M:%S")
    
    txt = textwrap.dedent(f"""
        <b>📄🌟 Страница отзыва</b>
        \n<b>👤 Оставил:</b> {esc(username)}\n<b>🔃 Статус:</b> {status_str}
        \n<b>✨ Оценка:</b> {rating}\n<b>🏷️ Текст:</b> {text}
        \n<b>🛍️ Товар:</b> {esc(item_name)}\n<b>💰 Цена:</b> {item_price}
        \n<b>📅 Дата создания:</b> {date}
    """)
    return txt


def review_kb(review: Review, last_page=0):
    rows = [[InlineKeyboardButton(text="⬅️ Назад", callback_data=calls.ReviewsPagination(page=last_page).pack())]]
    if review.deal:
        rows.insert(0, [InlineKeyboardButton(text="📋 Сделка", callback_data=calls.DealPage(id=review.deal.id).pack())])
        if review.deal.item:
            rows[0].append(InlineKeyboardButton(text="🛍️ Товар", callback_data=calls.ItemPage(id=review.deal.item.id).pack()))

    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    return kb


def review_float_text(placeholder):
    txt = textwrap.dedent(f"""
        <b>📄🌟 Страница отзыва</b>
        \n{placeholder}
    """)
    return txt