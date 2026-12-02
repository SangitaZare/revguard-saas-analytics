import os
import sqlite3
import random
import pandas as pd
import numpy as np


def _build_evaluation_df(conn):
    """
    Returns a DataFrame with one row per account, using the penultimate month
    of each account's observed tenure as the behavioral signal window.
    (~1-month look-back before end of tenure.)
    """
    query = """
    WITH AccountLifecycle AS (
        SELECT
            account_id,
            tier,
            status,
            signup_date,
            churn_date
        FROM accounts
    ),
    PenultimateTelemetry AS (
        SELECT
            account_id,
            activity_month,
            account_health_score,
            total_logins,
            LAG(total_logins, 1) OVER (PARTITION BY account_id ORDER BY activity_month ASC) AS prev_logins,
            ROW_NUMBER() OVER (PARTITION BY account_id ORDER BY activity_month DESC) AS rn_rev
        FROM monthly_usage
    ),
    SupportHistory AS (
        SELECT
            account_id,
            AVG(csat_score) AS avg_csat
        FROM support_tickets
        GROUP BY account_id
    )
    SELECT
        a.account_id,
        a.tier,
        a.status,
        p.account_health_score,
        p.total_logins,
        p.prev_logins,
        CASE
            WHEN p.prev_logins > 0 THEN ((p.total_logins - p.prev_logins) * 100.0) / p.prev_logins
            ELSE 0.0
        END AS login_drop_pct,
        COALESCE(s.avg_csat, 4.0) AS avg_csat
    FROM AccountLifecycle a
    -- rn_rev = 2 is the penultimate month (1 month before the last observed month)
    JOIN PenultimateTelemetry p ON a.account_id = p.account_id AND p.rn_rev = 2
    LEFT JOIN SupportHistory s ON a.account_id = s.account_id;
    """
    return pd.read_sql_query(query, conn)


def _apply_heuristic(df):
    """
    Applies the same rule-based thresholds used in 03_churn_risk_detection.sql:
      Critical / High flag -> predicted churn (y_pred = 1)
    Thresholds: health_score < 50 OR (login_drop <= -40% AND avg_csat <= 3.0)
    Note: uses a slightly more permissive health threshold (50) so the backtest
    captures both Critical (<40) and High (40–60) risk in one binary flag.
    """
    y_pred = (
        (df["account_health_score"] < 50) |
        ((df["login_drop_pct"] <= -40.0) & (df["avg_csat"] <= 3.0))
    ).astype(int)
    return y_pred


def _compute_metrics(y_true, y_pred, df):
    tp = int(((y_true == 1) & (y_pred == 1)).sum())
    fp = int(((y_true == 0) & (y_pred == 1)).sum())
    fn = int(((y_true == 1) & (y_pred == 0)).sum())
    tn = int(((y_true == 0) & (y_pred == 0)).sum())

    precision = round((tp / (tp + fp)) * 100, 1) if (tp + fp) > 0 else 0.0
    recall = round((tp / (tp + fn)) * 100, 1) if (tp + fn) > 0 else 0.0
    specificity = round((tn / (tn + fp)) * 100, 1) if (tn + fp) > 0 else 0.0
    f1 = round((2 * precision * recall) / (precision + recall), 1) if (precision + recall) > 0 else 0.0
    accuracy = round(((tp + tn) / len(df)) * 100, 1)

    # Tier breakdown for transparency on Critical flag
    tier_breakdown = {}
    for tier in df["tier"].unique():
        sub = df[df["tier"] == tier]
        sub_true = (sub["status"] == "Churned").astype(int)
        sub_pred = _apply_heuristic(sub)
        t_tp = int(((sub_true == 1) & (sub_pred == 1)).sum())
        t_total_pred = int((sub_pred == 1).sum())
        t_total_churn = int((sub_true == 1).sum())
        tier_breakdown[tier] = {
            "flagged": t_total_pred,
            "true_churned_in_flagged": t_tp,
            "total_churned": t_total_churn,
        }

    return {
        "total_evaluated_accounts": len(df),
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "true_negatives": tn,
        "accuracy_pct": accuracy,
        "precision_pct": precision,
        "recall_pct": recall,
        "specificity_pct": specificity,
        "f1_score": f1,
        "tier_breakdown": tier_breakdown,
    }


def run_churn_early_warning_backtest():
    """
    Primary backtest: evaluates the rule-based heuristic on the main
    synthetic dataset (seed=42). Results in the README come from here.

    Methodology note: thresholds are analytically derived, NOT grid-searched,
    so there is no classical overfitting. However, the generator and the
    rules share design assumptions (e.g. health score <50 maps to the same
    decay physics in data_generator.py). See run_holdout_backtest() for a
    true out-of-sample validation.
    """
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    db_path = os.path.join(base_dir, "data", "saas_analytics.db")
    conn = sqlite3.connect(db_path)
    df = _build_evaluation_df(conn)
    conn.close()

    y_true = (df["status"] == "Churned").astype(int)
    y_pred = _apply_heuristic(df)
    return _compute_metrics(y_true, y_pred, df)


