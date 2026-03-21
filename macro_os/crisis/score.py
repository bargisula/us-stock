"""
Crisis Radar — Scoring Engine
Converts raw indicator values into 0-100 crisis scores per layer,
then combines into a weighted composite score.

Layer weights:
  Vulnerability  35%  (partially mock until Phase 2)
  Trigger        25%  (real: T10Y3M)
  Amplification  25%  (real: STLFSI4, HY spread, IG spread)
  Confirmation   15%  (real: recession probability)
"""
import math
from typing import Optional

# ---------------------------------------------------------------------------
# Per-indicator scoring (0=safe, 100=crisis)
# ---------------------------------------------------------------------------

def score_t10y3m(v: Optional[float]) -> float:
    """10Y–3M spread. Deep inversion = high crisis score."""
    if v is None:
        return 50.0
    if v > 1.0:   return 5.0
    if v > 0.5:   return 15.0
    if v > 0.0:   return 30.0
    if v > -0.5:  return 55.0
    if v > -1.0:  return 72.0
    return 88.0


def score_stlfsi(v: Optional[float]) -> float:
    """St. Louis FSI. Positive = tight conditions = stress."""
    if v is None:
        return 40.0
    if v < -1.0:  return 5.0
    if v < -0.5:  return 15.0
    if v < 0.0:   return 28.0
    if v < 0.5:   return 48.0
    if v < 1.0:   return 65.0
    if v < 2.5:   return 80.0
    return 95.0


def score_hy_spread(v: Optional[float]) -> float:
    """HY OAS spread in %. <3% calm, >7% crisis."""
    if v is None:
        return 40.0
    if v < 3.0:   return 15.0
    if v < 3.5:   return 30.0
    if v < 4.5:   return 50.0
    if v < 5.5:   return 68.0
    if v < 7.0:   return 82.0
    return 95.0


def score_ig_spread(v: Optional[float]) -> float:
    """IG OAS spread in %. <1% calm, >3% stress."""
    if v is None:
        return 30.0
    if v < 0.8:   return 10.0
    if v < 1.2:   return 25.0
    if v < 1.8:   return 45.0
    if v < 2.5:   return 65.0
    if v < 3.5:   return 80.0
    return 92.0


def score_rec_prob(v: Optional[float]) -> float:
    """NY Fed recession probability (0–100%)."""
    if v is None:
        return 30.0
    if v < 10:   return 10.0
    if v < 20:   return 25.0
    if v < 30:   return 42.0
    if v < 40:   return 58.0
    if v < 55:   return 72.0
    if v < 70:   return 85.0
    return 95.0


def score_unrate(v: Optional[float]) -> float:
    """Unemployment rate (%). Rising fast = crisis signal."""
    if v is None:
        return 30.0
    if v < 4.0:   return 8.0
    if v < 4.5:   return 22.0
    if v < 5.0:   return 40.0
    if v < 5.5:   return 58.0
    if v < 7.0:   return 75.0
    return 90.0


def score_icsa(v: Optional[float]) -> float:
    """Initial jobless claims. FRED returns raw count (~200000-300000 typical).
    Spike = early recession signal."""
    if v is None:
        return 25.0
    if v < 200_000:   return 8.0
    if v < 250_000:   return 20.0
    if v < 300_000:   return 38.0
    if v < 400_000:   return 60.0
    if v < 600_000:   return 78.0
    return 92.0


def classify_stage(composite: float, vuln: float, trigger: float, ampl: float, conf: float) -> dict:
    """
    Data-driven crisis stage classification.
    Returns stage key, label, and level.
    """
    if composite < 28:
        return {"key": "calm",       "label": "平靜期",     "level": "safe"}
    if composite < 48 and ampl < 45 and conf < 35:
        return {"key": "accumulate", "label": "脆弱性累積", "level": "warn"}
    if trigger > 55 and composite >= 48:
        return {"key": "trigger",    "label": "觸發點",     "level": "warn"}
    if ampl > 60:
        return {"key": "amplify",    "label": "擴散期",     "level": "danger"}
    if composite >= 75:
        return {"key": "crisis",     "label": "全面危機",   "level": "danger"}
    # Default: still accumulating
    return {"key": "accumulate", "label": "脆弱性累積", "level": "warn"}


