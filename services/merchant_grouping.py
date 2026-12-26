import re

_TRAILING_PUNCT_RE = re.compile(r"[^\w.]+$")


def canonical_key(merchant: str) -> str:
    """Chain name used to group near-duplicate merchants from the same chain.
    Bank descriptors vary in what they tack onto the chain name — a store id
    ("Maxi 1234" vs "Maxi 5678"), a branch code ("Univerexport-MP135"), or a
    location that's sometimes present and sometimes not ("Univerexport Mokrin"
    vs "Univerexport"). All of that reliably comes after the chain name, so we
    use the first word as the key; a first word under 3 chars is usually an
    abbreviation too ambiguous to group on ("BS", "AU"), so fall back to the
    full string in that case (no grouping, but no false merges either)."""
    name = " ".join(merchant.strip().lower().split())
    first_word = _TRAILING_PUNCT_RE.sub("", name.split(" ", 1)[0]) if name else name
    return first_word if len(first_word) >= 3 else name


_LEADING_CODE_RE = re.compile(r"^\d+\s*[-–]\s*")
_NOISE_RE = re.compile(r"[*_,;:()]+")


def chain_key(merchant: str) -> str:
    """Chain name with store numbers stripped, so "Maxi 135" / "Maxi 149",
    "213 - Maxi 149" / "Maxi 767", "C Market 322" / "216 - C Market 613" and
    "Dm Drogerie Markt J010" / "Dm Drogerie Markt" all collapse to one key.
    Drops a leading store code ("213 - "), and any word containing a digit
    (store ids like 149, P-089, J010). Uses the first word, or the first two
    when the first is too short to be a reliable chain name ("c market")."""
    name = " ".join(merchant.strip().lower().split())
    name = _LEADING_CODE_RE.sub("", name)
    words = [w for w in _NOISE_RE.sub(" ", name).split() if not any(ch.isdigit() for ch in w)]
    words = [_TRAILING_PUNCT_RE.sub("", w) for w in words]
    words = [w for w in words if w]
    if not words:
        return canonical_key(merchant)
    return words[0] if len(words[0]) >= 3 else " ".join(words[:2])
