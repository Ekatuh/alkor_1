import asyncio
import asyncpg
import os
import calendar
from datetime import datetime

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import CommandStart
from aiogram.types import (
    ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton,
    MenuButtonCommands
)
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from dotenv import load_dotenv
from werkzeug.security import check_password_hash
from aiogram.filters import Command

load_dotenv()

TOKEN = os.getenv("BOT_TOKEN")

DB = dict(
    user=os.getenv("DB_USER"),
    password=os.getenv("DB_PASSWORD"),
    database=os.getenv("DB_NAME"),
    host=os.getenv("DB_HOST"),
    port=os.getenv("DB_PORT"),
)

bot = Bot(TOKEN)
dp = Dispatcher(storage=MemoryStorage())


# ================= STATES =================

class Auth(StatesGroup):
    login = State()
    password = State()

class Period(StatesGroup):
    from_date = State()
    to_date = State()

class TaskCreate(StatesGroup):
    type = State()
    qty = State()
    worker = State()
    custom = State()


# ================= DB =================

async def conn():
    return await asyncpg.connect(**DB)

async def get_user_by_tg(tg_id):
    c = await conn()
    u = await c.fetchrow(
        "select id, role from users where telegram_id=$1 and is_active=true",
        tg_id
    )
    await c.close()
    return u


# ================= MENU =================

def main_menu(role):

    kb = [
        [KeyboardButton(text="📊 Быстрый отчет")],
        [KeyboardButton(text="📅 Отчет за период")],
        [KeyboardButton(text="📦 Остатки")],
        [KeyboardButton(text="📋 Мои задачи")]
    ]

    if role in ("administrator", "director", "manager"):
        kb.append([KeyboardButton(text="➕ Создать задачу")])
        kb.append([KeyboardButton(text="📊 Контроль задач")])

    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


async def set_menu_button():
    await bot.set_chat_menu_button(menu_button=MenuButtonCommands())


# ================= START =================

@dp.message(CommandStart())
async def start(message: types.Message, state: FSMContext):

    user = await get_user_by_tg(message.from_user.id)

    if user:
        await message.answer("Меню", reply_markup=main_menu(user["role"]))
        return

    await message.answer("Введите логин")
    await state.set_state(Auth.login)


@dp.message(Auth.login)
async def step_login(message: types.Message, state: FSMContext):
    await state.update_data(login=message.text)
    await message.answer("Введите пароль")
    await state.set_state(Auth.password)


@dp.message(Auth.password)
async def step_pass(message: types.Message, state: FSMContext):

    await message.delete()

    data = await state.get_data()

    c = await conn()

    user = await c.fetchrow(
        "select id, role, password_hash from users where login=$1 and is_active=true",
        data["login"]
    )

    if not user or not check_password_hash(user["password_hash"], message.text):
        await message.answer("❌ Неверный логин или пароль")
        await c.close()
        return

    await c.execute(
        "update users set telegram_id=$1 where id=$2",
        message.from_user.id,
        user["id"]
    )

    await c.close()

    await message.answer("✅ Авторизация успешна", reply_markup=main_menu(user["role"]))
    await state.clear()


# ================= БЫСТРЫЙ ОТЧЕТ =================

@dp.message(F.text == "📊 Быстрый отчет")
async def fast(message: types.Message):

    c = await conn()

    dirty = await c.fetchval("select count(*) from eurocubes where stage_id=1")
    wash = await c.fetchval("select count(*) from eurocubes where stage_id=2")
    repair = await c.fetchval("select count(*) from eurocubes where stage_id=3")
    dry = await c.fetchval("select count(*) from eurocubes where stage_id=4")
    ready = await c.fetchval("select count(*) from eurocubes where stage_id=5")

    await c.close()

    await message.answer(
        f"📊 Быстрый отчет\n\n"
        f"Грязные: {dirty}\n"
        f"Мойка: {wash}\n"
        f"Ремонт: {repair}\n"
        f"Сушка: {dry}\n"
        f"Готовые: {ready}"
    )


# ================= ОСТАТКИ =================

