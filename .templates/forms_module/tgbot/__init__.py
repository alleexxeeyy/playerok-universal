from aiogram import Router

from .access import has_access
from .handlers import router as handlers_router
from .handlers.commands import router as commands_router
from .callback_handlers import router as callback_handlers_router

protected_router = Router()
protected_router.callback_query.filter(has_access) # все кнопки и вводы модуля — только для тех, у кого есть доступ к боту
protected_router.message.filter(has_access)
protected_router.include_routers(callback_handlers_router, handlers_router)

router = Router()
router.include_routers(commands_router, protected_router) # команда вне охраны — чужому она покажет экран входа