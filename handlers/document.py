import logging

from telegram import Update
from telegram.ext import ContextTypes

from config import CATEGORIES, CONFIRMING
from handlers.photo import _merge_pending
from keyboards import confirm_keyboard, format_card
from services.categorize import classify_transactions
from services.sheets import get_existing_transactions
from services.statement import (
    drop_duplicates,
    extract_text,
    is_freedom_statement,
    parse_statement,
)

logger = logging.getLogger(__name__)

_MAX_PDF_BYTES = 15 * 1024 * 1024
_TG_LIMIT = 3900


def _line(t: dict) -> str:
    merchant = f" {t['merchant']}" if t["merchant"] else ""
    return f"• {t['date']}{merchant} - {t['amount']} RSD → {t['suggested_category']}"


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    doc = update.message.document
    msg = await update.message.reply_text("📄 Читаю выписку...")

    if doc.file_size and doc.file_size > _MAX_PDF_BYTES:
        await msg.edit_text("❌ Файл слишком большой для разбора.")
        return -1

    try:
        file = await doc.get_file()
        pdf_bytes = bytes(await file.download_as_bytearray())
        text = extract_text(pdf_bytes)
    except Exception as e:
        logger.error("PDF read error: %s", e, exc_info=True)
        await msg.edit_text("❌ Не удалось прочитать PDF.")
        return -1

    if not is_freedom_statement(text):
        await msg.edit_text("❌ Это не похоже на выписку Freedom Bank. Пока умею читать только их формат.")
        return -1

    result = parse_statement(text)
    txs = result["txs"]
    if not txs:
        await msg.edit_text("❌ Расходов в выписке не нашёл.")
        return -1

    # Skip what is already in the sheet (e.g. entered earlier from screenshots).
    dups = 0
    try:
        txs, dups = drop_duplicates(txs, get_existing_transactions())
    except Exception as e:
        logger.error("Duplicate check failed, continuing without it: %s", e)

    for tx in txs:
        tx["suggested_category"] = tx["suggested_category"] or CATEGORIES[0]

    # No merchant in the statement → nothing to match history on; never auto-save
    # those (an empty name would collide with earlier bare-amount entries).
    named = [t for t in txs if t["merchant"]]
    auto_saved, pending_named = classify_transactions(named)
    keep = {id(t) for t in pending_named}
    pending = [t for t in txs if id(t) in keep or not t["merchant"]]  # statement order

    info = [f"📄 Расходов в выписке: {len(result['txs'])}"]
    if dups:
        info.append(f"⏭ Уже были в таблице, пропустил: {dups}")
    if result["converted"] and result["rate"]:
        info.append(
            f"💱 В RSD пересчитано по курсу выписки (~{result['rate']:.1f} RSD за USD): "
            f"{result['converted']} — суммы приблизительные, пометил в комментарии"
        )
    info.append(f"🙈 Не расходы (вклады, переводы) пропущено: {result['ignored']}")
    if auto_saved:
        report = "\n".join(_line(t) for t in auto_saved)
        if len(report) > _TG_LIMIT:
            report = report[:_TG_LIMIT] + "\n…"
        info.append(f"\n✅ Сразу записано ({len(auto_saved)}):\n{report}")
    if pending:
        info.append(f"\n❓ Нужна категория: {len(pending)}")
    await msg.edit_text("\n".join(info))

    if not pending:
        return -1

    await _merge_pending(context, update.effective_chat.id, context.user_data, auto_saved, pending)
    all_txs = context.user_data["txs"]
    idx = context.user_data["tx_idx"]
    await update.message.reply_text(
        format_card(all_txs[idx], idx=idx, total=len(all_txs)),
        reply_markup=confirm_keyboard(idx=idx),
        parse_mode="HTML",
    )
    return CONFIRMING