def classify_minsky(vuln: float, trigger: float, composite: float) -> dict:
    """
    Minsky position based on vulnerability + trigger scores.
    """
    if composite >= 78:
        return {"key": "moment",     "label": "明斯基時刻",   "level": "danger"}
    if vuln > 65 and trigger > 55:
        return {"key": "ponzi",      "label": "龐氏融資跡象", "level": "danger"}
    if vuln > 45 or trigger > 40:
        return {"key": "speculative","label": "投機融資主導", "level": "warn"}
    return {"key": "hedge",          "label": "對沖融資健康", "level": "safe"}


def classify_transmission(trigger: float, ampl: float, vuln: float, conf: float,
                          raw_vals: dict = None) -> list:
    """
    Determine transmission node statuses based on layer scores.
    Returns list of nodes with status (danger/warn/safe/dim), score (0-100), and hint.
    raw_vals: optional dict with keys hy_v, stlfsi_v, ur_v, rec_v, hp_v for richer hints.
    """
    raw_vals = raw_vals or {}
    hy_v      = raw_vals.get("hy_v")
    stlfsi_v  = raw_vals.get("stlfsi_v")
    ur_v      = raw_vals.get("ur_v")
    rec_v     = raw_vals.get("rec_v")
    hp_v      = raw_vals.get("hp_v")

    def _node(label, score, threshold_d=60, threshold_w=40, hint=""):
        score = round(score)
        if score >= threshold_d:
            status, icon, text = "danger", "▲", "壓力累積"
        elif score >= threshold_w:
            status, icon, text = "warn",   "◐", "邊緣偏緊"
        else:
            status, icon, text = "safe",   "○", "尚未反應"
        return {"label": label, "status": status,
                "desc": f"{icon} {text}", "score": score, "hint": hint}

    hy_score        = ampl
    fund_score      = (trigger + ampl) / 2
    equity_score    = max(0, composite_from(trigger, ampl, vuln, conf) - 20)
    re_score        = vuln * 0.6
    conf_score_node = conf

    hy_hint   = f"HY利差 {hy_v:.2f}%" if hy_v is not None else f"分放大層 {round(ampl)}/100"
    fund_hint = f"FSI {stlfsi_v:+.2f}" if stlfsi_v is not None else f"觸發+放大均值"
    eq_hint   = f"綜合 {round(composite_from(trigger,ampl,vuln,conf))}/100"
    re_hint   = (f"房價 {'+' if hp_v >= 0 else ''}{hp_v:.1f}% YoY" if hp_v is not None
                 else f"脆弱層×0.6")
    conf_hint = (f"衰退率 {rec_v:.0f}%  失業 {ur_v:.1f}%"
                 if rec_v is not None and ur_v is not None
                 else (f"失業率 {ur_v:.1f}%" if ur_v is not None else f"確認層 {round(conf)}/100"))

    return [
        _node("信用市場",      hy_score,        60, 38, hy_hint),
        _node("資金市場",      fund_score,      60, 38, fund_hint),
        _node("股票市場",      equity_score,    55, 35, eq_hint),
        _node("房地產市場",    re_score,        55, 35, re_hint),
        {"label": "外匯 / 新興市場", "status": "dim",
         "desc": "— 資料整合中", "score": None, "hint": ""},
        _node("實體經濟",      conf_score_node, 55, 30, conf_hint),
    ]


def composite_from(trigger, ampl, vuln, conf):
    """Recompute composite from layer scores (used internally)."""
    return 0.35 * vuln + 0.25 * trigger + 0.25 * ampl + 0.15 * conf


