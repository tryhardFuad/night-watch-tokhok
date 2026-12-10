"""Night Watch compiled-rule evaluator.

Public contract:
    evaluate_ruleset(compiled, event, history, state)
      -> (decision, reason_codes, matched_rules, should_freeze, facts)
"""
from __future__ import annotations

import unicodedata
from typing import Any

try:
    from .features import compute_fact
except ImportError:  # supports running app/ as a top-level import directory
    from features import compute_fact


DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
OPERATORS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}


def _same_type_equal(left: Any, right: Any) -> bool:
    """Compare JSON values without Python's bool-is-int equality trap."""
    if left is None or right is None:
        return left is right
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    # JSON has one number type; the challenge values are whole numbers.
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    return type(left) is type(right) and left == right


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _leaf_matches(fact_value: Any, op: str, expected: Any) -> bool:
    if op == "is_missing":
        return fact_value is None

    # All other operators fail closed on missing facts.
    if fact_value is None:
        return False

    if op in {"eq", "neq"}:
        if expected is None or type(fact_value) is not type(expected):
            # Treat int and float as the same JSON number category.
            if not (_is_number(fact_value) and _is_number(expected)):
                return False
        equal = _same_type_equal(fact_value, expected)
        return equal if op == "eq" else not equal

    if op in {"gt", "gte", "lt", "lte"}:
        if not _is_number(fact_value) or not _is_number(expected):
            return False
        if op == "gt":
            return fact_value > expected
        if op == "gte":
            return fact_value >= expected
        if op == "lt":
            return fact_value < expected
        return fact_value <= expected

    if op in {"in", "not_in"}:
        if not isinstance(expected, list) or not isinstance(fact_value, (str, int, float, bool)):
            return False
        found = any(_same_type_equal(fact_value, item) for item in expected)
        return found if op == "in" else not found

    if op == "contains_any":
        if not isinstance(fact_value, str) or not isinstance(expected, list):
            return False
        if not all(isinstance(item, str) for item in expected):
            return False
        haystack = unicodedata.normalize("NFC", fact_value).lower()
        return any(
            unicodedata.normalize("NFC", item).lower() in haystack
            for item in expected
        )

    return False


def _condition_facts(condition: Any) -> set[str]:
    """Collect all leaf fact names in a nested condition."""
    found: set[str] = set()
    if not isinstance(condition, dict):
        return found
    if "fact" in condition:
        fact = condition.get("fact")
        if isinstance(fact, str) and not fact.startswith("event."):
            found.add(fact)
        return found
    for key in ("all", "any"):
        children = condition.get(key)
        if isinstance(children, list):
            for child in children:
                found.update(_condition_facts(child))
    if "not" in condition:
        found.update(_condition_facts(condition["not"]))
    return found


def _evaluate_condition(condition: Any, fact_values: dict[str, Any], event: dict) -> bool:
    if not isinstance(condition, dict):
        return False

    if "fact" in condition:
        fact_name = condition.get("fact")
        op = condition.get("op")
        if not isinstance(fact_name, str) or op not in OPERATORS:
            return False
        if fact_name.startswith("event."):
            value = event
            for part in fact_name[6:].split("."):
                if not isinstance(value, dict) or part not in value:
                    value = None
                    break
                value = value[part]
        else:
            value = fact_values.get(fact_name)
        return _leaf_matches(value, op, condition.get("value"))

    if "all" in condition:
        children = condition.get("all")
        return isinstance(children, list) and all(
            _evaluate_condition(child, fact_values, event) for child in children
        )

    if "any" in condition:
        children = condition.get("any")
        return isinstance(children, list) and any(
            _evaluate_condition(child, fact_values, event) for child in children
        )

    if "not" in condition:
        return not _evaluate_condition(condition.get("not"), fact_values, event)

    return False


def evaluate_ruleset(
    compiled: dict,
    event: dict,
    history: list[dict],
    state: dict,
) -> tuple[str, list[str], list[str], bool, dict]:
    """Evaluate the live compiled ruleset and return its five-part contract.

    The ruleset is expected to have `default` and `rules`. Rule fields are
    `id`, optional `priority`/`enabled`, `when`, `then`, and `stop`.
    """
    if not isinstance(compiled, dict):
        compiled = {}
    if not isinstance(event, dict):
        event = {}
    if not isinstance(history, list):
        history = []
    if not isinstance(state, dict):
        state = {}

    rules = compiled.get("rules", [])
    if not isinstance(rules, list):
        rules = []

    enabled_rules = [
        rule for rule in rules
        if isinstance(rule, dict) and rule.get("enabled", True) is True
    ]

    # Facts are the union of all non-event facts referenced by every enabled
    # rule, computed even if an earlier matching rule has stop=true.
    required_facts: set[str] = set()
    for rule in enabled_rules:
        required_facts.update(_condition_facts(rule.get("when")))
    facts = {
        name: compute_fact(name, event, history, state)
        for name in sorted(required_facts)
    }

    ordered = sorted(
        enabled_rules,
        key=lambda r: (
            r.get("priority", 0) if type(r.get("priority", 0)) is int else 0,
            r.get("id", "") if isinstance(r.get("id", ""), str) else "",
        ),
    )

    matched_rules: list[str] = []
    reason_codes: list[str] = []
    should_freeze = False
    final_decision: str | None = None

    for rule in ordered:
        if not _evaluate_condition(rule.get("when"), facts, event):
            continue

        rule_id = rule.get("id")
        if isinstance(rule_id, str):
            matched_rules.append(rule_id)

        then = rule.get("then")
        if not isinstance(then, dict):
            then = {}
        decision = then.get("decision")
        reason = then.get("reason", "NONE")
        if decision in DECISIONS:
            if final_decision is None or SEVERITY[decision] > SEVERITY[final_decision]:
                final_decision = decision
        if isinstance(reason, str) and reason not in reason_codes:
            reason_codes.append(reason)

        if decision == "DECLINE" and then.get("freeze") is True:
            should_freeze = True

        if rule.get("stop") is True:
            break

    if final_decision is None:
        default = compiled.get("default")
        if not isinstance(default, dict):
            default = {"decision": "APPROVE", "reason": "NONE"}
        default_decision = default.get("decision", "APPROVE")
        final_decision = default_decision if default_decision in DECISIONS else "APPROVE"
        default_reason = default.get("reason", "NONE")
        reason_codes = [default_reason] if isinstance(default_reason, str) else ["NONE"]

    if not reason_codes:
        reason_codes = ["NONE"]

    return final_decision, reason_codes, matched_rules, should_freeze, facts