@dp.message(F.text == "📦 Остатки")
async def stock(message: types.Message):

    c = await conn()

    rows = await c.fetch("""
        select name,
        coalesce(sum(
            case when operation_type='IN' then quantity
                 when operation_type='OUT' then -quantity
            end
        ),0) qty
        from stock_operations so
        join products p on p.id=so.product_id
        group by name
    """)

    await c.close()

    text = "📦 Остатки\n\n"
    for r in rows:
        text += f"{r['name']} — {float(r['qty'])}\n"

    await message.answer(text)


# ================= КАЛЕНДАРЬ =================

def make_calendar(year, month):

    kb = []

    kb.append([
        InlineKeyboardButton(text="⬅️", callback_data=f"prev_{year}_{month}"),
        InlineKeyboardButton(text=f"{month}.{year}", callback_data="ignore"),
        InlineKeyboardButton(text="➡️", callback_data=f"next_{year}_{month}")
    ])

    for week in calendar.monthcalendar(year, month):

        row = []

        for d in week:

            if d == 0:
                row.append(InlineKeyboardButton(text=" ", callback_data="ignore"))
            else:
                date = f"{year}-{month:02}-{d:02}"
                row.append(
                    InlineKeyboardButton(text=str(d), callback_data=f"date_{date}")
                )

        kb.append(row)

    return InlineKeyboardMarkup(inline_keyboard=kb)


@dp.message(F.text == "📅 Отчет за период")
async def period_start(message: types.Message, state: FSMContext):

    now = datetime.now()

    await message.answer(
        "Выберите дату ОТ",
        reply_markup=make_calendar(now.year, now.month)
    )

    await state.set_state(Period.from_date)


@dp.callback_query(F.data.startswith(("prev_", "next_")))
async def change_month(call: types.CallbackQuery):

    action, year, month = call.data.split("_")

    year = int(year)
    month = int(month)

    if action == "prev":

        month -= 1

        if month == 0:
            month = 12
            year -= 1

    else:

        month += 1

        if month == 13:
            month = 1
            year += 1

    await call.message.edit_reply_markup(
        reply_markup=make_calendar(year, month)
    )


@dp.callback_query(F.data.startswith("date_"))
async def choose(call: types.CallbackQuery, state: FSMContext):

    date = call.data.split("_")[1]
    st = await state.get_state()

    if st == Period.from_date:

        await state.update_data(date_from=date)

        now = datetime.now()

        await call.message.answer(
            "Теперь дата ДО",
            reply_markup=make_calendar(now.year, now.month)
        )

        await state.set_state(Period.to_date)

        return


    if st == Period.to_date:

        data = await state.get_data()

        d1 = datetime.strptime(data["date_from"], "%Y-%m-%d")
        d2 = datetime.strptime(date, "%Y-%m-%d")

        c = await conn()

        profit = await c.fetchval("""
            select coalesce(sum(
                case when type='income' then amount else -amount end
            ),0)
            from finance_transactions
            where created_at between $1 and $2
        """, d1, d2)

        cubes = await c.fetchval("""
            select count(*) from eurocubes
            where sold_at between $1 and $2
        """, d1, d2)

        await c.close()

        await call.message.answer(
            f"📅 Отчет\n\n"
            f"💰 Прибыль: {profit}\n"
            f"📦 Отгружено кубов: {cubes}"
        )

        await state.clear()


# ================= ЗАДАЧИ =================

TASKS = [
    "Принять кубы",
    "Помыть кубы",
    "Отремонтировать кубы",
    "Высушить кубы"
]


@dp.message(F.text == "➕ Создать задачу")
async def task_type(message: types.Message, state: FSMContext):

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t, callback_data=f"task_{i}")]
            for i, t in enumerate(TASKS)
        ] + [[InlineKeyboardButton(text="✏️ Своя задача", callback_data="task_custom")]]
    )

    await message.answer("Выберите тип задачи", reply_markup=kb)

    await state.set_state(TaskCreate.type)


