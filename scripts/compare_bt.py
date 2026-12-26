"""
算法比較的回測：檢驗從 OP 投資理財學院 GEX 工具學來的做法，哪些真的有用、哪些只當參考。
只讀既有的 backtest/daily.json（含最近到期的報價鏈），不連網；輸出 backtest/compare.json。
用法：python scripts/compare_bt.py
"""
import json
import math
import os
import statistics as st
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(__file__))
import backtest as bt  # noqa: E402
import txo_gex as tg  # noqa: E402

OUT = os.path.join(os.path.dirname(__file__), "..", "backtest")
RANGE_K = math.sqrt(8 / math.pi)  # 布朗運動一天高低差的期望值 = 1.596 × 日 σ


def parity(chain, n=5):
    """最近到期的隱含期貨價：買賣權價差最小的 n 檔，K + C − P 的中位數"""
    v = sorted((abs(c[1] - c[2]), c[0] + c[1] - c[2]) for c in chain if c[1] and c[2])
    return st.median([x[1] for x in v[:n]]) if len(v) >= n else None


def atm_iv(chain, F, T):
    v = []
    for c in sorted((c for c in chain if c[1] and c[2]), key=lambda c: abs(c[0] - F))[:2]:
        v += [tg.implied_vol(c[1], F, c[0], T, True), tg.implied_vol(c[2], F, c[0], T, False)]
    v = [x for x in v if x]
    return sum(v) / len(v) if v else None


def welch(a, b):
    if len(a) < 5 or len(b) < 5:
        return None
    return round((st.mean(a) - st.mean(b)) / math.sqrt(st.variance(a) / len(a) + st.variance(b) / len(b)), 2)


def grp(v):
    """高低差平均、IV 推算平均、比值（比值＝平均÷平均，與 OP 的表格相同）"""
    if not v:
        return None
    a, b = st.mean(x["hl"] for x in v), st.mean(x["ivhl"] for x in v)
    return {"n": len(v), "hl": round(a, 2), "ivhl": round(b, 2), "ratio": round(a / b, 3)}


