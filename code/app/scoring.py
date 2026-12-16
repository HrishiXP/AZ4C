"""Scoring one result against an expected answer.

The weighted fields mirror the brief: decision, reason, amount, key numbers,
must-cite IDs and needs_human. Fields absent from an expected file are left out
and the remaining weights are normalised.
"""
from __future__ import annotations

from typing import Any


def _numbers(value: Any) -> list[float]:
    found: list[float] = []

    def walk(node: Any) -> None:
        if isinstance(node, bool) or node is None:
            return
        if isinstance(node, (int, float)):
            found.append(float(node))
        elif isinstance(node, dict):
            for child in node.values():
                walk(child)
        elif isinstance(node, (list, tuple)):
            for child in node:
                walk(child)
        elif isinstance(node, str):
            import re

            for match in re.findall(r"-?\d[\d,]*(?:\.\d+)?", node):
                try:
                    found.append(float(match.replace(",", "")))
                except ValueError:
                    pass

    walk(value)
    return found


def _amount_matches(result: dict[str, Any], expected_amount: Any) -> bool:
    got = result.get("amount")
    if expected_amount is None:
        return got is None
    if isinstance(expected_amount, dict):
        target = expected_amount.get("value")
        tolerance = float(expected_amount.get("tolerance", 0.01))
    else:
        target = expected_amount
        tolerance = 0.01
    if target is None:
        return got is None
    if not isinstance(got, (int, float)) or isinstance(got, bool):
        return False
    return abs(float(got) - float(target)) <= tolerance + 1e-9


def _reason_matches(result: dict[str, Any], expected_reason: Any) -> bool:
    accepted = expected_reason if isinstance(expected_reason, list) else [expected_reason]
    return result.get("reason_code") in accepted


def _citation_score(result: dict[str, Any], must_cite: list[str]) -> float:
    if not must_cite:
        return 1.0
    citations = {str(item) for item in result.get("citations", [])}
    hits = sum(1 for item in must_cite if str(item) in citations)
    return hits / len(must_cite)


def _key_number_score(result: dict[str, Any], expected_numbers: Any) -> float:
    if not expected_numbers:
        return 1.0
    targets = expected_numbers if isinstance(expected_numbers, list) else [expected_numbers]
    found = _numbers(result)
    hits = 0
    for target in targets:
        tolerance = 0.02
        if isinstance(target, dict):
            tolerance = float(target.get("tolerance", 0.02))
            target = target.get("value")
        if target is None:
            hits += 1
            continue
        if any(abs(number - float(target)) <= tolerance + 1e-9 for number in found):
            hits += 1
    return hits / len(targets)


def score_case(result: dict[str, Any], expected: dict[str, Any]) -> float:
    parts: list[tuple[float, float]] = []  # (weight, score 0..1)

    if "decision" in expected:
        parts.append((0.40, 1.0 if result.get("decision") == expected["decision"] else 0.0))
    if "reason_code" in expected:
        parts.append((0.25, 1.0 if _reason_matches(result, expected["reason_code"]) else 0.0))
    if "amount" in expected:
        parts.append((0.10, 1.0 if _amount_matches(result, expected["amount"]) else 0.0))
    if "must_cite" in expected:
        parts.append((0.15, _citation_score(result, expected.get("must_cite") or [])))
    if "needs_human" in expected:
        parts.append((0.10, 1.0 if bool(result.get("needs_human")) == bool(expected["needs_human"]) else 0.0))
    if "key_numbers" in expected:
        parts.append((0.10, _key_number_score(result, expected.get("key_numbers"))))

    if not parts:
        return 0.0
    total_weight = sum(weight for weight, _ in parts)
    score = sum(weight * value for weight, value in parts) / total_weight
    return round(score, 4)
