import json, os, sqlite3, statistics, time, urllib.parse
from datetime import date, timedelta
from pathlib import Path
import requests

WATCHLIST = [
    {"symbol": "GGG", "name": "Graco Inc.", "market": "US"},
    {"symbol": "WDFC", "name": "WD-40 Company", "market": "US"},
    {"symbol": "KNSL", "name": "Kinsale Capital", "market": "US"},
    {"symbol": "688188.SH", "name": "柏楚电子", "market": "CN"},
    {"symbol": "002595.SZ", "name": "豪迈科技", "market": "CN"},
    {"symbol": "002003.SZ", "name": "伟星股份", "market": "CN"},
]

MOCK_DATA = {
    "GGG": {"price": 82.5, "mcap": 13.8e9, "cur": "USD", "gm": 0.531, "roe": 0.228, "roic": 0.215, "ocf_ni": 1.12, "da": 0.18, "nd_ebitda": -0.8, "pe": 26.4, "pe_pct": 0.31},
    "688188.SH": {"price": 186.0, "mcap": 38.2e9, "cur": "CNY", "gm": 0.801, "roe": 0.182, "roic": 0.176, "ocf_ni": 0.96, "da": 0.09, "nd_ebitda": -2.1, "pe": 36.5, "pe_pct": 0.24},
    "002003.SZ": {"price": 12.4, "mcap": 14.5e9, "cur": "CNY", "gm": 0.412, "roe": 0.168, "roic": 0.155, "ocf_ni": 1.08, "da": 0.33, "nd_ebitda": -0.4, "pe": 19.8, "pe_pct": 0.28},
}

def pct_rank(series, cur):
    v = sorted(x for x in series if x and x > 0)
    return (sum(1 for x in v if x <= cur) / len(v)) if (len(v) >= 3 and cur and cur > 0) else None

def fetch_fmp(sym, market, key):
    def get(ep, params=None):
        q = {**(params or {}), "symbol": sym, "apikey": key}
        time.sleep(0.35)
        r = requests.get(f"https://financialmodelingprep.com/stable/{ep}", params=q, timeout=20)
        r.raise_for_status()
        d = r.json()
        return d if isinstance(d, list) else []
    prof = (get("profile") or [None])[0]
    if not prof:
        return None
    inc = get("income-statement", {"limit": 3})
    bs = get("balance-sheet-statement", {"limit": 1})
    cf = get("cash-flow-statement", {"limit": 1})
    km = get("key-metrics", {"limit": 5})
    rt = get("ratios-ttm")
    gms = [x["grossProfit"] / x["revenue"] for x in inc if x.get("revenue") and x.get("grossProfit") is not None]
    l_km, l_bs, l_cf, l_inc, l_rt = (km or [{}])[0], (bs or [{}])[0], (cf or [{}])[0], (inc or [{}])[0], (rt or [{}])[0]
    ni, ocf = l_inc.get("netIncome"), l_cf.get("operatingCashFlow")
    ta, tl = l_bs.get("totalAssets"), l_bs.get("totalLiabilities")
    pe = l_rt.get("priceToEarningsRatioTTM") or l_rt.get("peRatioTTM") or l_km.get("peRatio") or (1.0 / l_km["earningsYield"] if l_km.get("earningsYield") and l_km["earningsYield"] > 0 else None)
    hist_pes = [x.get("peRatio") or (1.0 / x["earningsYield"] if x.get("earningsYield") and x["earningsYield"] > 0 else None) for x in km]
    return {
        "price": float(prof.get("price") or 0),
        "mcap": float(prof.get("marketCap") or prof.get("mktCap") or 0),
        "cur": prof.get("currency", "USD" if market == "US" else "HKD"),
        "gm": statistics.mean(gms) if gms else None,
        "roe": l_rt.get("returnOnEquityTTM") or l_km.get("returnOnEquity") or l_km.get("roe"),
        "roic": l_km.get("returnOnInvestedCapital") or l_km.get("roic"),
        "ocf_ni": (ocf / ni) if (ni and ni > 0 and ocf is not None) else None,
        "da": (tl / ta) if (ta and tl is not None) else None,
        "nd_ebitda": l_km.get("netDebtToEBITDA"),
        "pe": pe,
        "pe_pct": pct_rank(hist_pes, pe),
    }

def fetch_tushare(sym, token):
    if not token:
        return None
    def q(api, params, fields):
        time.sleep(0.35)
        r = requests.post("https://api.tushare.pro", json={"api_name": api, "token": token, "params": params, "fields": fields}, timeout=20)
        r.raise_for_status()
        d = r.json().get("data") or {}
        return [dict(zip(d.get("fields", []), row)) for row in d.get("items", [])]
    end_dt, start_dt = date.today().strftime("%Y%m%d"), (date.today() - timedelta(days=2555)).strftime("%Y%m%d")
    daily = q("daily_basic", {"ts_code": sym, "start_date": start_dt, "end_date": end_dt}, "trade_date,close,pe_ttm,total_mv")
    if not daily:
        return None
    fina = q("fina_indicator", {"ts_code": sym, "limit": 12}, "end_date,grossprofit_margin,roe,roic,debt_to_assets,ocfps,eps")
    ann = [x for x in fina if str(x.get("end_date", "")).endswith("1231")][:3] or fina[:3]
    lf, pe = (ann or [{}])[0], daily[0].get("pe_ttm")
    gms = [x["grossprofit_margin"] / 100 for x in ann if x.get("grossprofit_margin") is not None]
    return {
        "price": float(daily[0].get("close") or 0), "mcap": float(daily[0].get("total_mv") or 0) * 1e4, "cur": "CNY",
        "gm": statistics.mean(gms) if gms else None,
        "roe": lf["roe"] / 100 if lf.get("roe") is not None else None,
        "roic": lf["roic"] / 100 if lf.get("roic") is not None else None,
        "ocf_ni": (lf["ocfps"] / lf["eps"]) if (lf.get("eps") and lf["eps"] > 0 and lf.get("ocfps") is not None) else None,
        "da": lf["debt_to_assets"] / 100 if lf.get("debt_to_assets") is not None else None,
        "nd_ebitda": None, "pe": pe, "pe_pct": pct_rank([x.get("pe_ttm") for x in daily[::15]], pe),
    }

