"""Feature engineering for the Fraud E-commerce purchase dataset.

Replaces the PaySim mobile-money pipeline (see ``paysim_features.py``, now
deprecated) for PS2. Source files:

- ``Fraud_Data.csv``: one row per purchase (user_id, signup_time,
  purchase_time, purchase_value, device_id, source, browser, sex, age,
  ip_address, class).
- ``IpAddress_to_Country.csv``: numeric IP range -> country lookup table.

All history/velocity features are computed strictly from transactions that
occurred *before* the current purchase (rows are processed in ``purchase_time``
order) — no feature here ever looks at a later row or at the ``class`` label.
Categorical encoding and imbalance handling are deliberately left to the
training script, since those must be fit on the training split only.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

REQUIRED_COLUMNS: tuple[str, ...] = (
    "user_id",
    "signup_time",
    "purchase_time",
    "purchase_value",
    "device_id",
    "source",
    "browser",
    "sex",
    "age",
    "ip_address",
    "class",
)

IP_COUNTRY_COLUMNS: tuple[str, ...] = (
    "lower_bound_ip_address",
    "upper_bound_ip_address",
    "country",
)

UNKNOWN_COUNTRY = "Unknown"

DEFAULT_FRAUD_DATA_PATH = Path("data/raw/fraud_ecommerce/Fraud_Data.csv")
DEFAULT_IP_COUNTRY_PATH = Path("data/raw/fraud_ecommerce/IpAddress_to_Country.csv")
DEFAULT_ENTITY_MAPPING_PATH = Path("data/synthetic/entity_mapping.json")
DEFAULT_OUTPUT_PATH = Path("data/processed/ecommerce_features.parquet")


def load_fraud_data(path: str) -> pd.DataFrame:
    """Load Fraud_Data.csv and apply validated dtype cleanup."""

    df = pd.read_csv(Path(path))
    _validate_required_columns(df.columns, REQUIRED_COLUMNS, "Fraud_Data.csv")

    df = df.copy()
    df["user_id"] = pd.to_numeric(df["user_id"], errors="raise").astype("int64")
    df["signup_time"] = pd.to_datetime(df["signup_time"], errors="raise")
    df["purchase_time"] = pd.to_datetime(df["purchase_time"], errors="raise")
    df["purchase_value"] = pd.to_numeric(df["purchase_value"], errors="raise").astype("float64")
    df["device_id"] = df["device_id"].astype("string")
    df["source"] = df["source"].astype("string")
    df["browser"] = df["browser"].astype("string")
    df["sex"] = df["sex"].astype("string")
    df["age"] = pd.to_numeric(df["age"], errors="raise").astype("int64")
    df["ip_address"] = pd.to_numeric(df["ip_address"], errors="raise").astype("float64")
    df["class"] = pd.to_numeric(df["class"], errors="raise").astype("int8")

    return df


def load_ip_country_map(path: str) -> pd.DataFrame:
    """Load IpAddress_to_Country.csv, sorted by lower bound for range lookup."""

    df = pd.read_csv(Path(path))
    _validate_required_columns(df.columns, IP_COUNTRY_COLUMNS, "IpAddress_to_Country.csv")

    df = df.copy()
    df["lower_bound_ip_address"] = np.floor(
        pd.to_numeric(df["lower_bound_ip_address"], errors="raise")
    ).astype("int64")
    df["upper_bound_ip_address"] = np.floor(
        pd.to_numeric(df["upper_bound_ip_address"], errors="raise")
    ).astype("int64")
    df["country"] = df["country"].astype("string")

    return df.sort_values("lower_bound_ip_address", kind="mergesort").reset_index(drop=True)


def map_ip_to_country(ip_values: pd.Series, country_ranges: pd.DataFrame) -> pd.Series:
    """Vectorized range lookup mapping IP floats to a country, or "Unknown".

    ``country_ranges`` must already be sorted by ``lower_bound_ip_address``
    (see ``load_ip_country_map``). Handles floating-point IPs (floored to the
    nearest integer), gaps between ranges, and out-of-range/missing IPs.
    """

    if country_ranges.empty:
        return pd.Series([UNKNOWN_COUNTRY] * len(ip_values), index=ip_values.index, dtype="string")

    numeric_ip = pd.to_numeric(ip_values, errors="coerce")
    is_missing = numeric_ip.isna()
    ip_int = np.floor(numeric_ip.fillna(-1)).astype(np.int64).to_numpy()

    lowers = country_ranges["lower_bound_ip_address"].to_numpy()
    uppers = country_ranges["upper_bound_ip_address"].to_numpy()
    countries = country_ranges["country"].to_numpy()

    # Rightmost range whose lower bound is <= this IP.
    candidate_idx = np.searchsorted(lowers, ip_int, side="right") - 1
    safe_idx = np.clip(candidate_idx, 0, len(lowers) - 1)
    within_range = (candidate_idx >= 0) & (ip_int <= uppers[safe_idx])

    result = np.full(len(ip_int), UNKNOWN_COUNTRY, dtype=object)
    result[within_range] = countries[safe_idx[within_range]]
    result[is_missing.to_numpy()] = UNKNOWN_COUNTRY

    return pd.Series(result, index=ip_values.index, dtype="string")


def load_entity_mapping(path: str) -> dict[str, str]:
    """Load entity_mapping.json as an e-commerce user_id -> synthetic entity_id map."""

    mapping_path = Path(path)
    with mapping_path.open("r", encoding="utf-8") as file:
        payload = json.load(file)

    entities = payload.get("entities", [])
    if not isinstance(entities, list):
        raise ValueError("entity_mapping.json must contain an entities list")

    entity_map: dict[str, str] = {}
    for entry in entities:
        if not isinstance(entry, dict):
            continue
        entity = entry.get("entity", {})
        source_ids = entry.get("source_ids", {})
        if not isinstance(entity, dict) or not isinstance(source_ids, dict):
            continue

        entity_id = entity.get("entity_id")
        ecommerce_ids = source_ids.get("ecommerce", {})
        if not isinstance(entity_id, str) or not isinstance(ecommerce_ids, dict):
            continue

        user_id_values = ecommerce_ids.get("user_id")
        for user_id in _as_string_values(user_id_values):
            entity_map[user_id] = entity_id

    return entity_map


def build_feature_set(
    df: pd.DataFrame,
    country_ranges: pd.DataFrame,
    entity_map: dict[str, str] | None = None,
) -> pd.DataFrame:
    """Return purchases with leakage-safe e-commerce fraud features.

    Every history/velocity feature is computed using only rows that occur
    strictly earlier in ``purchase_time`` than the current row.
    """

    _validate_required_columns(df.columns, REQUIRED_COLUMNS, "Fraud_Data.csv")
    entity_map = entity_map or {}

    features = df.reset_index(drop=True).copy()
    features["entity_id"] = features["user_id"].astype(str).map(entity_map)

    features["purchase_hour"] = features["purchase_time"].dt.hour.astype("int64")
    features["purchase_dayofweek"] = features["purchase_time"].dt.dayofweek.astype("int64")
    features["is_weekend"] = features["purchase_dayofweek"].isin([5, 6]).astype("int8")

    seconds_since_signup = (
        features["purchase_time"] - features["signup_time"]
    ).dt.total_seconds()
    features["seconds_since_signup"] = seconds_since_signup
    features["hours_since_signup"] = seconds_since_signup / 3600.0

    features["country"] = map_ip_to_country(features["ip_address"], country_ranges)
    features["is_unknown_country"] = (features["country"] == UNKNOWN_COUNTRY).astype("int8")

    history = _history_features(features)
    for column in history.columns:
        features[column] = history[column]

    return features


def _history_features(df: pd.DataFrame) -> pd.DataFrame:
    """Compute prior-history/velocity features in strict chronological order."""

    work = df[["user_id", "device_id", "ip_address", "purchase_time", "purchase_value"]].copy()
    time_order = work.sort_values("purchase_time", kind="mergesort").index
    ordered = work.loc[time_order].copy()

    ordered["prior_txn_count_on_device"] = ordered.groupby("device_id", sort=False).cumcount()
    ordered["prior_txn_count_on_ip"] = ordered.groupby("ip_address", sort=False).cumcount()
    ordered["user_prior_txn_count"] = ordered.groupby("user_id", sort=False).cumcount()

    ordered["prior_distinct_users_on_device"] = _prior_distinct_count(
        ordered, group_key="device_id", value_key="user_id"
    )
    ordered["prior_distinct_users_on_ip"] = _prior_distinct_count(
        ordered, group_key="ip_address", value_key="user_id"
    )

    ordered["time_since_user_prev_txn_seconds"] = (
        ordered.groupby("user_id", sort=False)["purchase_time"].diff().dt.total_seconds()
    )
    prior_avg_purchase_value = ordered.groupby("user_id", sort=False)["purchase_value"].transform(
        lambda s: s.expanding().mean().shift(1)
    )
    ratio = ordered["purchase_value"] / prior_avg_purchase_value
    ordered["purchase_value_vs_user_avg_ratio"] = ratio.where(
        prior_avg_purchase_value.notna() & (prior_avg_purchase_value != 0)
    )

    ordered["has_prior_device_activity"] = (ordered["prior_txn_count_on_device"] > 0).astype("int8")
    ordered["has_prior_ip_activity"] = (ordered["prior_txn_count_on_ip"] > 0).astype("int8")
    ordered["has_user_history"] = (ordered["user_prior_txn_count"] > 0).astype("int8")

    result_columns = [
        "prior_txn_count_on_device",
        "prior_txn_count_on_ip",
        "user_prior_txn_count",
        "prior_distinct_users_on_device",
        "prior_distinct_users_on_ip",
        "time_since_user_prev_txn_seconds",
        "purchase_value_vs_user_avg_ratio",
        "has_prior_device_activity",
        "has_prior_ip_activity",
        "has_user_history",
    ]
    return ordered[result_columns].sort_index()


def _prior_distinct_count(ordered: pd.DataFrame, group_key: str, value_key: str) -> pd.Series:
    """Count of distinct ``value_key`` values seen in a ``group_key`` group before this row.

    ``ordered`` must already be sorted chronologically. Counts strictly prior
    rows only: a row is never counted as a "prior distinct value" of itself.
    """

    is_first_pair_occurrence = ~ordered.duplicated(subset=[group_key, value_key])
    running_total = is_first_pair_occurrence.groupby(ordered[group_key]).cumsum()
    return running_total - is_first_pair_occurrence.astype("int64")


def _as_string_values(value: Any) -> list[str]:
    """Normalize a mapping value that may be one string/int or a list of them."""

    if isinstance(value, (str, int)):
        return [str(value)]
    if isinstance(value, list):
        return [str(item) for item in value if isinstance(item, (str, int))]
    return []


def _validate_required_columns(
    columns: Iterable[str], required: tuple[str, ...], label: str
) -> None:
    """Raise a clear error when the dataframe is missing required columns."""

    present_columns = set(columns)
    missing_columns = [column for column in required if column not in present_columns]
    if missing_columns:
        missing = ", ".join(missing_columns)
        raise ValueError(f"Missing required {label} columns: {missing}")


def _default_project_path(relative_path: Path) -> Path:
    """Resolve a repository-relative path from this module's location."""

    return Path(__file__).resolve().parents[2] / relative_path


def main() -> None:
    """Build the e-commerce feature parquet from the default project data paths."""

    fraud_data_path = _default_project_path(DEFAULT_FRAUD_DATA_PATH)
    ip_country_path = _default_project_path(DEFAULT_IP_COUNTRY_PATH)
    entity_mapping_path = _default_project_path(DEFAULT_ENTITY_MAPPING_PATH)
    output_path = _default_project_path(DEFAULT_OUTPUT_PATH)

    fraud_data = load_fraud_data(str(fraud_data_path))
    country_ranges = load_ip_country_map(str(ip_country_path))
    entity_map = load_entity_mapping(str(entity_mapping_path)) if entity_mapping_path.exists() else {}

    feature_set = build_feature_set(fraud_data, country_ranges, entity_map=entity_map)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    feature_set.to_parquet(output_path, index=False)
    print(f"Wrote {len(feature_set):,} e-commerce feature rows to {output_path}")


if __name__ == "__main__":
    main()