def score_t10y2y(v: Optional[float]) -> float:
    """10Y–2Y spread. Inversion = recession signal."""
    if v is None:
        return 50.0
    if v > 1.5:   return 5.0
    if v > 0.5:   return 18.0
    if v > 0.0:   return 32.0
    if v > -0.5:  return 55.0
    if v > -1.0:  return 70.0
    return 85.0


def score_debt_gdp(v: Optional[float]) -> float:
    """Federal debt as % of GDP. Higher = more vulnerable."""
    if v is None:
        return 65.0
    if v < 60:    return 10.0
    if v < 80:    return 25.0
    if v < 100:   return 45.0
    if v < 120:   return 65.0
    if v < 135:   return 80.0
    return 92.0


def score_tdsp(v: Optional[float]) -> float:
    """Household debt service as % of disposable income."""
    if v is None:
        return 45.0
    if v < 9.0:   return 10.0
    if v < 10.5:  return 25.0
    if v < 11.5:  return 40.0
    if v < 12.5:  return 58.0
    if v < 14.0:  return 72.0
    return 88.0


def score_sp_pe(v: Optional[float]) -> float:
    """S&P 500 trailing PE ratio. Higher = more expensive = more vulnerable."""
    if v is None:
        return 65.0   # default elevated (historically markets tend to be pricey)
    if v < 15:    return 10.0
    if v < 18:    return 20.0
    if v < 22:    return 35.0
    if v < 27:    return 52.0
    if v < 32:    return 68.0
    if v < 38:    return 80.0
    return 90.0


def score_credit_gap(v: Optional[float]) -> float:
    """
    BIS private credit/GDP gap vs 8-quarter trend (in percentage points).
    Positive gap = credit expanding faster than trend = bubble risk.
    """
    if v is None:
        return 50.0
    if v < -10:   return 20.0   # credit contraction — deleveraging, less bubble risk
    if v < -5:    return 30.0
    if v < 0:     return 40.0
    if v < 5:     return 52.0
    if v < 10:    return 65.0
    if v < 15:    return 78.0
    return 88.0


def score_house_prices(v: Optional[float]) -> float:
    """Case-Shiller national HPI YoY % change (pc1 from FRED).
    High positive growth = bubble risk; negative = crash signal."""
    if v is None:
        return 50.0   # moderate default when data unavailable
    if v < -5.0:  return 82.0   # price crash = crisis confirmation
    if v < 0.0:   return 62.0   # declining prices = elevated risk
    if v < 3.0:   return 30.0   # soft landing
    if v < 6.0:   return 45.0   # moderate appreciation
    if v < 10.0:  return 60.0   # rapid appreciation = bubble building
    return 75.0                  # extreme appreciation = high vulnerability


# ---------------------------------------------------------------------------
# Layer scores
# ---------------------------------------------------------------------------

# All vulnerability indicators are now real — no static mocks remain
VULNERABILITY_STATIC: dict = {}


