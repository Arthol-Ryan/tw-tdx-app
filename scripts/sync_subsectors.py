#!/usr/bin/env python3
"""
從官方櫃買中心「產業價值鏈資訊平台」(ic.tpex.org.tw) 動態讀取真實 47 條產業鏈代碼與標題，
並疊加經核對的台股「實戰輪動細分族群」(hot_themes)，輸出 docs/data/subsectors.json
供前端雙層分類、首頁實戰細分熱力圖與「細分產業獨立合成 K 線」使用（零額度消耗）。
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

# 官網真實 47 條產業鏈代碼 -> 對應 index.json 官方大類股（全部核對 ic.tpex.org.tw 首頁真實標題）
OFFICIAL_CHAIN_SECTOR_MAP = {
    # 半導體 / 電子零組件 / 電腦 / 光電 / 網通
    "D000": ["半導體業"],
    "L000": ["電子零組件業"],        # 印刷電路板
    "J000": ["電子零組件業"],        # 被動元件
    "K000": ["電子零組件業"],        # 連接器
    "F000": ["電腦及週邊設備業"],     # 電腦週邊
    "G000": ["光電業"],              # 平面顯示器
    "H000": ["光電業"],              # 觸控面板
    "A200": ["光電業"],              # ◈LED照明
    "I000": ["通信網路業"],          # 通信網路
    "4100": ["通信網路業"],          # 太空衛星科技
    # AI / 軟體 / 雲端 / 資安 / 電商 / 金融科技
    "5300": ["資訊服務業", "數位雲端", "電腦及週邊設備業"],  # 人工智慧
    "5400": ["數位雲端", "資訊服務業"],                      # 雲端運算
    "5500": ["數位雲端", "資訊服務業"],                      # 資通訊安全
    "5600": ["數位雲端", "資訊服務業"],                      # 大數據
    "5100": ["數位雲端", "資訊服務業"],                      # 區塊鏈
    "5700": ["數位雲端", "光電業"],                          # 體驗科技
    "R000": ["資訊服務業", "數位雲端"],                      # 軟體服務
    "R300": ["數位雲端", "貿易百貨業"],                      # 電子商務
    "5200": ["金融保險業", "數位雲端"],                      # 金融科技
    # 綠能 / 能源 / 風電 / 太陽能 / 電網 / 電動車
    "A100": ["綠能環保", "光電業"],                          # ◈太陽能
    "AB10": ["綠能環保", "油電燃氣業"],                      # ◈汽電共生
    "AB20": ["綠能環保", "電機機械"],                        # ◈風力發電
    "AD10": ["綠能環保", "電機機械", "電器電纜"],            # ◈智慧電網
    "E000": ["綠能環保", "其他電子業"],                      # ◈能源元件
    "A300": ["汽車工業", "電子零組件業"],                    # ◈電動車
    # 生技醫療
    "C100": ["生技醫療業"],          # 製藥
    "C200": ["生技醫療業"],          # 醫療器材
    "C300": ["生技醫療業", "食品工業"],  # 食品生技
    "C400": ["生技醫療業"],          # 再生醫療
    # 電機 / 自動化 / 汽車 / 傳產各大類（完全對齊官網真實代碼）
    "6000": ["電機機械", "其他電子業"],  # 自動化
    "P000": ["電機機械"],            # 電機機械
    "3000": ["汽車工業"],            # 汽車
    "1000": ["水泥工業"],            # 水泥
    "2000": ["造紙工業"],            # 造紙
    "M000": ["食品工業"],            # 食品
    "N000": ["塑膠工業", "化學工業", "橡膠工業"],  # 石化及塑橡膠
    "O000": ["紡織纖維"],            # 紡織
    "Q000": ["鋼鐵工業"],            # 鋼鐵
    "S000": ["建材營造業"],          # 建材營造
    "T000": ["航運業"],              # 交通運輸及航運
    "U000": ["金融保險業"],          # 金融
    "V000": ["貿易百貨業"],          # 貿易百貨
    "W000": ["油電燃氣業"],          # 油電燃氣
    "Y000": ["文化創意業"],          # 文化創意
    "B000": ["觀光餐旅", "運動休閒"],  # 休閒娛樂
    "5800": ["運動休閒"],            # 運動科技
    "X000": ["其他業", "其他電子業"],  # 其他
}

# 特定群組 ID 消歧（避免同大類下重複短名）
GROUP_ID_OVERRIDE = {
    "D400": "晶圓製程設備",
    "D600": "封測製程設備",
    "L700": "PCB製程設備",
}

# 經逐檔核對 index.json 之台股「實戰輪動細分族群」
# 格式: (id, name, primary_sector, extra_sectors, codes)
HOT_THEMES = [
    # --- 半導體材料 / 晶圓 / 製程 ---
    ("HT_WAFER", "矽晶圓/碳化矽襯底", "半導體業", [], ["6488", "5483", "6182", "3532", "3016", "3707", "8028"]),
    ("HT_RECLAIM", "再生晶圓", "半導體業", [], ["8028", "1560", "3583", "5434"]),
    ("HT_TARGET_CHEM", "靶材/半導體特化/光阻", "半導體業", ["化學工業"], ["1785", "4755", "1773", "1727", "4749", "4772", "4770", "1711", "4768"]),
    ("HT_MASK", "光罩/光罩盒/載具", "半導體業", [], ["2338", "3680", "6196", "5434", "3413"]),
    ("HT_COWOS", "CoWoS先進封裝設備", "半導體業", ["其他電子業"], ["3131", "3583", "6187", "6640", "2467", "5443", "8027", "6207", "3413", "6667", "3455"]),
    ("HT_OSAT", "先進封裝/封測龍頭", "半導體業", [], ["3711", "2449", "6239", "8150", "3374", "3264", "3265"]),
    ("HT_PROBE", "探針卡/測試介面", "半導體業", [], ["6223", "6515", "6510", "6683", "6217", "3587", "3289"]),
    ("HT_CLEANROOM", "無塵室/廠務工程", "其他電子業", ["半導體業"], ["2404", "6196", "5536", "6139", "6691", "6667"]),
    ("HT_IP_ASIC", "IC設計IP/ASIC", "半導體業", [], ["3661", "3443", "3529", "3035", "6643", "6531", "6533", "2454"]),
    ("HT_IC_DESIGN", "IC設計/驅動/電源管理", "半導體業", [], ["2379", "3034", "2454", "2458", "8016", "3592", "4961", "5269", "4966", "2436", "3545", "8081", "6138", "6415", "5274", "3227", "6202", "5471", "4919", "2401", "2363", "3041"]),
    ("HT_POWER_SEMI", "功率半導體/二極體", "半導體業", [], ["2481", "5425", "8255", "3675", "8261", "6435", "5299", "3317", "2342", "2302", "3707", "3016"]),
    ("HT_LEADFRAME", "導線架/封測材料", "半導體業", ["電子零組件業"], ["2351", "5285", "6548", "3653", "8070"]),
    ("HT_COMPOUND", "化合物半導體/PA", "半導體業", ["通信網路業"], ["2455", "3105", "8086", "4991", "3016", "3707"]),
    ("HT_DRAM", "DRAM/利基型記憶體", "半導體業", [], ["2408", "2344", "2337", "3006", "6531", "5351"]),
    ("HT_MEM_MOD", "記憶體模組/控制IC", "半導體業", ["電腦及週邊設備業"], ["8299", "3260", "2451", "4967", "5289", "8271", "8088"]),
    # --- PCB / 載板 / 上游材料 ---
    ("HT_FIBER", "玻纖布/玻纖紗", "電子零組件業", ["玻璃陶瓷"], ["1815", "1802", "5475", "5340", "1303"]),
    ("HT_COPPER", "電解銅箔", "電子零組件業", [], ["8358", "4989", "1303", "3388"]),
    ("HT_CCL", "CCL銅箔基板", "電子零組件業", [], ["2383", "6274", "6213", "1303", "8039"]),
    ("HT_ABF", "ABF/BT載板", "電子零組件業", ["半導體業"], ["3037", "8046", "3189", "2313"]),
    ("HT_AI_PCB", "AI伺服器高階PCB", "電子零組件業", [], ["2368", "3044", "2313", "2367", "4958", "6191", "5469", "8155"]),
    ("HT_PCB_EQ", "鑽針/PCB製程設備", "電子零組件業", ["其他電子業"], ["8021", "3093", "3535", "3030", "2467", "3563", "6667", "3498"]),
    # --- AI伺服器 / 高速傳輸 / 散熱 / 電源 ---
    ("HT_CPO", "矽光子/CPO", "通信網路業", ["半導體業"], ["3081", "3363", "3163", "4979", "6442", "4977", "6451", "3450", "4908", "3234"]),
    ("HT_LIQUID", "水冷/液冷散熱", "電腦及週邊設備業", ["電子零組件業"], ["3017", "3324", "3653", "6230", "8996", "2421", "3483", "6805", "2308", "2301"]),
    ("HT_BBU", "BBU備援電池", "電腦及週邊設備業", ["電子零組件業"], ["6781", "3211", "4931", "6558", "3625", "2308", "2301"]),
    ("HT_RACK", "AI伺服器機殼/滑軌", "電腦及週邊設備業", ["電子零組件業"], ["2059", "8210", "3013", "6117", "3693", "6805"]),
    ("HT_AI_ODM", "AI伺服器代工", "電腦及週邊設備業", ["其他電子業"], ["2382", "3231", "6669", "2317", "2356", "2376", "3706", "2324"]),
    ("HT_HS_CONN", "高速連接器/銅纜", "電子零組件業", ["其他電子業"], ["3665", "3533", "3023", "3003", "6197", "3526", "3217", "2392"]),
    # --- 其他台股強輪動次族群 ---
    ("HT_POWER", "重電/變壓器/電網", "電機機械", ["電器電纜"], ["1519", "1503", "1513", "1514", "1504", "1609", "1605", "1608"]),
    ("HT_ROBOT", "機器人/工具機", "電機機械", ["其他電子業"], ["2049", "1590", "2359", "4576", "4562", "4540", "6188", "8234", "2374", "4583", "6215"]),
    ("HT_LEO", "低軌衛星", "通信網路業", ["電子零組件業"], ["2313", "3491", "6285", "2314", "3380", "2383", "6274", "3062", "5388"]),
    ("HT_SHIP_C", "貨櫃航運", "航運業", [], ["2603", "2609", "2615"]),
    ("HT_SHIP_B", "散裝航運", "航運業", [], ["2606", "2637", "2605", "2612", "2617", "5608", "2641"]),
    ("HT_AIR", "航空", "航運業", [], ["2618", "2610", "2646", "6757"]),
    ("HT_IC_DIST", "IC通路/電子通路", "電子通路業", [], ["3702", "3036", "8112", "2347", "3010", "3033", "3028", "6189"]),
]


def clean_group_name(gid: str, raw: str) -> str:
    """自然清理細分名稱，絕不硬截斷造成未閉合括號。"""
    if gid in GROUP_ID_OVERRIDE:
        return GROUP_ID_OVERRIDE[gid]
    s = re.sub(r"\s+", "", raw or "").replace("、", "/")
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
    # 若超過 14 字且含括號舉例「(如...) / (例如...) / (...)」，先移除括號舉例保持語意完整
    if len(s) > 14:
        no_paren = re.sub(r"\([^)]*\)", "", s).strip("/")
        if len(no_paren) >= 2:
            s = no_paren
    # 清理殘留未閉合括號（防呆）
    if "(" in s and ")" not in s:
        s = s.split("(", 1)[0].strip("/")
    return s


def discover_all_official_chains() -> dict[str, str]:
    """從 ic.tpex.org.tw 首頁完整解析所有真實產業鏈代碼與官方名稱。"""
    req = urllib.request.Request(INDEX_URL, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=18) as resp:
        html = resp.read().decode("utf-8", errors="ignore")

    found: dict[str, str] = {}
    for cid, inner in re.findall(
        r'<a[^>]*href=["\']?[^"\']*introduce\.php\?ic=([A-Za-z0-9]+)[^"\']*["\']?[^>]*>(.*?)</a>',
        html,
        re.S,
    ):
        label = re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", inner)).strip()
        label = label.replace("產業鏈", "").replace("簡介", "").lstrip("◈").strip()
        if cid and label and cid not in found:
            found[cid] = label
    for cid, label in re.findall(r'introduce\.php\?ic=([A-Za-z0-9]+)[^>]*>\s*([^<]{1,30})', html):
        label = re.sub(r"\s+", "", label).replace("產業鏈", "").replace("簡介", "").lstrip("◈").strip()
        if cid and label and cid not in found:
            found[cid] = label
    return found


def fetch_chain(chain_id: str, valid_codes: set[str]) -> list[dict]:
    url = f"{BASE}{chain_id}"
    html = ""
    last_err = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=22) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            break
        except Exception as e:
            last_err = e
            time.sleep(0.8 * (attempt + 1))
    else:
        raise last_err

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
        codes = sorted(c for c in set(re.findall(r"company_basic\.php\?stk_code=(\d{4})", body)) if c in valid_codes)
        if not codes:
            continue
        groups.append({
            "id": gid,
            "name": clean_group_name(gid, title),
            "raw_name": title,
            "codes": codes,
        })
    return groups


def add_group_to_sector(sector_map: dict, sector_name: str, gid: str, gname: str, cname: str, codes: list[str], hot: bool = False):
    """同大類下若出現同名稱細產業：若已有 hot 精選族群則保留精選名單，否則合併去重。"""
    lst = sector_map.setdefault(sector_name, [])
    for existing in lst:
        if existing["name"] == gname:
            if existing.get("hot") and not hot:
                return
            if hot and not existing.get("hot"):
                existing["id"] = gid
                existing["chain"] = cname
                existing["codes"] = list(codes)
                existing["hot"] = True
                return
            existing["codes"] = sorted(set(existing["codes"]) | set(codes))
            return
    entry = {
        "id": gid,
        "name": gname,
        "chain": cname,
        "codes": list(codes),
    }
    if hot:
        entry["hot"] = True
    lst.append(entry)


def main():
    out_dir = Path("docs/data") if Path("docs").exists() else Path("artifacts/file_generation/ttl=63d/intermediate/tw-tdx-cloud-planA/docs/data")
    out_dir.mkdir(parents=True, exist_ok=True)

    index_path = out_dir / "index.json"
    idx_data = json.loads(index_path.read_text(encoding="utf-8"))
    valid_codes = {s["code"] for s in idx_data["stocks"]}
    valid_sectors = {s["sector"] for s in idx_data["stocks"] if s.get("sector")}
    print(f"Loaded index.json: {len(valid_codes)} codes, {len(valid_sectors)} official sectors")

    mkt_path = DATA_DIR / "market.json"
    trade_date = ""
    if mkt_path.exists():
        try:
            trade_date = str(json.loads(mkt_path.read_text(encoding="utf-8")).get("date") or "").strip()
        except Exception:
            trade_date = ""
    tw_now = f"{trade_date} 13:30:00" if trade_date else datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
    official_chains = discover_all_official_chains()
    print(f"Discovered {len(official_chains)} official chains from {INDEX_URL}")

    sector_to_groups: dict[str, list[dict]] = {}
    stock_tags: dict[str, list[str]] = {}
    hot_themes_out: list[dict] = []

    # 1. 先寫入實戰輪動細分族群（置頂、精準驗證）
    for tid, tname, primary_sec, extra_secs, raw_codes in HOT_THEMES:
        codes = [c for c in raw_codes if c in valid_codes]
        missing = [c for c in raw_codes if c not in valid_codes]
        assert not missing, f"HOT_THEME {tid} ({tname}) has invalid codes: {missing}"
        target_secs = [primary_sec] + [s for s in extra_secs if s != primary_sec]
        for sec in target_secs:
            assert sec in valid_sectors, f"HOT_THEME {tid} target sector {sec} not in index.json"
            add_group_to_sector(sector_to_groups, sec, tid, tname, "實戰輪動", codes, hot=True)
        for c in codes:
            tags = stock_tags.setdefault(c, [])
            if tname not in tags:
                tags.append(tname)
        hot_themes_out.append({
            "id": tid,
            "name": tname,
            "sector": primary_sec,
            "codes": codes,
        })

    # 2. 再依官網真實 47 條產業鏈抓取底層官方細分
    chains_meta = {}
    for cid, cname in sorted(official_chains.items()):
        target_secs = [s for s in OFFICIAL_CHAIN_SECTOR_MAP.get(cid, ["其他業"]) if s in valid_sectors]
        if not target_secs:
            target_secs = ["其他業"]
        try:
            groups = fetch_chain(cid, valid_codes)
            if not groups:
                print(f"[{cid}] {cname} -> 0 valid groups (skipped)")
                continue
            print(f"[{cid}] {cname} ({', '.join(target_secs)}) -> {len(groups)} groups")
            chains_meta[cid] = {
                "name": cname,
                "sector": target_secs[0],
                "group_count": len(groups),
            }
            for g in groups:
                for sec in target_secs:
                    add_group_to_sector(sector_to_groups, sec, g["id"], g["name"], cname, g["codes"], hot=False)
                for code in g["codes"]:
                    tags = stock_tags.setdefault(code, [])
                    if g["name"] not in tags:
                        tags.append(g["name"])
            time.sleep(0.15)
        except Exception as e:
            print(f"[{cid}] {cname} ERROR: {e}")

    # 2B. 補齊所有尚未被 47 條官網鏈或實戰族群覆蓋的普通股（確保非 ETF 100% 全涵蓋）
    non_etf_stocks = [s for s in idx_data["stocks"] if s.get("market") != "ETF" and s.get("sector") != "ETF"]
    non_etf_codes = {s["code"] for s in non_etf_stocks}
    uncovered_by_sec: dict[str, list[str]] = {}
    for s in non_etf_stocks:
        if s["code"] not in stock_tags:
            uncovered_by_sec.setdefault(s["sector"], []).append(s["code"])

    fallback_name_map = {
        "半導體業": "半導體其他IC/元件",
        "生技醫療業": "生技醫材/新藥其他",
        "居家生活": "居家生活綜合",
        "農業科技業": "農業科技",
        "汽車工業": "汽車零組件其他",
        "運動休閒": "運動製鞋/健身其他",
        "化學工業": "特化/化工其他",
        "塑膠工業": "塑化原料其他",
        "電機機械": "精密機械/電機其他",
        "其他業": "其他綜合產業",
    }
    for sec, codes in sorted(uncovered_by_sec.items()):
        codes = sorted(set(codes))
        fb_name = fallback_name_map.get(sec, f"{sec.replace('業', '')}其他細分")
        fb_id = f"FB_{abs(hash(sec)) % 100000:05d}"
        add_group_to_sector(sector_to_groups, sec, fb_id, fb_name, "全市場補齊", codes, hot=False)
        for c in codes:
            stock_tags.setdefault(c, []).append(fb_name)

    # 排序：實戰輪動細分排最前，其餘依成分股數量由多到少
    for sec, lst in sector_to_groups.items():
        lst.sort(key=lambda x: (0 if x.get("hot") else 1, -len(x["codes"])))

    # 建立全市場去重細分板塊清單（核心實戰板塊優先，其餘依所屬大類與檔數排列）
    all_boards_out = []
    seen_board_names = set()
    for t in hot_themes_out:
        all_boards_out.append({
            "id": t["id"],
            "name": t["name"],
            "sector": t["sector"],
            "codes": t["codes"],
            "hot": True,
        })
        seen_board_names.add(t["name"])
    for sec, lst in sorted(sector_to_groups.items()):
        for g in lst:
            if g["name"] in seen_board_names:
                continue
            seen_board_names.add(g["name"])
            all_boards_out.append({
                "id": g["id"],
                "name": g["name"],
                "sector": sec,
                "codes": g["codes"],
                "hot": False,
            })

    # 3. 嚴格自動化驗收（零錯誤 + 100% 普通股涵蓋才寫檔）
    bad_sectors = [s for s in sector_to_groups if s not in valid_sectors]
    assert not bad_sectors, f"Ghost sectors found: {bad_sectors}"
    bad_names = []
    empty_groups = []
    for sec, lst in sector_to_groups.items():
        for g in lst:
            if "(" in g["name"] and ")" not in g["name"]:
                bad_names.append((sec, g["name"]))
            if not g["codes"]:
                empty_groups.append((sec, g["name"]))
    assert not bad_names, f"Truncated/unclosed names found: {bad_names}"
    assert not empty_groups, f"Empty groups found: {empty_groups}"
    covered_non_etf = non_etf_codes & set(stock_tags.keys())
    still_missing = non_etf_codes - covered_non_etf
    assert not still_missing, f"Uncovered non-ETF stocks remain: {len(still_missing)}"

    coverage = {
        "total_ordinary": len(non_etf_codes),
        "covered_ordinary": len(covered_non_etf),
        "pct": round(len(covered_non_etf) / max(1, len(non_etf_codes)) * 100.0, 2),
        "hot_themes_count": len(hot_themes_out),
        "all_boards_count": len(all_boards_out),
    }

    payload = {
        "updated_at": tw_now,
        "source": "ic.tpex.org.tw + curated_rotation_themes (100% coverage)",
        "coverage": coverage,
        "hot_themes": hot_themes_out,
        "all_boards": all_boards_out,
        "sector_to_groups": sector_to_groups,
        "stock_tags": stock_tags,
        "chains": chains_meta,
    }

    out_path = out_dir / "subsectors.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    total_groups = sum(len(v) for v in sector_to_groups.values())
    print(f"\n✅ Verified & Saved {out_path} ({out_path.stat().st_size:,} bytes)")
    print(f"Coverage: {coverage['covered_ordinary']}/{coverage['total_ordinary']} ({coverage['pct']}%) | Hot themes: {len(hot_themes_out)} | All boards: {len(all_boards_out)} | Official chains: {len(chains_meta)} | Mapped sectors: {len(sector_to_groups)}")


if __name__ == "__main__":
    main()
