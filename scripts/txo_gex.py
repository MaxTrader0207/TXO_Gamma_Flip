"""
TXO Gamma Flip 每日資料管線
- 從期交所下載 TXO 選擇權每日行情與 TX 期貨行情（Big5 CSV）
- 以 Black-76 反推 IV、計算各到期與合併的 GEX 曲線與 Gamma Flip
- 輸出 data/latest.json（儀表板原始資料）、data/history.json（每日摘要）、data/daily/YYYYMMDD.json

用法：python scripts/txo_gex.py [--days 30]
"""
import argparse
import csv
import io
import json
import math
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone

import requests

TPE = timezone(timedelta(hours=8))
OPT_URL = "https://www.taifex.com.tw/cht/3/optDataDown"
FUT_URL = "https://www.taifex.com.tw/cht/3/futDataDown"
INST_URL = "https://www.taifex.com.tw/cht/3/callsAndPutsDateDown"
MULT, TX_MULT, RATE = 50, 200, 0.015
DATA = os.path.join(os.path.dirname(__file__), "..", "data")
DEBUG = []
UA = {"User-Agent": "Mozilla/5.0 (txo-gamma-flip data job)"}


# ---------------- download ----------------
def download(url, commodity, start, end):
    form = {
        "down_type": "1",
        "commodity_id": commodity,
        "commodityId": commodity,
        "commodity_id2": "",
        "queryStartDate": start.strftime("%Y/%m/%d"),
        "queryEndDate": end.strftime("%Y/%m/%d"),
    }
    for attempt in range(4):
        try:
            r = requests.post(url, data=form, headers=UA, timeout=60)
            DEBUG.append(f"{commodity} {url} status={r.status_code} len={len(r.content)} ctype={r.headers.get('content-type')}")
            r.raise_for_status()
            raw = r.content
            for enc in ("big5", "cp950", "utf-8-sig"):
                try:
                    txt = raw.decode(enc)
                    if "履約價" in txt or "到期月份" in txt or "身份別" in txt:
                        return txt
                except UnicodeDecodeError:
                    continue
            DEBUG.append(raw[:600].decode("utf-8", "replace"))
            return ""  # 無資料（假日）時期交所回傳 HTML 提示
        except Exception as e:  # noqa: BLE001
            print(f"download retry {attempt+1}: {e}", file=sys.stderr)
            time.sleep(5 * (attempt + 1))
    return ""


def download_range(url, commodity, start, end):
    """期交所單次查詢上限約一個月，且當日資料公布前查詢會被拒，分段並自動退回前一日"""
    parts, cur = [], start
    while cur <= end:
        stop = min(cur + timedelta(days=27), end)
        txt = download(url, commodity, cur, stop)
        while not txt and stop > cur:
            stop -= timedelta(days=1)
            txt = download(url, commodity, cur, stop)
        if txt:
            parts.append(txt)
        cur = cur + timedelta(days=28)
    return parts


def read_csv(txt):
    rows = list(csv.reader(io.StringIO(txt)))
    hi = next((i for i, r in enumerate(rows) if any("到期月份" in c for c in r)), None)
    if hi is None:
        return [], []
    head = [c.strip() for c in rows[hi]]
    return head, [[c.strip() for c in r] for r in rows[hi + 1:] if len(r) >= len(head) - 3]


def col(head, *keys, exact=False):
    for i, h in enumerate(head):
        for k in keys:
            if (h == k) if exact else (k in h):
                return i
    return -1


def num(s):
    try:
        return float(str(s).replace(",", ""))
    except ValueError:
        return float("nan")


def ymd(s):
    d = re.sub(r"\D", "", s or "")
    return date(int(d[:4]), int(d[4:6]), int(d[6:8])) if len(d) == 8 else None