@dp.callback_query(F.data.startswith("task_"))
async def task_qty(call: types.CallbackQuery, state: FSMContext):

    if call.data == "task_custom":

        await call.message.answer("Введите текст задачи")

        await state.set_state(TaskCreate.custom)

        return

    idx = int(call.data.split("_")[1])

    await state.update_data(task=TASKS[idx])

    await call.message.answer("Введите количество")

    await state.set_state(TaskCreate.qty)


@dp.message(TaskCreate.custom)
async def custom_text(message: types.Message, state: FSMContext):

    await state.update_data(task=message.text, qty=None)

    c = await conn()

    workers = await c.fetch("""
        select id, full_name
        from users
        where role in ('worker','manager')
        and is_active=true
    """)

    await c.close()

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=w["full_name"], callback_data=f"worker_{w['id']}")]
            for w in workers
        ]
    )

    await message.answer("Кому назначить?", reply_markup=kb)

    await state.set_state(TaskCreate.worker)


@dp.message(TaskCreate.qty)
async def choose_worker(message: types.Message, state: FSMContext):

    await state.update_data(qty=message.text)

    c = await conn()

    workers = await c.fetch("""
        select id, full_name
        from users
        where role in ('worker','manager')
        and is_active=true
    """)

    await c.close()

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=w["full_name"], callback_data=f"worker_{w['id']}")]
            for w in workers
        ]
    )

    await message.answer("Кому назначить?", reply_markup=kb)

    await state.set_state(TaskCreate.worker)


@dp.callback_query(F.data.startswith("worker_"))
async def save_task(call: types.CallbackQuery, state: FSMContext):

    worker_id = int(call.data.split("_")[1])

    data = await state.get_data()

    c = await conn()

    creator = await c.fetchrow(
        "select id from users where telegram_id=$1",
        call.from_user.id
    )

    # 👉 ВОТ ЭТО МЫ ВСТАВИЛИ
    text = data['task']

    if data.get("qty"):
        text += f" ({data['qty']})"

    await c.execute("""
        insert into tasks(text, created_by, assigned_to)
        values($1,$2,$3)
    """, text, creator["id"], worker_id)

    await c.close()

    await call.message.answer("✅ Задача создана")

    await state.clear()


@dp.message(F.text == "📊 Контроль задач")
async def control_tasks(message: types.Message):

    c = await conn()

    user = await c.fetchrow(
        "select role from users where telegram_id=$1",
        message.from_user.id
    )

    if user["role"] not in ("administrator", "director", "manager"):
        await message.answer("❌ Нет доступа")
        await c.close()
        return

    tasks = await c.fetch("""
        select t.id, t.text, t.is_done, t.is_checked, u.full_name
        from tasks t
        left join users u on u.id = t.completed_by
        where t.is_checked=false
        order by t.created_at desc
    """)

    await c.close()

    if not tasks:
        await message.answer("📭 Нет задач")
        return


    for t in tasks:

        if t["is_done"] and not t["is_checked"]:

            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(
                        text="✔️ Проверено",
                        callback_data=f"check_{t['id']}"
                    )]
                ]
            )

            await message.answer(
                f"✅ {t['text']} — 👤 {t['full_name']}",
                reply_markup=kb
            )

        elif not t["is_done"]:
            await message.answer(f"❌ {t['text']}")

        else:
            await message.answer(f"✔️ {t['text']} — проверено")


@dp.callback_query(F.data.startswith("check_"))
async def check_task(call: types.CallbackQuery):

    task_id = int(call.data.split("_")[1])

    c = await conn()

    user = await c.fetchrow(
        "select role from users where telegram_id=$1",
        call.from_user.id
    )

    if user["role"] not in ("administrator", "director", "manager"):
        await call.answer("❌ Нет доступа", show_alert=True)
        await c.close()
        return

    await c.execute("""
        update tasks
        set is_checked=true
        where id=$1
    """, task_id)

    await c.close()

    await call.message.edit_text("✔️ Проверено")

