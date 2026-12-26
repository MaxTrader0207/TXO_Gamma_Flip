"""
GEX 算法比較與優化版計算（獨立模組，不改動 txo_gex.py 的燈號與結論）

現行算法（txo_gex.py）：所有到期都用台指期近月結算價當標的；取離現價最近的一個 Flip。
優化算法（本檔）      ：每個到期各自用買賣權平價反推隱含價，另外輸出 ±8% 內全部 Flip、結算後預覽、
                        不分價內外的最大 GEX 履約價、IV 預期範圍、各價位情境、各履約價依到期分色的 GEX。
「各到期隱含價、最大 GEX 價位、多個 Flip、IV 預期範圍、情境」的想法參考 OP 投資理財學院公開頁面
https://opop.tw/txo-gamma-exposure/ 的文字說明，程式為自行撰寫；對照結果見 docs/ALGO_COMPARE.md。

讀 data/daily/*.json 與 data/history.json，輸出 data/compare.json。不連網。
用法：python scripts/gex_compare.py [--rebuild]
"""
import argparse
import json
import math
import os
import statistics as st
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(__file__))
import txo_gex as tg  # noqa: E402

DATA = os.path.join(os.path.dirname(__file__), "..", "data")
PCT, N = 0.08, 160      # 掃描 ±8%，每格 0.1%
KEEP = 250
BUCKETS = ((7, "7 天內"), (30, "8～30 天"), (9999, "30 天以上"))


def parity_forward(rows, n=5):
    """買賣權平價：F = K + (C − P)，取 |C − P| 最小的 n 檔中位數（利率影響可忽略）"""
    m = {}
    for _, _, k, cp, px, *_ in rows:
        if px:
            m.setdefault(k, {})[cp] = px
    v = sorted((abs(x["C"] - x["P"]), k + x["C"] - x["P"]) for k, x in m.items() if len(x) == 2)
    return st.median([f for _, f in v[:n]]) if len(v) >= 3 else None


def atm_iv(rows, F, T):
    """離隱含價最近兩檔的買權、賣權 IV 平均"""
    m = {}
    for _, _, k, cp, px, *_ in rows:
        if px:
            m.setdefault(k, {})[cp] = px
    v = []
    for k in sorted((k for k in m if len(m[k]) == 2), key=lambda k: abs(k - F))[:2]:
        v += [tg.implied_vol(m[k]["C"], F, k, T, True), tg.implied_vol(m[k]["P"], F, k, T, False)]
    v = [x for x in v if x]
    return sum(v) / len(v) if v else None


def max_pain(rows):
    ks = sorted({r[2] for r in rows})
    return min(ks, key=lambda x: sum(r[5] * (max(0, x - r[2]) if r[3] == "C" else max(0, r[2] - x)) for r in rows)) if ks else None


def crossings(grid, vals):
    out = []
    for i in range(1, len(grid)):
        a, b = vals[i - 1], vals[i]
        if (a <= 0 < b) or (a >= 0 > b):
            out.append(round(grid[i - 1] + (grid[i] - grid[i - 1]) * (-a) / (b - a), 1))
    return out


def nearest(xs, S):
    return min(xs, key=lambda x: abs(x - S)) if xs else None