def parse_institutional(txt):
    """三大法人選擇權買賣權分計（TXO）：回傳 {date: {"自營商": {"C": {...}, "P": {...}}, "外資": ..., "投信": ...}}"""
    rows = list(csv.reader(io.StringIO(txt)))
    hi = next((i for i, r in enumerate(rows) if any("身份別" in c for c in r)), None)
    if hi is None:
        return {}
    head = [c.strip() for c in rows[hi]]
    c = dict(d=col(head, "日期"), prod=col(head, "商品"), cp=col(head, "買賣權"), who=col(head, "身份別"),
             lo=col(head, "買方未平倉口數"), so=col(head, "賣方未平倉口數"), no=col(head, "未平倉口數買賣淨額"))
    if min(c["d"], c["cp"], c["who"], c["lo"], c["so"]) < 0:
        DEBUG.append("三大法人欄位無法辨識：" + "|".join(head))
        return {}
    out = {}
    for r in rows[hi + 1:]:
        if len(r) < len(head) - 2:
            continue
        r = [x.strip() for x in r]
        if c["prod"] >= 0 and r[c["prod"]] and not re.search(r"臺指|台指|TXO", r[c["prod"]]):
            continue
        d = ymd(r[c["d"]])
        if not d:
            continue
        v = r[c["cp"]].upper()
        if "賣" in v or "PUT" in v:
            side = "P"
        elif "買" in v or "CALL" in v:
            side = "C"
        else:
            DEBUG.append("三大法人買賣權別無法辨識：" + r[c["cp"]])
            continue
        who = r[c["who"]]
        lo, so = num(r[c["lo"]]), num(r[c["so"]])
        out.setdefault(d, {}).setdefault(who, {})[side] = {"long": lo, "short": so, "net": lo - so}
    if out:
        print("三大法人買賣權別樣本：", sorted({r[c["cp"]].strip() for r in rows[hi + 1:] if len(r) > c["cp"]})[:6])
    return out


# ---------------- dates ----------------
def nth_weekday(y, m, wd, n):  # wd: Mon=0
    d = date(y, m, 1)
    return d + timedelta(days=(wd - d.weekday()) % 7 + 7 * (n - 1))


def expiry_from_code(code):
    m = re.match(r"^(\d{4})(\d{2})(?:([WF])(\d))?$", code)
    if not m:
        return None
    y, mo = int(m[1]), int(m[2])
    if not m[3]:
        return nth_weekday(y, mo, 2, 3)
    return nth_weekday(y, mo, 2 if m[3] == "W" else 4, int(m[4]))


def group_of(code):
    return "F" if re.search(r"F\d$", code) else "W" if re.search(r"W\d$", code) else "M"


# ---------------- parse ----------------
def q(r, i):
    """最後最佳買／賣價；沒有掛單時為 None"""
    if i < 0 or i >= len(r):
        return None
    v = num(r[i])
    return round(v, 2) if v and v > 0 else None


def parse_options(txt, keep_zero_oi=False):
    head, rows = read_csv(txt)
    if not head:
        return {}
    c = dict(
        d=col(head, "交易日期"), prod=col(head, "契約", "商品代號", exact=True), mon=col(head, "到期月份"),
        exp=col(head, "契約到期日"), k=col(head, "履約價"), cp=col(head, "買賣權"),
        settle=col(head, "結算價"), close=col(head, "收盤價"), oi=col(head, "未沖銷"), sess=col(head, "交易時段"),
        bid=col(head, "最後最佳買價"), ask=col(head, "最後最佳賣價"), opn=col(head, "開盤價"),
    )
    out = {}
    for r in rows:
        if c["prod"] >= 0 and "TXO" not in r[c["prod"]].upper():
            continue
        if c["sess"] >= 0 and r[c["sess"]] and "一般" not in r[c["sess"]]:
            continue
        code = re.sub(r"\s", "", r[c["mon"]])
        if not re.match(r"^\d{6}([WF]\d)?$", code):
            continue
        k, oi = num(r[c["k"]]), num(r[c["oi"]])
        if not (k > 0) or (not (oi > 0) and not keep_zero_oi):
            continue
        oi = oi if oi > 0 else 0
        px = num(r[c["settle"]])
        if not (px > 0) and c["close"] >= 0:
            px = num(r[c["close"]])
        exp = ymd(r[c["exp"]]) if c["exp"] >= 0 else None
        exp = exp or expiry_from_code(code)
        td = ymd(r[c["d"]])
        if not exp or not td:
            continue
        out.setdefault(td, []).append(
            [code, exp.isoformat(), k, "C" if ("買" in r[c["cp"]] or "call" in r[c["cp"]].lower()) else "P",
             round(px, 2) if px > 0 else None, int(oi),
             q(r, c["bid"]), q(r, c["ask"]), q(r, c["opn"])]
        )
    return out


