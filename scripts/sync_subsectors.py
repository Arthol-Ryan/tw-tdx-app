#!/usr/bin/env python3
"""
從官方櫃買中心「產業價值鏈資訊平台」(ic.tpex.org.tw) 自動探索並抓取全市場台股細產業族群對照表，
輸出 docs/data/subsectors.json 供前端雙層分類與「細分產業獨立合成 K 線」使用（零 Fugle 額度）。
"""
import json
import re
import time
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

UA = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
INDEX_URL = "https://ic.tpex.org.tw/index.php"
BASE = "https://ic.tpex.org.tw/introduce.php?ic="

# (chain_id, display_name, mapped_official_sectors_list)
TARGET_CHAINS = [
    # 電子零組件 / PCB / 被動 / 連接器
    ("L000", "印刷電路板", ["電子零組件業"]),
    ("J000", "被動元件", ["電子零組件業"]),
    ("K000", "連接器", ["電子零組件業"]),
    # 半導體
    ("D000", "半導體", ["半導體業"]),
    # 電腦週邊 / AI伺服器 / 散熱
    ("F000", "電腦週邊", ["電腦及週邊設備業"]),
    ("5300", "人工智慧", ["AI伺服器", "其他電子業", "資訊服務業"]),
    # 光電 / 面板 / LED / 太陽能
    ("G000", "平面顯示器", ["光電業"]),
    ("H000", "觸控面板", ["光電業"]),
    ("E000", "LED照明光電", ["光電業"]),
    ("2000", "太陽能", ["光電業", "綠能環保"]),
    # 通信網路 / 衛星
    ("I000", "通信網路", ["通信網路業"]),
    ("4100", "太空衛星", ["通信網路業"]),
    # 資訊服務 / 數位雲端 / 電商
    ("5400", "雲端運算", ["數位雲端", "資訊服務業"]),
    ("5500", "資通訊安全", ["數位雲端", "資訊服務業"]),
    ("R000", "軟體服務", ["資訊服務業", "數位雲端"]),
    ("5200", "電子商務", ["數位雲端", "貿易百貨業"]),
    ("5600", "金融科技", ["數位雲端", "金融保險業"]),
    # 電機機械 / 自動化 / 綠能儲能 / 風電
    ("6000", "自動化", ["電機機械", "其他電子業"]),
    ("3000", "風力發電", ["綠能環保", "電機機械", "油電燃氣業"]),
    ("3100", "儲能", ["綠能環保", "電機機械", "其他電子業"]),
    ("3200", "氫能", ["綠能環保", "油電燃氣業"]),
    ("3300", "水資源", ["綠能環保"]),
    # 汽車 / 電動車
    ("N000", "汽車", ["汽車工業"]),
    ("4000", "電動車輛", ["汽車工業", "電子零組件業"]),
    ("O000", "自行車", ["運動休閒", "汽車工業"]),
    # 生技醫療
    ("C100", "製藥", ["生技醫療業"]),
    ("C200", "醫療器材", ["生技醫療業"]),
    ("C300", "再生醫療", ["生技醫療業"]),
    ("C400", "精準健康", ["生技醫療業"]),
    # 傳產各大類
    ("M000", "食品", ["食品工業"]),
    ("P000", "紡織", ["紡織纖維"]),
    ("Q000", "石化塑膠", ["塑膠工業", "化學工業"]),
    ("S000", "鋼鐵", ["鋼鐵工業"]),
    ("V000", "水泥", ["水泥工業"]),
    ("W000", "建材營造", ["建材營造業"]),
    ("X000", "觀光餐旅", ["觀光餐旅"]),
    ("Y000", "文化創意", ["文化創意業"]),
    ("Z000", "貿易百貨", ["貿易百貨業"]),
    ("T000", "交通航運", ["航運業"]),
    ("U000", "金融", ["金融保險業"]),
]

# 特定群組 ID 消歧（避免同大類下出現兩個相同短名）
GROUP_ID_OVERRIDE = {
    "D400": "晶圓製程設備",
    "D600": "封測製程設備",
    "L700": "PCB製程設備",
}

# 關鍵字額外映射到熱門細分大類（例如散熱模組同時歸入「散熱」大類）
EXTRA_KEYWORD_SECTORS = [
    ("散熱", "散熱"),
    ("伺服器", "AI伺服器"),
    ("人工智慧", "AI伺服器"),
    ("雲端", "數位雲端"),
    ("資安", "數位雲端"),
    ("電商", "數位雲端"),
    ("綠能", "綠能環保"),
    ("儲能", "綠能環保"),
    ("太陽能", "綠能環保"),
    ("風電", "綠能環保"),
]


