"""
Dalio Macro System — LLM Explanation Generator
Uses Groq (llama-3.3-70b) via the existing ask_ai helper.
Generates two types of output:
  1. allocation_summary  — why these allocations, in plain investor language
  2. feedback_forward    — forward-looking implications of the feedback loops
"""
from utils.ai_helpers import ask_ai

SYSTEM = (
    "你是橋水基金（Bridgewater）的宏觀分析師，精通 Ray Dalio 的債務週期理論與全天候框架。"
    "請用繁體中文，以投資人能理解的語言回答，避免學術術語。"
    "回答要具體、有洞察力，不要流於表面。"
)


def generate_allocation_summary(regime_data: dict) -> str:
    """
    Explain why the current asset allocation makes sense,
    and highlight the key risk to watch.
    """
    l1 = regime_data.get("layer1_state", "Transition")
    l2 = regime_data.get("layer2_state", "Bubble")
    l3 = regime_data.get("layer3_state", "Stagflation")
    regime = regime_data.get("regime", "高壓滯脹")
    alloc = regime_data.get("allocation", {})

    alloc_str = "\n".join([
        f"  股票 {alloc.get('equity_pct', 25)}%（中性 50%）",
        f"  債券 {alloc.get('bond_pct', 15)}%（中性 35%）",
        f"  大宗商品 {alloc.get('commodity_pct', 70)}%（中性 25%）",
        f"  現金 {alloc.get('cash_pct', 45)}%（中性 10%）",
        f"  黃金 {alloc.get('gold_pct', 80)}%（中性 15%）",
    ])

    l2_raw = regime_data.get("layer2_raw", {})
    indicator_str = (
        f"Debt/GDP={l2_raw.get('debt_gdp_fmt','?')}, "
        f"實質利率={l2_raw.get('real_rate_fmt','?')}, "
        f"HY Spread={l2_raw.get('hy_spread_fmt','?')}, "
        f"殖利率曲線={l2_raw.get('yield_curve_fmt','?')}"
    )

    prompt = f"""
當前宏觀環境：
  世界秩序 L1：{l1}
  債務週期 L2：{l2}（關鍵指標：{indicator_str}）
  宏觀引擎 L3：{l3}
  Regime 判斷：{regime}

建議資產配置（相對全天候中性基準）：
{alloc_str}

請用 3–4 句話，用一般投資人看得懂的語言：
1. 解釋為什麼在這個環境下要這樣配置（重點說明實物資產、黃金為何高配，股債為何低配）
2. 指出目前最需要警惕的一個尾部風險
不要使用 Overweight/Underweight 這類英文術語。
"""
    return ask_ai(prompt, system_msg=SYSTEM)


def generate_feedback_forward(regime_data: dict) -> dict:
    """
    Generate forward-looking text for each feedback loop.
    Returns dict with keys: l3_to_l2, l2_to_l1, l3_to_l1_trigger
    """
    l2 = regime_data.get("layer2_state", "Bubble")
    l3 = regime_data.get("layer3_state", "Stagflation")
    l2_raw = regime_data.get("layer2_raw", {})
    indicator_str = (
        f"Debt/GDP={l2_raw.get('debt_gdp_fmt','?')}, "
        f"HY Spread={l2_raw.get('hy_spread_fmt','?')}"
    )

    l3_raw = regime_data.get("layer3_raw", {})
    l3_indicator_str = (
        f"ISM PMI={l3_raw.get('ism_pmi_fmt','?')}, "
        f"CPI={l3_raw.get('cpi_fmt','?')}, "
        f"Core PCE={l3_raw.get('core_pce_fmt','?')}, "
        f"AHE={l3_raw.get('ahe_fmt','?')}"
    )

    prompt_l3_l2 = f"""
當前 L3 宏觀狀態：{l3}（關鍵指標：{l3_indicator_str}）
當前 L2 債務狀態：{l2}（{indicator_str}）
根據達利延遲回饋機制，L3 的惡化約 2 季（6個月）後會傳導至 L2。

請用 2 句話說明：
1. 未來 6 個月，L2 債務環境可能出現什麼具體變化（請引用當前指標數字）
2. 投資人應該盯緊哪一個指標作為預警訊號
語氣要像在提醒朋友，具體可操作。
"""

    prompt_l3_l1 = f"""
當前 L3 宏觀狀態：{l3}（{l3_indicator_str}）已連續惡化 2 季，再惡化 2 季將觸發 L1（世界秩序）覆蓋機制。
L1 目前為 Transition 狀態，已在過渡期。

請用 2 句話說明：
1. 若 L3 再惡化 2 季，對地緣政治格局與資產配置的具體含義是什麼
2. 投資人現在應提前做什麼準備（給出具體資產或操作）
要具體，不要說「需要關注」這種空話。
"""

    return {
        "l3_to_l2": ask_ai(prompt_l3_l2, system_msg=SYSTEM),
        "l3_to_l1_trigger": ask_ai(prompt_l3_l1, system_msg=SYSTEM),
    }


def generate_crisis_assessment(scores: dict) -> str:
    """
    Generate a plain-language crisis assessment based on real indicator values.
    Uses the indicator_summary and composite score from compute_scores() output.
    """
    c = scores.get("composite", {})
    ind = scores.get("indicator_summary", {})
    layers = scores.get("layers", {})

    layer_str = "\n".join([
        f"  脆弱性層：{layers.get('vulnerability', {}).get('score', '?')} / 100",
        f"  觸發層：  {layers.get('trigger', {}).get('score', '?')} / 100",
        f"  擴散層：  {layers.get('amplification', {}).get('score', '?')} / 100",
        f"  確認層：  {layers.get('confirmation', {}).get('score', '?')} / 100",
    ])

    ind_str = (
        f"殖利率曲線 10Y–3M={ind.get('t10y3m','?')}, "
        f"10Y–2Y={ind.get('t10y2y','?')}, "
        f"金融壓力指數={ind.get('stlfsi','?')}, "
        f"HY利差={ind.get('hy_spread','?')}, "
        f"IG利差={ind.get('ig_spread','?')}, "
        f"衰退機率={ind.get('rec_prob','?')}, "
        f"政府債務/GDP={ind.get('debt_gdp','?')}, "
        f"家庭債務還款佔比={ind.get('tdsp','?')}"
    )

    prompt = f"""
當前危機雷達偵測結果（數據來自 FRED 即時數據）：

綜合危機評分：{c.get('score','?')} / 100（30天前：{c.get('prev','?')}，變化：{c.get('delta',0):+d}）
判斷：{c.get('label','?')}

四層壓力評分：
{layer_str}

關鍵指標當前數值：
{ind_str}

請用 4–6 句繁體中文，針對這份即時數據，提供具體的危機評估：
1. 目前系統處於哪個風險階段，最主要的壓力來源是什麼（引用具體數字）
2. 哪個層面的指標正在快速惡化，需要特別注意
3. 未來 3–6 個月，如果壓力持續累積，最可能發生的傳遞路徑是什麼
4. 給投資人一個具體可操作的應對建議

語氣：像橋水分析師在向投資委員會彙報，直接、具體、不廢話。
"""
    return ask_ai(prompt, system_msg=SYSTEM)