def parse_futures(txt, session="一般"):
    """session：一般（日盤）或 盤後（夜盤）"""
    head, rows = read_csv(txt)
    if not head:
        return {}
    c = dict(d=col(head, "交易日期"), prod=col(head, "契約", "商品代號", exact=True), mon=col(head, "到期月份"),
             settle=col(head, "結算價"), close=col(head, "收盤價"), sess=col(head, "交易時段"),
             o=col(head, "開盤價"), h=col(head, "最高價"), l=col(head, "最低價"))
    best = {}
    for r in rows:
        if c["prod"] >= 0 and r[c["prod"]].upper() != "TX":
            continue
        if c["sess"] >= 0 and r[c["sess"]] and session not in r[c["sess"]]:
            continue
        if c["sess"] < 0 and session != "一般":
            continue
        code = re.sub(r"\s", "", r[c["mon"]])
        if not re.match(r"^\d{6}$", code):  # 只取月契約，排除價差
            continue
        px = num(r[c["settle"]])
        if not (px > 0):
            px = num(r[c["close"]])
        td = ymd(r[c["d"]])
        if td and px > 0 and (td not in best or code < best[td][0]):
            ohlc = [num(r[c[k]]) if c[k] >= 0 else float("nan") for k in ("o", "h", "l", "close")]
            best[td] = (code, px, *ohlc)
    return best


# ---------------- math ----------------
def ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def b76(F, K, T, s, call):
    sq = s * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * s * s * T) / sq
    d2 = d1 - sq
    df = math.exp(-RATE * T)
    return df * (F * ncdf(d1) - K * ncdf(d2)) if call else df * (K * ncdf(-d2) - F * ncdf(-d1))


def gamma(F, K, T, s):
    sq = s * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * s * s * T) / sq
    return math.exp(-RATE * T) * math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi) / (F * sq)


def implied_vol(px, F, K, T, call):
    if px is None or px <= 0:
        return None
    intr = math.exp(-RATE * T) * max(F - K if call else K - F, 0)
    if px <= intr + 0.05 or b76(F, K, T, 3.0, call) < px:
        return None
    lo, hi = 0.01, 3.0
    for _ in range(70):
        m = (lo + hi) / 2
        lo, hi = (lo, m) if b76(F, K, T, m, call) > px else (m, hi)
    return (lo + hi) / 2


def year_frac(exp_iso, val):
    e = datetime.fromisoformat(exp_iso).replace(hour=13, minute=30, tzinfo=TPE)
    return max((e - val).total_seconds() / 86400, 0.15) / 365


def enrich(rows, F, val, fallback=0.18):
    """回傳 [(code, grp, K, call, T, iv, oi)]，與儀表板相同的 IV 補值規則"""
    by = {}
    for code, exp, k, cp, px, oi, *_ in rows:
        T = year_frac(exp, val)
        call = cp == "C"
        by.setdefault(code, []).append(dict(code=code, K=k, call=call, T=T, oi=oi, iv=implied_vol(px, F, k, T, call)))
    out = []
    for code, lst in by.items():
        otm = lambda x: (x["call"] and x["K"] >= F) or (not x["call"] and x["K"] <= F)  # noqa: E731
        pool = [x for x in lst if x["iv"] and otm(x)] or [x for x in lst if x["iv"]]
        for x in lst:
            iv = x["iv"] if (x["iv"] and otm(x)) else None
            if iv is None:
                iv = min(pool, key=lambda p: abs(p["K"] - x["K"]))["iv"] if pool else fallback
            out.append((code, group_of(code), x["K"], x["call"], x["T"], iv, x["oi"]))
    return out


def gex(contracts, S, mode, w=None):
    """mode: naive（Call 多 Put 空）、short（全部空方）、dealer（自營商實際淨部位比例，w=(wc, wp)）"""
    g = 0.0
    for _, _, K, call, T, iv, oi in contracts:
        if mode == "dealer":
            sign = w[0] if call else w[1]
        else:
            sign = -1 if mode == "short" else (1 if call else -1)
        g += sign * gamma(S, K, T, iv) * oi * MULT * S * S * 0.01
    return g / 1e8


