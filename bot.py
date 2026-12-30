import asyncio, os
from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import Message, WebAppInfo, InlineKeyboardMarkup, InlineKeyboardButton
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")
URL = os.getenv("WEBAPP_URL")
if not TOKEN or not URL:
    raise RuntimeError("Set BOT_TOKEN and WEBAPP_URL in .env")

bot = Bot(TOKEN)
dp = Dispatcher()

@dp.message(CommandStart())
async def start(message: Message):
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="♟ Играть в шахматы", web_app=WebAppInfo(url=URL))
    ]])
    await message.answer(
        "Добро пожаловать в Chess Arena! Создавай комнату, играй с друзьями, "
        "ищи соперников или тренируйся против компьютера.",
        reply_markup=kb
    )

async def main():
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
