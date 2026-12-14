"""Vocabulaires liturgiques : types de pièces (dans l'ordre de la messe) et temps liturgiques."""

from __future__ import annotations

# Ordre de la messe (forme ordinaire et extraordinaire confondues) ; sert au tri des dossiers.
PIECE_TYPES: list[str] = [
    "Chant d'entrée",
    "Introït",
    "Aspersion",
    "Kyrie",
    "Gloria",
    "Graduel",
    "Psaume",
    "Alléluia",
    "Trait",
    "Séquence",
    "Credo",
    "Prière universelle",
    "Offertoire",
    "Sanctus",
    "Anamnèse",
    "Pater",
    "Agnus Dei",
    "Communion",
    "Action de grâce",
    "Antienne mariale",
    "Hymne",
    "Antienne",
    "Répons",
    "Cantique",
    "Chant d'envoi",
    "Chant d'assemblée",
    "Motet",
    "Autre",
]

SEASONS: list[str] = [
    "Avent",
    "Noël",
    "Temps ordinaire",
    "Carême",
    "Semaine sainte",
    "Pâques",
    "Pentecôte",
    "Fêtes de la Vierge",
    "Fêtes des saints",
    "Défunts",
    "Mariage",
    "Baptême",
    "Tout temps",
]

LANGUAGES: list[str] = ["Latin", "Français", "Grec", "Autre"]

SOURCES: list[str] = [
    "Liber Usualis",
    "Graduale Romanum",
    "Graduale Triplex",
    "Graduale simplex",
    "Kyriale",
    "Antiphonale",
    "Liber Hymnarius",
    "Chants notés de l'assemblée",
    "Signes musicaux",
    "Carnet paroissial",
]


def type_rank(piece_type: str | None) -> int:
    """Rang liturgique d'un type ; les types inconnus vont à la fin."""
    try:
        return PIECE_TYPES.index(piece_type or "")
    except ValueError:
        return len(PIECE_TYPES)
