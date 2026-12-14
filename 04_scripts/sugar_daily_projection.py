"""Column allowlist for local daily research; never copy a row or worksheet."""
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
import re

from openpyxl import load_workbook


def _iso(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?", value.strip()):
        return datetime.fromisoformat(value.strip()).date().isoformat()
    return None


def table(path, name, start, headers):
    wb = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        rows = wb[name].iter_rows(min_row=start, values_only=True)
        header = next(rows)
        for i, label in headers.items():
            if " ".join(str(header[i]).split()) != label:
                raise ValueError(f"{name} 第{i + 1}列含义变化")
        return [r for r in rows if _iso(r[0])]
    finally:
        wb.close()


def vhp_rows(rows):
    dates = {}
    for row in rows:
        note = str(row[6] or "")
        match = re.search(r"报价日(\d{4}-\d\d-\d\d).*?文华综合(?:发布)?(\d{4}-\d\d-\d\d)", note)
        if match and "发布" in note and match[2] >= match[1]:
            dates[match[1]] = match[2]
    result = [dict(date=_iso(r[0]), shipment=str(r[1]), quote=r[2], ice_month=r[4],
                   published=dates.get(_iso(r[0]))) for r in rows]
    return sorted(result, key=lambda r: (r["date"], r["shipment"]))


def daily(root: Path):
    folder = root / "09-日度更新"
    result = []
    now = datetime.now(timezone(timedelta(hours=8))).date()

    def add(rows, group, source, spec, published=None):
        for i, (sid, name, unit) in spec.items():
            pts = []
            for r in rows:
                if date.fromisoformat(_iso(r[0])) > now:
                    if r[i] is not None:
                        raise ValueError(f"{name} 存在未来观测")
                    continue
                pt = dict(date=_iso(r[0]), value=r[i])
                if published:
                    pt["published"] = _iso(r[published])
                pts.append(pt)
            result.append(dict(id=sid, label=name, group=group, source=source, unit=unit,
                               points=sorted(pts, key=lambda p: p["date"])))

    quotes = folder / "巴西与泰国原糖基差.xlsx"
    vhp = vhp_rows(table(quotes, "巴西VHP基差", 5,
                         {0: "报价日期", 1: "装船期", 2: "卖价", 4: "ICE基准合约年月"}))
    refs = table(quotes, "日度来源", 4, {0: "数据日期", 1: "产地", 2: "原糖升贴水（美分/磅）",
                                       3: "发布日期（北京时间）"})
    for origin, code in (("巴西", "br"), ("泰国", "th")):
        add([r for r in refs if r[1] == origin], origin, "沐甜日度参考",
            {2: (code + "_msweet", origin + "原糖升贴水", "美分/磅")}, 3)
    add(table(folder / "04-印度出口价格.xlsx", "原糖等价与价差", 30,
              {0: "日期", 1: "马邦 S/30 卢比/100公斤", 5: "原糖等价 美分/磅", 6: "等价价 − No.11 美分/磅"}),
        "印度", "印度出口价格·原糖等价", {
            1: ("india_s30", "马邦 S/30", "卢比/100公斤"),
            5: ("india_raw", "印度原糖等价", "美分/磅"),
            6: ("india_parity", "印度原糖等价 − No.11", "美分/磅")})
    factory = folder / "中国糖厂价格.xlsx"
    add(table(factory, "中粮加工糖历史", 25, {0: "报价日期", 1: "中粮漳州", 2: "中粮唐山", 3: "中粮辽宁"}),
        "中国", "钢联及沐甜", {1: ("cn_zhangzhou", "中粮漳州", "元/吨"),
                                2: ("cn_tangshan", "中粮唐山", "元/吨"),
                                3: ("cn_liaoning", "中粮辽宁", "元/吨")})
    add(table(factory, "漳州与巴西进口成本", 25, {0: "报价日期", 2: "巴西配额内成本", 3: "巴西配额外成本",
                                               4: "配额内进口利润", 5: "配额外进口利润", 8: "成本发布日期"}),
        "中国", "漳州现货与泛糖同日测算", {2: ("cn_cost_in", "巴西配额内成本", "元/吨"),
                                       3: ("cn_cost_out", "巴西配额外成本", "元/吨"),
                                       4: ("cn_margin_in", "漳州配额内价差", "元/吨"),
                                       5: ("cn_margin_out", "漳州配额外价差", "元/吨")}, 8)
    positions = folder / "白糖持仓_当日版.xlsx"
    seats = table(positions, "日期与净仓底稿", 4, {0: "交易日", 7: "中粮官方净仓", 16: "高盛官方净仓"})
    for idx, code, label in [(7, "cofco", "中粮"), (16, "goldman", "高盛")]:
        add([r for r in seats if r[idx + 1] == "品种·代客"], "中国", "郑商所品种排名",
            {idx: ("cn_" + code, label + "代客榜内净仓", "手")})
    add(table(positions, "中信白糖持仓", 2, {19: "总净仓"}),
        "中国", "郑商所品种汇总", {19: ("cn_citic", "中信榜内净仓", "手")})
    return result, vhp