def compute_scores(raw: dict) -> dict:
    """
    raw: output of fetch_crisis_raw()
    Returns full score breakdown for current and 30-day-ago baseline.
    """
    def _s(key, fn):
        cur = raw.get(key, {}).get("current")
        prv = raw.get(key, {}).get("prev_30d")
        return fn(cur), fn(prv), cur, prv

    t10y3m_s,  t10y3m_p,  t10y3m_v,  _  = _s("t10y3m",      score_t10y3m)
    t10y2y_s,  t10y2y_p,  t10y2y_v,  _  = _s("t10y2y",      score_t10y2y)
    stlfsi_s,  stlfsi_p,  stlfsi_v,  _  = _s("stlfsi",       score_stlfsi)
    hy_s,      hy_p,      hy_v,      _  = _s("hy_spread",    score_hy_spread)
    ig_s,      ig_p,      ig_v,      _  = _s("ig_spread",    score_ig_spread)
    rec_s,     rec_p,     rec_v,     _  = _s("rec_prob",     score_rec_prob)
    ur_s,      ur_p,      ur_v,      _  = _s("unrate",       score_unrate)
    icsa_s,    icsa_p,    icsa_v,    _  = _s("icsa",         score_icsa)
    dg_s,      dg_p,      dg_v,      _  = _s("debt_gdp",     score_debt_gdp)
    tdsp_s,    tdsp_p,    tdsp_v,    _  = _s("tdsp",         score_tdsp)
    hp_s,      hp_p,      hp_v,      _  = _s("house_prices", score_house_prices)
    pe_s,      pe_p,      pe_v,      _  = _s("sp_pe",        score_sp_pe)
    cg_s,      cg_p,      cg_v,      _  = _s("credit_gap",   score_credit_gap)

    inversion_months: int = raw.get("inversion_months", 0)

    def _status(score):
        if score >= 65: return "danger"
        if score >= 40: return "warn"
        return "safe"

    def fmt_pct(v, d=2):
        return f"{v:+.{d}f}%" if v is not None else "N/A"
    def fmt_val(v, d=2):
        return f"{v:.{d}f}" if v is not None else "N/A"

    # Vulnerability: 5 real indicators (all mock removed)
    vuln_score = (dg_s + tdsp_s + hp_s + pe_s + cg_s) / 5
    vuln_prev  = (dg_p + tdsp_p + hp_p + pe_p + cg_p) / 5

    # Trigger: average T10Y3M + T10Y2Y
    trigger_score = (t10y3m_s + t10y2y_s) / 2
    trigger_prev  = (t10y3m_p + t10y2y_p) / 2

    # Amplification: STLFSI + HY + IG
    ampl_score = (stlfsi_s + hy_s + ig_s) / 3
    ampl_prev  = (stlfsi_p + hy_p + ig_p) / 3

    # Confirmation: rec_prob + unemployment + jobless claims
    conf_score = (rec_s + ur_s + icsa_s) / 3
    conf_prev  = (rec_p + ur_p + icsa_p) / 3

    # Composite (weighted)
    composite      = round(0.35 * vuln_score + 0.25 * trigger_score + 0.25 * ampl_score + 0.15 * conf_score)
    composite_prev = round(0.35 * vuln_prev  + 0.25 * trigger_prev  + 0.25 * ampl_prev  + 0.15 * conf_prev)
    delta = composite - composite_prev

    # Build vulnerability indicators dict (real + static merged)
    vuln_indicators = {
        "debt_gdp": {
            "score": round(dg_s), "fmt": f"{dg_v:.1f}% GDP" if dg_v else "N/A",
            "status": _status(dg_s), "is_real": True, "label": "政府負債 / GDP",
        },
        "tdsp": {
            "score": round(tdsp_s), "fmt": f"{tdsp_v:.1f}%" if tdsp_v else "N/A",
            "status": _status(tdsp_s), "is_real": True, "label": "家庭債務還款佔比",
        },
        "house_prices": {
            "score": round(hp_s),
            "fmt": f"+{hp_v:.1f}% YoY" if (hp_v and hp_v >= 0) else (f"{hp_v:.1f}% YoY" if hp_v else "N/A"),
            "status": _status(hp_s), "is_real": True, "label": "房價 YoY (Case-Shiller)",
        },
        "sp_pe": {
            "score": round(pe_s),
            "fmt": f"{pe_v:.1f}×" if pe_v else "N/A",
            "status": _status(pe_s), "is_real": True, "label": "S&P 500 P/E (TTM)",
        },
        "credit_gap": {
            "score": round(cg_s),
            "fmt": f"{cg_v:+.1f}pp" if cg_v is not None else "N/A",
            "status": _status(cg_s), "is_real": True, "label": "家庭債務/GDP 缺口",
        },
    }

    # Summary dict for LLM prompt (raw values)
    indicator_summary = {
        "t10y3m":      fmt_pct(t10y3m_v),
        "t10y2y":      fmt_pct(t10y2y_v),
        "stlfsi":      fmt_val(stlfsi_v),
        "hy_spread":   f"{hy_v:.2f}%" if hy_v else "N/A",
        "ig_spread":   f"{ig_v:.2f}%" if ig_v else "N/A",
        "rec_prob":    f"{rec_v:.1f}%" if rec_v else "N/A",
        "unrate":      f"{ur_v:.1f}%" if ur_v else "N/A",
        "icsa":        f"{icsa_v/1000:.0f}K" if icsa_v else "N/A",
        "debt_gdp":    f"{dg_v:.1f}%" if dg_v else "N/A",
        "tdsp":        f"{tdsp_v:.1f}%" if tdsp_v else "N/A",
        "house_prices": f"{hp_v:.1f}% YoY" if hp_v else "N/A",
        "sp_pe":        f"{pe_v:.1f}×" if pe_v else "N/A",
        "credit_gap":   f"{cg_v:+.1f}pp (HH)" if cg_v is not None else "N/A",
    }

    # Data-driven classifications
    stage    = classify_stage(composite, vuln_score, trigger_score, ampl_score, conf_score)
    minsky   = classify_minsky(vuln_score, trigger_score, composite)
    tx_nodes = classify_transmission(trigger_score, ampl_score, vuln_score, conf_score, {
        "hy_v": hy_v, "stlfsi_v": stlfsi_v, "ur_v": ur_v, "rec_v": rec_v, "hp_v": hp_v,
    })

    # Historical analogy (B2) — vector distance to reference crisis periods
    analogy = classify_historical_analogy(
        t10y3m_s, t10y2y_s, hy_s, ig_s, stlfsi_s, rec_s, ur_s, icsa_s, dg_s, tdsp_s
    )

    # Timeline probabilities (B3) — data-driven vs hardcoded
    timeline_probs = compute_timeline_probs(composite, inversion_months, rec_v, ampl_score)

    # Historical comparison: current vs 2008 crisis benchmarks (static)
    hist_2008 = {
        "hy_spread": "6.50%", "t10y2y": "-0.51%", "stlfsi": "+5.8",
        "rec_prob":  "45.0%", "unrate": "10.0%",  "shiller_pe": "27.2×",
    }
    hist_current = {
        "hy_spread": f"{hy_v:.2f}%" if hy_v else "N/A",
        "t10y2y":    fmt_pct(t10y2y_v),
        "stlfsi":    fmt_val(stlfsi_v),
        "rec_prob":  f"{rec_v:.1f}%" if rec_v else "N/A",
        "unrate":    f"{ur_v:.1f}%" if ur_v else "N/A",
        "shiller_pe": "34.2×",  # static (no FRED source)
    }

    return {
        "composite": {
            "score": composite,
            "prev":  composite_prev,
            "delta": delta,
            "label": _score_label(composite),
            "level": _status(composite),
        },
        "inversion_months": inversion_months,
        "stage":   stage,
        "minsky":  minsky,
        "transmission": tx_nodes,
        "analogy":        analogy,
        "timeline_probs": timeline_probs,
        "historical": {"current": hist_current, "ref_2008": hist_2008},
        "indicator_summary": indicator_summary,
        "layers": {
            "vulnerability": {
                "score": round(vuln_score),
                "prev":  round(vuln_prev),
                "level": _status(vuln_score),
                "is_partial_mock": True,
                "indicators": vuln_indicators,
            },
            "trigger": {
                "score": round(trigger_score),
                "prev":  round(trigger_prev),
                "level": _status(trigger_score),
                "is_partial_mock": False,
                "indicators": {
                    "t10y3m": {
                        "score": round(t10y3m_s), "fmt": fmt_pct(t10y3m_v),
                        "status": _status(t10y3m_s), "is_real": True,
                        "label": "殖利率曲線 10Y–3M",
                    },
                    "t10y2y": {
                        "score": round(t10y2y_s), "fmt": fmt_pct(t10y2y_v),
                        "status": _status(t10y2y_s), "is_real": True,
                        "label": "殖利率曲線 10Y–2Y",
                    },
                },
            },
            "amplification": {
                "score": round(ampl_score),
                "prev":  round(ampl_prev),
                "level": _status(ampl_score),
                "is_partial_mock": False,
                "indicators": {
                    "stlfsi": {
                        "score": round(stlfsi_s), "fmt": fmt_val(stlfsi_v),
                        "status": _status(stlfsi_s), "is_real": True,
                        "label": "金融壓力指數 STLFSI",
                    },
                    "hy_spread": {
                        "score": round(hy_s), "fmt": f"{hy_v:.2f}%" if hy_v else "N/A",
                        "status": _status(hy_s), "is_real": True,
                        "label": "HY 信用利差",
                    },
                    "ig_spread": {
                        "score": round(ig_s), "fmt": f"{ig_v:.2f}%" if ig_v else "N/A",
                        "status": _status(ig_s), "is_real": True,
                        "label": "IG 信用利差",
                    },
                },
            },
            "confirmation": {
                "score": round(conf_score),
                "prev":  round(conf_prev),
                "level": _status(conf_score),
                "is_partial_mock": False,
                "indicators": {
                    "rec_prob": {
                        "score": round(rec_s), "fmt": f"{rec_v:.1f}%" if rec_v else "N/A",
                        "status": _status(rec_s), "is_real": True,
                        "label": "衰退機率 (NY Fed)",
                    },
                    "unrate": {
                        "score": round(ur_s), "fmt": f"{ur_v:.1f}%" if ur_v else "N/A",
                        "status": _status(ur_s), "is_real": True,
                        "label": "失業率",
                    },
                    "icsa": {
                        "score": round(icsa_s), "fmt": f"{icsa_v/1000:.0f}K" if icsa_v else "N/A",
                        "status": _status(icsa_s), "is_real": True,
                        "label": "初領失業金人數",
                    },
                },
            },
        },
    }