@dp.message(F.text == "📋 Мои задачи")
async def my_tasks(message: types.Message):

    c = await conn()

    user = await c.fetchrow(
        "select id from users where telegram_id=$1",
        message.from_user.id
    )

    tasks = await c.fetch("""
        select id, text, is_done
        from tasks
        where assigned_to=$1
        and is_done=false
        order by created_at desc
    """, user["id"])

    await c.close()

    if not tasks:
        await message.answer("📭 У вас нет задач")
        return

    for t in tasks:

        status = "✅" if t["is_done"] else "❌"

        kb = None

        if not t["is_done"]:
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(
                        text="✅ Выполнено",
                        callback_data=f"done_{t['id']}"
                    )]
                ]
            )

        await message.answer(
            f"{status} {t['text']}",
            reply_markup=kb
        )

@dp.callback_query(F.data.startswith("done_"))
async def task_done(call: types.CallbackQuery):

    task_id = int(call.data.split("_")[1])

    c = await conn()

    # получаем пользователя
    user = await c.fetchrow(
        "select id, role from users where telegram_id=$1",
        call.from_user.id
    )

    # получаем задачу
    task = await c.fetchrow(
        "select assigned_to, is_done from tasks where id=$1",
        task_id
    )

    # ❌ если не его задача
    if task["assigned_to"] != user["id"] and user["role"] not in ("administrator", "director"):
        await call.answer("❌ Это не ваша задача", show_alert=True)
        await c.close()
        return

    # ❌ если уже выполнена
    if task["is_done"]:
        await call.answer("⚠️ Уже выполнено", show_alert=True)
        await c.close()
        return

    # ✅ отмечаем выполненной
    await c.execute("""
        update tasks
        set is_done=true,
            completed_by=$2
        where id=$1
    """, task_id, user["id"])

    await c.close()

    await call.message.edit_text("✅ Задача выполнена")

# ================= УВЕДОМЛЕНИЯ =================

async def notify():

    while True:

        try:
            now = datetime.now()

            # проверяем: ровно 18:00
            if now.hour == 18 and now.minute == 0:

                c = await conn()

                ready = await c.fetchval("select count(*) from eurocubes where stage_id=5")
                total = await c.fetchval("select count(*) from eurocubes where stage_id!=6")

                profit = await c.fetchval("""
                    select coalesce(sum(
                        case when type='income' then amount else -amount end
                    ),0)
                    from finance_transactions
                    where date(created_at)=current_date
                """)

                users = await c.fetch("""
                    select telegram_id
                    from users
                    where role in ('director','administrator')
                    and telegram_id is not null
                """)

                await c.close()

                for u in users:

                    if ready < 20:
                        await bot.send_message(u["telegram_id"], f"⚠️ Мало готовых кубов: {ready}")

                    if total < 50:
                        await bot.send_message(u["telegram_id"], f"⚠️ Всего кубов мало: {total}")

                    await bot.send_message(
                        u["telegram_id"],
                        f"💰 Прибыль сегодня: {profit}"
                    )

                # важно: чтобы не отправляло несколько раз в 18:00
                await asyncio.sleep(60)

        except Exception as e:
            print("notify error", e)

        # проверка каждую минуту
        await asyncio.sleep(60)

@dp.message(Command("stock"))
async def cmd_stock(message: types.Message):
    await stock(message)


@dp.message(Command("tasks"))
async def cmd_tasks(message: types.Message):
    await my_tasks(message)


@dp.message(Command("report"))
async def cmd_report(message: types.Message):
    await fast(message)


@dp.message(Command("period"))
async def cmd_period(message: types.Message, state: FSMContext):
    await period_start(message, state)


@dp.message(Command("create_task"))
async def cmd_create_task(message: types.Message, state: FSMContext):
    await task_type(message, state)

@dp.message(Command("logout"))
async def logout(message: types.Message):

    c = await conn()

    await c.execute("""
        update users
        set telegram_id = null
        where telegram_id = $1
    """, message.from_user.id)

    await c.close()

    await message.answer("Вы вышли. Введите /start для входа")
# ================= MAIN =================

async def main():

    await set_menu_button()

    asyncio.create_task(notify())

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())