"""Calibrated baseline classifier for future walk-forward setup models."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CalibrationResult:
    train_rows: int
    test_rows: int
    accuracy: float
    brier_score: float
    coefficients: dict


def train_logistic_baseline(rows: list[dict], label_key: str = "target") -> CalibrationResult | None:
    """Train an out-of-sample logistic baseline; return None for insufficient data."""
    try:
        import numpy as np
        from sklearn.linear_model import LogisticRegression
        from sklearn.metrics import accuracy_score, brier_score_loss
    except ImportError:
        return None
    if len(rows) < 40:
        return None

    feature_keys = sorted(key for key in rows[0] if key != label_key)
    X = np.asarray([[float(row[key]) for key in feature_keys] for row in rows], dtype=float)
    y = np.asarray([int(row[label_key]) for row in rows], dtype=int)
    if len(set(y.tolist())) < 2:
        return None

    split = int(len(rows) * 0.8)
    model = LogisticRegression(max_iter=1000, class_weight="balanced")
    model.fit(X[:split], y[:split])
    probabilities = model.predict_proba(X[split:])[:, 1]
    predictions = (probabilities >= 0.5).astype(int)
    accuracy = float(accuracy_score(y[split:], predictions))
    brier = float(brier_score_loss(y[split:], probabilities))
    coefficients = {
        key: float(value)
        for key, value in zip(feature_keys, model.coef_[0])
    }
    return CalibrationResult(split, len(rows) - split, accuracy, brier, coefficients)


def train_xgboost_baseline(rows: list[dict], label_key: str = "target") -> CalibrationResult | None:
    try:
        import numpy as np
        from sklearn.metrics import accuracy_score, brier_score_loss
        import xgboost as xgb
    except ImportError:
        return None
    if len(rows) < 40:
        return None

    feature_keys = sorted(key for key in rows[0] if key != label_key)
    X = np.asarray([[float(row[key]) for key in feature_keys] for row in rows], dtype=float)
    y = np.asarray([int(row[label_key]) for row in rows], dtype=int)
    if len(set(y.tolist())) < 2:
        return None

    split = int(len(rows) * 0.8)
    model = xgb.XGBClassifier(
        n_estimators=100,
        max_depth=3,
        learning_rate=0.05,
        subsample=0.8,
        colsample_bytree=0.8,
        eval_metric="logloss",
        random_state=42,
    )
    model.fit(X[:split], y[:split])
    probabilities = model.predict_proba(X[split:])[:, 1]
    predictions = (probabilities >= 0.5).astype(int)
    return CalibrationResult(
        split,
        len(rows) - split,
        float(accuracy_score(y[split:], predictions)),
        float(brier_score_loss(y[split:], probabilities)),
        {
            key: float(value)
            for key, value in zip(feature_keys, model.feature_importances_)
        },
    )


def train_lightgbm_baseline(rows: list[dict], label_key: str = "target") -> CalibrationResult | None:
    try:
        import numpy as np
        from sklearn.metrics import accuracy_score, brier_score_loss
        import lightgbm as lgb
    except ImportError:
        return None
    if len(rows) < 40:
        return None

    feature_keys = sorted(key for key in rows[0] if key != label_key)
    X = np.asarray([[float(row[key]) for key in feature_keys] for row in rows], dtype=float)
    y = np.asarray([int(row[label_key]) for row in rows], dtype=int)
    if len(set(y.tolist())) < 2:
        return None

    split = int(len(rows) * 0.8)
    model = lgb.LGBMClassifier(
        n_estimators=100,
        learning_rate=0.05,
        max_depth=-1,
        random_state=42,
        verbosity=-1,
    )
    model.fit(X[:split], y[:split])
    probabilities = model.predict_proba(X[split:])[:, 1]
    predictions = (probabilities >= 0.5).astype(int)
    return CalibrationResult(
        split,
        len(rows) - split,
        float(accuracy_score(y[split:], predictions)),
        float(brier_score_loss(y[split:], probabilities)),
        {
            key: float(value)
            for key, value in zip(feature_keys, model.feature_importances_) 
        },
    )
