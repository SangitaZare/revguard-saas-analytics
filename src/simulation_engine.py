import pandas as pd


class RetentionSimulator:
    """
    Financial Simulation Engine for SaaS Retention Campaigns.

    Provides executive decision modeling:
    - Campaign Cost vs. Retained Annual Recurring Revenue (ARR)
    - Net Saved Revenue, Return on Investment (ROI %), and Payback Period
    - Break-Even Save Rate analysis

    Key design principle (probability-adjusted savings):
    --------------------------------------------------
    Not every flagged account would actually churn. The simulator applies an
    empirically calibrated churn_probability (P_churn) so that only the
    incremental value of *genuinely at-risk* accounts is counted:

        Expected ARR Saved = N × P_churn × save_rate × avg_MRR × horizon

    Default probabilities are calibrated from the synthetic backtest
    (src/backtest_model.py):
        - Critical Risk: P_churn = 0.65
        - High Risk:     P_churn = 0.35

    On real data these should be recalibrated per tier from observed churn rates.
    """

    # Backtest-calibrated churn probabilities per risk tier
    CHURN_PROBABILITY = {
        "CRITICAL RISK": 0.65,
        "HIGH RISK": 0.35,
        "MODERATE RISK": 0.15,
    }

    @staticmethod
    def simulate_campaign(
        target_accounts_df: pd.DataFrame,
        intervention_type: str,
        intervention_cost_per_account: float,
        expected_save_rate_pct: float = 0.0,
        time_horizon_months: int = 12,
        churn_probability: float = 0.65,
        # Legacy alias kept for backwards compat with any external callers
        expected_winback_rate_pct: float = None,
    ):
        """
        Runs the probability-adjusted financial simulation.

        Parameters:
        - target_accounts_df       : DataFrame of selected at-risk accounts.
        - intervention_type        : e.g., 'Dedicated CSM Outreach'.
        - intervention_cost_per_account : Dollar budget spent per targeted account.
        - expected_save_rate_pct   : % of *genuinely churning* accounts successfully
                                     saved by the intervention (0–100). Sometimes
                                     called "win-back rate" in the literature.
        - time_horizon_months      : Horizon for preserved recurring revenue (default 12).
        - churn_probability        : Fraction of flagged accounts that would actually
                                     churn without intervention (default 0.65 = Critical Risk).
                                     Apply 0.35 for High Risk cohorts.
        - expected_winback_rate_pct: Deprecated alias for expected_save_rate_pct.
                                     If supplied, overrides expected_save_rate_pct.

        Returns:
        - dict: Comprehensive financial outcome metrics.

        Formula:
            Total Campaign Cost       = N × cost_per_account
            Accounts truly at risk    = N × P_churn
            Expected accounts saved   = accounts_truly_at_risk × save_rate
            Gross Revenue Preserved   = accounts_saved × avg_MRR × horizon
            Net Profit Saved          = Gross Revenue - Total Campaign Cost
            Net ROI %                 = (Net Profit / Campaign Cost) × 100
            Payback Period (months)   = Campaign Cost / monthly_revenue_saved
            Break-Even Save Rate %    = Campaign Cost / (N × P_churn × avg_MRR × horizon) × 100
        """
        # Legacy alias support
        if expected_winback_rate_pct is not None:
            expected_save_rate_pct = expected_winback_rate_pct

        targeted_count = len(target_accounts_df)
        if targeted_count == 0:
            return {
                "targeted_count": 0,
                "accounts_truly_at_risk": 0.0,
                "total_campaign_cost": 0.0,
                "expected_saved_accounts": 0.0,
                "avg_targeted_mrr": 0.0,
                "gross_revenue_saved": 0.0,
                "net_profit_saved": 0.0,
                "roi_percentage": 0.0,
                "payback_months": 0.0,
                "breakeven_save_rate_pct": 0.0,
                # Legacy key alias
                "breakeven_winback_rate_pct": 0.0,
            }

        # 1. Total Campaign Cost (spent on all targeted accounts, risk-agnostic)
        total_campaign_cost = float(targeted_count * intervention_cost_per_account)

        # 2. Accounts truly at risk of churning (probability-adjusted)
        p_churn = max(0.0, min(1.0, float(churn_probability)))
        accounts_truly_at_risk = targeted_count * p_churn

        # 3. Save rate — clamped 0–100%
        save_fraction = max(0.0, min(100.0, float(expected_save_rate_pct))) / 100.0

        # 4. Expected accounts actually saved (can't save more than those truly at risk)
        expected_saved_accounts = round(accounts_truly_at_risk * save_fraction, 1)

        # 5. Average MRR of targeted cohort
        avg_targeted_mrr = float(target_accounts_df["monthly_mrr"].mean())

        # 6. Gross Revenue Preserved over time horizon
        # Only the saved accounts (N × P_churn × save_rate) contribute incremental value
        gross_revenue_saved = expected_saved_accounts * avg_targeted_mrr * float(time_horizon_months)

        # 7. Net Profit Saved
        net_profit_saved = gross_revenue_saved - total_campaign_cost

        # 8. Return on Investment
        roi_percentage = (net_profit_saved / total_campaign_cost * 100.0) if total_campaign_cost > 0 else 0.0

        # 9. Payback Period (months to recover campaign cost from monthly saved revenue)
        monthly_revenue_saved = expected_saved_accounts * avg_targeted_mrr
        if monthly_revenue_saved > 0:
            payback_months = total_campaign_cost / monthly_revenue_saved
        else:
            payback_months = float("inf") if total_campaign_cost > 0 else 0.0

        # 10. Break-Even Save Rate
        # Minimum save rate (applied to genuinely at-risk accounts) needed for Net Profit = $0
        max_potential_revenue = accounts_truly_at_risk * avg_targeted_mrr * float(time_horizon_months)
        if max_potential_revenue > 0:
            breakeven_save_rate_pct = min(100.0, (total_campaign_cost / max_potential_revenue) * 100.0)
        else:
            breakeven_save_rate_pct = 0.0

        return {
            "targeted_count": targeted_count,
            "accounts_truly_at_risk": round(accounts_truly_at_risk, 1),
            "total_campaign_cost": round(total_campaign_cost, 2),
            "expected_saved_accounts": expected_saved_accounts,
            "avg_targeted_mrr": round(avg_targeted_mrr, 2),
            "gross_revenue_saved": round(gross_revenue_saved, 2),
            "net_profit_saved": round(net_profit_saved, 2),
            "roi_percentage": round(roi_percentage, 1),
            "payback_months": round(payback_months, 1) if payback_months != float("inf") else None,
            "breakeven_save_rate_pct": round(breakeven_save_rate_pct, 2),
            # Legacy alias so existing callers don't break
            "breakeven_winback_rate_pct": round(breakeven_save_rate_pct, 2),
        }
