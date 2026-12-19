import logging

# Force this import eagerly, single-threaded, at startup. apscheduler otherwise
# resolves its 'date' trigger lazily via importlib on first job_queue.run_once()
# call — if several album photos arrive at once, multiple concurrent first-time
# lazy loads can race and raise OSError("Resource deadlock avoided").
import apscheduler.triggers.date  # noqa: F401

from telegram import Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ConversationHandler,
    MessageHandler,
    PicklePersistence,
    filters,
)

from config import TELEGRAM_TOKEN, CONFIRMING, CHOOSING_CATEGORY
from handlers.photo import handle_photo
from handlers.text import handle_text
from keyboards import category_keyboard, confirm_keyboard, format_card
from services.sheets import add_merchant_rule, append_transaction, get_month_total, repair_summary_formulas

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


async def cmd_start(update: Update, context) -> None:
    await update.message.reply_text(
        "👋 Привет! Я записываю расходы в таблицу.\n\n"
        "Пришли скрин транзакции из банка или напиши текстом:\n"
        "<i>Кофе 500</i> или <i>Wolt 1200 RSD еда</i>",
        parse_mode="HTML",
    )


async def cmd_repair(update: Update, context) -> None:
    msg = await update.message.reply_text("🔧 Восстанавливаю формулы в листе 'суммы по месяцам'...")
    try:
        repair_summary_formulas()
        await msg.edit_text("✅ Формулы восстановлены.")
    except Exception as e:
        logger.error("Repair error: %s", e)
        await msg.edit_text(f"❌ Ошибка: {e}")


async def cmd_cancel(update: Update, context) -> int:
    context.user_data.clear()
    await update.message.reply_text("Отменено.")
    return ConversationHandler.END


def _current_tx(context) -> tuple[dict, int, int]:
    txs = context.user_data.get("txs", [])
    idx = context.user_data.get("tx_idx", 0)
    return txs[idx], idx, len(txs)


async def _show_next(query, context, idx: int) -> int:
    """Show next transaction or finish."""
    txs = context.user_data.get("txs", [])
    if idx >= len(txs):
        # Build full report: auto-saved + manually confirmed
        auto_saved = context.user_data.get("auto_saved", [])
        confirmed = context.user_data.get("confirmed", [])
        all_saved = auto_saved + confirmed
        report = ""
        if all_saved:
            lines = "\n".join(
                f"• {t['date']} {t['merchant']} - {t['amount']} RSD → {t['suggested_category']}"
                for t in all_saved
            )
            report = f"Записано ({len(all_saved)}):\n{lines}"

        # Monthly total
        saved = context.user_data.get("saved_dates", [])
        summary = ""
        if saved:
            try:
                month_num = int(saved[-1].split(".")[1])
                total = get_month_total(month_num)
                from config import MONTH_NAMES
                month_name = MONTH_NAMES.get(month_num, str(month_num))
                if total is not None:
                    summary = f"\n\n📊 Итого за {month_name}: {total:,} RSD".replace(",", " ")
            except Exception:
                pass

        text = f"✅ Все транзакции обработаны."
        if report:
            text += f"\n\n{report}"
        text += summary
        await query.edit_message_text(text)
        context.user_data.clear()
        return ConversationHandler.END
    context.user_data["tx_idx"] = idx
    tx = txs[idx]
    await query.edit_message_text(
        format_card(tx, idx=idx, total=len(txs)),
        reply_markup=confirm_keyboard(idx=idx, merge_candidate=tx.get("merge_candidate")),
        parse_mode="HTML",
    )
    return CONFIRMING


async def _confirm_and_advance(query, context, idx: int) -> int:
    """Save the transaction at idx and move to the next one. Shared by the plain
    confirm button and the merge_yes/merge_once flow (which pre-set the category
    before calling this)."""
    txs = context.user_data.get("txs", [])
    tx = txs[idx]
    try:
        append_transaction(
            date=tx["date"],
            merchant=tx["merchant"],
            amount=tx["amount"],
            category=tx["suggested_category"],
            comment=tx.get("comment", ""),
        )
        dates = context.user_data.setdefault("saved_dates", [])
        dates.append(tx["date"])
        context.user_data.setdefault("confirmed", []).append(tx)
        await query.answer(f"✅ {tx['merchant']} добавлен", show_alert=False)
    except Exception as e:
        logger.error("Sheets error: %s", e)
        await query.answer("❌ Ошибка записи", show_alert=True)
    return await _show_next(query, context, idx + 1)


async def cb_confirm(update: Update, context) -> int:
    query = update.callback_query
    await query.answer()
    idx = int(query.data.split(":")[1])
    return await _confirm_and_advance(query, context, idx)


async def cb_merge_yes(update: Update, context) -> int:
    """User confirmed a new merchant is the same chain as a known one — save the
    rule so future store-id variants of it auto-categorize without asking."""
    query = update.callback_query
    await query.answer()
    idx = int(query.data.split(":")[1])
    txs = context.user_data.get("txs", [])
    tx = txs[idx]
    mc = tx.pop("merge_candidate", None)
    if mc:
        tx["suggested_category"] = mc["category"]
        try:
            add_merchant_rule(mc["canonical_key"], mc["category"], tx["merchant"])
        except Exception as e:
            logger.error("add_merchant_rule error: %s", e)
    return await _confirm_and_advance(query, context, idx)


