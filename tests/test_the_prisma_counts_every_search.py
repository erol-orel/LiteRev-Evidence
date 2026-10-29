"""Le PRISMA compte toutes les recherches, pas la dernière.

PRISMA 2020 demande les enregistrements identifiés PAR BASE pour toute la revue. Or une
revue vivante est cherchée plusieurs fois, et chaque recherche écrasait les chiffres de la
précédente. Sur la revue COVID exposition de l'ISS, le tableau lisait :

    identifiés dans les bases   104 580      (le dernier tour)
    gardés des tours d'avant      49 039
    passés au screening          112 182

Le tableau n'était pas faux : ce que les tours précédents avaient ramené survivait sur la
ligne « gardés d'avant ». Mais personne ne lit cette ligne comme une identification, et
c'est 104 580 qu'une section méthodes aurait publié sous « records identified from
databases ». Les tours sont donc gardés, et leur somme servie.

Ce fichier pine :
  1. un `populate` ajoute un tour, un `rebuild` n'en ajoute pas : il ne cherche rien ;
  2. la somme par base est celle de TOUS les tours, pas du dernier ;
  3. l'historique est borné, et c'est le plus ANCIEN qui tombe ;
  4. un scénario cherché avant cette comptabilité n'a pas de somme : sa borne basse est
     servie comme un plancher, nommé comme tel, jamais comme un total ;
  5. rien de tout cela ne touche aux chiffres du tour lui-même.
"""
import pytest

pytest.importorskip("fastapi")

from api import search as S  # noqa: E402


def _round(n_openalex: int, n_pubmed: int = 0, at: str = "2026-10-01T00:00:00+00:00",
           method: str = "populate", kept: int = 0) -> dict:
    """Les chiffres d'un tour, réduits à ce que la somme lit."""
    return {"method": method, "computed_at": at,
            "records_by_source": {"openalex": n_openalex, "pubmed": n_pubmed},
            "records_identified_databases": n_openalex + n_pubmed,
            "records_identified_library": 0, "duplicates_removed": 0,
            "kept_previous_links": kept}


def test_a_search_adds_a_round():
    out = S._prisma_with_rounds(None, _round(60_000, 19_000))
    assert out["rounds_count"] == 1
    assert out["records_by_source_all"] == {"openalex": 60_000, "pubmed": 19_000}


def test_the_sum_is_every_round_not_the_last():
    """LE défaut. Deux recherches, et c'est leur somme que PRISMA demande."""
    first = S._prisma_with_rounds(None, _round(60_000, 19_000, at="2026-09-01T00:00:00+00:00"))
    second = S._prisma_with_rounds(first, _round(39_521, 19_220, at="2026-10-22T00:00:00+00:00"))
    assert second["rounds_count"] == 2
    assert second["records_by_source_all"] == {"openalex": 99_521, "pubmed": 38_220}
    assert second["records_identified_databases_all"] == 137_741
    # Les chiffres du tour, eux, ne bougent pas : la carte doit pouvoir dire les deux.
    assert second["records_by_source"] == {"openalex": 39_521, "pubmed": 19_220}
    assert second["records_identified_databases"] == 58_741
    # Et chaque tour garde sa date, sans quoi on ne peut pas dire QUAND la revue a cherché.
    assert [r["computed_at"] for r in second["rounds"]] == ["2026-09-01T00:00:00+00:00",
                                                            "2026-10-22T00:00:00+00:00"]


def test_a_rebuild_is_not_a_search():
    """Un rebuild rejoue la requête sur la bibliothèque locale sans interroger personne :
    le compter doublerait l'identification d'un corpus que rien n'a ramené."""
    first = S._prisma_with_rounds(None, _round(60_000, 19_000))
    after = S._prisma_with_rounds(first, _round(0, 0, method="rebuild"))
    assert after["rounds_count"] == 1
    assert after["records_identified_databases_all"] == 79_000


def test_the_history_is_bounded_and_drops_the_oldest():
    state = None
    for i in range(S.PRISMA_MAX_ROUNDS + 5):
        state = S._prisma_with_rounds(state, _round(100, at=f"2026-01-{i + 1:02d}T00:00:00+00:00"))
    assert state["rounds_count"] == S.PRISMA_MAX_ROUNDS
    assert state["rounds"][0]["computed_at"] == "2026-01-06T00:00:00+00:00"
    assert state["records_by_source_all"]["openalex"] == 100 * S.PRISMA_MAX_ROUNDS


def test_a_review_searched_before_the_rounds_gets_a_floor_not_a_total():
    """Les tours passés des quatre revues des partenaires ne sont stockés nulle part et ne
    peuvent pas être reconstitués. Ce qui en reste est le nombre d'enregistrements gardés
    d'avant : une borne BASSE de ce que les bases ont rendu, puisque les doublons de ces
    tours ne sont plus comptés. Servie comme plancher, jamais comme total."""
    out = S._prisma_with_rounds(None, _round(104_580, 0, kept=49_039)
                                | {"records_identified_library": 13_424})
    assert out["records_identified_floor"] == 104_580 + 13_424 + 49_039
    # Et aucune somme n'est annoncée pour un seul tour connu : elle vaudrait ce tour.
    assert out["rounds_count"] == 1


def test_a_review_with_real_rounds_has_no_floor():
    """Dès que les tours sont connus, la somme est exacte et le plancher n'a plus lieu
    d'être : deux nombres pour une même chose se contrediraient."""
    first = S._prisma_with_rounds(None, _round(60_000))
    second = S._prisma_with_rounds(first, _round(39_521, kept=49_039))
    assert second["records_identified_floor"] is None
    assert second["records_identified_databases_all"] == 99_521