def flip(contracts, F, mode, pct=0.08, n=400, w=None):
    if not contracts:
        return None
    grid = [F * (1 - pct + 2 * pct * i / n) for i in range(n + 1)]
    vals = [gex(contracts, s, mode, w) for s in grid]
    best = None
    for i in range(1, len(grid)):
        a, b = vals[i - 1], vals[i]
        if (a <= 0 < b) or (a >= 0 > b):
            x = grid[i - 1] + (grid[i] - grid[i - 1]) * (-a) / (b - a)
            if best is None or abs(x - F) < abs(best - F):
                best = x
    return round(best, 1) if best else None


def summarize(rows, F, val, w=None):
    cs = enrich(rows, F, val)
    out = {}
    for mode in ("naive", "short", "dealer"):
        if mode == "dealer" and not w:
            continue
        m = {"gex": round(gex(cs, F, mode, w), 3), "flip": flip(cs, F, mode, w=w)}
        for g in "WFM":
            sub = [c for c in cs if c[1] == g]
            m[f"flip{g}"] = flip(sub, F, mode, w=w)
            m[f"gex{g}"] = round(gex(sub, F, mode, w), 3) if sub else None
        out[mode] = m
    return out


def dealer_weights(inst_day, oi_tot):
    """自營商 Call／Put 淨未平倉 ÷ 全市場未平倉 → 每口的方向權重（-1～+1）"""
    dl = (inst_day or {}).get("自營商")
    if not dl or "C" not in dl or "P" not in dl:
        return None
    tc = sum(v[0] for v in oi_tot.values())
    tp = sum(v[1] for v in oi_tot.values())
    if tc <= 0 or tp <= 0:
        return None
    wc = max(-1.0, min(1.0, dl["C"]["net"] / tc))
    wp = max(-1.0, min(1.0, dl["P"]["net"] / tp))
    return round(wc, 4), round(wp, 4)


# ---------------- 回測燈號 ----------------
BT_WINDOW = 60
BT_LABELS = {"red": "紅燈｜Flip 之下（負 Gamma）", "green": "綠燈｜Flip 之上（正 Gamma）"}


def bt_bucket(F, flip, gex_v):
    """與 scripts/backtest.py 共用：以「Call 多、Put 空」的合併 Flip 判斷。
    483 日回測顯示 Flip 之上不論距離遠近、GEX 百分位高低，隔日波動都差不多，所以只分兩級。"""
    if flip:
        return "red" if F < flip else "green"
    return "red" if (gex_v is not None and gex_v < 0) else "green"


def gex_pct(values, v):
    win = [x for x in values[-BT_WINDOW:] if x is not None]
    if v is None or len(win) < 40:
        return None
    return sum(1 for x in win if x <= v) / len(win)


def vol_ind(rows, F, val):
    """30 天價平 IV（作 VRP 用）與最近到期偏斜（價外 3% Put IV − 價外 3% Call IV），與 scripts/backtest.py 相同定義"""
    cs = enrich(rows, F, val)
    by = {}
    for c in cs:
        by.setdefault(c[0], []).append(c)
    out = {"iv30": None, "skew": None}
    if not by:
        return out
    code = min(by, key=lambda k: abs(by[k][0][4] * 365 - 30))
    near = sorted(by[code], key=lambda c: abs(c[2] - F))[:4]
    v = [c[5] for c in near if c[5]]
    out["iv30"] = round(sum(v) / len(v), 4) if v else None
    nc = min(by, key=lambda k: by[k][0][4])
    def ivk(target, call):
        c = [x for x in by[nc] if x[3] == call and x[5]]
        return min(c, key=lambda x: abs(x[2] - target))[5] if c else None
    p_, c_ = ivk(F * 0.97, False), ivk(F * 1.03, True)
    out["skew"] = round(p_ - c_, 4) if p_ and c_ else None
    return out


MA_LIST = (30, 60, 100)


def inst_history(latest, n=6):
    """三大法人選擇權未平倉淨部位的近 n 個交易日紀錄（含當日），頁面用來列出每日變化。
    來源是每日快照 data/daily/*.json；當日以 latest 為準。"""
    days = {}
    dd = os.path.join(os.path.dirname(__file__), "..", "data", "daily")
    for f in sorted(os.listdir(dd))[-(n + 4):] if os.path.isdir(dd) else []:
        try:
            x = json.load(open(os.path.join(dd, f), encoding="utf-8"))
            if x.get("institutional"):
                days[x["tradeDate"]] = x["institutional"]
        except Exception:  # noqa: BLE001
            continue
    if latest.get("institutional"):
        days[latest["tradeDate"]] = latest["institutional"]
    out = []
    for d in sorted(k for k in days if k <= latest["tradeDate"])[-n:]:
        out.append({"date": d, "inst": {k: {"C": v["C"]["net"], "P": v["P"]["net"]} for k, v in days[d].items()}})
    return out