async def cb_merge_once(update: Update, context) -> int:
    """User accepted the suggested category for just this transaction, without
    turning it into a standing rule."""
    query = update.callback_query
    await query.answer()
    idx = int(query.data.split(":")[1])
    txs = context.user_data.get("txs", [])
    mc = txs[idx].pop("merge_candidate", None)
    if mc:
        txs[idx]["suggested_category"] = mc["category"]
    return await _confirm_and_advance(query, context, idx)


async def cb_skip(update: Update, context) -> int:
    query = update.callback_query
    await query.answer("Пропущено")
    idx = int(query.data.split(":")[1])
    return await _show_next(query, context, idx + 1)


async def cb_cancel(update: Update, context) -> int:
    query = update.callback_query
    await query.answer()
    await query.edit_message_text("Отменено.")
    context.user_data.clear()
    return ConversationHandler.END


async def cb_edit_category(update: Update, context) -> int:
    query = update.callback_query
    await query.answer()
    idx = int(query.data.split(":")[1])
    await query.edit_message_reply_markup(reply_markup=category_keyboard(idx=idx))
    return CHOOSING_CATEGORY


async def cb_choose_category(update: Update, context) -> int:
    """Picking a category from the full list is itself a confirmation — save
    right away instead of asking the user to also tap "Добавить"."""
    query = update.callback_query
    await query.answer()
    _, idx_str, category = query.data.split(":", 2)
    idx = int(idx_str)
    txs = context.user_data.get("txs", [])
    txs[idx]["suggested_category"] = category
    txs[idx].pop("merge_candidate", None)  # manual choice overrides any merge suggestion
    context.user_data["txs"] = txs
    return await _confirm_and_advance(query, context, idx)


async def cb_back(update: Update, context) -> int:
    query = update.callback_query
    await query.answer()
    idx = int(query.data.split(":")[1])
    txs = context.user_data.get("txs", [])
    await query.edit_message_text(
        format_card(txs[idx], idx=idx, total=len(txs)),
        reply_markup=confirm_keyboard(idx=idx, merge_candidate=txs[idx].get("merge_candidate")),
        parse_mode="HTML",
    )
    return CONFIRMING


async def cb_stale(update: Update, context) -> None:
    query = update.callback_query
    await query.answer("Эта карточка устарела — бот перезапускался. Пришли скрин заново.", show_alert=True)
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass


async def on_error(update: object, context) -> None:
    logger.error("Unhandled exception: %s", context.error, exc_info=context.error)
    if isinstance(update, Update) and update.effective_chat:
        try:
            await context.bot.send_message(
                chat_id=update.effective_chat.id,
                text="⚠️ Что-то пошло не так при обработке. Попробуй прислать ещё раз.",
            )
        except Exception:
            pass


def main() -> None:
    # Running locally, the process can restart unexpectedly (crash, Mac sleep/wake,
    # a code update) — persist pending-review state to disk so an in-progress card
    # survives a restart instead of pointing at memory that's gone.
    persistence = PicklePersistence(filepath="bot_state.pickle")
    app = Application.builder().token(TELEGRAM_TOKEN).persistence(persistence).build()
    app.add_error_handler(on_error)

    conv = ConversationHandler(
        entry_points=[
            MessageHandler(filters.PHOTO, handle_photo),
            MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text),
        ],
        states={
            CONFIRMING: [
                # Allow additional album photos to arrive while confirming
                MessageHandler(filters.PHOTO, handle_photo),
                    CallbackQueryHandler(cb_confirm, pattern=r"^confirm:"),
                CallbackQueryHandler(cb_merge_yes, pattern=r"^merge_yes:"),
                CallbackQueryHandler(cb_merge_once, pattern=r"^merge_once:"),
                CallbackQueryHandler(cb_skip, pattern=r"^skip:"),
                CallbackQueryHandler(cb_cancel, pattern=r"^cancel$"),
                CallbackQueryHandler(cb_edit_category, pattern=r"^edit_category:"),
            ],
            CHOOSING_CATEGORY: [
                CallbackQueryHandler(cb_choose_category, pattern=r"^cat:"),
                CallbackQueryHandler(cb_back, pattern=r"^back:"),
            ],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        per_message=False,
        persistent=True,
        name="budget_conversation",
    )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("repair", cmd_repair))
    app.add_handler(conv)
    # Buttons on a card whose conversation state is gone (e.g. Railway redeploy wipes
    # bot_state.pickle) match no handler above — tell the user instead of staying silent.
    app.add_handler(CallbackQueryHandler(cb_stale))

    logger.info("Bot started")
    # Running locally, the Mac sleeps sometimes — pick up messages sent while
    # offline on wake instead of silently discarding them.
    app.run_polling(drop_pending_updates=False)


if __name__ == "__main__":
    main()
