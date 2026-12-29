"""一次性測試：GitHub 執行主機能否讀取中信投信官網的 00406A 投資組合。

只送三個請求（取 token、查基金代號、讀一天），被拒絕就停止，不重試、不換路徑。
"""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = "https://www.ctbcinvestments.com.tw/API"
DATE = "2026-12-28"
# 已人工核對的 2026-12-28 官方數字
EXPECT = {"nav_total": 193352562381, "units": 32316062000, "fut": 6100, "opt": -20627}


def post(path, token, body):
    req = urllib.request.Request(
        f"{BASE}/{path}?token={urllib.request.quote(token)}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Referer": "https://www.ctbcinvestments.com.tw/"},
    )
    t = time.time()
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            raw = r.read()
            print(f"{path}: HTTP {r.status}, {len(raw)} bytes, {time.time() - t:.1f}s")
    except urllib.error.HTTPError as e:
        print(f"{path}: HTTP {e.code}，停止", e.read()[:300])
        sys.exit(1)
    try:
        return json.loads(raw)
    except ValueError:
        print("回應不是 JSON，停止：", raw[:300])
        sys.exit(1)


def num(x):
    return float(str(x or 0).replace(",", "").split("(")[0])


tok = post("home/AuthToken", "www.ctbcinvestments.com", {})["Data"]["token"]
time.sleep(3)
lst = post("etf/ETFList", tok, {"token": tok})["Data"]
rows = lst["Data"] if isinstance(lst, dict) else lst
hit = [x for x in rows if str(x.get("ETF_ID", "")).strip().upper() == "00406A"]
print("ETFList 00406A:", json.dumps(hit, ensure_ascii=False)[:600])
if len(hit) != 1:
    sys.exit(1)
FID = hit[0]["FID"]
time.sleep(3)
res = post("etf/ETFHoldingWeight", tok, {"FID": FID, "StartDate": f"{DATE}T00:00:00.000Z", "token": tok})
print("ResultCode", res.get("ResultCode"), res.get("ResultMsg"))
data = res["Data"]
print("Data keys:", {k: type(v).__name__ for k, v in data.items()})
print("FundAssets:", json.dumps(data.get("FundAssets"), ensure_ascii=False)[:900])
for g in data.get("FundAssetsDetail") or []:
    rows = g.get("Data") or []
    code = g.get("Code")
    print(f"--- {code} {({k: v for k, v in g.items() if k != 'Data'})} rows={len(rows)}")
    for row in rows[:1] if str(code).upper() == "STOCK" else rows:
        print("   ", json.dumps(row, ensure_ascii=False))
G = {str(g.get("Code")).upper(): g.get("Data") or [] for g in data["FundAssetsDetail"]}
fa = data["FundAssets"][0]
got = {
    "nav_total": num(fa["基金淨資產"]),
    "units": num(fa["基金在外流通單位數"]),
    "fut": sum(num(x["qty_"]) for x in G.get("FUTURE", [])),
    "opt": sum(num(x["qty_"]) for k, v in G.items() if k.startswith("OPT") for x in v),
}
ok = fa["NAV_DT"][:10] == DATE
print("資料日期", fa["NAV_DT"][:10], "相符" if ok else "不符")
for k, v in EXPECT.items():
    same = got[k] == v
    ok &= same
    print("CHECK", k, "官網", got[k], "已核對", v, "相符" if same else "不符")
sys.exit(0 if ok else 1)
