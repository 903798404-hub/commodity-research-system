"""Sugar desk. All feed reads are local and independent of the collectors."""
from datetime import date, datetime, timedelta
import os
from pathlib import Path

import pandas as pd
import streamlit as st

from agri_research_agent.application.sugar_spreads import (
    DATA_PATH, RAW_PAIRS, PREMIUM_PAIRS, load_quotes, resolve_server_quotes, spread_history,
)
from agri_research_agent.monitoring.catalog import SUGAR_SUMMARY
from agri_research_agent.monitoring.freshness import QUIET, SHANGHAI
from agri_research_agent.positions.workspace import data_root, validate_domain
from agri_research_agent.sugar_positions.model import MARKETS, foreign_metrics
from agri_research_agent.sugar_positions.storage import read_snapshot
from agri_research_agent.sugar_research import checks_calendar, load_snapshot
from navigation import NAVIGATION_GROUPS
from page_monitor_page import STATUS_LABELS, load_report
from ui_theme import render_workspace_page_link


def market_changes(data, today):
    source = resolve_server_quotes(data).get("foreign", data / DATA_PATH)
    quotes = load_quotes(source, as_of=today)
    for premium, pairs in [(False, RAW_PAIRS), (True, PREMIUM_PAIRS)]:
        points = [point for months in pairs.values() for point in
                  spread_history(quotes, *months, premium=premium, price_type="settlement")]
        if not points:
            continue
        last = min(points, key=lambda p: (-p.trade_date.toordinal(), p.delivery_month))
        earlier = [p for p in points if p.trade_date < last.trade_date
                   and (p.left.contract, p.right.contract, p.left.provider)
                   == (last.left.contract, last.right.contract, last.left.provider)]
        prev = max(earlier, key=lambda p: p.trade_date, default=None)
        yield ("伦敦升水" if premium else "纽约月差", f"{last.value:,.2f}",
               f"{last.value-prev.value:+,.2f}" if prev else None,
               f"{last.left.contract} − {last.right.contract} · " +
               ("美元/吨" if premium else "美分/磅"), last.trade_date, prev.trade_date if prev else None)


def money_changes(project):
    snap = validate_domain(read_snapshot(data_root(project, "sugar")), project, "sugar")
    points = foreign_metrics(snap["foreign"])
    for market, label in MARKETS.items():
        rows = [r for r in points if r["market"] == market and r["group"] == "managed_money"
                and r["report_type"] == "futures_only" and r["net"] is not None]
        if rows:
            last = rows[-1]
            delta = last["net_change"]
            yield (label, f"{last['net']:,}", f"{delta:+,}" if delta is not None else None,
                   "基金净仓 · 纯期货 · 手", last["report_date"], last["previous_date"])


def market_panel(project, data, today):
    cards = []
    for source, name in ((market_changes(data, today), "外盘结算"), (money_changes(project), "基金持仓")):
        try:
            cards.extend(source)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            st.caption(name + "未取得可核验的快照。")
    if cards:
        for col, (name, price, change, note, day, prev) in zip(st.columns(len(cards)), cards):
            with col, st.container(border=True):
                st.metric(name, price, delta=change, delta_color="off")
                st.caption(note)
                st.caption(str(day) + (" 较 " + str(prev) if prev else ""))
        st.caption("价差采用相同合约、同交易日两腿结算价。持仓按报告统计日展示。")


