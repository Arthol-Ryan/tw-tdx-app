#!/usr/bin/env python3
"""
從官方櫃買中心「產業價值鏈資訊平台」(ic.tpex.org.tw) 抓取真實台股細產業族群對照表，
輸出 docs/data/subsectors.json 供前端雙層分類使用（不消耗任何 Fugle 額度）。

輸出格式：
{
  "updated_at": "YYYY-MM-DD HH:MM:SS",
  "source": "ic.tpex.org.tw",
  "chains": {
    "D000": { "name": "半導體", "sector": "半導體業", "groups": [{ "id": "...", "name": "...", "codes": ["2330", ...] }] }
  },
  "sector_to_groups": {
    "電子零組件業": [{ "name": "硬板/軟板/IC載板", "chain": "印刷電路板", "codes": [...] }, ...],
    "半導體業": [...],
    ...
  },
  "stock_tags": {
    "2330": ["IC製造", "半導體"],
    "6274": ["銅箔基板", "印刷電路板"],
    ...
  }
}
"""
import json
import re
import time
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

UA = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
BASE = "https://ic.tpex.org.tw/introduce.php?ic="

# (chain_id, display_name, mapped_official_sector)
TARGET_CHAINS = [
    ("L000", "印刷電路板", "電子零組件業"),
    ("J000", "被動元件", "電子零組件業"),
    ("K000", "連接器", "電子零組件業"),
    ("D000", "半導體", "半導體業"),
    ("F000", "電腦週邊", "電腦及週邊設備業"),
    ("G000", "平面顯示器", "光電業"),
    ("H000", "觸控面板", "光電業"),
    ("I000", "通信網路", "通信網路業"),
    ("5300", "人工智慧", "其他電子業"),
    ("5400", "雲端運算", "資訊服務業"),
    ("5500", "資通訊安全", "資訊服務業"),
    ("4100", "太空衛星", "通信網路業"),
    ("R000", "軟體服務", "資訊服務業"),
    ("6000", "自動化", "電機機械"),
    ("C100", "製藥", "生技醫療業"),
    ("C200", "醫療器材", "生技醫療業"),
    ("T000", "交通航運", "航運業"),
    ("U000", "金融", "金融保險業"),
]


def short_group_name(raw: str) -> str:
    s = re.sub(r"\s+", "", raw or "")
    s = s.replace("、", "/")
    # 適度縮短太長的標籤以便手機排版
    repl = {
        "硬板/軟板/IC載板製造": "PCB硬板/軟板/載板",
        "基板組裝加工及相關製造": "PCB組裝加工",
        "生產製程及檢測設備": "製程與檢測設備",
        "玻璃纖維/玻纖布": "玻纖布/玻纖紗",
        "記憶體(DRAM/SRAM/Flash)": "記憶體/DRAM",
        "DRAM/Flash/記憶體": "記憶體/DRAM",
        "IC/晶圓製造": "晶圓代工/製造",
        "封裝及測試": "IC封測",
    }
    if s in repl:
        return repl[s]
    if len(s) > 12:
        return s[:12]
    return s


def fetch_chain(chain_id: str) -> list[dict]:
    url = f"{BASE}{chain_id}"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=18) as resp:
        html = resp.read().decode("utf-8", errors="ignore")

    # 依 <div id="companyList_XXXX" 邊界切塊，避免非貪婪正則跨區塊合併
    head = html.split("<noscript>", 1)[0]
    parts = re.split(r'(?=<div\s+id="companyList_[A-Za-z0-9_]+")', head)
    groups = []
    seen_ids = set()
    for chunk in parts[1:]:
        m = re.match(r'<div\s+id="companyList_([A-Za-z0-9_]+)"\s+title="([^"]+)"[^>]*>(.*)', chunk, re.S)
        if not m:
            continue
        gid, title, body = m.group(1), m.group(2).strip(), m.group(3)
        if gid in seen_ids:
            continue
        seen_ids.add(gid)
        # 只取這個區塊內的 </table> 之前，避免抓到下一個段落
        table_end = body.find("</table>")
        if table_end != -1:
            body = body[:table_end]
        codes = sorted(set(re.findall(r"company_basic\.php\?stk_code=(\d{4})", body)))
        if not codes:
            continue
        groups.append({
            "id": gid,
            "name": short_group_name(title),
            "raw_name": title,
            "codes": codes,
        })
    return groups


def main():
    out_dir = Path("docs/data") if Path("docs").exists() else Path("artifacts/file_generation/ttl=63d/intermediate/tw-tdx-cloud-planA/docs/data")
    out_dir.mkdir(parents=True, exist_ok=True)

    tw_now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
    chains = {}
    sector_to_groups = {}
    stock_tags = {}

    for cid, cname, official_sector in TARGET_CHAINS:
        try:
            groups = fetch_chain(cid)
            print(f"[{cid}] {cname} -> {len(groups)} sub-groups, {sum(len(g['codes']) for g in groups)} mappings")
            chains[cid] = {
                "name": cname,
                "sector": official_sector,
                "groups": groups,
            }
            for g in groups:
                # 寫入對應大產業
                sector_to_groups.setdefault(official_sector, []).append({
                    "id": g["id"],
                    "name": g["name"],
                    "chain": cname,
                    "codes": g["codes"],
                })
                # 反向標籤：個股 -> 所屬細族群清單（去重）
                for code in g["codes"]:
                    tags = stock_tags.setdefault(code, [])
                    if g["name"] not in tags:
                        tags.append(g["name"])
            time.sleep(0.25)
        except Exception as e:
            print(f"[{cid}] {cname} ERROR: {e}")

    # 依成分股數量排序，讓主要族群排前面
    for sec, lst in sector_to_groups.items():
        lst.sort(key=lambda x: -len(x["codes"]))

    payload = {
        "updated_at": tw_now,
        "source": "ic.tpex.org.tw",
        "sector_to_groups": sector_to_groups,
        "stock_tags": stock_tags,
        "chains": {k: {"name": v["name"], "sector": v["sector"], "group_count": len(v["groups"])} for k, v in chains.items()},
    }

    out_path = out_dir / "subsectors.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"\nSaved {out_path} ({out_path.stat().st_size:,} bytes)")
    print(f"Total tagged stocks: {len(stock_tags)}")
    print(f"Mapped official sectors: {list(sector_to_groups.keys())}")


if __name__ == "__main__":
    main()
