"""Unit tests for pure logic (no network, no GPU). Run from recommendation/: python -m pytest tests -q"""
from datetime import date

import numpy as np
import pytest

from scholar_rec import collect, label_worker, recommender


@pytest.mark.parametrize("nP,nN,nR", [(5, 0, 5000), (30, 20, 5000), (78, 40, 5000)])
def test_sample_weights_balance(nP, nN, nR):
    S, V = 5.0, 0.8
    wP, wN, wR = recommender.sample_weights(nP, nN, nR, S=S, V=V)
    # Eq. 1: total negative weight = S x total positive weight
    assert S * nP * wP == pytest.approx(nN * wN + nR * wR)
    # explicit negatives weigh V/(1-V) times more than random ones
    if nN:
        assert wN / wR == pytest.approx(V / (1 - V))
    # rescaled by nT
    nT = nP + nN + nR
    assert wP == pytest.approx(nT / nP)


def test_lr_separates_clusters():
    rng = np.random.default_rng(0)
    d = 256
    mu = rng.normal(size=d) * 0.05
    Xp = rng.normal(size=(20, d)) * 0.03 + mu
    Xn = rng.normal(size=(10, d)) * 0.03 - mu
    Xr = rng.normal(size=(2000, d)) * 0.03
    coef, b = recommender.fit_lr(Xp, Xn, Xr)
    test_p = rng.normal(size=(50, d)) * 0.03 + mu
    test_r = rng.normal(size=(500, d)) * 0.03
    assert (test_p @ coef + b).mean() > (test_r @ coef + b).mean()


def test_digest_calendar():
    mon, tue = date(2026, 12, 7), date(2026, 12, 8)
    assert collect.submission_window(mon) == (date(2026, 12, 4), date(2026, 12, 6))
    assert collect.submission_window(tue) == (date(2026, 12, 7), date(2026, 12, 7))
    assert collect.digest_day_for_submission(date(2026, 12, 5)) == mon  # Saturday -> Monday
    assert not collect.is_digest_day(date(2026, 12, 6))


def test_label_parse():
    txt = """field_of_Paper: Computer Science
subfield: Computer Vision
sub_subfield: Video Generation
keywords: diffusion, KV caching, flow matching
method_name_shortname: SMF
key_sentence: We therefore propose Source Motion Forcing."""
    d = label_worker.parse(txt)
    assert d["field"] == "Computer Science" and d["sub_subfield"] == "Video Generation"
    assert d["keywords"] == ["diffusion", "KV caching", "flow matching"]
    assert d["method"] == "SMF"
    assert label_worker.parse("method_name_shortname: None")["method"] is None
