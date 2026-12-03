"""Utility module for calculating the Opportunity Score.

Formula:
Opportunity Score = (S_trend * 0.4) + (S_tavily * 0.3) + (G_stock * 0.3)
"""

def calculate_stock_gap_score(asset_count: int) -> float:
    """Calculate the stock competition gap score (G_stock) based on indexed asset volume.
    
    Low indexed asset count = high opportunity gap (90-100).
    Moderate asset count = moderate opportunity (60-80).
    Over-saturated asset count = low opportunity (<40).
    """
    if asset_count <= 0:
        return 95.0
    elif asset_count < 500:
        return 95.0
    elif asset_count < 1500:
        return 88.0
    elif asset_count < 5000:
        return 78.0
    elif asset_count < 15000:
        return 65.0
    elif asset_count < 50000:
        return 48.0
    else:
        return max(20.0, 40.0 - ((asset_count - 50000) / 100000) * 10)


def calculate_opportunity_score(
    trend_score,
    tavily_score: float,
    asset_count: int
) -> dict:
    """Compute overall Opportunity Score and recommendation level.
    
    Weights:
    - Google Trends (S_trend): 40%
    - Tavily Market Intel (S_tavily): 30%
    - Adobe Stock Gap (G_stock): 30%
    """
    trend_available = trend_score is not None
    # Clamp inputs between 0 and 100
    s_trend = max(0.0, min(100.0, float(trend_score))) if trend_available else None
    s_tavily = max(0.0, min(100.0, float(tavily_score)))
    g_stock = calculate_stock_gap_score(asset_count)

    if trend_available:
        weights = (0.4, 0.3, 0.3)
        total_score = round((s_trend * 0.4) + (s_tavily * 0.3) + (g_stock * 0.3), 1)
    else:
        # Missing Google Trends data is unknown, not zero: spread its weight over the other signals.
        weights = (0.0, 0.5, 0.5)
        total_score = round((s_tavily * 0.5) + (g_stock * 0.5), 1)

    if total_score >= 80.0:
        recommendation = "HIGH OPPORTUNITY"
        recommendation_label = "Peluang Sangat Tinggi (Prioritas Produksi)"
    elif total_score >= 65.0:
        recommendation = "MODERATE OPPORTUNITY"
        recommendation_label = "Peluang Bagus (Diferensiasi Diperlukan)"
    else:
        recommendation = "LOW OPPORTUNITY"
        recommendation_label = "Peluang Rendah / Pasar Jenuh"

    return {
        "total_score": total_score,
        "recommendation": recommendation,
        "recommendation_label": recommendation_label,
        "breakdown": {
            "trend_score": s_trend if trend_available else 0.0,
            "trend_available": trend_available,
            "trend_weight": weights[0],
            "tavily_score": s_tavily,
            "tavily_weight": weights[1],
            "stock_gap_score": g_stock,
            "stock_gap_weight": weights[2],
            "indexed_assets": asset_count
        }
    }


def theme_verdict(result: dict) -> dict:
    """One sell/no-sell call from score, buyer panel and audit.

    Rule: LAYAK needs score >= 65 AND >= 3 BUY_NOW personas; HINDARI when score < 45
    or most personas PASS; everything else is PERTIMBANGKAN. Without a completed
    buyer panel the theme can never be LAYAK (no buyer evidence).
    """
    scoring = result.get("scoring", {}) or {}
    score = float(scoring.get("total_score", 0) or 0)
    panel = result.get("buyer_panel", {}) or {}
    panel_ok = panel.get("status") == "COMPLETED"
    buy = int(panel.get("buy_now_votes", 0) or 0)
    consider = int(panel.get("consider_votes", 0) or 0)
    passed = int(panel.get("pass_votes", 0) or 0)
    total_votes = buy + consider + passed

    if score < 45 or (panel_ok and total_votes and passed > total_votes / 2):
        label = "HINDARI"
    elif panel_ok and score >= 65 and buy >= 3:
        label = "LAYAK"
    else:
        label = "PERTIMBANGKAN"

    sources = result.get("sources", {}) or {}
    trends = sources.get("google_trends", {}) or {}
    stock = sources.get("adobe_stock_tracker", {}) or {}
    risks = []
    assets = int(stock.get("total_results", 0) or 0)
    if assets >= 15000:
        risks.append(f"~{assets:,} aset sudah ada ({stock.get('competition_level', 'padat')})")
    growth = str(trends.get("growth_percentage", ""))
    if trends.get("data_quality") != "normalized_index":
        risks.append("data Google Trends tidak tersedia")
    elif growth.startswith("-") or growth.startswith("UNVERIFIED"):
        risks.append("minat pencarian tidak naik")
    caveats = (result.get("verification", {}) or {}).get("conflicts_and_caveats") or []
    if isinstance(caveats, list) and caveats:
        risks.append(str(caveats[0]))
    if not panel_ok:
        risks.append("buyer panel belum tersedia")

    return {
        "label": label,
        "basis": "estimasi AI + data indeks, bukan data penjualan",
        "score": score,
        "panel_available": panel_ok,
        "demand": panel.get("average_demand_score"),
        "intent": panel.get("average_purchase_intent"),
        "buy_now": buy,
        "consider": consider,
        "pass": passed,
        "strongest_segments": panel.get("strongest_buyer_segments") or [],
        "risks": risks,
        "make": (result.get("actionable_brief", {}) or {}).get("title_suggestion", ""),
    }