# ---------------------------------------------------------------------------
# Historical reference vectors (pre-computed indicator crisis scores, 0–100)
# Indicators order: [t10y3m, t10y2y, hy_spread, ig_spread, stlfsi,
#                    rec_prob, unrate, icsa, debt_gdp, tdsp]
# ---------------------------------------------------------------------------
_HISTORICAL_REFS: dict = {
    "1998 Q4": {
        "label_zh": "LTCM/俄債危機",
        "scores": [30, 32, 95, 65, 80, 25, 22, 38, 25, 58],
        "desc": "LTCM 崩潰 + 俄羅斯違約，HY利差急升但持續時間短，Fed 三次緊急降息後市場快速恢復。",
    },
    "2000 Q1": {
        "label_zh": "科技泡沫頂點",
        "scores": [72, 55, 50, 45, 28, 25, 8, 38, 10, 72],
        "desc": "科技股泡沫頂點，殖利率曲線深度倒掛，信用壓力仍局限於科技股，隨後 Nasdaq 下跌 78%。",
    },
    "2007 Q3": {
        "label_zh": "GFC 前夕",
        "scores": [72, 55, 30, 10, 48, 10, 22, 38, 10, 72],
        "desc": "信用市場開始定價次貸風險，HY利差走寬，10Y–2Y倒掛持續，15 個月後進入全面金融危機。",
    },
    "2008 Q4": {
        "label_zh": "GFC 全面爆發",
        "scores": [5, 18, 95, 92, 95, 72, 75, 92, 25, 72],
        "desc": "雷曼倒閉，系統性流動性枯竭，HY利差超過 18%，標普 500 自高點下跌 57%。",
    },
    "2011 Q3": {
        "label_zh": "歐債危機",
        "scores": [30, 32, 82, 65, 80, 10, 90, 60, 45, 25],
        "desc": "歐債危機蔓延至義大利、西班牙，HY利差急升，ECB「不計代價」承諾 6 個月後化解危機。",
    },
    "2018 Q4": {
        "label_zh": "Fed 緊縮尾段",
        "scores": [15, 32, 68, 45, 28, 10, 8, 20, 65, 25],
        "desc": "Fed 快速升息導致 HY利差走寬、市場修正 20%，但 Fed 在 3 個月後轉向降息，危機未實現。",
    },
    "2020 Q1": {
        "label_zh": "COVID 金融恐慌",
        "scores": [30, 55, 95, 80, 95, 25, 22, 38, 65, 25],
        "desc": "疫情初期金融市場恐慌，HY與IG利差急速走寬，Fed 緊急降息至零並啟動無限量 QE。",
    },
    "2022 Q4": {
        "label_zh": "通膨升息衝擊",
        "scores": [88, 70, 68, 45, 28, 58, 8, 20, 80, 25],
        "desc": "Fed 激進升息 525bp，殖利率曲線深度倒掛，但金融體系仍穩，實體經濟未顯著惡化。",
    },
}