def analyze(snap):
    """回傳當日優化算法的完整結果"""
    TXF, val, w = snap["F"], datetime.fromisoformat(snap["valuation"]), snap.get("dealerWeights")
    by = {}
    for r in snap["rows"]:
        by.setdefault(r[0], []).append(r)
    codes = sorted(by, key=lambda c: (by[c][0][1], c))
    fwd = {c: parity_forward(by[c]) for c in codes}
    near = codes[0]
    S = fwd[near] or TXF
    for c in codes:                     # 報價不足時退回台指期
        fwd[c] = fwd[c] or TXF
    grid = [S * (1 - PCT + 2 * PCT * i / N) for i in range(N + 1)]
    # 每個到期各算買權、賣權兩條曲線（皆為正值、單位億），其他結果都由這兩條組合
    cur, now, strikes, sC, sP = {}, {}, {}, {}, {}
    for c in codes:
        k_ = fwd[c] / S                 # 現價移動時，各到期隱含價同比例移動
        cs = tg.enrich(by[c], fwd[c], val)
        bk = next(i for i, (d, _) in enumerate(BUCKETS) if cs[0][4] * 365 <= d)

        def g1(x, s):
            f = s * k_
            return tg.gamma(f, x[2], x[4], x[5]) * x[6] * tg.MULT * f * f * 0.01 / 1e8
        C, P = [x for x in cs if x[3] and x[6]], [x for x in cs if not x[3] and x[6]]
        cur[c] = ([sum(g1(x, s) for x in C) for s in grid], [sum(g1(x, s) for x in P) for s in grid])
        now[c] = (sum(g1(x, S) for x in C), sum(g1(x, S) for x in P))
        for side, tot, sg in ((C, sC, 1), (P, sP, -1)):
            for x in side:
                v = g1(x, S)
                tot[x[2]] = tot.get(x[2], 0) + v
                strikes.setdefault(x[2], [0.0] * 6)[bk + (0 if sg > 0 else 3)] += v

    def curve(cl, a, b):
        return [sum(a * cur[c][0][i] + b * cur[c][1][i] for c in cl) for i in range(N + 1)]

    def total(cl, a, b):
        return sum(a * now[c][0] + b * now[c][1] for c in cl)

    def pack(cl, a, b):
        v = curve(cl, a, b)
        f = crossings(grid, v)
        return {"gex": round(total(cl, a, b), 2), "flips": f, "flip": nearest(f, S)}, v
    rest = codes[1:]
    naive, vn = pack(codes, 1, -1)
    after, va = pack(rest, 1, -1) if rest else (None, None)
    dealer, vd = pack(codes, *w) if w else (None, None)
    top = lambda d: [[k, round(d[k], 2)] for k in sorted(d, key=lambda k: -d[k])[:3]]  # noqa: E731
    # 剔除最近到期後的最大 GEX 履約價
    aC, aP = {}, {}
    for c in rest:
        for x in tg.enrich(by[c], fwd[c], val):
            f = fwd[c]
            d = aC if x[3] else aP
            d[x[2]] = d.get(x[2], 0) + tg.gamma(f, x[2], x[4], x[5]) * x[6] * tg.MULT * f * f * 0.01 / 1e8
    T = tg.year_frac(by[near][0][1], val)
    iv = atm_iv(by[near], S, T)
    mv = S * iv * math.sqrt(T) if iv else None
    gross = {c: sum(now[c]) for c in codes}
    ot = snap.get("oiTotals") or {c: [sum(r[5] for r in by[c] if r[3] == s) for s in "CP"] for c in codes}
    oi_all = sum(sum(v) for v in ot.values())
    ks = sorted(strikes, key=lambda k: abs(k - S))[:40]
    return {
        "date": snap["tradeDate"], "TX": TXF, "S": round(S, 1), "basis": round(TXF - S, 1), "naive": naive, "dealer": dealer, "after": after,
        "callTop": top(sC), "putTop": top(sP), "afterCallTop": top(aC)[:1], "afterPutTop": top(aP)[:1],
        "near": {"code": near, "exp": by[near][0][1], "iv": round(iv, 4) if iv else None, "move": round(mv) if mv else None,
                 "maxPain": max_pain(by[near]), "oi": sum(ot.get(near, [0, 0])), "oiShare": round(sum(ot.get(near, [0, 0])) / oi_all, 3) if oi_all else None,
                 "gexShare": round(gross[near] / sum(gross.values()), 3)},
        "exps": [{"code": c, "exp": by[c][0][1], "fwd": round(fwd[c], 1), "gex": round(now[c][0] - now[c][1], 2), "share": round(gross[c] / sum(gross.values()), 3)} for c in codes],
        "strikes": [[k] + [round(v, 3) for v in strikes[k]] for k in sorted(ks, reverse=True)],
        "curve": {"x": [round(x) for x in grid[::4]], "naive": [round(x, 2) for x in vn[::4]],
                  "after": [round(x, 2) for x in va[::4]] if va else None, "dealer": [round(x, 2) for x in vd[::4]] if vd else None},
    }


def brief(a, snap):
    """每日序列用的一列"""
    m = snap["summary"]
    return {"date": a["date"], "TX": a["TX"], "S": a["S"], "basis": a["basis"],
            "oldGex": m["naive"]["gex"], "oldFlip": m["naive"]["flip"], "gex": a["naive"]["gex"], "flip": a["naive"]["flip"],
            "dealerGex": a["dealer"]["gex"] if a["dealer"] else None,
            "afterGex": a["after"]["gex"] if a["after"] else None, "afterFlip": a["after"]["flip"] if a["after"] else None,
            "call": a["callTop"][0][0], "put": a["putTop"][0][0], "move": a["near"]["move"], "share": a["near"]["gexShare"]}


