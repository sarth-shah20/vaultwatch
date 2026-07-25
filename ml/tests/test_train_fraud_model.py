"""Tests for the e-commerce fraud-model training utilities (no dataset required)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ml.models.train_fraud_model import (
    DEGENERATE_FEATURE_COLUMNS,
    LABEL,
    NUMERIC_FEATURE_COLUMNS,
    best_f1_threshold,
    fit_categories,
    one_hot_encode,
    time_split,
)

LEAKAGE_COLUMNS = {
    "class", "user_id", "device_id", "ip_address", "signup_time", "purchase_time", "entity_id",
}


def test_numeric_feature_columns_exclude_leakage_and_degenerate_columns() -> None:
    assert LABEL == "class"
    assert LEAKAGE_COLUMNS.isdisjoint(NUMERIC_FEATURE_COLUMNS)
    assert set(DEGENERATE_FEATURE_COLUMNS).isdisjoint(NUMERIC_FEATURE_COLUMNS)
    assert len(NUMERIC_FEATURE_COLUMNS) == len(set(NUMERIC_FEATURE_COLUMNS))  # no dupes


def _synthetic_features(n: int = 1000) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    frame = pd.DataFrame({feature: rng.normal(size=n) for feature in NUMERIC_FEATURE_COLUMNS})
    frame["purchase_time"] = pd.date_range("2015-01-01", periods=n, freq="h")
    frame["source"] = rng.choice(["SEO", "Ads", "Direct"], size=n)
    frame["browser"] = rng.choice(["Chrome", "Safari"], size=n)
    frame["country"] = rng.choice(["United States", "China", "Brazil"], size=n)
    frame[LABEL] = ((np.arange(n) % 13) == 0).astype(int)  # fraud spread across all rows
    return frame


def test_time_split_is_chronological_and_non_overlapping() -> None:
    train, val, test, train_cut, val_cut = time_split(_synthetic_features(), 0.70, 0.15)

    assert train["purchase_time"].max() <= train_cut < val["purchase_time"].min()
    assert val["purchase_time"].max() <= val_cut < test["purchase_time"].min()
    assert set(train.index).isdisjoint(val.index)
    assert set(val.index).isdisjoint(test.index)

    for part in (train, val, test):
        assert part[LABEL].sum() > 0
    assert len(train) > len(val) and len(train) > len(test)


def test_time_split_raises_when_a_split_has_no_positives() -> None:
    frame = _synthetic_features()
    frame[LABEL] = 0
    frame.loc[frame.index[-1], LABEL] = 1  # all fraud crammed into the test tail
    with pytest.raises(ValueError, match="no fraud positives"):
        time_split(frame, 0.70, 0.15)


def test_best_f1_threshold_separates_a_clean_signal() -> None:
    y_true = np.array([0, 0, 0, 1, 1, 1])
    proba = np.array([0.05, 0.10, 0.20, 0.80, 0.85, 0.90])
    threshold = best_f1_threshold(y_true, proba)
    assert 0.20 < threshold <= 0.80
    predictions = (proba >= threshold).astype(int)
    assert list(predictions) == list(y_true)


def test_fit_categories_learns_only_from_train() -> None:
    train = pd.DataFrame({
        "source": ["SEO", "Ads", "SEO"],
        "browser": ["Chrome", "Chrome", "Safari"],
        "sex": ["M", "F", "M"],
        "country": ["United States"] * 3,
    })
    categories = fit_categories(train)
    assert categories["source"] == ["Ads", "SEO"]
    assert categories["browser"] == ["Chrome", "Safari"]
    assert categories["country"] == ["United States"]


def test_one_hot_encode_handles_unseen_category_safely() -> None:
    categories = {"source": ["Ads", "SEO"], "country": ["United States"]}
    df = pd.DataFrame({"source": ["Ads", "NeverSeenBefore"], "country": ["Mongolia", "United States"]})

    encoded, dummy_columns = one_hot_encode(df, categories)

    assert dummy_columns == ["source_Ads", "source_SEO", "country_United States"]
    # Unseen "NeverSeenBefore" -> no source_* flag set (all zero), not an error.
    assert encoded.loc[1, "source_Ads"] == 0
    assert encoded.loc[1, "source_SEO"] == 0
    assert encoded.loc[0, "source_Ads"] == 1
    # Unseen "Mongolia" -> no country_* flag set.
    assert encoded.loc[0, "country_United States"] == 0
    assert encoded.loc[1, "country_United States"] == 1