def brief(item):
    points = item["points"]
    idx = next(i for i in reversed(range(len(points))) if points[i]["value"] is not None)
    last = points[idx]
    current = date.fromisoformat(last["date"])

    def delta(prior):
        if prior is None or prior.get("season") != last.get("season") or prior.get("value") is None:
            return None
        return round(last["value"] - prior["value"], 4)

    week = (current - timedelta(days=7)).isoformat()
    prior = points[idx-1] if idx else None
    year_ago = current.replace(year=current.year-1) if (current.month, current.day) != (2, 29) else None
    history = [p for p in points[:idx] if p.get("value") is not None
               and current.year-5 <= int(p["date"][:4]) < current.year and p["date"][5:] == last["date"][5:]]
    last_year = next((p["value"] for p in history if year_ago and p["date"] == year_ago.isoformat()), None)
    return {"国家": item["group"], "指标": item["label"], "统计日": last["date"],
            "数值": round(last["value"], 4), "单位": item["unit"],
            "较上期": delta(prior), "上期": prior["date"] if prior else None,
            "较7日前": delta(next((r for r in reversed(points) if r["date"] == week), None)),
            "同比差": round(last["value"]-last_year, 4) if last_year is not None else None,
            "前5年同日均值": round(sum(p["value"] for p in history)/len(history), 4) if history else None,
            "同日样本数": len(history), "发布日": last.get("published"), "来源": item["source"], "榨季": last.get("season"),
            "待补": points[-1]["date"] if idx != len(points)-1 else None}


def desk(snapshot):
    rows = [brief(s) for s in snapshot["series"]]
    frame = pd.DataFrame(rows).sort_values(["统计日", "国家"], ascending=[False, True])
    country = st.radio("研究范围", ["全部", "中国", "巴西", "印度", "泰国"], horizontal=True)
    if country != "全部":
        frame = frame[frame["国家"] == country]
    st.subheader("分国最新观测")
    st.caption("按实际数据日排序。较上期指相邻记录，周变化只比较恰好 7 天前的同口径记录。同比和前 5 年均值用同月同日有效值。比例差以百分点计。")
    st.dataframe(frame, hide_index=True, width="stretch", height=380)
    items = [s for s in snapshot["series"] if country in ("全部", s["group"])]
    if not items:
        return
    index = st.selectbox("追溯历史", range(len(items)), format_func=lambda i: items[i]["label"])
    item = items[index]
    hist = pd.DataFrame(item["points"]).rename(columns={
        "date": "日期", "value": "数值", "season": "榨季", "published": "发布日"})
    st.caption(item["source"] + " · " + item["unit"])
    st.dataframe(hist.iloc[::-1], hide_index=True, width="stretch", height=235)
    st.download_button("导出本项历史", hist.to_csv(index=False).encode("utf-8-sig"),
                       file_name=item["id"]+".csv", mime="text/csv")


def server_status(data, only_todo):
    try:
        report, stale = load_report(data / "update_status/page_monitor.json")
    except (OSError, ValueError, KeyError, TypeError):
        st.warning("未取得有效网站监测回执，不能据此判断更新状态。")
        return {}
    stamp = datetime.fromisoformat(report["checked_at"].replace("Z", "+00:00")).astimezone(SHANGHAI)
    st.caption("网站上次核查 · " + stamp.strftime("%Y-%m-%d %H:%M 北京时间"))
    if stale:
        st.warning("该回执已超过 60 分钟，状态需重新核对。")
    rows = [r for r in report["rows"] if r["identity"] in SUGAR_SUMMARY or
            r["identity"] in {"guangxi", "yunnan", "thailand", "weather_IND_SUGARCANE"}]
    show = [r for r in rows if not only_todo or r["status"] not in QUIET]
    if show:
        st.dataframe([{"项目": r["label"], "实际截止": r["actual_date"],
                       "状态": STATUS_LABELS[r["status"]], "原因": r["reason"]} for r in show],
                     hide_index=True, width="stretch")
    elif not stale:
        st.caption("网站监测未列出待处理项目。")
    return {} if stale else {r["identity"]: r["actual_date"] for r in rows}


