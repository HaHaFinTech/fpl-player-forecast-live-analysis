"""Player_Search: name normalisation and in-memory search (Req 4.1-4.4).

Normalisation (``normalise``) makes matching case- and accent-insensitive:

1. ``str.casefold`` (handles "ß"/"ẞ" -> "ss", "İ" -> "i" + combining dot, ...)
2. fold table for letters that Unicode NFKD does not decompose (ø, đ, ł, æ, ...)
3. NFKD decomposition
4. drop combining marks
5. a second casefold + fold pass, because NFKD can expose new fold-table
   letters (e.g. "ǿ" -> "ø" + acute) or compatibility capitals (e.g. "ℌ" -> "H")

The same function is applied to queries and names, so both sides always agree
("gross" and "GRÓSS" both match "Groß"; "odegaard" matches "Ødegaard").

Query rule: the query is trimmed and normalised; if the result (trimmed again)
has fewer than 2 characters, the search returns ``[]`` (Req 4.1).

Result order is deterministic:
    1. matches at the start of a name field (player_name, first_name, second_name)
    2. matches at the start of a word inside a name field
    3. any other substring match
  then by normalised ``player_name``, then by ``player_id``.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable

from app.csv_io import PlayerRecord

if TYPE_CHECKING:  # pragma: no cover
    from app.store import SnapshotStore

FOLD = {
    "ø": "o",
    "ß": "ss",
    "đ": "d",
    "ł": "l",
    "æ": "ae",
    "œ": "oe",
    "ı": "i",
    "þ": "th",
    "ð": "d",
}
_FOLD_TABLE = str.maketrans(FOLD)

MIN_QUERY_LENGTH = 2
DEFAULT_LIMIT = 20

# Characters after which a match counts as a "word start".
_WORD_SEPARATORS = frozenset(" -'’.")


def _fold(s: str) -> str:
    return s.casefold().translate(_FOLD_TABLE)


def normalise(s: str) -> str:
    """Case- and accent-fold ``s`` for matching (see module docstring)."""
    decomposed = unicodedata.normalize("NFKD", _fold(s))
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return _fold(stripped)


@dataclass(frozen=True)
class SearchHit:
    """One search result with the fields shown by the UI (Req 4.3)."""

    player_id: int
    player_name: str
    club_name: str
    position_name: str
    now_cost: int | float | None


@dataclass(frozen=True)
class _Entry:
    hit: SearchHit
    names: tuple[str, ...]  # normalised player_name, first_name, second_name
    sort_name: str  # normalised player_name


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _entry(record: PlayerRecord) -> _Entry:
    player_name = _text(record.get("player_name"))
    names = tuple(
        normalise(n)
        for n in (player_name, _text(record.first_name), _text(record.second_name))
    )
    hit = SearchHit(
        player_id=record.player_id,
        player_name=player_name,
        club_name=_text(record.get("club_name")),
        position_name=_text(record.get("position_name")),
        now_cost=record.now_cost,
    )
    return _Entry(hit=hit, names=names, sort_name=names[0])


def _normalise_query(query: str) -> str | None:
    """Normalised query, or ``None`` when it is too short to search."""
    q = normalise(query.strip()).strip()
    return q if len(q) >= MIN_QUERY_LENGTH else None


def _match_rank(q: str, names: tuple[str, ...]) -> int | None:
    """0 = name prefix, 1 = word start, 2 = elsewhere, None = no match."""
    best: int | None = None
    for name in names:
        start = name.find(q)
        while start != -1:
            if start == 0:
                return 0
            rank = 1 if name[start - 1] in _WORD_SEPARATORS else 2
            if best is None or rank < best:
                best = rank
            if best == 1:
                break
            start = name.find(q, start + 1)
    return best


def _passes(hit: SearchHit, club: set[str] | None, position: set[str] | None) -> bool:
    # AND between filters, OR within each; None / empty set = no filter (Req 4.4).
    if club and hit.club_name not in club:
        return False
    if position and hit.position_name not in position:
        return False
    return True


def _run(
    query: str,
    entries: Iterable[_Entry],
    club: set[str] | None,
    position: set[str] | None,
    limit: int,
) -> list[SearchHit]:
    q = _normalise_query(query)
    if q is None or limit <= 0:
        return []
    ranked: list[tuple[int, str, int, SearchHit]] = []
    for e in entries:
        if not _passes(e.hit, club, position):
            continue
        rank = _match_rank(q, e.names)
        if rank is not None:
            ranked.append((rank, e.sort_name, e.hit.player_id, e.hit))
    ranked.sort(key=lambda t: t[:3])
    return [t[3] for t in ranked[:limit]]


def search(
    query: str,
    players: Iterable[PlayerRecord],
    club: set[str] | None = None,
    position: set[str] | None = None,
    limit: int = DEFAULT_LIMIT,
) -> list[SearchHit]:
    """Search ``players`` by name (reference implementation, no precomputation)."""
    return _run(query, (_entry(p) for p in players), club, position, limit)


class SearchIndex:
    """Precomputed normalised names for one ``data_version``.

    Rebuild when the store's ``data_version`` changes; ``search`` gives the same
    results as the module-level ``search`` over the same records.
    """

    def __init__(self, entries: list[_Entry], data_version: str) -> None:
        self._entries = entries
        self.data_version = data_version
        self._clubs = sorted({e.hit.club_name for e in entries if e.hit.club_name})
        self._positions = sorted(
            {e.hit.position_name for e in entries if e.hit.position_name}
        )

    @classmethod
    def build(cls, players: Iterable[PlayerRecord], data_version: str) -> SearchIndex:
        return cls([_entry(p) for p in players], data_version)

    @classmethod
    def from_store(cls, store: SnapshotStore) -> SearchIndex:
        """Index the records of the store's latest active snapshot.

        Players absent from the latest snapshot are not searchable; an empty
        store gives an empty index.
        """
        data_version = store.data_version()
        latest = store.latest()
        if latest is None:
            return cls([], data_version)
        return cls.build(store.records_for(latest.id).values(), data_version)

    def __len__(self) -> int:
        return len(self._entries)

    def search(
        self,
        query: str,
        club: set[str] | None = None,
        position: set[str] | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> list[SearchHit]:
        return _run(query, self._entries, club, position, limit)

    def clubs(self) -> list[str]:
        """Sorted distinct club names (for the UI filter)."""
        return list(self._clubs)

    def positions(self) -> list[str]:
        """Sorted distinct position names (for the UI filter)."""
        return list(self._positions)
