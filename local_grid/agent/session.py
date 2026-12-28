"""Conversation helpers for the Agent dock (no QGIS).

Follow-ups in the same thread keep one layer group. Cards already added by
``query_id`` are not re-added; a card can replace the previous layer instead.
"""

from __future__ import annotations

from typing import Dict, Iterable, Optional, Set


def conversation_group_name(question: str, max_len: int = 60) -> str:
    """Stable layer-tree group name for the first question of a conversation."""
    text = (question or "").strip() or "conversation"
    return f"Agent: {text[:max_len]}"


def should_skip_duplicate(query_id: str, already_added: Iterable[str]) -> bool:
    """True when this ``query_id`` was already added in the current conversation."""
    if not query_id:
        return False
    return query_id in set(already_added)


def record_added(
    query_id: str,
    layer_ids: Iterable[str],
    added_query_ids: Set[str],
    layers_by_query_id: Dict[str, list],
) -> None:
    """Remember that ``query_id`` produced ``layer_ids`` (for replace / dedupe)."""
    if not query_id:
        return
    added_query_ids.add(query_id)
    layers_by_query_id[query_id] = list(layer_ids)


def layer_ids_to_replace(
    query_id: str, layers_by_query_id: Dict[str, list]
) -> list:
    """Layer ids previously produced by ``query_id``, or an empty list."""
    if not query_id:
        return []
    return list(layers_by_query_id.get(query_id) or [])
