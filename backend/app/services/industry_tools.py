"""Deterministic, bounded tools for common professional workflows."""
import json
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation


def _rows(raw: str, label: str, limit: int = 200) -> list[dict]:
    if len(raw) > 50_000:
        raise ValueError(f"{label} is too large")
    rows = json.loads(raw)
    if not isinstance(rows, list) or len(rows) > limit or any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"{label} must be a JSON array of at most {limit} objects")
    return rows


def reconcile_entries(ledger_json: str, bank_json: str) -> str:
    """Compare entries by reference and amount without changing any records."""
    ledger = _rows(ledger_json, "ledger")
    bank = _rows(bank_json, "bank")

    def normalize(rows: list[dict], label: str):
        result = []
        for index, row in enumerate(rows):
            reference = str(row.get("reference", "")).strip()
            if not reference or len(reference) > 100:
                raise ValueError(f"{label} row {index + 1} needs a reference")
            try:
                amount = Decimal(str(row["amount"]))
            except (KeyError, InvalidOperation, ValueError) as exc:
                raise ValueError(f"{label} row {index + 1} needs a numeric amount") from exc
            if not amount.is_finite() or abs(amount) > Decimal("1000000000000"):
                raise ValueError("Amount is out of range")
            result.append((reference, amount))
        return result

    left, right = normalize(ledger, "ledger"), normalize(bank, "bank")
    left_counts, right_counts = Counter(left), Counter(right)
    unmatched_ledger = list((left_counts - right_counts).elements())
    unmatched_bank = list((right_counts - left_counts).elements())
    return json.dumps({
        "matched_count": sum((left_counts & right_counts).values()),
        "ledger_total": str(sum((amount for _, amount in left), Decimal(0))),
        "bank_total": str(sum((amount for _, amount in right), Decimal(0))),
        "difference": str(sum((amount for _, amount in left), Decimal(0)) - sum((amount for _, amount in right), Decimal(0))),
        "unmatched_ledger": [{"reference": ref, "amount": str(amount)} for ref, amount in unmatched_ledger],
        "unmatched_bank": [{"reference": ref, "amount": str(amount)} for ref, amount in unmatched_bank],
    }, ensure_ascii=False)


def financial_ratios(revenue: float, net_income: float, assets: float, liabilities: float) -> str:
    """Calculate basic ratios from supplied figures; never infer missing data."""
    values = [Decimal(str(value)) for value in (revenue, net_income, assets, liabilities)]
    if any(not value.is_finite() or abs(value) > Decimal("1000000000000000") for value in values):
        raise ValueError("Financial value is out of range")
    revenue_d, income_d, assets_d, liabilities_d = values
    if revenue_d <= 0 or assets_d <= 0 or liabilities_d < 0:
        raise ValueError("Revenue and assets must be positive; liabilities cannot be negative")
    return json.dumps({
        "net_margin_percent": str((income_d / revenue_d * 100).quantize(Decimal("0.01"))),
        "debt_to_assets_percent": str((liabilities_d / assets_d * 100).quantize(Decimal("0.01"))),
        "return_on_assets_percent": str((income_d / assets_d * 100).quantize(Decimal("0.01"))),
        "equity": str(assets_d - liabilities_d),
        "note": "Calculated from supplied values only; units and accounting period must match.",
    }, ensure_ascii=False)


def triage_logs(logs: str) -> str:
    """Summarize supplied log lines and show evidence, without executing commands."""
    if len(logs) > 50_000:
        raise ValueError("Logs are too large")
    lines = logs.splitlines()
    if len(lines) > 500:
        raise ValueError("At most 500 log lines are supported")
    errors = [line[:300] for line in lines if any(marker in line.lower() for marker in ("error", "exception", "fatal"))]
    warnings = [line[:300] for line in lines if "warn" in line.lower()]
    return json.dumps({"line_count": len(lines), "error_count": len(errors), "warning_count": len(warnings),
                       "error_examples": errors[:10], "warning_examples": warnings[:5]}, ensure_ascii=False)


def organize_news_sources(items_json: str) -> str:
    """Sort supplied source notes and flag unattributed or invalid entries."""
    rows = _rows(items_json, "items", limit=100)
    timeline, needs_review = [], []
    for index, row in enumerate(rows):
        claim, source, published = (str(row.get(key, "")).strip() for key in ("claim", "source", "date"))
        if not claim or len(claim) > 1000:
            raise ValueError(f"Item {index + 1} needs a claim of at most 1000 characters")
        try:
            date.fromisoformat(published)
        except ValueError:
            needs_review.append({"item": index + 1, "reason": "Missing or invalid date"})
        if not source:
            needs_review.append({"item": index + 1, "reason": "Missing source"})
        timeline.append({"date": published, "claim": claim, "source": source})
    timeline.sort(key=lambda item: item["date"])
    return json.dumps({"timeline": timeline, "needs_review": needs_review,
                       "note": "This organizes supplied material; it does not verify the claims."}, ensure_ascii=False)
