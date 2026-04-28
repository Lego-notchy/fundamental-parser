import logging
from bisect import bisect_right
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from src.core.config import settings
from src.models.fundamental import InstitutionalAudit
from src.utils.math_utils import safe_decimal

logger = logging.getLogger(__name__)


def parse_historical_fundamentals(
    ticker: str, raw_json: dict[str, Any], prices: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """
    Traverses the EODHD Fundamentals JSON and flattens historical yearly reports.
    Aligns with Graham's 'Decade of Stability' requirement.

    Implements Plan 4: Hybrid Reconstruction (Sector-Specific Intangibles).
    """
    financials = raw_json.get("Financials", {})
    income_stmt = financials.get("Income_Statement", {}).get("yearly", {})
    balance_sheet = financials.get("Balance_Sheet", {}).get("yearly", {})
    cash_flow = financials.get("Cash_Flow", {}).get("yearly", {})

    if not income_stmt:
        logger.warning(f"[{ticker}] No yearly income statements found in payload.")
        return []

    # Sort dates to process chronologically for intangible accumulation
    report_dates = sorted(income_stmt.keys())
    
    # Prepare sorted price series for Bisect Search
    sorted_prices = sorted(prices, key=lambda x: x["date"]) if prices else []
    price_dates = [p["date"] for p in sorted_prices]

    processed_records = []
    intangible_asset = Decimal("0")
    
    # Track historical metrics for trend analysis
    croic_history = []

    # Sector-Specific Capitalization Rates
    sector_proxy = settings.SECTOR_PROXY_MAP.get(ticker, "SPY")
    cap_rate = settings.SECTOR_RND_CAPITALIZATION.get(sector_proxy, 0.3)

    for report_date_str in report_dates:
        try:
            # 1. Standardize Input via InstitutionalAudit
            # Merges data from Income Statement, Balance Sheet, and Cash Flow into one audited model
            report_raw = {
                "ticker": ticker,
                "date": report_date_str,
                **income_stmt[report_date_str],
                **balance_sheet.get(report_date_str, {}),
                **cash_flow.get(report_date_str, {}),
            }
            audit = InstitutionalAudit(**report_raw)

            # 2. Extract Validated Metrics
            net_income = audit.net_income
            shares_out = audit.shares_outstanding
            total_assets = audit.total_assets
            total_debt = audit.long_term_debt or Decimal("0")
            fcf = audit.free_cash_flow
            total_liabilities = audit.total_liabilities or (
                (audit.long_term_debt or Decimal("0")) + (audit.current_liabilities or Decimal("0"))
            )

            # 3. Intangibles Capitalization
            rnd = audit.research_development or Decimal("0")
            sga = audit.selling_general_administrative or Decimal("0")

            current_intangible_spend = (rnd * Decimal(str(cap_rate))) + (sga * Decimal("0.3"))

            # Amortization: 15% flat per annum (Graham-standard)
            amortization = intangible_asset * Decimal("0.15")
            intangible_asset = (intangible_asset - amortization) + current_intangible_spend

            adj_book_value = (total_assets or Decimal("0")) + intangible_asset
            adj_net_income = (net_income or Decimal("0")) + (current_intangible_spend - amortization)

            # 4. CROIC Calculation: FCF / (Adj Book Value + Debt)
            croic = None
            denom = adj_book_value + total_debt
            if fcf is not None and denom > 0:
                croic = fcf / denom
                croic_history.append(croic)

            record = {
                "ticker": ticker,
                "date": audit.report_date,
                "net_income": net_income,
                "operating_cash_flow": audit.operating_cash_flow,
                "free_cash_flow": fcf,
                "total_assets": total_assets,
                "total_liabilities": total_liabilities,
                "long_term_debt": total_debt,
                "current_assets": audit.current_assets,
                "current_liabilities": audit.current_liabilities,
                "retained_earnings": audit.retained_earnings,
                "ebit": audit.ebit,
                "shares_outstanding": shares_out,
                "gross_profit": audit.gross_profit,
                "total_revenue": audit.total_revenue,
                "adj_book_value": adj_book_value,
                "adj_net_income": adj_net_income,
                "croic_5y_trend": _calculate_trend(croic_history, window=5),
                "pe_ratio": None,
                "fcf_payout": None,
            }

            # 5. Historical P/E Derivation (Lookahead-free mapping to Filing Date)
            hist_price = None
            if price_dates:
                # Doctrine: Map price to filing_date (or r_date + 60d) to prevent SEC Point-in-Time trap
                lookup_date = audit.price_lookup_date
                idx = bisect_right(price_dates, lookup_date)
                if idx > 0:
                    hist_price = sorted_prices[idx - 1]["close"]

            if hist_price and adj_net_income and shares_out and shares_out > 0:
                eps = adj_net_income / shares_out
                if eps > 0:
                    record["pe_ratio"] = safe_decimal(hist_price) / eps

            # Strategy A: Ruin Sentinel (OH SHIT (Bankruptcy) Risk Score + Altman Z-Score)
            record["ruin_risk_score"] = _calculate_ruin_risk(record, hist_price)

            # 6. FCF Payout
            dividends = audit.dividends_paid
            if fcf and fcf != 0:
                record["fcf_payout"] = abs(dividends / fcf) if dividends else Decimal("0")

            processed_records.append(record)
        except Exception as e:
            logger.error(f"[{ticker}] Failed to parse report for {report_date_str}: {e}")
            continue

    return processed_records


def _calculate_trend(history: list[Decimal], window: int = 5) -> Decimal | None:
    """Calculates simple linear slope of the last N entries."""
    if len(history) < 2:
        return None
    
    subset = history[-window:]
    if len(subset) < 2:
        return None
        
    # Simple delta for 'Minimalist' plan
    delta = subset[-1] - subset[0]
    return delta / Decimal(str(len(subset) - 1))


def _calculate_ruin_risk(record: dict[str, Any], price: Decimal | None) -> Decimal:
    """
    Calculates a bankruptcy risk score (0.0 to 1.0) using hybrid metrics.
    Includes Altman Z-Score logic for institutional-grade detection.
    """
    risk_score = Decimal("0.0")

    # 1. Core Financial Fragility -> +0.4 risk
    assets = record.get("total_assets")
    liab = record.get("total_liabilities") or (
        (record.get("long_term_debt") or Decimal("0")) + 
        (record.get("current_liabilities") or Decimal("0"))
    )
    if assets and liab > assets:
        risk_score += Decimal("0.4")

    # 2. Negative CROIC Trend -> +0.3 risk
    croic_trend = record.get("croic_5y_trend")
    if croic_trend and croic_trend < 0:
        risk_score += Decimal("0.3")

    # 3. Altman Z-Score Lite (Public Co Formula) -> +0.3 risk
    # Z = 1.2(WC/TA) + 1.4(RE/TA) + 3.3(EBIT/TA) + 0.6(MktVal/TL) + 1.0(Sales/TA)
    # Risk if Z < 1.81 (Distress Zone)
    try:
        working_cap = (record.get("current_assets") or Decimal("0")) - (record.get("current_liabilities") or Decimal("0"))
        retained_earnings = record.get("retained_earnings") or Decimal("0")
        ebit = record.get("ebit") or Decimal("0")
        sales = record.get("total_revenue") or Decimal("0")
        shares = record.get("shares_outstanding")
        
        if assets and assets > 0 and liab and liab > 0 and price and shares:
            mkt_val = price * shares
            z = (Decimal("1.2") * (working_cap / assets)) + \
                (Decimal("1.4") * (retained_earnings / assets)) + \
                (Decimal("3.3") * (ebit / assets)) + \
                (Decimal("0.6") * (mkt_val / liab)) + \
                (Decimal("1.0") * (sales / assets))
            
            if z < Decimal("1.81"):
                risk_score += Decimal("0.3")
    except Exception:
        pass  # If drivers missing, fallback to base metrics

    # 4. Consistent FCF Burn -> +0.1 risk (if not already fully covered by Z-score)
    fcf = record.get("free_cash_flow")
    if fcf and fcf < 0 and risk_score < 0.9:
        risk_score += Decimal("0.1")

    return min(risk_score, Decimal("1.0"))