def close_series(items, upto, n=372):
    """台指期近月收盤價序列（到 upto 為止最多 n 筆）：頁面用來計算不同天數的實際波動。
    每日歷史只留 250 筆，更早的部分用回測的每日資料補上。"""
    cl = {}
    try:
        for it in json.load(open(os.path.join(os.path.dirname(__file__), "..", "backtest", "daily.json"), encoding="utf-8")):
            if it.get("close"):
                cl[it["date"]] = it["close"]
    except Exception:  # noqa: BLE001
        pass
    for d, it in items.items():
        if it.get("close"):
            cl[d] = it["close"]
    return [cl[d] for d in sorted(cl) if d <= upto][-n:]


def vol_status(past):
    """VRP＝30 天價平 IV − 近 20 日實現波動（年化）；偏斜的 60 日百分位"""
    cur = past[-1] if past else {}
    closes = [it.get("close") for it in past[-21:]]
    rets = [(closes[i] / closes[i - 1] - 1) for i in range(1, len(closes)) if closes[i] and closes[i - 1]]
    rv = math.sqrt(sum(x * x for x in rets) / len(rets)) * math.sqrt(252) if len(rets) >= 15 else None
    iv = cur.get("iv30")
    sk = [it.get("skew") for it in past[-60:] if it.get("skew") is not None]
    pct = (sum(1 for x in sk if x <= cur["skew"]) / len(sk)) if cur.get("skew") is not None and len(sk) >= 40 else None
    return {"iv30": iv, "rv20": round(rv, 4) if rv else None, "vrp": round(iv - rv, 4) if iv and rv else None,
            "skew": cur.get("skew"), "skewPct": round(pct, 3) if pct is not None else None}


def spot_ok(past):
    w = past[-112:]
    return len(w) >= 100 and all(it.get("spot") for it in w)


def ma_prices(past):
    """均線價格：最近 112 日都有加權指數時用現貨，否則用台指期收盤"""
    return [it.get("spot") for it in past] if spot_ok(past) else [it.get("close") for it in past]


def ma_status(closes, N=10, slope=1):
    """收盤相對 30／60／100 日均線的狀態；breaks＝今天「近期第一次跌破、且均線上揚」的均線（與 scripts/ma_bt.py 相同定義）"""
    C = [c for c in closes if c]
    if len(C) != len(closes) or len(C) < 2:
        C = [c for c in closes if c]
    out = {"vals": {}, "rising": {}, "above": {}, "breaks": []}

    def sma(n, i):
        return sum(C[i - n + 1:i + 1]) / n if i >= n - 1 else None
    i = len(C) - 1
    for n in MA_LIST:
        m, m1, ms = sma(n, i), sma(n, i - 1), sma(n, i - slope)
        if m is None:
            continue
        out["vals"][n] = round(m, 1)
        out["above"][n] = C[i] >= m
        if ms is not None:
            out["rising"][n] = m > ms
        if m1 is not None and ms is not None and i - N >= n - 1 and C[i] < m and C[i - 1] >= m1 and m > ms \
                and all(C[k] >= sma(n, k) for k in range(i - N, i)):
            out["breaks"].append(n)
    return out


def attach_signal(latest, seq):
    """latest：當日快照；seq：依日期排序的歷史 items（含當日）。回傳 btSignal 物件"""
    path = os.path.join(os.path.dirname(__file__), "..", "backtest", "signal.json")
    if not os.path.exists(path):
        return None
    table = json.load(open(path, encoding="utf-8"))
    d = latest["tradeDate"]
    vals = [it.get("naive_gex") for it in seq if it["date"] <= d]
    s = latest["summary"]["naive"]
    pct = gex_pct(vals, s["gex"])
    b = bt_bucket(latest["F"], s["flip"], s["gex"])
    # 買方條件：近 5 日 ATR 是否高於 5 個交易日前（波動放大）、當日漲跌
    past = [it for it in seq if it["date"] <= d]
    expand = ret = None
    if len(past) >= 6 and past[-1].get("atr5") and past[-6].get("atr5"):
        expand = past[-1]["atr5"] > past[-6]["atr5"]
    if len(past) >= 2 and past[-1].get("close") and past[-2].get("close"):
        ret = round((past[-1]["close"] / past[-2]["close"] - 1) * 100, 2)
    # 前一個交易日的燈號（用來判斷燈號是否轉向）
    prev = bt_bucket(past[-2]["F"], past[-2].get("naive_flip"), past[-2].get("naive_gex")) if len(past) >= 2 else None
    return {"bucket": b, "prevBucket": prev, "label": BT_LABELS[b], "flip": s["flip"], "gex": s["gex"],
            "pct": round(pct, 3) if pct is not None else None, "expand": expand, "ret": ret,
            "vol": vol_status(past),
            "ma": ma_status(ma_prices(past)), "maSrc": "加權指數" if spot_ok(past) else "台指期近月", "stats": table}