def test_the_figures_of_the_round_are_untouched():
    """La fonction AJOUTE ; elle ne réécrit rien de ce que la recherche a établi."""
    figures = _round(39_521, 19_220) | {"sources_failed": ["doaj"], "per_source_cap": 100_000}
    out = S._prisma_with_rounds(S._prisma_with_rounds(None, _round(60_000)), figures)
    for k, v in figures.items():
        assert out[k] == v, k


# ── 6. Une source rejouée du cache n'est pas une identification de plus (A4-28) ─
# Une relance dans les douze heures du cache des sources rend la réponse d'une recherche
# précédente, sans appel. La somme de tous les tours la comptait une fois de plus à chaque
# relance.

def _replay_round(n_openalex: int, n_pubmed: int, at: str, qh: str = "q-1",
                  outcomes: dict | None = None) -> dict:
    r = _round(n_openalex, n_pubmed, at=at)
    r["source_query_hash"] = qh
    r["source_outcomes"] = outcomes if outcomes is not None else {"openalex": "ok", "pubmed": "ok"}
    return r


def test_the_replayed_keys_are_those_of_the_cached_sources():
    assert S.replayed_record_keys({"openalex": "cached", "pubmed": "ok", "crossref": "error"}) \
        == ["openalex"]
    assert S.replayed_record_keys(None) == [] and S.replayed_record_keys({}) == []
    # The key a round's `records_by_source` carries is the source's NAME, the raw key its
    # fetcher writes under ("preprint") folded into it: the replayed key is that name.
    assert S.replayed_record_keys({"_fetch_preprints": "cached", "_fetch_pubmed": "ok"}) == ["preprints"]


def _figures_round(n_preprints: int, n_pubmed: int, preprints: str) -> dict:
    """A round as `_prisma_identification_figures` writes it: preprints are written under
    the raw key "preprint" and folded under the source's name."""
    return S._prisma_identification_figures(
        {"preprint": n_preprints, "pubmed": n_pubmed}, n_preprints + n_pubmed, 0, n_preprints + n_pubmed,
        source_outcomes={"_fetch_preprints": preprints, "_fetch_pubmed": "ok"}, source_query_hash="q-1")


def test_a_preprint_source_replayed_from_the_cache_is_not_counted_twice():
    first = S._prisma_with_rounds(None, _figures_round(249, 50, "ok"))
    again = S._prisma_with_rounds(first, _figures_round(249, 52, "cached"))
    assert again["records_by_source"] == {"preprints": 249, "pubmed": 52}
    assert again["rounds"][-1]["replayed_sources"] == ["preprints"]
    assert again["records_by_source_all"] == {"preprints": 249, "pubmed": 102}, (
        "the preprints, replayed from the cache, were summed a second time")
    assert again["records_replayed_not_counted"] == 249


def test_each_round_says_what_the_sum_left_out_of_it():
    first = S._prisma_with_rounds(None, _replay_round(100, 50, "2026-10-01T08:00:00+00:00"))
    again = S._prisma_with_rounds(first, _replay_round(
        100, 52, "2026-10-01T09:00:00+00:00", outcomes={"openalex": "cached", "pubmed": "ok"}))
    summed = S._sum_prisma_rounds(again["rounds"])
    assert summed["replayed_not_counted_by_round"] == [{}, {"openalex": 100}]
    assert summed["replayed_not_counted"] == again["records_replayed_not_counted"] == 100
    assert summed["by_source"] == again["records_by_source_all"]
    # The rounds, each whole, add up to the sum plus what it left out.
    whole = sum(r["records_identified_databases"] for r in again["rounds"])
    assert whole == again["records_identified_databases_all"] + summed["replayed_not_counted"]


def test_a_source_replayed_from_the_cache_is_not_counted_twice():
    first = S._prisma_with_rounds(None, _replay_round(100, 50, "2026-10-01T08:00:00+00:00"))
    again = S._prisma_with_rounds(first, _replay_round(
        100, 52, "2026-10-01T09:00:00+00:00", outcomes={"openalex": "cached", "pubmed": "ok"}))
    assert again["rounds_count"] == 2
    assert again["records_by_source_all"] == {"openalex": 100, "pubmed": 102}, (
        "openalex, replayed from the cache, was summed a second time")
    assert again["records_replayed_not_counted"] == 100
    assert again["records_identified_databases_all"] == 202
    # The round's own figures still say what this search served.
    assert again["records_by_source"] == {"openalex": 100, "pubmed": 52}


def test_a_replay_of_another_query_or_with_no_earlier_round_counts():
    lone = S._prisma_with_rounds(None, _replay_round(
        70, 0, "2026-10-01T08:00:00+00:00", outcomes={"openalex": "cached", "pubmed": "ok"}))
    assert lone["records_by_source_all"]["openalex"] == 70, (
        "the cache was written by another scenario: this is this review's only identification")
    other = S._prisma_with_rounds(lone, _replay_round(
        30, 0, "2026-10-02T08:00:00+00:00", qh="q-2", outcomes={"openalex": "cached"}))
    assert other["records_by_source_all"]["openalex"] == 100
    assert other["records_replayed_not_counted"] == 0


def test_a_new_fetch_of_the_same_query_still_counts():
    first = S._prisma_with_rounds(None, _replay_round(100, 50, "2026-10-01T08:00:00+00:00"))
    later = S._prisma_with_rounds(first, _replay_round(110, 55, "2026-10-20T08:00:00+00:00"))
    assert later["records_by_source_all"] == {"openalex": 210, "pubmed": 105}
    assert later["rounds"][-1]["replayed_sources"] == []
