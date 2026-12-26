import logging

from services.merchant_grouping import canonical_key, chain_key
from services.sheets import append_transaction, get_merchant_categories, get_merchant_rules

logger = logging.getLogger(__name__)


def classify_transactions(txs: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split parsed transactions into auto-saved and pending-confirmation lists.

    A transaction auto-saves when its merchant exactly matches history, matches
    an already-confirmed merchant-grouping rule, or merely shares a canonical key
    (first word of the name) with a merchant already in history — the known
    merchant's category is reused without asking. Only merchants with no
    resemblance to anything seen before are left pending for manual confirmation.
    """
    try:
        known_exact = get_merchant_categories()
    except Exception:
        known_exact = {}
    try:
        known_rules = get_merchant_rules()
    except Exception:
        known_rules = {}

    # Group history by both keys: the original first-word key and the number-stripped
    # chain key (so "Maxi 135" finds "Maxi 149", "216 - C Market 613" finds "C Market 322").
    # known_exact is newest-first, so setdefault keeps the most recent merchant's category.
    known_groups: dict[str, tuple[str, str]] = {}
    for merchant, category in known_exact.items():
        for k in (canonical_key(merchant), chain_key(merchant)):
            known_groups.setdefault(k, (merchant, category))

    auto_saved: list[dict] = []
    pending: list[dict] = []
    for tx in txs:
        category = lookup_category(tx["merchant"], known_exact, known_rules, known_groups)
        if category:
            tx["suggested_category"] = category
            _save(tx, auto_saved, pending)
        else:
            pending.append(tx)

    return auto_saved, pending


def lookup_category(merchant, known_exact, known_rules, known_groups):
    """Category for a merchant already known (exactly, via a confirmed rule, or as the
    same chain under a different store number); None if it needs a manual choice."""
    key = merchant.strip().lower()
    if key in known_exact:
        return known_exact[key]
    keys = (canonical_key(merchant), chain_key(merchant))
    for k in keys:
        if k in known_rules:
            return known_rules[k]
    for k in keys:
        candidate = known_groups.get(k)
        if candidate:
            return candidate[1]
    return None


def _save(tx: dict, auto_saved: list[dict], pending: list[dict]) -> None:
    try:
        append_transaction(
            date=tx["date"],
            merchant=tx["merchant"],
            amount=tx["amount"],
            category=tx["suggested_category"],
            comment=tx.get("comment", ""),
        )
        auto_saved.append(tx)
    except Exception as e:
        logger.error("Auto-save error: %s", e)
        pending.append(tx)
