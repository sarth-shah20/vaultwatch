"""Tests for Fraud E-commerce feature engineering."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from ml.data_pipeline.ecommerce_features import (
    build_feature_set,
    load_entity_mapping,
    load_fraud_data,
    load_ip_country_map,
    map_ip_to_country,
)


def _sample_fraud_frame() -> pd.DataFrame:
    """Six purchases: two users share a device, two share an IP, chronologically ordered."""

    return pd.DataFrame(
        {
            "user_id": [1, 2, 3, 4, 5, 6],
            "signup_time": pd.to_datetime(
                [
                    "2015-01-01 00:00:00",
                    "2015-01-01 00:00:00",
                    "2015-01-01 00:00:00",
                    "2015-01-01 00:00:00",
                    "2015-01-01 00:00:00",
                    "2015-01-01 00:00:00",
                ]
            ),
            "purchase_time": pd.to_datetime(
                [
                    "2015-01-02 10:00:00",  # Friday
                    "2015-01-02 12:00:00",  # same device as row 0
                    "2015-01-03 09:00:00",
                    "2015-01-03 09:30:00",  # same ip as row 2
                    "2015-01-04 23:00:00",
                    "2015-01-05 01:00:00",  # Monday
                ]
            ),
            "purchase_value": [50, 60, 20, 500, 30, 40],
            "device_id": ["DEV-A", "DEV-A", "DEV-B", "DEV-C", "DEV-D", "DEV-E"],
            "source": ["SEO", "Ads", "SEO", "Direct", "Ads", "SEO"],
            "browser": ["Chrome", "Chrome", "Safari", "Opera", "Chrome", "IE"],
            "sex": ["M", "F", "M", "F", "M", "F"],
            "age": [25, 30, 40, 22, 35, 28],
            "ip_address": [16777217.0, 16777472.0, 16777473.0, 16777473.0, 999999999.0, 16777218.0],
            "class": [0, 1, 0, 1, 0, 0],
        }
    )


def _sample_country_ranges() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "lower_bound_ip_address": [16777216, 16777472],
            "upper_bound_ip_address": [16777471, 16777727],
            "country": ["Australia", "China"],
        }
    ).sort_values("lower_bound_ip_address").reset_index(drop=True)


def test_map_ip_to_country_handles_boundaries_float_and_unknown() -> None:
    ranges = _sample_country_ranges()
    ips = pd.Series([16777216.0, 16777216.9, 16777471.0, 16777472.0, 16777727.0, 16777728.0, np.nan])

    countries = map_ip_to_country(ips, ranges)

    assert list(countries) == [
        "Australia",  # exact lower bound
        "Australia",  # floors into range
        "Australia",  # exact upper bound
        "China",  # next range's lower bound
        "China",  # exact upper bound
        "Unknown",  # just past the last range
        "Unknown",  # missing/NaN ip
    ]


def test_map_ip_to_country_empty_ranges_returns_all_unknown() -> None:
    countries = map_ip_to_country(pd.Series([1.0, 2.0]), pd.DataFrame(columns=["lower_bound_ip_address", "upper_bound_ip_address", "country"]))
    assert list(countries) == ["Unknown", "Unknown"]


def test_calendar_and_signup_gap_features() -> None:
    features = build_feature_set(_sample_fraud_frame(), _sample_country_ranges())

    assert features.loc[0, "purchase_hour"] == 10
    assert features.loc[0, "purchase_dayofweek"] == 4  # Friday
    assert bool(features.loc[0, "is_weekend"]) is False
    assert features.loc[0, "seconds_since_signup"] == pytest.approx(34 * 3600)
    assert features.loc[0, "hours_since_signup"] == pytest.approx(34)


def test_ip_country_and_unknown_indicator() -> None:
    features = build_feature_set(_sample_fraud_frame(), _sample_country_ranges())

    assert features.loc[0, "country"] == "Australia"
    assert features.loc[1, "country"] == "China"
    assert features.loc[4, "country"] == "Unknown"
    assert features.loc[4, "is_unknown_country"] == 1
    assert features.loc[0, "is_unknown_country"] == 0


def test_device_and_ip_prior_history_features_use_only_past_rows() -> None:
    features = build_feature_set(_sample_fraud_frame(), _sample_country_ranges())

    # Row 0: first ever purchase on DEV-A -> no prior activity.
    assert features.loc[0, "prior_txn_count_on_device"] == 0
    assert features.loc[0, "prior_distinct_users_on_device"] == 0
    assert features.loc[0, "has_prior_device_activity"] == 0

    # Row 1: second purchase on DEV-A (by a different user) -> one prior txn, one prior distinct user.
    assert features.loc[1, "prior_txn_count_on_device"] == 1
    assert features.loc[1, "prior_distinct_users_on_device"] == 1
    assert features.loc[1, "has_prior_device_activity"] == 1

    # Row 3 shares an IP with row 2 (which came first) -> one prior txn/user on that IP.
    assert features.loc[3, "prior_txn_count_on_ip"] == 1
    assert features.loc[3, "prior_distinct_users_on_ip"] == 1

    # Row 2 (earlier) must NOT see row 3's future activity.
    assert features.loc[2, "prior_txn_count_on_ip"] == 0
    assert features.loc[2, "prior_distinct_users_on_ip"] == 0


def test_user_level_history_features_are_cold_start_when_no_repeat_users() -> None:
    """This dataset has one purchase per user; user-history features stay at cold-start."""

    features = build_feature_set(_sample_fraud_frame(), _sample_country_ranges())

    assert (features["user_prior_txn_count"] == 0).all()
    assert (features["has_user_history"] == 0).all()
    assert features["time_since_user_prev_txn_seconds"].isna().all()
    assert features["purchase_value_vs_user_avg_ratio"].isna().all()


def test_repeat_user_gets_real_history_features() -> None:
    frame = _sample_fraud_frame()
    frame.loc[5, "user_id"] = 1  # user 1 now has a second, later purchase
    features = build_feature_set(frame, _sample_country_ranges())

    assert features.loc[5, "user_prior_txn_count"] == 1
    assert features.loc[5, "has_user_history"] == 1
    assert features.loc[5, "time_since_user_prev_txn_seconds"] == pytest.approx(
        (pd.Timestamp("2015-01-05 01:00:00") - pd.Timestamp("2015-01-02 10:00:00")).total_seconds()
    )
    assert features.loc[5, "purchase_value_vs_user_avg_ratio"] == pytest.approx(40 / 50)


def test_entity_id_mapping_applied_and_missing_users_are_nan() -> None:
    features = build_feature_set(_sample_fraud_frame(), _sample_country_ranges(), entity_map={"1": "E001"})

    assert features.loc[0, "entity_id"] == "E001"
    assert pd.isna(features.loc[1, "entity_id"])


def test_load_fraud_data_accepts_csv_and_cleans_dtypes(tmp_path: Path) -> None:
    csv_path = tmp_path / "Fraud_Data.csv"
    _sample_fraud_frame().to_csv(csv_path, index=False)

    loaded = load_fraud_data(str(csv_path))

    assert loaded["user_id"].dtype == "int64"
    assert str(loaded["signup_time"].dtype).startswith("datetime64")
    assert str(loaded["purchase_time"].dtype).startswith("datetime64")
    assert loaded["class"].dtype == "int8"


def test_load_fraud_data_missing_column_raises(tmp_path: Path) -> None:
    csv_path = tmp_path / "bad.csv"
    _sample_fraud_frame().drop(columns=["device_id"]).to_csv(csv_path, index=False)

    with pytest.raises(ValueError, match="Missing required"):
        load_fraud_data(str(csv_path))


def test_load_ip_country_map_sorts_and_cleans(tmp_path: Path) -> None:
    csv_path = tmp_path / "IpAddress_to_Country.csv"
    _sample_country_ranges().iloc[::-1].to_csv(csv_path, index=False)

    loaded = load_ip_country_map(str(csv_path))

    assert list(loaded["lower_bound_ip_address"]) == sorted(loaded["lower_bound_ip_address"])


def test_load_entity_mapping_parses_ecommerce_user_ids(tmp_path: Path) -> None:
    mapping_path = tmp_path / "entity_mapping.json"
    mapping_path.write_text(
        json.dumps(
            {
                "entities": [
                    {"entity": {"entity_id": "E001"}, "source_ids": {"ecommerce": {"user_id": 22058}}},
                    {"entity": {"entity_id": "E002"}, "source_ids": {"ecommerce": {"user_id": [1, 2]}}},
                ]
            }
        ),
        encoding="utf-8",
    )

    assert load_entity_mapping(str(mapping_path)) == {"22058": "E001", "1": "E002", "2": "E002"}
