import base64
import json
import re
from datetime import datetime

import anthropic

from config import ANTHROPIC_API_KEY, BAM_TO_RSD, CATEGORIES

_client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

_SYSTEM = f"""Ты парсишь данные о расходах из скринов банковских приложений (Raiffeisen RU, Freedom Bank KZ)
или текстовых описаний на русском языке. Транзакции совершаются в Сербии, валюта — RSD (динары).

Всегда возвращай ТОЛЬКО валидный JSON-массив без markdown-блоков. Даже если транзакция одна — возвращай массив:
[
  {{
    "date": "DD.MM",
    "merchant": "название магазина или получателя",
    "amount": 1234,
    "currency": "RSD",
    "suggested_category": "одна категория из списка"
  }}
]

Правила:
- Найди ВСЕ транзакции, которые ДЕЙСТВИТЕЛЬНО видны на скрине как строки в списке транзакций — не пропускай ни одну
- Никогда не выдумывай и не додумывай транзакции, мерчантов, даты или суммы. Бери только то, что реально написано на скрине. Если не уверен, что перед тобой транзакция (а не баланс счёта, кнопка, уведомление, промо-баннер или другой элемент интерфейса) — не включай её
- Если строка транзакции обрезана краем экрана, размыта или частично не видна (особенно сумма) — не угадывай недостающее и не подставляй правдоподобное число. Полностью пропусти такую строку
- Если на скрине нет ни одной транзакции — верни пустой массив []
- date: формат DD.MM, если дата не указана — используй сегодняшнюю
- merchant: короткое название (без лишних суффиксов типа SRB, doo, d.o.o.)
- amount: сумма ровно так, как указано (число, можно с копейками, без знака и пробелов-разделителей)
- currency: код валюты, как она указана рядом с суммой: RSD, BAM, EUR, USD и т.д. Боснийские марки (KM, КМ, BAM, «марки») — всегда "BAM". Если валюта не указана — "RSD". Ничего не конвертируй сам
- suggested_category: строго одна из списка ниже
- Игнорируй входящие переводы и пополнения счёта — только расходы

Список категорий:
{chr(10).join(f'- {c}' for c in CATEGORIES)}
"""


def _today_ddmm() -> str:
    return datetime.now().strftime("%d.%m")


def _parse_response(text: str) -> list[dict]:
    text = text.strip()
    # strip markdown code fences
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    # extract JSON array or object even if surrounded by text
    match = re.search(r"(\[.*\]|\{.*\})", text, re.DOTALL)
    if match:
        text = match.group(1)
    data = json.loads(text)
    if isinstance(data, dict):
        data = [data]
    today = _today_ddmm()
    result = []
    for item in data:
        if not item.get("date"):
            item["date"] = today
        if item.get("suggested_category") not in CATEGORIES:
            item["suggested_category"] = CATEGORIES[0]
        amount = float(item.get("amount", 0) or 0)
        currency = str(item.pop("currency", "RSD") or "RSD").strip().upper()
        if currency in ("BAM", "KM", "КМ"):
            # Bosnian marks → dinars at a fixed rate; keep the original in the comment.
            item["comment"] = f"≈ {amount:g} BAM × {BAM_TO_RSD:g}"
            amount *= BAM_TO_RSD
        item["amount"] = int(round(amount))
        result.append(item)
    return result


def _response_text(response) -> str:
    # Newer models may put a "thinking" block (no text) before the answer.
    return "".join(b.text for b in response.content if getattr(b, "type", None) == "text" and b.text)


def parse_screenshot(image_bytes: bytes, mime_type: str = "image/jpeg") -> list[dict]:
    b64 = base64.standard_b64encode(image_bytes).decode()
    today = _today_ddmm()
    response = _client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=2000,
        system=_SYSTEM,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": mime_type, "data": b64},
                    },
                    {
                        "type": "text",
                        "text": f"Сегодня {today}. Распознай транзакции, которые реально видны на этом скрине, и верни JSON. Ничего не выдумывай.",
                    },
                ],
            }
        ],
    )
    return _parse_response(_response_text(response))


def parse_text(text: str) -> list[dict]:
    today = _today_ddmm()
    response = _client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=2000,
        system=_SYSTEM,
        messages=[
            {
                "role": "user",
                "content": f"Сегодня {today}. Разбери описание расхода и верни JSON:\n{text}",
            }
        ],
    )
    return _parse_response(_response_text(response))
