"""Deterministic extractive query variants for broader lexical retrieval."""

from __future__ import annotations

import re

_QUERY_STOP_WORDS = frozenset(
    {
        "a", "an", "and", "are", "about", "can", "do", "does", "for",
        "from", "how", "i", "in", "is", "it", "me", "my", "of", "on",
        "or", "please", "show", "tell", "that", "the", "these", "this",
        "those", "to", "was", "were", "what", "when", "where", "which",
        "who", "why", "with",
    }
)


def expand_retrieval_query(query: str, *, max_terms: int = 12) -> tuple[str, ...]:
    """Return the original query and a focused variant made only from its terms.

    The variant removes common question words and duplicate terms. It adds no
    financial concepts or facts that were absent from the user's wording.
    """
    original = query.strip()
    if not original:
        return ()
    if max_terms < 1:
        raise ValueError("max_terms must be positive")

    terms: list[str] = []
    seen: set[str] = set()
    for match in re.finditer(r"[A-Za-z0-9][A-Za-z0-9_-]{1,}", original):
        term = match.group(0)
        normalized = term.casefold()
        if normalized in _QUERY_STOP_WORDS or normalized in seen:
            continue
        seen.add(normalized)
        terms.append(term)
        if len(terms) >= max_terms:
            break

    focused = " ".join(terms)
    return (original, focused) if focused and focused.casefold() != original.casefold() else (original,)