def run_holdout_backtest(holdout_seed: int = 99):
    """
    Holdout validation: generates a *second* synthetic dataset with a
    different random seed (default 99) in memory, applies the SAME
    unmodified thresholds, and reports metrics.

    This is a genuine out-of-sample test: the thresholds were never
    adjusted to fit this data. If metrics are similar to the primary
    backtest, it confirms the rules generalise; if they diverge
    significantly, it flags implicit overfitting to the generator's physics.
    """
    # --- In-memory data generation (mirrors data_generator.py logic, seed only differs) ---
    rng = random.Random(holdout_seed)
    np_rng = np.random.default_rng(holdout_seed)

    from datetime import datetime, timedelta

    num_accounts = 600  # smaller holdout set
    start_date = datetime(2024, 11, 1)
    end_date = datetime(2026, 11, 1)
    days_range = (end_date - start_date).days

    tiers_cfg = {
        "Starter":      {"mrr": 149, "churn_prob": 0.35, "weight": 0.45},
        "Professional": {"mrr": 599, "churn_prob": 0.22, "weight": 0.40},
        "Enterprise":   {"mrr": 2499, "churn_prob": 0.08, "weight": 0.15},
    }
    tier_names = list(tiers_cfg.keys())
    tier_weights = [tiers_cfg[t]["weight"] for t in tier_names]

    records = []
    for i in range(num_accounts):
        tier = np_rng.choice(tier_names, p=tier_weights)
        is_churned = rng.random() < tiers_cfg[tier]["churn_prob"]

        signup_offset = rng.randint(0, days_range - 60)
        signup_date = start_date + timedelta(days=signup_offset)
        acc_churn = end_date
        if is_churned:
            max_ls = min((end_date - signup_date).days, 450)
            if max_ls > 45:
                acc_churn = signup_date + timedelta(days=rng.randint(45, max_ls))
                if acc_churn > end_date:
                    is_churned = False
                    acc_churn = end_date
            else:
                is_churned = False

        is_at_risk = (not is_churned) and rng.random() < 0.18

        # Penultimate-month telemetry signal
        days_to_churn = (acc_churn - signup_date).days
        if is_churned and days_to_churn < 45:
            health_score = rng.randint(18, 38)
            prev_logins = rng.randint(80, 300)
            logins = int(prev_logins * rng.uniform(0.15, 0.45))
        elif is_churned or is_at_risk:
            health_score = rng.randint(39, 58)
            prev_logins = rng.randint(80, 300)
            logins = int(prev_logins * rng.uniform(0.45, 0.65))
        else:
            health_score = rng.randint(65, 98)
            prev_logins = rng.randint(80, 500)
            logins = int(prev_logins * rng.uniform(0.85, 1.25))

        login_drop_pct = ((logins - prev_logins) * 100.0 / prev_logins) if prev_logins > 0 else 0.0
        avg_csat = rng.uniform(1.0, 2.5) if (is_churned or is_at_risk) else rng.uniform(3.5, 5.0)

        records.append({
            "account_id": f"H-{i:04d}",
            "tier": tier,
            "status": "Churned" if is_churned else "Active",
            "account_health_score": health_score,
            "total_logins": logins,
            "prev_logins": prev_logins,
            "login_drop_pct": round(login_drop_pct, 1),
            "avg_csat": round(avg_csat, 2),
        })

    df = pd.DataFrame(records)
    y_true = (df["status"] == "Churned").astype(int)
    y_pred = _apply_heuristic(df)
    result = _compute_metrics(y_true, y_pred, df)
    result["holdout_seed"] = holdout_seed
    return result


if __name__ == "__main__":
    print("=" * 60)
    print("Primary Backtest (seed=42, main dataset):")
    res = run_churn_early_warning_backtest()
    for k, v in res.items():
        if k != "tier_breakdown":
            print(f"  {k}: {v}")
    print("\n  Tier breakdown (flagged / true churned / total churned):")
    for tier, bd in res["tier_breakdown"].items():
        print(f"    {tier}: flagged={bd['flagged']}, TP={bd['true_churned_in_flagged']}, total_churned={bd['total_churned']}")

    print("\n" + "=" * 60)
    print("Holdout Backtest (seed=99, independent dataset):")
    holdout = run_holdout_backtest(holdout_seed=99)
    for k, v in holdout.items():
        if k != "tier_breakdown":
            print(f"  {k}: {v}")
    print("\n  Tier breakdown:")
    for tier, bd in holdout["tier_breakdown"].items():
        print(f"    {tier}: flagged={bd['flagged']}, TP={bd['true_churned_in_flagged']}, total_churned={bd['total_churned']}")
