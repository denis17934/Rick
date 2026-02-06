import json
import os
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.types import Message, CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")

TEST = json.loads(Path("test.json").read_text(encoding="utf-8"))

# MVP state (in-memory). For production use Redis/DB.
USER = {}  # user_id -> state dict


def get_state(user_id: int):
    if user_id not in USER:
        USER[user_id] = {
            "current_index": 0,
            "hint_used": False,
            "hint_used_on_question_id": None,
            "answers": [],  # {question_id, code, free_text}
            "awaiting_free_text": False,
            "awaiting_free_text_qid": None,
        }
    return USER[user_id]


def make_keyboard(can_hint: bool):
    kb = InlineKeyboardBuilder()
    kb.button(text="0", callback_data="ans:0")
    kb.button(text="0.5", callback_data="ans:0.5")
    kb.button(text="1", callback_data="ans:1")
    kb.button(text="2 (text)", callback_data="ans:2")
    kb.adjust(4)

    if can_hint:
        kb.row()
        kb.button(text="💡 Hint (1 time)", callback_data="hint")

    return kb.as_markup()


def classify_free_text(text: str) -> str:
    """Return '0' (Rick), '0.5' (Morty), or '1' (Watcher) using a simple heuristic."""
    t = (text or "").lower()

    r_words = ["вероят", "оптим", "логик", "модель", "метрик", "ошиб", "если", "то", "доказ", "calculate", "optimiz", "logic", "model", "metrics"]
    m_words = ["люди", "чувств", "больно", "морал", "страш", "забот", "стыд", "отношен", "people", "feel", "hurt", "moral", "care", "empath"]
    w_words = ["рамк", "масштаб", "переформ", "наблюд", "контекст", "уров", "reframe", "frame", "scale", "observer", "meta", "context"]

    r = sum(1 for w in r_words if w in t)
    m = sum(1 for w in m_words if w in t)
    w = sum(1 for w in w_words if w in t)

    if w >= r and w >= m:
        return "1"
    if m >= r and m >= w:
        return "0.5"
    return "0"


def add_answer(user_id: int, qid: str, code: str, free_text: str = ""):
    st = get_state(user_id)
    st["answers"].append({"question_id": qid, "code": code, "free_text": free_text})
    st["current_index"] += 1


def score(state: dict):
    R = M = W = 0
    free_text_count = 0

    for a in state["answers"]:
        code = a["code"]

        if code == "0":
            R += 2
        elif code == "0.5":
            M += 2
        elif code == "1":
            W += 2
        elif code == "2":
            free_text_count += 1
            cls = classify_free_text(a.get("free_text", ""))
            if cls == "0":
                R += 2
            elif cls == "0.5":
                M += 2
            else:
                W += 2

    total = max(1, R + M + W)
    pr = round(R / total * 100)
    pm = round(M / total * 100)
    pw = 100 - pr - pm

    base = TEST["scoring"]["iq_like_formula"]["base"]
    iq = base + (R * 2 + W * 1) + (free_text_count * 2)
    iq = max(70, min(160, iq))

    return iq, pr, pm, pw


def render_result(state: dict) -> str:
    iq, pr, pm, pw = score(state)
    return (
        "Result:\n"
        f"IQ-like: {iq}\n"
        f"Rick: {pr}%\n"
        f"Morty: {pm}%\n"
        f"Watcher: {pw}%\n\n"
        "(Fictional cognitive index. Not a clinical IQ test.)"
    )


async def send_question(bot: Bot, chat_id: int, user_id: int):
    st = get_state(user_id)
    idx = st["current_index"]

    if idx >= len(TEST["questions"]):
        await bot.send_message(chat_id, render_result(st))
        return

    q = TEST["questions"][idx]
    can_hint = not st["hint_used"]

    text = (
        f"Question {idx + 1}/10:\n{q['text']}\n\n"
        f"0: {q['options']['0']}\n"
        f"0.5: {q['options']['0.5']}\n"
        f"1: {q['options']['1']}\n"
        f"2: {q['options']['2']}"
    )

    await bot.send_message(chat_id, text, reply_markup=make_keyboard(can_hint))


dp = Dispatcher()


@dp.message(F.text.in_({"/start", "start"}))
async def start(m: Message, bot: Bot):
    st = get_state(m.from_user.id)
    st.update(
        {
            "current_index": 0,
            "hint_used": False,
            "hint_used_on_question_id": None,
            "answers": [],
            "awaiting_free_text": False,
            "awaiting_free_text_qid": None,
        }
    )
    await m.answer("Let’s go. 10 questions. You have 1 hint total.")
    await send_question(bot, m.chat.id, m.from_user.id)


@dp.callback_query(F.data == "hint")
async def hint(c: CallbackQuery, bot: Bot):
    st = get_state(c.from_user.id)
    if st["hint_used"]:
        await c.answer("Hint already used.", show_alert=True)
        return

    idx = st["current_index"]
    q = TEST["questions"][idx]
    st["hint_used"] = True
    st["hint_used_on_question_id"] = q["id"]

    await c.message.answer(TEST["rules"]["global_hint_text"])
    await c.answer()


@dp.callback_query(F.data.startswith("ans:"))
async def answer(c: CallbackQuery, bot: Bot):
    st = get_state(c.from_user.id)
    idx = st["current_index"]

    if idx >= len(TEST["questions"]):
        await c.answer()
        return

    q = TEST["questions"][idx]
    code = c.data.split(":", 1)[1]

    if code == "2":
        st["awaiting_free_text"] = True
        st["awaiting_free_text_qid"] = q["id"]
        await c.message.answer("Type your answer (1–3 sentences).")
        await c.answer()
        return

    add_answer(c.from_user.id, q["id"], code)
    await c.answer("OK")
    await send_question(bot, c.message.chat.id, c.from_user.id)


@dp.message()
async def free_text(m: Message, bot: Bot):
    st = get_state(m.from_user.id)
    if not st["awaiting_free_text"]:
        return

    qid = st["awaiting_free_text_qid"]
    st["awaiting_free_text"] = False
    st["awaiting_free_text_qid"] = None

    add_answer(m.from_user.id, qid, "2", free_text=m.text or "")
    await m.answer("OK")
    await send_question(bot, m.chat.id, m.from_user.id)


async def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing. Put it into .env as BOT_TOKEN=...")
    bot = Bot(BOT_TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())