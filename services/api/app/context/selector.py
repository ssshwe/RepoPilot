"""Select a bounded candidate list before building and citing context."""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.context.builder import ContextBuilder
from app.schemas.retrieval import RetrievalResult

SelectionMode = Literal["ranked", "diverse"]


@dataclass(frozen=True, slots=True)
class ContextSelection:
    # Indices refer to the original retrieval order. The copied result ranks
    # refer to builder order and must be used with the resulting citation map.
    input_positions: tuple[int, ...]
    results: tuple[RetrievalResult, ...]


@dataclass(frozen=True, slots=True)
class ContextSelector:
    """Prefer new files with a small, capped penalty for repeating a path."""

    mode: SelectionMode = "ranked"
    candidate_limit: int = 5
    extra_candidates: int = 3
    repeat_penalty: int = 2

    def __post_init__(self) -> None:
        if self.mode not in ("ranked", "diverse"):
            raise ValueError("Unknown context selection mode.")
        for name, low, high in (
            ("candidate_limit", 1, 20), ("extra_candidates", 0, 19), ("repeat_penalty", 1, 4),
        ):
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"Invalid context selection {name}.")

    def select(
        self, repository: str, results: Sequence[RetrievalResult],
    ) -> ContextSelection:
        # Validate the full pool, including its unselected tail, with the same
        # scope, rank and overlapping-line checks the builder applies.
        validated = ContextBuilder._validate(repository, results)
        limit = min(len(validated), self.candidate_limit)
        if self.mode == "ranked":
            return ContextSelection(tuple(range(1, limit + 1)), tuple(validated[:limit]))

        remaining = list(range(min(len(validated), limit + self.extra_candidates)))
        path_counts: Counter[str] = Counter()
        selected = []
        for _ in range(limit):
            position = min(remaining, key=lambda index: (
                index + self.repeat_penalty * min(path_counts[validated[index].path], 2), index,
            ))
            remaining.remove(position)
            selected.append(position)
            path_counts[validated[position].path] += 1

        return ContextSelection(
            tuple(index + 1 for index in selected),
            tuple(validated[index].model_copy(update={"rank": rank})
                  for rank, index in enumerate(selected, 1)),
        )