def short_group_name(gid: str, raw: str) -> str:
    if gid in GROUP_ID_OVERRIDE:
        return GROUP_ID_OVERRIDE[gid]
    s = re.sub(r"\s+", "", raw or "")
    s = s.replace("、", "/")
    repl = {
        "硬板/軟板/IC載板製造": "PCB硬板/軟板/載板",
        "基板組裝加工及相關製造": "PCB組裝加工",
        "生產製程及檢測設備": "製程與檢測設備",
        "玻璃纖維/玻纖布": "玻纖布/玻纖紗",
        "記憶體(DRAM/SRAM/Flash)": "記憶體/DRAM",
        "DRAM/Flash/記憶體": "記憶體/DRAM",
        "IC/晶圓製造": "晶圓代工/製造",
        "封裝及測試": "IC封測",
        "散熱片/風扇馬達/散熱模組": "散熱模組/風扇",
    }
    if s in repl:
        return repl[s]
    if len(s) > 12:
        return s[:12]
    return s


def discover_extra_chains(known_ids: set[str]) -> list[tuple[str, str, list[str]]]:
    """自動從 ic.tpex.org.tw 首頁掃描尚未收錄的官方產業鏈代碼。"""
    extras = []
    try:
        req = urllib.request.Request(INDEX_URL, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=18) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        for cid, label in re.findall(r'introduce\.php\?ic=([A-Za-z0-9]+)[^>]*>\s*([^<]{2,20})', html):
            cid = cid.strip()
            label = re.sub(r"\s+", "", label).replace("產業鏈", "").replace("簡介", "")
            if cid and cid not in known_ids and label:
                known_ids.add(cid)
                # 依名稱關鍵字粗配對大類
                secs = []
                if any(k in label for k in ("農", "畜")): secs.append("農業科技業")
                elif any(k in label for k in ("運動", "健身", "鞋", "球")): secs.append("運動休閒")
                elif any(k in label for k in ("居家", "家具", "家電")): secs.append("居家生活")
                elif any(k in label for k in ("橡膠", "輪胎")): secs.append("橡膠工業")
                elif any(k in label for k in ("造紙", "紙")): secs.append("造紙工業")
                elif any(k in label for k in ("玻璃", "陶瓷")): secs.append("玻璃陶瓷")
                elif any(k in label for k in ("油", "燃氣", "電廠")): secs.append("油電燃氣業")
                elif any(k in label for k in ("電線", "電纜")): secs.append("電器電纜")
                elif any(k in label for k in ("光", "雷射", "鏡頭")): secs.append("光電業")
                elif any(k in label for k in ("遊戲", "影音", "文創")): secs.append("文化創意業")
                else: secs.append("其他")
                extras.append((cid, label, secs))
    except Exception as e:
        print(f"[discover_extra_chains] skip: {e}")
    return extras


def fetch_chain(chain_id: str) -> list[dict]:
    url = f"{BASE}{chain_id}"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=18) as resp:
        html = resp.read().decode("utf-8", errors="ignore")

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
        table_end = body.find("</table>")
        if table_end != -1:
            body = body[:table_end]
        codes = sorted(set(re.findall(r"company_basic\.php\?stk_code=(\d{4})", body)))
        if not codes:
            continue
        groups.append({
            "id": gid,
            "name": short_group_name(gid, title),
            "raw_name": title,
            "codes": codes,
        })
    return groups


def add_group_to_sector(sector_map: dict, sector_name: str, gid: str, gname: str, cname: str, codes: list[str]):
    """同大類下若出現同名稱細產業，自動合併成分股去重，避免畫面出現重複按鈕。"""
    lst = sector_map.setdefault(sector_name, [])
    for existing in lst:
        if existing["name"] == gname:
            merged = sorted(set(existing["codes"]) | set(codes))
            existing["codes"] = merged
            return
    lst.append({
        "id": gid,
        "name": gname,
        "chain": cname,
        "codes": list(codes),
    })


def main():
    out_dir = Path("docs/data") if Path("docs").exists() else Path("artifacts/file_generation/ttl=63d/intermediate/tw-tdx-cloud-planA/docs/data")
    out_dir.mkdir(parents=True, exist_ok=True)

    tw_now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
    known_ids = {cid for cid, _, _ in TARGET_CHAINS}
    all_chains = list(TARGET_CHAINS) + discover_extra_chains(known_ids)

    chains = {}
    sector_to_groups = {}
    stock_tags = {}

    for cid, cname, official_sectors in all_chains:
        try:
            groups = fetch_chain(cid)
            if not groups:
                continue
            print(f"[{cid}] {cname} -> {len(groups)} sub-groups, {sum(len(g['codes']) for g in groups)} mappings")
            chains[cid] = {
                "name": cname,
                "sector": official_sectors[0],
                "groups": groups,
            }
            for g in groups:
                target_secs = list(official_sectors)
                for kw, extra_sec in EXTRA_KEYWORD_SECTORS:
                    if (kw in g["raw_name"] or kw in g["name"]) and extra_sec not in target_secs:
                        target_secs.append(extra_sec)
                for sec in target_secs:
                    add_group_to_sector(sector_to_groups, sec, g["id"], g["name"], cname, g["codes"])
                for code in g["codes"]:
                    tags = stock_tags.setdefault(code, [])
                    if g["name"] not in tags:
                        tags.append(g["name"])
            time.sleep(0.2)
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
    print(f"Mapped official sectors ({len(sector_to_groups)}): {list(sector_to_groups.keys())}")


if __name__ == "__main__":
    main()