def todo(snapshot, cutoff, today):
    st.subheader("本地数据核对")
    todos = []
    for s in snapshot["series"]:
        entry = brief(s)
        if entry["待补"]:
            todos.append((s["label"], entry["待补"], "该期缺值", "最近有效期 " + entry["统计日"]))
        if s["id"] in ("cn_cofco", "cn_citic", "cn_goldman") and cutoff.get("positions_SR"):
            server = cutoff["positions_SR"]
            if entry["统计日"] != server:
                todos.append((s["label"], entry["统计日"], "与网站 SR 截止不同", "网站品种日 " + server))
        if s["id"] == "brazil_unica_sugar_cum_mt" and (today-date.fromisoformat(entry["统计日"])).days > 31:
            todos.append(("UNICA 中南部产糖", entry["统计日"], "核实后续半月报告", "本地表间隔超过一个月"))
        if "czapp" in s["id"].lower() and (today-date.fromisoformat(entry["统计日"])).days > 7:
            todos.append((s["label"], entry["统计日"], "独立核查原图", "无固定发布日期，不能凭 CEPEA 推断"))
    vhp = snapshot["vhp"]
    latest = max(r["date"] for r in vhp)
    from agri_research_agent.sugar_import_profit.model import default_mapping, month_periods
    from agri_research_agent.sugar_import_profit.prefill import build_candidates
    periods = month_periods(date.fromisoformat(latest))
    candidates = build_candidates([r for r in vhp if r["date"] == latest], periods, latest,
                                  [dict(period=p, ice_contract=default_mapping(p)[0]) for p in periods])
    for row in candidates:
        if not row["eligible"]:
            todos.append(("巴西 VHP · " + row["shipment"], latest, "不自动套用", row["reason"]))
    if todos:
        st.dataframe(pd.DataFrame(todos, columns=["项目", "日期", "状态", "核对事项"]),
                     hide_index=True, width="stretch")
    st.caption("网站只能核对已送达的快照。电脑离线期间或工作簿尚未送达时，无法判定本地是否已有新版。")
    with st.expander("核对全部同步系列"):
        st.dataframe([brief(s) for s in snapshot["series"]], hide_index=True, width="stretch")


def calendar(snapshot, today):
    st.subheader("白糖事件日历")
    days = st.radio("核查范围", (7, 14, 30), format_func=lambda x: f"未来 {x} 天", horizontal=True, index=1)
    items = checks_calendar(today, days, snapshot["events"])
    region = st.selectbox("国家或地区", ["全部", *sorted({row[1] for row in items})])
    st.caption("核查按北京时间安排，计划发布日按原来源当地日期列示。预计窗口与定档均需核实实际发布。")
    st.dataframe(pd.DataFrame([r[1:] for r in items if region in ("全部", r[1])],
                 columns=["国家", "事项", "性质", "核查时间或窗口", "计划发布日"]),
                 hide_index=True, width="stretch", height=440)


def render_sugar_research(project_root, *, workspace_page=None):
    today = datetime.now(SHANGHAI).date()
    data = Path(os.environ.get("PUBLIC_MARKET_DATA_RUNTIME_ROOT") or project_root / "01_data")
    st.title("白糖研究")
    view = st.radio("白糖研究栏目", ["今日变化", "更新待办", "事件日历", "巴西基本面"],
                    horizontal=True, label_visibility="collapsed", key="sugar_desk_view")
    if view == "今日变化":
        market_panel(project_root, data, today)
        with st.expander("直接进入研究工具"):
            for item in next(g for g in NAVIGATION_GROUPS if g.title == "白糖").items:
                if item.key != "sugar_research":
                    render_workspace_page_link(item, label=item.label, workspace_page=workspace_page)
    if view == "更新待办":
        only_todo = st.checkbox("只看网站待处理项目", value=True)
        cutoff = server_status(data, only_todo)
    try:
        snapshot = load_snapshot()
    except ValueError:
        st.error("本地研究快照未通过校验，已暂停展示。")
        return
    if not snapshot:
        st.info("尚未收到正式研究数据。")
        return
    generated = datetime.fromisoformat(snapshot["generated_at"]).astimezone(SHANGHAI)
    st.caption(f"本地快照 · {generated:%Y-%m-%d %H:%M} 北京时间 · {len(snapshot['series'])} 个系列 · 统计日逐项列示")
    if (today-generated.date()).days > 1:
        st.warning("快照已有超过一个自然日未变化，请核对同步回执。")
    if view == "今日变化":
        desk(snapshot)
    elif view == "事件日历":
        calendar(snapshot, today)
    elif view == "更新待办":
        todo(snapshot, cutoff, today)
    else:
        from sugar_brazil_panel import render_brazil
        render_brazil(snapshot)
