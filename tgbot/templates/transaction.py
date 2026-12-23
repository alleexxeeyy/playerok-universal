import textwrap
import pytz
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from playerokapi.models import Transaction, TransactionDirection, TransactionOperation, TransactionStatus

from .. import callback_datas as calls


def transaction_text(transaction: Transaction):
    sum_sym = "+" if transaction.direction == TransactionDirection.IN else "-"
    sum = f"{sum_sym}{transaction.value}"
    provider = transaction.provider.name if transaction.provider else "-"

    operation_str = "❔ Неизвестна"
    operation = transaction.operation
    if operation:
        if operation == TransactionOperation.DEPOSIT:
            operation_str = "💳 Пополнение"
        elif operation == TransactionOperation.BUY:
            operation_str = "🛒 Покупка"
        elif operation == TransactionOperation.SELL:
            operation_str = "🤑 Продажа"
        elif operation == TransactionOperation.ITEM_DEFAULT_PRIORITY:
            operation_str = "🛍️ Выставление"
        elif operation == TransactionOperation.ITEM_PREMIUM_PRIORITY:
            operation_str = "🚀 Премиум"
        elif operation == TransactionOperation.WITHDRAW:
            operation_str = "💰 Выплата"
        elif operation == TransactionOperation.MANUAL_BALANCE_INCREASE:
            operation_str = "➕ Начисление"
        elif operation == TransactionOperation.MANUAL_BALANCE_DECREASE:
            operation_str = "➖ Списание"
        elif operation == TransactionOperation.REFERRAL_BONUS:
            operation_str = "👤 Реферал"
        elif operation == TransactionOperation.STEAM_DEPOSIT:
            operation_str = "🎮 Steam пополнение"

    status_str = "Неизвестен"
    status = transaction.status
    if status:
        if status == TransactionStatus.PENDING:
            status_str = "В ожидании"
        elif status == TransactionStatus.PROCESSING:
            status_str = "В заморозке"
        elif status == TransactionStatus.CONFIRMED:
            status_str = "Успешно"
        elif status == TransactionStatus.ROLLED_BACK:
            status_str = "Возврат"
        elif status == TransactionStatus.FAILED:
            status_str = "Ошибка"

    cr_date = "-"
    if transaction.created_at:
        cr_date = transaction.created_at.astimezone(pytz.timezone("Europe/Moscow")).strftime("%d.%m %H:%M:%S")
    
    txt = textwrap.dedent(f"""
        <b>📄💳 Страница транзакции</b>
        
        <b>🏷️ Операция:</b> {operation_str} ({sum}₽)
        <b>💵 Способ оплаты:</b> {provider}
        <b>🔃 Статус:</b> {status_str}
        
        <b>📅 Дата создания:</b> {cr_date}
    """)
    return txt


def transaction_kb(transaction: Transaction, last_page=0):
    rows = [[InlineKeyboardButton(text="⬅️ Назад", callback_data=calls.TransactionsPagination(page=last_page).pack())]]
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    return kb


def transaction_float_text(placeholder):
    txt = textwrap.dedent(f"""
        <b>📄💳 Страница транзакции</b>
        \n{placeholder}
    """)
    return txt