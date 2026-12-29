"""一次性測試：GitHub 執行主機能否讀取中信投信官網的 00406A 投資組合。

只送兩個請求（取 token、讀一天），被拒絕就停止，不重試、不換路徑。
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
res = post("etf/ETFHoldingWeight", tok, {"FID": "E0036", "StartDate": f"{DATE}T00:00:00.000Z", "token": tok})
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
text = json.dumps(data, ensure_ascii=False)
for k, v in EXPECT.items():
    print("expect", k, v)
print("contains nav_total:", "193352562381" in text.replace(",", ""), "| contains units:", "32316062000" in text.replace(",", ""))
