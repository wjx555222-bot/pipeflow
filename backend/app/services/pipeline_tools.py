"""Bounded transformations for list-shaped workflow data."""

import json
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from app.core.safe_expression import evaluate


def parse_json_value(value) -> str:
    """Reject ambiguous JSON before downstream nodes use silently overwritten data."""
    def unique_fields(pairs):
        record = {}
        for key, item in pairs:
            if key in record:
                raise ValueError("JSON contains duplicate fields; keep each field once")
            record[key] = item
        return record
    def finite_constant(_):
        raise ValueError("JSON numbers must be finite")
    if isinstance(value, str):
        if len(value) > 100_000:
            raise ValueError("JSON parser input exceeds 100 KB")
        try:
            parsed = json.loads(value, object_pairs_hook=unique_fields, parse_constant=finite_constant)
        except RecursionError as exc:
            raise ValueError("JSON nesting is too deep") from exc
    else:
        parsed = value
    return json.dumps(parsed, ensure_ascii=False, indent=2, allow_nan=False)


def _rows(inputs: dict, field: str) -> list:
    if not isinstance(field, str) or not field.isidentifier():
        raise ValueError("List field must be a simple name")
    rows = inputs.get(field)
    if not isinstance(rows, list) or len(rows) > 200:
        raise ValueError(f"{field} must be a list of at most 200 items")
    if len(json.dumps(rows, ensure_ascii=False)) > 100_000:
        raise ValueError("Input list exceeds 100 KB")
    return rows


def _field(row: dict, field: str):
    if not isinstance(row, dict) or not field.isidentifier() or field not in row:
        raise ValueError(f"Each item needs field: {field}")
    value = row[field]
    if type(value) not in (str, int, float, bool, type(None)):
        raise ValueError("Matching fields must contain simple values")
    return value


def _encoded(value: dict) -> str:
    result = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if len(result) > 100_000:
        raise ValueError("Tool output exceeds 100 KB")
    return result


def filter_items(config: dict, inputs: dict) -> str:
    rows = _rows(inputs, str(config.get("items_field", "items")))
    expression = str(config.get("expression", "True"))
    results = [item for index, item in enumerate(rows)
               if bool(evaluate(expression, {"item": item, "index": index, "input": inputs}))]
    return _encoded({"items": results, "matched_count": len(results), "total_count": len(rows)})


def deduplicate_items(config: dict, inputs: dict) -> str:
    rows = _rows(inputs, str(config.get("items_field", "items")))
    field = str(config.get("key_field", "id"))
    seen, results = set(), []
    for row in rows:
        value = _field(row, field)
        key = (type(value).__name__, value)
        if key not in seen:
            seen.add(key)
            results.append(row)
    return _encoded({"items": results, "removed_count": len(rows) - len(results), "total_count": len(rows)})


def sort_items(config: dict, inputs: dict) -> str:
    """Stable numeric or text ordering; missing keys and mixed types fail visibly."""
    rows = _rows(inputs, str(config.get("items_field", "items")))
    field = str(config.get("sort_field", "amount"))
    order = config.get("order", "ascending")
    if not field.isidentifier():
        raise ValueError("Sort field must be a simple name")
    if order not in ("ascending", "descending"):
        raise ValueError("Sort order must be ascending or descending")
    raw_limit = config.get("limit")
    if raw_limit in (None, ""):
        limit = None
    else:
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError) as exc:
            raise ValueError("Sort limit must be an integer from 1 to 200") from exc
        if isinstance(raw_limit, bool) or str(raw_limit).strip() != str(limit) or not 1 <= limit <= 200:
            raise ValueError("Sort limit must be an integer from 1 to 200")
    non_null = []
    null_rows = []
    kind = None
    for row in rows:
        value = _field(row, field)
        if value is None:
            null_rows.append(row)
            continue
        current_kind = "number" if type(value) in (int, float) else "text" if isinstance(value, str) else "invalid"
        if current_kind == "invalid" or (kind is not None and current_kind != kind):
            raise ValueError("Sort field must contain only numbers or only text")
        kind = current_kind
        if kind == "number":
            number = Decimal(str(value))
            if not number.is_finite():
                raise ValueError("Sort number must be finite")
            key = number
        else:
            key = value.casefold()
        non_null.append((key, row))
    non_null.sort(key=lambda pair: pair[0], reverse=order == "descending")
    results = [row for _, row in non_null] + null_rows
    if limit is not None:
        results = results[:limit]
    return _encoded({"items": results, "total_count": len(rows), "selected_count": len(results),
                     "sort_field": field, "order": order})


def group_items(config: dict, inputs: dict) -> str:
    rows = _rows(inputs, str(config.get("items_field", "items")))
    group_field = str(config.get("group_field", "category"))
    value_field = str(config.get("value_field", "amount"))
    groups = defaultdict(lambda: {"count": 0, "total": Decimal(0)})
    for row in rows:
        key = _field(row, group_field)
        if key is None:
            raise ValueError("Group field cannot be null")
        try:
            value = Decimal(str(_field(row, value_field)))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"{value_field} must be numeric") from exc
        if not value.is_finite() or abs(value) > Decimal("1000000000000"):
            raise ValueError("Numeric value is out of range")
        group = groups[(type(key).__name__, key)]
        group["count"] += 1
        group["total"] += value
    results = [{"group": key, "count": data["count"], "sum": str(data["total"]),
                "average": str(data["total"] / data["count"])}
               for (_, key), data in groups.items()]
    return _encoded({"groups": results, "group_count": len(results), "total_count": len(rows)})


def join_items(config: dict, inputs: dict) -> str:
    left = _rows(inputs, str(config.get("left_field", "left")))
    right = _rows(inputs, str(config.get("right_field", "right")))
    key_field = str(config.get("key_field", "id"))
    right_index = defaultdict(list)
    for row in right:
        right_index[(type(_field(row, key_field)).__name__, _field(row, key_field))].append(row)
    results = []
    for row in left:
        key = _field(row, key_field)
        for match in right_index.get((type(key).__name__, key), []):
            results.append({"left": row, "right": match})
            if len(results) > 200:
                raise ValueError("Join produces more than 200 matches")
    return _encoded({"matches": results, "match_count": len(results)})