def classify_historical_analogy(
    t10y3m_s: float, t10y2y_s: float, hy_s: float, ig_s: float, stlfsi_s: float,
    rec_s: float, ur_s: float, icsa_s: float, dg_s: float, tdsp_s: float,
) -> dict:
    """
    Compare current indicator score vector against historical crisis reference vectors
    using Euclidean distance (RMS of normalized differences).
    Returns the most similar historical period and similarity percentage.
    """
    current = [t10y3m_s, t10y2y_s, hy_s, ig_s, stlfsi_s, rec_s, ur_s, icsa_s, dg_s, tdsp_s]
    best_period = "2018 Q4"
    best_sim = 0.0

    for period, ref in _HISTORICAL_REFS.items():
        sq_diffs = [(c - r) ** 2 for c, r in zip(current, ref["scores"])]
        rms = math.sqrt(sum(sq_diffs) / len(sq_diffs))
        sim = max(0.0, 1.0 - rms / 100.0)
        if sim > best_sim:
            best_sim = sim
            best_period = period

    ref = _HISTORICAL_REFS[best_period]
    return {
        "period":         best_period,
        "period_zh":      ref["label_zh"],
        "similarity_pct": round(best_sim * 100),
        "desc":           ref["desc"],
    }


def compute_timeline_probs(
    composite: float,
    inversion_months: int,
    rec_prob_v: Optional[float],
    ampl_score: float,
) -> dict:
    """
    Compute probability estimates for crisis progression timing.
    Calibrated so:
      composite=30 → ~18/15/12/7
      composite=45 → ~35/28/20/13
      composite=60 → ~48/38/26/17
      composite=75 → ~60/49/35/21
    """
    scale       = max(0.0, min(1.0, (composite - 20.0) / 60.0))
    inv_bonus   = min(10.0, inversion_months * 0.8)
    ampl_bonus  = max(0.0, (ampl_score - 40.0) * 0.25) if ampl_score else 0.0
    rec_contrib = (rec_prob_v or 0.0) * 0.25

    p3_6m   = round(min(65, 10.0 + scale * 50.0 + inv_bonus + ampl_bonus))
    p6_12m  = round(min(55,  8.0 + scale * 42.0 + inv_bonus * 0.6))
    p12_18m = round(min(45,  5.0 + scale * 32.0 + rec_contrib))
    p18_30m = round(min(35,  3.0 + scale * 25.0))

    return {"p3_6m": p3_6m, "p6_12m": p6_12m, "p12_18m": p12_18m, "p18_30m": p18_30m}


def _score_label(s: float) -> str:
    if s < 25:  return "✓ 系統健康"
    if s < 45:  return "◐ 輕度壓力"
    if s < 60:  return "▲ 中度警戒"
    if s < 75:  return "⚠ 高度警戒"
    return "✖ 危機狀態"