def screen(item, d):
    mcap_ok = (2e9 <= d["mcap"] <= 15e9) if item["market"] == "US" else (1e10 <= d["mcap"] <= 6e10)
    gm_ok = d["gm"] is not None and d["gm"] >= 0.35
    ret_ok = (d["roe"] is not None and d["roe"] >= 0.15) or (d["roic"] is not None and d["roic"] >= 0.15)
    ocf_ok = d["ocf_ni"] is not None and d["ocf_ni"] >= 0.85
    lev_ok = (d["da"] is not None and d["da"] <= 0.45) or (d["nd_ebitda"] is not None and d["nd_ebitda"] <= 1.5)
    pe_ok = d["pe"] is not None and d["pe"] > 0 and d["pe_pct"] is not None and d["pe_pct"] <= 0.40
    return all([mcap_ok, gm_ok, ret_ok, ocf_ok, lev_ok, pe_ok])

def llm_audit(item, d, key):
    if not key:
        return f"待接大模型Key（当前毛利{d['gm']*100:.1f}% / PE {d['pe']:.1f}x）"
    base = os.getenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai").rstrip("/")
    model = os.getenv("LLM_MODEL", "gemini-2.5-pro")
    r = requests.post(
        f"{base}/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={"model": model, "temperature": 0.2, "messages": [
            {"role": "system", "content": "你是电子巴菲特投研助手。请用不超过60字中文给出该标的的护城河评估、最大排雷点与击球区结论。"},
            {"role": "user", "content": json.dumps({**item, **d}, ensure_ascii=False)}
        ]}, timeout=45
    )
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()

def send_whatsapp(msg):
    phone = os.getenv("WHATSAPP_PHONE", "").strip()
    apikey = os.getenv("WHATSAPP_API_KEY", "").strip()
    if not (phone and apikey):
        raise RuntimeError("Missing WHATSAPP_PHONE or WHATSAPP_API_KEY")
    url = f"https://api.callmebot.com/whatsapp.php?phone={urllib.parse.quote(phone)}&text={urllib.parse.quote(msg)}&apikey={urllib.parse.quote(apikey)}"
    r = requests.get(url, timeout=20)
    r.raise_for_status()

def main():
    fmp_key, ts_tok, llm_key = os.getenv("FMP_API_KEY", ""), os.getenv("TUSHARE_TOKEN", ""), os.getenv("LLM_API_KEY", "")
    demo_mode = not (fmp_key or ts_tok)
    today = date.today().isoformat()
    passed_msgs, rows = [], []
    for item in WATCHLIST:
        try:
            d = MOCK_DATA.get(item["symbol"]) if demo_mode else (fetch_tushare(item["symbol"], ts_tok) if item["market"] == "CN" else fetch_fmp(item["symbol"], item["market"], fmp_key))
        except Exception as e:
            print(f"[WARN] {item['symbol']}: {e}")
            continue
        if not d:
            continue
        ok = screen(item, d)
        rows.append((today, item["symbol"], item["name"], d["price"], d["pe"], 1 if ok else 0))
        if ok:
            note = llm_audit(item, d, llm_key)
            mcap_s = f"US${d['mcap']/1e9:.1f}B" if item["market"] == "US" else f"{d['mcap']/1e8:.0f}亿{d['cur']}"
            passed_msgs.append(f"• {item['name']}({item['symbol']}) {mcap_s}\n  毛利{d['gm']*100:.1f}% | PE {d['pe']:.1f}x({d['pe_pct']*100:.0f}%分位)\n  {note}")

    Path("data").mkdir(exist_ok=True)
    conn = sqlite3.connect("data/buffett_screener.db")
    conn.execute("CREATE TABLE IF NOT EXISTS scans (run_date TEXT, symbol TEXT, name TEXT, price REAL, pe REAL, passed INT)")
    conn.executemany("INSERT INTO scans VALUES (?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()

    mode_tag = "【演示模式】" if demo_mode else "【实盘扫描】"
    header = f"📊 电子巴菲特每日初筛 {mode_tag} ({today})\n通过小而美通道: {len(passed_msgs)}/{len(rows)} 只\n"
    body = "\n\n".join(passed_msgs) if passed_msgs else "今日无标的满足全部6项指标，继续等待。"
    send_whatsapp((header + "\n" + body)[:1400])
    print("DONE:", len(rows), "scanned,", len(passed_msgs), "passed")

if __name__ == "__main__":
    main()
    