VERIFY = "20261224"     # 與 OP 公開頁面逐項核對的日期


def old_walls(snap):
    """現行頁面的牆：Call 只看現價以上、Put 只看現價以下"""
    F, val = snap["F"], datetime.fromisoformat(snap["valuation"])
    c, p = {}, {}
    for x in tg.enrich(snap["rows"], F, val):
        d = c if x[3] else p
        d[x[2]] = d.get(x[2], 0) + tg.gamma(F, x[2], x[4], x[5]) * x[6]
    return max((k for k in c if k >= F), key=c.get, default=None), max((k for k in p if k <= F), key=p.get, default=None)


def verify(snap):
    a, m, (cw, pw) = analyze(snap), snap["summary"], old_walls(snap)
    return {"date": a["date"], "old": {"S": snap["F"], "gex": m["naive"]["gex"], "flip": m["naive"]["flip"], "call": cw, "put": pw,
                                       "dg": m["dealer"]["gex"], "df": m["dealer"]["flip"]},
            "new": {"S": a["S"], "gex": a["naive"]["gex"], "flip": a["naive"]["flip"], "call": a["callTop"][0][0], "put": a["putTop"][0][0],
                    "dg": a["dealer"]["gex"], "df": a["dealer"]["flip"], "mv": a["near"]["move"], "mp": a["near"]["maxPain"], "sh": a["near"]["gexShare"]}}


def light(S, flip, gex):
    return tg.bt_bucket(S, flip, gex)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild", action="store_true", help="重算全部每日快照（預設只補缺少的日期與最新 3 天）")
    a = ap.parse_args()
    path, dd = os.path.join(DATA, "compare.json"), os.path.join(DATA, "daily")
    files = sorted(f for f in os.listdir(dd) if f.endswith(".json"))
    old = {}
    if os.path.exists(path) and not a.rebuild:
        old = {x["date"]: x for x in json.load(open(path, encoding="utf-8")).get("series", [])}
    last = None
    for i, f in enumerate(files):
        d = f"{f[:4]}-{f[4:6]}-{f[6:8]}"
        if d in old and i < len(files) - 3:
            continue
        snap = json.load(open(os.path.join(dd, f), encoding="utf-8"))
        if not snap.get("rows"):
            continue
        last = analyze(snap)
        old[d] = brief(last, snap)
        lastsnap = snap
    if not last:
        raise SystemExit("沒有每日快照可計算")
    ser = [old[k] for k in sorted(old)][-KEEP:]
    m, dl = lastsnap["summary"], [abs(x["flip"] - x["oldFlip"]) for x in ser if x["flip"] and x["oldFlip"]]
    diff = [x["date"] for x in ser if light(x["TX"], x["oldFlip"], x["oldGex"]) != light(x["S"], x["flip"], x["gex"])]
    out = {"latest": last, "current": {"S": last["TX"], "gex": m["naive"]["gex"], "flip": m["naive"]["flip"],
                                       "dealerGex": (m.get("dealer") or {}).get("gex"), "dealerFlip": (m.get("dealer") or {}).get("flip"),
                                       "light": light(last["TX"], m["naive"]["flip"], m["naive"]["gex"])},
           "light": light(last["S"], last["naive"]["flip"], last["naive"]["gex"]),
           "agreement": {"days": len(ser), "lightDiff": diff, "flipMedAbs": round(st.median(dl), 1) if dl else None, "flipMaxAbs": round(max(dl), 1) if dl else None},
           "verify": verify(json.load(open(os.path.join(dd, VERIFY + ".json"), encoding="utf-8"))),
           "series": ser, "generatedAt": datetime.now(tg.TPE).isoformat(timespec="seconds")}
    bt = os.path.join(DATA, "..", "backtest", "compare.json")
    if os.path.exists(bt):
        out["bt"] = json.load(open(bt, encoding="utf-8"))
    json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("ok", last["date"], "S", last["S"], "gex", last["naive"], "結算後", last["after"], "燈號不同天數", len(diff), "/", len(ser))


if __name__ == "__main__":
    main()
