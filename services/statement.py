"""Deterministic parser for Freedom Bank Kazakhstan account statements (PDF).

The statement is a USD account; card purchases carry the original amount and
currency in the description ("Сумма транзакции: 2961 RSD"). Parsing is plain
text/regex on purpose — no LLM involved, so nothing can be invented.
"""
import io
import re
import statistics
from collections import Counter

from pypdf import PdfReader

_PAGE_HEADER_RE = re.compile(r"ДАТА\s+ОПЕРАЦИИ\s+НОМЕР\s+ДОКУМЕНТА\s+СУММА\s+НАЗНАЧЕНИЕ ПЛАТЕЖА\s*")
_FOOTER_RE = re.compile(r"\nОперации:\s*\d+.*$", re.DOTALL)
_ROW_SPLIT_RE = re.compile(r"\n(?=\d\d\.\d\d\.\d{4}\s+\d+\s+-?\d)")
_ROW_RE = re.compile(
    r"^(\d\d)\.(\d\d)\.(\d{4})\s+(\d+)\s+(-?\d[\d\s ]*\.\d\d)\s+(.*)$", re.DOTALL
)
_TX_DATE_RE = re.compile(r"Дата транзакции:\s*(\d\d)\.(\d\d)\.\d{4}")
_TX_AMOUNT_RE = re.compile(r"Сумма транзакции:\s*(\d[\d\s]*(?:\.\d+)?)\s*([A-Z]{3})")

ATM_MERCHANT = "Снятие наличных"
FEE_MERCHANT = "Комиссия за снятие наличных"
FEE_CATEGORY = "штрафы, налоги, комиссии"


def is_freedom_statement(text: str) -> bool:
    return "Выписка по текущему счету" in text and "Движение денег" in text


def extract_text(pdf_bytes: bytes) -> str:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def _usd(raw: str) -> float:
    return float(re.sub(r"[\s ]", "", raw))


def _merchant(body: str) -> str:
    if "\\" not in body:
        return ""
    return body.rsplit("\\", 1)[1].strip()


def parse_statement(text: str) -> dict:
    """Return {"txs": [...], "ignored": int, "rate": float|None, "converted": int}.

    Each tx: date (DD.MM, the real purchase date), merchant ("" when the bank
    gives none), amount (int RSD), comment, suggested_category.
    Only card purchases, ATM cash withdrawals and fees are expenses; deposit
    movements and own-funds transfers are ignored.
    """
    text = _PAGE_HEADER_RE.sub("", text)
    text = _FOOTER_RE.sub("", text)
    start = text.find("Движение денег")
    body_text = text[start + len("Движение денег"):] if start >= 0 else text

    raw = []  # kind, date, merchant, usd_abs, orig_amount, orig_cur
    ignored = 0
    for chunk in _ROW_SPLIT_RE.split(body_text.strip()):
        m = _ROW_RE.match(chunk.strip())
        if not m:
            continue
        dd, mm, _yyyy, _doc, amount_raw, desc = m.groups()
        usd = _usd(amount_raw)
        desc = re.sub(r"\s+", " ", desc).strip()
        if usd >= 0:
            ignored += 1
            continue
        usd_abs = -usd
        tx_date = _TX_DATE_RE.search(desc)
        date = f"{tx_date.group(1)}.{tx_date.group(2)}" if tx_date else f"{dd}.{mm}"
        orig = _TX_AMOUNT_RE.search(desc)
        orig_amount = float(re.sub(r"\s", "", orig.group(1))) if orig else None
        orig_cur = orig.group(2) if orig else None

        if "Снятие наличных" in desc and orig:
            raw.append(("atm", date, ATM_MERCHANT, usd_abs, orig_amount, orig_cur))
        elif desc.startswith("Комиссия"):
            raw.append(("fee", date, FEE_MERCHANT, usd_abs, None, None))
        elif "Покупка" in desc and orig:
            raw.append(("purchase", date, _merchant(desc), usd_abs, orig_amount, orig_cur))
        else:
            ignored += 1

    # RSD per USD, inferred from the statement's own RSD purchases.
    ratios = [r[4] / r[3] for r in raw if r[5] == "RSD" and r[3] > 0]
    rate = statistics.median(ratios) if ratios else None

    txs, converted = [], 0
    for kind, date, merchant, usd_abs, orig_amount, orig_cur in raw:
        comment = ""
        if orig_cur == "RSD":
            amount = round(orig_amount)
        elif rate:
            amount = round(usd_abs * rate)
            converted += 1
            orig_txt = f"{orig_amount:g} {orig_cur}, " if orig_cur else ""
            comment = f"≈ пересчёт: {orig_txt}{usd_abs:.2f} USD × {rate:.1f}"
        else:
            continue
        txs.append({
            "date": date,
            "merchant": merchant,
            "amount": amount,
            "comment": comment,
            "suggested_category": FEE_CATEGORY if kind == "fee" else None,
        })
    return {"txs": txs, "ignored": ignored, "rate": rate, "converted": converted}


def drop_duplicates(txs: list[dict], existing: Counter) -> tuple[list[dict], int]:
    """Skip statement rows already present in the sheet (same date + amount).
    Multiplicity is respected: two identical rows in the sheet cancel two."""
    left = Counter(existing)
    fresh, dups = [], 0
    for tx in txs:
        key = (tx["date"], tx["amount"])
        if left[key] > 0:
            left[key] -= 1
            dups += 1
        else:
            fresh.append(tx)
    return fresh, dups
