"""Normalisation de texte pour une recherche tolérante (accents, graphies latines)."""

from __future__ import annotations

import re
import unicodedata

_LIGATURES = str.maketrans({
    "æ": "ae", "œ": "oe", "ß": "ss", "ﬁ": "fi", "ﬂ": "fl",
    # Graphies latines interchangeables : Jesu/Iesu, vultum/uultum.
    "j": "i", "v": "u",
    "’": " ", "'": " ", "ʼ": " ",
})
_WORD = re.compile(r"[0-9a-z]+")


def fold(text: str) -> str:
    """Minuscules, sans diacritiques, ligatures développées, i/j et u/v confondus."""
    if not text:
        return ""
    text = text.casefold().translate(_LIGATURES)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(_WORD.findall(text))


def fts_query(user_query: str) -> str:
    """Construit une requête FTS5 sûre : chaque mot devient un préfixe, combinés en ET.

    Les guillemets délimitent une expression exacte. Aucune syntaxe FTS n'est transmise telle quelle.
    """
    parts: list[str] = []
    for match in re.finditer(r'"([^"]*)"|(\S+)', user_query or ""):
        phrase, word = match.groups()
        if phrase is not None:
            tokens = fold(phrase).split()
            if tokens:
                parts.append('"' + " ".join(tokens) + '"')
        else:
            for token in fold(word).split():
                parts.append(f'"{token}"*')
    return " ".join(parts[:20])
