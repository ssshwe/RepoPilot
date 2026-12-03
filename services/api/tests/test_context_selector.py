from copy import deepcopy

import pytest

from app.citations import CitationValidator
from app.context import ContextBuilder, ContextBuilderError
from app.context.selector import ContextSelector
from tests.test_context_builder import result


def test_ranked_policy_matches_legacy_top_k_context():
    pool = [result(rank=2, start=1, end=3), result(rank=4, start=2, end=5),
            result(rank=6, path="other.py")]
    selected = ContextSelector(candidate_limit=2).select("demo", pool)
    builder = ContextBuilder()
    assert selected.input_positions == (1, 2)
    assert builder.build("demo", selected.results) == builder.build("demo", pool[:2])


def test_diversity_can_admit_another_file_and_preserves_provenance():
    pool = [result(rank=1, start=10, end=11), result(rank=2, start=15, end=16),
            result(rank=3, path="src/ledger.py", start=7, end=9)]
    original = deepcopy(pool)
    selection = ContextSelector(mode="diverse", candidate_limit=2).select("demo", pool)
    assert selection.input_positions == (1, 3)
    assert pool == original
    assert [item.model_dump(exclude={"rank"}) for item in selection.results] == [
        pool[index].model_dump(exclude={"rank"}) for index in (0, 2)
    ]
    context = ContextBuilder().build("demo", selection.results)
    citations = CitationValidator().validate("demo", ["S2"], context=context, retrieval_results=selection.results)
    assert (citations[0].path, citations[0].start_line, citations[0].end_line) == ("src/ledger.py", 7, 9)


def test_diversity_has_no_file_quota_and_bounds_lookahead():
    pool = [result(rank=i, start=i*3, end=i*3+1) for i in range(1, 4)]
    pool.append(result(rank=4, path="outside.py"))
    selector = ContextSelector(mode="diverse", candidate_limit=2, extra_candidates=1)
    assert selector.select("demo", pool).input_positions == (1, 2)
    assert selector.select("demo", []).results == ()


def test_selected_order_still_uses_builder_overlap_and_character_cutoff():
    pool = [result(rank=1, start=1, end=3), result(rank=2, start=3, end=8),
            result(rank=3, path="src/ledger.py")]
    selection = ContextSelector(mode="diverse", candidate_limit=3).select("demo", pool)
    assert selection.input_positions == (1, 3, 2)
    full = ContextBuilder().build("demo", selection.results)
    budget = full.characters_used - 15
    context = ContextBuilder(max_context_characters=budget).build("demo", selection.results)
    final = context.sources[-1]
    assert final.overlap_trimmed and final.budget_truncated
    assert final.start_line == 4 and final.end_line < 8
    assert final.content == "".join(
        pool[1].content.splitlines(keepends=True)[1:final.end_line-2]
    )
    citation, = CitationValidator().validate("demo", [final.source_id], context=context, retrieval_results=selection.results)
    assert (citation.start_line, citation.end_line) == (final.start_line, final.end_line)


@pytest.mark.parametrize("mode", ["ranked", "diverse"])
def test_unselected_tail_is_validated_for_scope_and_source_conflicts(mode):
    selector = ContextSelector(mode=mode, candidate_limit=1, extra_candidates=0)
    first = result()
    with pytest.raises(ContextBuilderError):
        selector.select("demo", [first, result(rank=2, repository="foreign")])
    with pytest.raises(ContextBuilderError):
        selector.select("demo", [first, result(rank=2, content="changed\nline_2\nline_3\n")])


@pytest.mark.parametrize("options", [{"mode": "random"}, {"candidate_limit": True},
    {"candidate_limit": 21}, {"extra_candidates": -1}, {"repeat_penalty": 0}])
def test_selection_policy_limits_are_strict(options):
    with pytest.raises(ValueError):
        ContextSelector(**options)
