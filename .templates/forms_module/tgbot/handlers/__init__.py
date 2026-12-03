from aiogram import Router

from .entering import router as entering_router

router = Router()
router.include_routers(entering_router)