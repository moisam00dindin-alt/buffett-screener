import json, math, os, sqlite3, statistics, time, urllib.parse
from datetime import date, timedelta
from pathlib import Path
import requests
import yfinance as yf

WATCHLIST = [
    {"symbol": "GGG", "name": "Graco Inc.", "market": "US"},
    {"symbol": "WDFC", "name": "WD-40 Company", "market": "US"},
    {"symbol": "KNSL", "name": "Kinsale Capital", "market": "US"},
    {"symbol": "688188.SH", "name": "柏楚电子", "market": "CN"},
    {"symbol": "002595.SZ", "name": "豪迈科技", "market": "CN"},
    {"symbol": "002003.SZ", "name": "伟星股份", "market": "CN"},
]

def to_yf_symbol(sym, market):
    if market == "CN" and sym.endswith(".SH"):
        return sym[:-3] + ".SS"
    if market == "HK" and sym.endswith(".HK"):
        code = sym[:-3]
        return f"{int(code):04d}.HK"
    return sym

def safe_num(v):
    if v is None:
        return None
    try:
        f = float(v)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except Exception:
        return None

def pick_row(df, keys):
    if df is None or df.empty:
        return []
    for k in keys:
        if k in df.index:
            return [safe_num(x) for x in df.loc[k].tolist()]
    return []

def pct_rank(series, cur):
    v = sorted(x for x in series if x and x > 0)
    return (sum(1 for x in v if x <= cur) / len(v)) if (len(v) >= 5 and cur and cur > 0) else None

def fetch_yf(sym, market):
    yf_sym = to_yf_symbol(sym, market)
    t = yf.Ticker(yf_sym)
    info = t.info or {}
    price = safe_num(info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose"))
    mcap = safe_num(info.get("marketCap"))
    if not (price and mcap):
        return None

    fin, bs, cf = t.financials, t.balance_sheet, t.cashflow
    gps = pick_row(fin, ["Gross Profit"])
    revs = pick_row(fin, ["Total Revenue", "Operating Revenue"])
    gms = [gp / rv for gp, rv in zip(gps[:3], revs[:3]) if gp is not None and rv and rv > 0]
    gm_3y = statistics.mean(gms) if gms else safe_num(info.get("grossMargins"))

    nis = pick_row(fin, ["Net Income", "Net Income Common Stockholders"])
    ocfs = pick_row(cf, ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"])
    ocf_ni = (ocfs[0] / nis[0]) if (nis and ocfs and nis[0] and nis[0] > 0 and ocfs[0] is not None) else None

    tas = pick_row(bs, ["Total Assets"])
    tls = pick_row(bs, ["Total Liabilities Net Minority Interest", "Total Liab"])
    da = (tls[0] / tas[0]) if (tas and tls and tas[0] and tls[0] is not None) else None

    ebitdas = pick_row(fin, ["EBITDA", "Normalized EBITDA"])
    net_debts = pick_row(bs, ["Net Debt"])
    nd_ebitda = (net_debts[0] / ebitdas[0]) if (net_debts and ebitdas and ebitdas[0] and ebitdas[0] > 0 and net_debts[0] is not None) else None

    roe = safe_num(info.get("returnOnEquity"))
    roic = None
    pe = safe_num(info.get("trailingPE"))
    eps = safe_num(info.get("trailingEps"))
    pe_pct = None
    if pe and eps and eps > 0:
        hist = t.history(period="5y", interval="1mo")
        if hist is not None and not hist.empty and "Close" in hist:
            hist_pes = [safe_num(c) / eps for c in hist["Close"].tolist() if safe_num(c)]
            pe_pct = pct_rank(hist_pes, pe)

    return {
        "price": price, "mcap": mcap, "cur": info.get("currency", "USD"),
        "gm": gm_3y, "roe": roe, "roic": roic, "ocf_ni": ocf_ni,
        "da": da, "nd_ebitda": nd_ebitda, "pe": pe, "pe_pct": pe_pct,
    }

def screen(item, d):
    mcap_ok = (2e9 <= d["mcap"] <= 15e9) if item["market"] == "US" else (1e10 <= d["mcap"] <= 6e10)
    gm_ok = d["gm"] is not None and d["gm"] >= 0.35
    ret_ok = (d["roe"] is not None and d["roe"] >= 0.15) or (d["roic"] is not None and d["roic"] >= 0.15)
    ocf_ok = d["ocf_ni"] is not None and d["ocf_ni"] >= 0.85
    lev_ok = (d["da"] is not None and d["da"] <= 0.45) or (d["nd_ebitda"] is not None and d["nd_ebitda"] <= 1.5)
    pe_ok = d["pe"] is not None and d["pe"] > 0 and d["pe_pct"] is not None and d["pe_pct"] <= 0.40
    fails = []
    if not mcap_ok: fails.append("市值")
    if not gm_ok: fails.append("毛利")
    if not ret_ok: fails.append("ROE")
    if not ocf_ok: fails.append("现金流")
    if not lev_ok: fails.append("负债")
    if not pe_ok: fails.append(f"PE分位({int((d['pe_pct'] or 0)*100)}%)" if d["pe_pct"] is not None else "PE")
    return len(fails) == 0, fails

def llm_audit(item, d, key):
    if not key:
        return f"待接大模型Key（毛利{(d['gm'] or 0)*100:.1f}% / PE {(d['pe'] or 0):.1f}x）"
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
    llm_key = os.getenv("LLM_API_KEY", "")
    today = date.today().isoformat()
    passed_msgs, miss_msgs, rows = [], [], []
    for item in WATCHLIST:
        try:
            d = fetch_yf(item["symbol"], item["market"])
        except Exception as e:
            print(f"[WARN] {item['symbol']}: {e}")
            continue
        if not d:
            continue
        ok, fails = screen(item, d)
        rows.append((today, item["symbol"], item["name"], d["price"], d["pe"], 1 if ok else 0))
        mcap_s = f"US${d['mcap']/1e9:.1f}B" if item["market"] == "US" else f"{d['mcap']/1e8:.0f}亿{d['cur']}"
        if ok:
            note = llm_audit(item, d, llm_key)
            passed_msgs.append(f"✅ {item['name']}({item['symbol']}) {mcap_s}\n  毛利{(d['gm'] or 0)*100:.1f}% | ROE {(d['roe'] or 0)*100:.1f}% | PE {(d['pe'] or 0):.1f}x({int((d['pe_pct'] or 0)*100)}%分位)\n  {note}")
        else:
            miss_msgs.append(f"• {item['name']}({item['symbol']}) {mcap_s} 缺:{','.join(fails)}")

    Path("data").mkdir(exist_ok=True)
    conn = sqlite3.connect("data/buffett_screener.db")
    conn.execute("CREATE TABLE IF NOT EXISTS scans (run_date TEXT, symbol TEXT, name TEXT, price REAL, pe REAL, passed INT)")
    conn.executemany("INSERT INTO scans VALUES (?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()

    header = f"📊 电子巴菲特每日初筛 【Yahoo实盘】 ({today})\n通过小而美通道: {len(passed_msgs)}/{len(rows)} 只\n"
    body = "\n\n".join(passed_msgs) if passed_msgs else "今日无标的满足全部6项指标。"
    if miss_msgs:
        body += "\n\n未通过明细：\n" + "\n".join(miss_msgs[:6])
    send_whatsapp((header + "\n" + body)[:1400])
    print("DONE:", len(rows), "scanned,", len(passed_msgs), "passed")

if __name__ == "__main__":
    main()