def center_test(rows):
    import buyer_bt as bb
    import scoreboard as sc
    import strategy_bt as sb
    model = json.load(open(os.path.join(OUT, "signal.json"), encoding="utf-8"))["_model"]
    sb.set_fill("quote")
    pf = {r["date"]: r["pf"] for r in rows}
    ts, bs, mid = sb.trades(rows, model), bb.build(rows, model), rows[len(rows) // 2]["date"]

    def sell(k, new):
        v = []
        for t in ts:
            if t["red"]:
                continue
            u = {**t, "F": pf[t["date"]] if new and pf[t["date"]] else t["F"]}
            d = k * t["E"] * math.sqrt(t["n"])
            a, b = sb.leg(u, d, True), sb.leg(u, d, False)
            if a and b:
                v.append((t["date"], a["pnl"] + b["pnl"]))
        return v

    def buy(new):
        v = []
        for t in bs:
            if not t["red"] or (t["ret"] or 0) >= 0:
                continue
            u = dict(t)
            if new and pf[t["date"]]:
                u["K"] = min((c[0] for c in t["row"]["chain"] if c[1] and c[2]), key=lambda k: abs(k - pf[t["date"]]))
            x = bb.pnl(u, "call", "hold")
            if x:
                v.append((t["date"], x["pnl"]))
        return v

    res = {}
    for key, f in (("賣方標準", lambda n: sell(2.5, n)), ("賣方保守", lambda n: sell(3.0, n)), ("買方 Call", buy)):
        a, b = f(False), f(True)
        A, B = dict(a), dict(b)
        both = [k for k in A if k in B]
        d = [B[k] - A[k] for k in both]
        sd = st.stdev(d)
        h = [st.mean([B[k] - A[k] for k in both if g(k)]) for g in (lambda k: k < mid, lambda k: k >= mid)]
        res[key] = {"old": sc.summ(a), "new": sc.summ(b), "paired": len(d), "changed": sum(1 for x in d if x), "diff": round(st.mean(d), 2),
                    "t": round(st.mean(d) / (sd / math.sqrt(len(d))), 2) if sd else None, "halves": [round(x, 2) for x in h]}
    return res


def main():
    rows = json.load(open(os.path.join(OUT, "daily.json"), encoding="utf-8"))
    rows = sorted((r for r in rows if r["close"] > 0), key=lambda r: r["date"])
    bt.add_forward(rows)
    final = {}
    for r in rows:
        for code, f in (r.get("final") or {}).items():
            if f["n"] >= 5:
                final[code] = f["S"]
    for i, r in enumerate(rows):
        r["red"] = tg.bt_bucket(r["F"], r.get("naive_flip"), r.get("naive_gex")) == "red"
        r["pf"] = parity(r.get("chain") or [])
        r["ivn"] = None
        if r["pf"] and r.get("near_exp"):
            y, m, d = map(int, r["date"].split("-"))
            T = tg.year_frac(r["near_exp"], datetime(y, m, d, 13, 45, tzinfo=tg.TPE))
            r["T"], r["ivn"] = T, atm_iv(r["chain"], r["pf"], T)
        if i + 1 < len(rows):
            b = rows[i + 1]
            r["hl"] = (b["high"] - b["low"]) / r["close"] * 100
            r["next"] = b["date"]
            if r["ivn"]:
                r["ivhl"] = RANGE_K * r["ivn"] / math.sqrt(252) * 100
    use = [r for r in rows if r.get("hl") and r.get("ivhl")]
    mid = use[len(use) // 2]["date"]
    out = {"from": rows[0]["date"], "to": rows[-1]["date"], "days": len(use), "mid": mid}

    # 1 標的價：台指期近月 − 最近到期隱含價
    b = [r["F"] - r["pf"] for r in use]
    out["basis"] = {"mean": round(st.mean(b), 1), "medAbs": round(st.median(map(abs, b)), 1),
                    "p90": round(sorted(map(abs, b))[int(len(b) * .9)], 1), "max": round(max(map(abs, b)), 1),
                    "over100": round(sum(abs(x) > 100 for x in b) / len(b), 3),
                    "byYear": {y: round(st.median(abs(r["F"] - r["pf"]) for r in use if r["date"][:4] == y), 1)
                               for y in sorted({r["date"][:4] for r in use})}}

    # 2 燈號扣掉 IV 之後還剩多少
    red, green = [r for r in use if r["red"]], [r for r in use if not r["red"]]
    rat = lambda v: [x["hl"] / x["ivhl"] for x in v]  # noqa: E731
    out["ivAdj"] = {"red": grp(red), "green": grp(green), "tRaw": welch([x["hl"] for x in red], [x["hl"] for x in green]),
                    "tAdj": welch(rat(red), rat(green)),
                    "halves": [{"red": grp([x for x in red if f(x)]), "green": grp([x for x in green if f(x)])}
                               for f in (lambda x: x["date"] < mid, lambda x: x["date"] >= mid)]}
    reg = [r for r in use if r.get("atr5p")]
    names = ["常數", "log 近5日ATR", "log 最近到期IV", "紅燈"]
    c, t = bt.ols([[1.0, math.log(r["atr5p"]), math.log(r["ivn"]), 1.0 if r["red"] else 0.0] for r in reg],
                  [math.log(r["hl"]) for r in reg])
    out["reg"] = {"n": len(reg), "coef": {n: [round(a, 4), round(z, 2)] for n, a, z in zip(names, c, t)}}

    # 3 兩種方向算法是否一致
    dl = [r for r in use if r.get("dealer_gex") is not None and r.get("naive_gex") is not None]
    ag = {}
    for r in dl:
        ag.setdefault(("負" if r["naive_gex"] < 0 else "正") + ("負" if r["dealer_gex"] < 0 else "正"), []).append(r)
    out["agree"] = {k: grp(v) for k, v in sorted(ag.items())}
    out["agreeFrom"] = dl[0]["date"] if dl else None
    out["tDisagree"] = {"一般正：自營負 vs 自營正": welch(rat(ag.get("正負", [])), rat(ag.get("正正", []))),
                        "一般負：自營負 vs 自營正": welch(rat(ag.get("負負", [])), rat(ag.get("負正", [])))}

    # 4 結算後預覽：最近到期次一交易日結算時，剔除該期後的 GEX 正負，對照「結算日的下一天」的高低差
    ix = {r["date"]: i for i, r in enumerate(rows)}
    ev = []
    for r in use:
        i = ix[r["date"]]
        if r["near_exp"] == r["next"] and i + 2 < len(rows) and r.get("near_gex") is not None:
            a, z = rows[i + 1], rows[i + 2]
            ev.append({"full": r["naive_gex"], "ex": r["naive_gex"] - r["near_gex"], "near": r["near_gex"], "ivhl": r["ivhl"],
                       "hl": (z["high"] - z["low"]) / a["close"] * 100})
    g = lambda k, s: grp([e for e in ev if (e[k] < 0) == s])  # noqa: E731
    out["roll"] = {"n": len(ev), "signChange": round(sum((e["full"] < 0) != (e["ex"] < 0) for e in ev) / len(ev), 3),
                   "nearShare": round(st.median(abs(e["near"]) / (abs(e["near"]) + abs(e["ex"])) for e in ev), 3),
                   "full": {"neg": g("full", True), "pos": g("full", False)}, "ex": {"neg": g("ex", True), "pos": g("ex", False)},
                   "tFull": welch([e["hl"] / e["ivhl"] for e in ev if e["full"] < 0], [e["hl"] / e["ivhl"] for e in ev if e["full"] >= 0]),
                   "tEx": welch([e["hl"] / e["ivhl"] for e in ev if e["ex"] < 0], [e["hl"] / e["ivhl"] for e in ev if e["ex"] >= 0])}

    # 5 IV 預期範圍（現價 ± 現價×IV×√T）實際涵蓋最後結算價的比例；理論值約 68%
    cov = []
    for r in use:
        S = final.get(r["near_code"])
        if S and r["near_exp"] > r["date"]:
            cov.append((r["date"], abs(S - r["pf"]) <= r["pf"] * r["ivn"] * math.sqrt(r["T"]), abs(S - r["pf"]) <= 2 * r["pf"] * r["ivn"] * math.sqrt(r["T"]), r["red"]))
    p = lambda v, k=1: round(sum(x[k] for x in v) / len(v), 3)  # noqa: E731
    out["cover"] = {"n": len(cov), "sd1": p(cov), "sd2": p(cov, 2), "first": p([x for x in cov if x[0] < mid]), "second": p([x for x in cov if x[0] >= mid]),
                    "red": p([x for x in cov if x[3]]), "green": p([x for x in cov if not x[3]])}
    # 6 現有交易規則改用隱含價當中心，績效是否改善（同一天配對比較）
    out["center"] = center_test(rows)
    json.dump(out, open(os.path.join(OUT, "compare.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