# ---------------- main ----------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7, help="往回抓幾個日曆天（首次建議 30）")
    a = ap.parse_args()
    today = datetime.now(TPE).date()
    start = today - timedelta(days=a.days)
    opt, fut = {}, {}
    for txt in download_range(OPT_URL, "TXO", start, today):
        opt.update(parse_options(txt, keep_zero_oi=True))
    for txt in download_range(FUT_URL, "TX", start, today):
        fut.update(parse_futures(txt))
    inst = {}
    for txt in download_range(INST_URL, "TXO", start, today):
        inst.update(parse_institutional(txt))
    print("三大法人資料天數", len(inst))
    if not inst:
        print("三大法人除錯：", [x for x in DEBUG if "callsAndPuts" in x or "身份別" in x][-3:])
    days = sorted(d for d in opt if d in fut)
    # 期交所約 16:15 後才公布完整盤後資料（未平倉、結算價）；在那之前抓到的當日資料是半成品，不採用
    now = datetime.now(TPE)
    if days and days[-1] == today and (now.hour, now.minute) < (16, 15) and not os.environ.get("TXO_ALLOW_PARTIAL"):
        print("當日盤後資料尚未完整公布（16:15 前），略過", today)
        days = days[:-1]
    if not days:
        print("沒有可用的交易日資料（假日或期交所尚未公布）")
        os.makedirs(DATA, exist_ok=True)
        with open(os.path.join(DATA, "_debug.txt"), "w", encoding="utf-8") as f:
            f.write(datetime.now(TPE).isoformat() + "\n" + f"opt days={len(opt)} fut days={len(fut)}\n" + "\n----\n".join(DEBUG))
        return
    os.makedirs(os.path.join(DATA, "daily"), exist_ok=True)
    hist_path = os.path.join(DATA, "history.json")
    hist = json.load(open(hist_path, encoding="utf-8")) if os.path.exists(hist_path) else {"items": []}
    items = {it["date"]: it for it in hist["items"]}

    # 台指期近月一般盤 OHLC（供 ATR 計算），已存在的日期也補上
    for d, v in fut.items():
        o, h, l, c = v[2:]
        if d.isoformat() in items and all(x > 0 for x in (h, l, c)):
            items[d.isoformat()].update({"open": o, "high": h, "low": l, "close": c})

    latest = None
    for d in days:
        fcode, F = fut[d][:2]
        o, h, l, c = fut[d][2:]
        val = datetime(d.year, d.month, d.day, 13, 45, tzinfo=TPE)
        live = [r for r in opt[d] if date.fromisoformat(r[1]) > d and r[5] > 0]
        # 每個到期的完整未平倉（含 ±15% 以外的履約價），供頁面顯示；Gamma 計算仍只用 ±15% 內
        oi_tot = {}
        for r in live:
            t = oi_tot.setdefault(r[0], [0, 0])
            t[0 if r[3] == "C" else 1] += r[5]
        rows = [r for r in live if abs(r[2] - F) / F <= 0.15]
        old = items.get(d.isoformat())
        if old and d != days[-1] and ("dealer_flip" in old or d not in inst):
            continue
        w = dealer_weights(inst.get(d), oi_tot)
        summ = summarize(rows, F, val, w)
        inst_out = {who: v for who, v in (inst.get(d) or {}).items()}
        snap = {"tradeDate": d.isoformat(), "valuation": val.isoformat(), "F": F, "futContract": fcode,
                "fields": ["code", "expiry", "strike", "cp", "settle", "oi", "bid", "ask", "open"], "rows": rows, "summary": summ,
                "oiTotals": oi_tot, "institutional": inst_out,
                "dealerWeights": list(w) if w else None,
                "generatedAt": datetime.now(TPE).isoformat(timespec="seconds")}
        json.dump(snap, open(os.path.join(DATA, "daily", d.strftime("%Y%m%d") + ".json"), "w", encoding="utf-8"),
                  ensure_ascii=False, separators=(",", ":"))
        items[d.isoformat()] = {"date": d.isoformat(), "F": F, **{f"{m}_{k}": v for m, s in summ.items() for k, v in s.items()}}
        if w:
            items[d.isoformat()].update({"dealer_wc": w[0], "dealer_wp": w[1]})
        if all(x > 0 for x in (h, l, c)):
            items[d.isoformat()].update({"open": o, "high": h, "low": l, "close": c})
        try:
            items[d.isoformat()].update(vol_ind(rows, F, val))
        except Exception as e:  # noqa: BLE001
            print("波動指標失敗", d, e)
        latest = snap
        print(d, "F", F, "flip", summ["naive"]["flip"], "dealer", w, summ.get("dealer", {}).get("flip"), "rows", len(rows))

    # 加權指數現貨收盤（均線用）與台灣休市日曆（剩餘交易日用）
    holi = set()
    margin = None
    try:
        import twse
        first = min(date.fromisoformat(k) for k in items) if items else start
        tx = twse.taiex(max(first, today - timedelta(days=400)), today)
        for k, it in items.items():
            v = tx.get(date.fromisoformat(k))
            if v:
                it["spot"] = v
        holi = twse.holidays([today.year, today.year + 1])
        margin = twse.txo_margin()
    except Exception as e:  # noqa: BLE001
        print("證交所資料失敗：", e)

    # 近 5 日 ATR（True Range = max(H-L, |H-前收|, |L-前收|)）
    seq = sorted(items.values(), key=lambda x: x["date"])
    trs, prev = [], None
    for it in seq:
        if not all(k in it for k in ("high", "low", "close")):
            prev, trs = None, []
            it.pop("atr5", None)
            continue
        tr = it["high"] - it["low"] if prev is None else max(it["high"] - it["low"], abs(it["high"] - prev), abs(it["low"] - prev))
        trs.append(tr)
        prev = it["close"]
        it["tr"] = round(tr, 1)
        if len(trs) >= 5:
            it["atr5"] = round(sum(trs[-5:]) / 5, 1)
    if latest:
        it = items.get(latest["tradeDate"], {})
        latest["atr5"] = it.get("atr5")
        latest["ohlc"] = [it.get(k) for k in ("open", "high", "low", "close")]
        rr = latest.get("rows") or []
        latest["health"] = {"rows": len(rr),
                            "quotes": round(sum(1 for r in rr if len(r) > 7 and (r[6] or r[7])) / len(rr), 3) if rr else 0,
                            "inst": bool(latest.get("dealerWeights")), "spot": bool(seq and seq[-1].get("spot")),
                            "atr": bool(latest.get("atr5"))}
        latest["margin"] = margin
        latest["closes"] = close_series(items, latest["tradeDate"])
        latest["instHist"] = inst_history(latest)
        latest["holidays"] = sorted(x.isoformat() for x in holi if x >= today - timedelta(days=7))
        latest["btSignal"] = attach_signal(latest, seq)
        try:
            import paper
            paper.HOLI = holi
            sig = (latest["btSignal"] or {}).get("stats") or {}
            st_ = sig.get("_strategy") or {}
            tiers = [{"name": t["name"], "k": t["k"]} for t in st_.get("tiers", [])]
            if sig.get("_model") and tiers:
                latest["paper"] = paper.update(days, opt, fut, items, sys.modules[__name__], sig["_model"], tiers)
        except Exception as ex:  # noqa: BLE001
            print("模擬帳本更新失敗：", ex)
        json.dump(latest, open(os.path.join(DATA, "latest.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, separators=(",", ":"))
    hist["items"] = sorted(items.values(), key=lambda x: x["date"])[-250:]
    hist["updatedAt"] = datetime.now(TPE).isoformat(timespec="seconds")
    json.dump(hist, open(hist_path, "w", encoding="utf-8"), ensure_ascii=False, indent=0)


if __name__ == "__main__":
    main()
