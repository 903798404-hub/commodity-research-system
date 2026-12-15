"""Brazil/Thailand sugar import profits with dated market archives and late quote input."""
from __future__ import annotations
from datetime import date
import json
import sqlite3
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from computation_cache import cache_computation
from agri_research_agent.sugar_import_profit.model import COUNTRIES, LABELS, today, ice_quote, historical_input
from agri_research_agent.sugar_import_profit.runtime import storage_context
from agri_research_agent.sugar_import_profit.store import Store


@st.cache_data(show_spinner=False, max_entries=4)
def _cached_freight(root, identity):
    from agri_research_agent.sugar_import_profit.freight import load_freight
    return load_freight(root)


def _public_freight(root):
    """Read the sealed source once per artifact change, with no page-time downloads."""
    pointer = root / 'current.json'
    if not pointer.exists(): return []
    from pathlib import Path
    if pointer.stat().st_size > 16384: raise ValueError('泛糖运费索引无效')
    manifest = json.loads(pointer.read_text(encoding='utf-8'))
    if not isinstance(manifest, dict): raise ValueError('泛糖运费索引无效')
    name = manifest.get('file')
    if not isinstance(name, str) or Path(name).name != name: raise ValueError('泛糖运费文件名无效')
    target = root / name
    stat = target.stat()
    return _cached_freight(root, (pointer.read_bytes(), stat.st_mtime_ns, stat.st_size))


def _freight_source(row):
    origin = row.get('freight_origin') or {}
    kind = origin.get('kind', 'missing' if row.get('freight') is None else 'manual')
    source = (origin.get('sources') or [{}])[0]
    label = {'missing':'缺失', 'manual':'人工', 'hisugar_reference':'泛糖公开参考'}[kind]
    if origin.get('basis') == 'last_known_freight':
        label = '沿用泛糖公开参考' if origin['source_kind'] == 'hisugar_reference' else '沿用人工报价'
    return dict(运费来源=label,
        运费原始日期=origin.get('quote_date', ''), 运费来源链接=source.get('article_url', ''),
        运费原图校验值=source.get('image_sha256', ''))


def monthly_table(rows):
    return pd.DataFrame([dict(船期=r['period'], 原糖合约=r['ice_contract'],
        原糖价格=r['ice'], 原糖口径=r.get('ice_price_kind', ''), 原糖价格日期=r.get('ice_quote_date', ''),
        升贴水=r['quote'], 海运费=r['freight'], 汇率=r['fx'], 汇率口径=r.get('fx_kind', ''), 汇率日期=r.get('fx_quote_date', ''),
        郑糖合约=r['sr_contract'], 郑糖价格=r['sr'], 郑糖口径=r.get('sr_price_kind', ''), 郑糖日期=r.get('sr_quote_date', ''), 配额内成本=r['cost_in'],
        配额外成本=r['cost_out'], 配额内进口利润=r['margin_in'], 配额外进口利润=r['margin_out'])
        for r in rows]).rename(columns={'原糖价格':'原糖（美分/磅）', '升贴水':'升贴水（美分/磅）',
        '海运费':'海运费（美元/吨）', '郑糖价格':'郑糖（元/吨）'})


def monthly_html(rows, country='巴西', day=''):
    from html import escape
    from pathlib import Path
    from soybean_margin_page import _cell
    css = (Path(__file__).parent / 'soybean_margin_assets/tables.css').read_text(encoding='utf-8')
    frame = monthly_table(rows).drop(columns=['原糖口径', '汇率口径', '汇率日期', '郑糖日期'])
    for i, r in enumerate(rows):
        if r.get('settlement_url'):
            frame.at[i, '原糖价格日期'] += ' · Czapp 结算价'
    result = f'<style>{css}</style><section class="panel"><header>中国进口白糖盘面利润 · {escape(country)}<small>{escape(str(day))} · 元/吨</small></header><div class="scroll"><table class="terminal-table"><thead><tr>'
    result += ''.join('<th>' + escape(c) + '</th>' for c in frame.columns) + '</tr></thead><tbody>'
    for row in frame.to_dict('records'):
        cells = []
        for key, value in row.items():
            if isinstance(value, str): text = escape(value)
            elif key == '汇率': text = f'{value:.4f}' if value is not None and pd.notna(value) else '—'
            else: text = _cell(value, profit='利润' in key)
            cells.append('<td>' + text + '</td>')
        result += '<tr>' + ''.join(cells) + '</tr>'
    return result + '</tbody></table></div><footer>原糖与升贴水：美分/磅；海运费：美元/吨；成本、利润：元/吨。进口利润 = 对应郑糖合约价格 − 进口加工后成本。<br>原糖最新价不可用时采用同一合约最近7天已收盘日线，实际交易日见“原糖价格日期”；收盘价不代表实时价格。若归档无原糖价格，仅用对应交易日、同合约的 Czapp 结算价补算，并在日期旁标注。<br>保险、利息、手续费、税率与加工费见下方固定参数；缺少报价或具体合约行情时留空。</footer></section>'


def _freight_grid(rows):
    observed = pd.DataFrame([dict(date=r['date'], freight_usd_per_tonne=r['freight_usd_per_tonne'],
        published_at=r['sources'][0]['published_at'], article_url=r['sources'][0]['article_url'],
        image_url=r['sources'][0]['image_url'], image_sha256=r['sources'][0]['image_sha256']) for r in rows])
    return pd.DataFrame({'date': pd.date_range(rows[0]['date'], today()).strftime('%Y-%m-%d')}).merge(observed, on='date', how='left')


def _freight_history(rows):
    """Original daily reference observations, separate from calculated profit history."""
    st.subheader('泛糖公开运费历史 · 巴西')
    st.caption('泛糖测算采用运费，单位美元/吨；不是SYCAC00或逐月船期成交报价。没有原始数值的日期留空，不用利润反推运费。')
    if not rows:
        st.info('尚无已交付的公开运费历史；可继续手工录入。')
        return
    grid = _freight_grid(rows)
    from agri_research_agent.shared.chart_style import CURRENT_YEAR_COLOR, GRID_COLOR
    chart = go.Figure(go.Scatter(x=grid.date, y=grid.freight_usd_per_tonne, mode='lines+markers',
        connectgaps=False, line=dict(color=CURRENT_YEAR_COLOR, width=2)))
    chart.update_layout(height=300, yaxis_title='美元/吨', plot_bgcolor='white',
        xaxis=dict(gridcolor=GRID_COLOR), yaxis=dict(gridcolor=GRID_COLOR), margin=dict(l=30,r=10,t=10,b=30))
    st.plotly_chart(chart, width='stretch', key='sugar-public-freight-history')
    st.caption(f"已取得{len(rows)}个原始日期，范围{rows[0]['date']}—{rows[-1]['date']}；日历中的空白不表示零运费。")
    st.dataframe(grid.sort_values('date', ascending=False), hide_index=True, width='stretch')
    st.download_button('导出泛糖公开运费历史（含空白日期及来源）', _csv(grid), 'hisugar-freight-history.csv', 'text/csv', key='sugar-public-freight-export')


def _monthly(store, enabled, freight_root=None):
    import hashlib
    from agri_research_agent.sugar_import_profit.store import packed
    from agri_research_agent.sugar_import_profit.model import (
        RESEARCH_VERSION, RESEARCH_PARAMETERS, QUOTE_MODES, month_periods, default_mapping,
        monthly_rows, validate_monthly)
    from agri_research_agent.sugar_import_profit.freight import latest_reference, freight_default, provenance
    try:
        public_freight = _public_freight(freight_root) if freight_root else []
    except (OSError, ValueError, KeyError, TypeError) as exc:
        st.warning('公开运费暂不可用，手工测算仍可使用：' + str(exc))
        public_freight = []
    st.caption('未来12个月船期 · 当月表示次年同月 · 原糖和郑糖按具体合约取价')
    controls = st.columns([1, 2])
    country = controls[0].radio('产地', COUNTRIES, horizontal=True, key='sugar-month-country')
    day = controls[1].date_input('报价所属日期（可补录历史）', date.fromisoformat(today()), max_value=date.fromisoformat(today()), key='sugar-month-day')
    st.caption('每日北京时间15:15先保存行情，再补录该日升贴水。晚收到的报价选择其所属日期，匹配该日归档；本次录入日期为' + today() + '。')
    st.caption('汇率同大豆自动选择：近1—2个月用即期，3个月起用对应期限远期；标准期限之间插值，不外推，缺少对应汇率时留空。')
    reference = latest_reference(public_freight, day.isoformat(), country)
    st.caption('海运费沿用最近报价，无需每天重填；人工修改或主动清空优先。沿用值为测算假设，原始运费历史仍保留真实日期和空白。')
    if reference:
        st.caption(f"最近泛糖公开参考：{reference['date']}，{reference['freight_usd_per_tonne']:g}美元/吨；无人工报价时作为各船期统一测算参考。")
        st.markdown('[查看原始来源](' + reference['sources'][0]['article_url'] + ')')
    elif country == '巴西':
        st.caption('该日期之前尚无泛糖公开运费；无已保存人工报价时留空。')
    with st.expander('查看泛糖公开运费历史与来源'):
        _freight_history(public_freight)
    key = f'sugar-month:{country}:{day}'
    records = store.monthly_records()
    current = next((r for r in records if r['payload']['date'] == day.isoformat() and r['payload']['country'] == country and r['payload']['schema_version'] == RESEARCH_VERSION), None)
    archived = store.daily_market(day)
    if st.button('重新载入月份记录', key=key + ':reload'):
        for name in list(st.session_state):
            if name.startswith(key + ':') and name != key + ':reload': del st.session_state[name]
        st.rerun()
    if key + ':initial' not in st.session_state:
        defaults = {p: freight_default(public_freight, records, day.isoformat(), country, p) for p in month_periods(day)} if current is None else {}
        payload = current['payload'] if current and current['payload']['schema_version'] == RESEARCH_VERSION else dict(schema_version=RESEARCH_VERSION, date=day.isoformat(), country=country,
            quote_mode=QUOTE_MODES[0], source='人工录入升贴水及海运费', parameters=dict(next((r['payload']['parameters'] for r in records if r['payload']['country'] == country and r['payload']['schema_version'] == RESEARCH_VERSION and r['payload']['date'] < day.isoformat()), RESEARCH_PARAMETERS)), market=None,
            quotes=[dict(period=p, ice_contract=default_mapping(p)[0], sr_contract=default_mapping(p)[1],
                         quote=None, freight=defaults[p][0], freight_origin=defaults[p][1],
                         insurance=None, rizhao=None, rizhao_date='') for p in month_periods(day)])
        st.session_state[key + ':initial'] = payload
        st.session_state[key + ':version'] = current['version'] if current else None
        st.session_state[key + ':market'] = payload['market']
        if payload['market'] is None and historical_input(payload) is None and archived is not None:
            st.session_state[key + ':market'] = archived['payload']
            st.session_state[key + ':archive-version'] = archived['version']
        elif payload['market'] is not None and payload['market'].get('archive_policy'):
            reference = payload.get('market_archive_version')
            st.session_state[key + ':archive-version'] = (reference if reference is not None else
                hashlib.sha256(packed(payload['market']).encode('utf-8')).hexdigest())
    initial = st.session_state[key + ':initial']
    fields = dict(period='船期', quote='升贴水（美分/磅）', freight='海运费（美元/吨）', ice_contract='ICE合约', sr_contract='郑糖合约')
    mode = QUOTE_MODES[0]
    with st.expander('录入升贴水和海运费'):
        st.caption('升贴水按日报价填写；海运费只在有新报价时修改并保存，后续日期自动沿用。平水填0，无依据留空。')
        freight_values = [r.get('freight') for r in initial['quotes']]
        uniform_default = freight_values[0] if all(v == freight_values[0] for v in freight_values) else None
        uniform_freight = st.number_input('统一海运费（美元/吨）', min_value=0.,
            value=float(uniform_default) if uniform_default is not None else None,
            format='%.4f', key=key + ':uniform-freight')
        apply_uniform = st.button('应用到全部12个月', key=key + ':apply-uniform-freight',
                                  disabled=uniform_freight is None)
        st.caption('运费相同填一次即可；应用后仍可逐月微调，确认后点击“保存当日报价与测算”。')
        st.dataframe(pd.DataFrame([dict(船期=r['period'], **_freight_source(r)) for r in initial['quotes']]),
                     hide_index=True, width='stretch')
        st.caption('巴西按船期加2个月匹配首个郑糖1/5/9月：1月→5月；ICE取船期后首个3/5/7/10月合约：1月→3月。此为研究映射，可修改。')
        editor_generation = st.session_state.get(key + ':editor-generation', 0)
        editor_key = key + ':editor' + (f':{editor_generation}' if editor_generation else '')
        edited = st.data_editor(pd.DataFrame(initial['quotes'])[['period', 'quote', 'freight', 'ice_contract', 'sr_contract']].sort_values('period').rename(columns=fields),
            hide_index=True, disabled=['船期'], num_rows='fixed', height=460, key=editor_key,
            column_config={name: st.column_config.NumberColumn(name, min_value=0. if field == 'freight' else None, format='%.4f')
                           for field, name in fields.items() if field in ('quote', 'freight')})
    quotes = edited.rename(columns={v: k for k, v in fields.items()}).astype(object).where(pd.notna(edited.rename(columns={v: k for k, v in fields.items()})), None).to_dict('records')
    initial_quotes = {r['period']: r for r in initial['quotes']}
    for r in quotes:
        old = initial_quotes[r['period']]
        if r['freight'] is None:
            r['freight_origin'] = (dict(kind='missing', explicit_clear=True, quote_date=day.isoformat())
                if old.get('freight') is not None else old.get('freight_origin') or provenance(None, None))
        elif r['freight'] == old.get('freight'):
            r['freight_origin'] = old.get('freight_origin') or provenance(None, r['freight'])
        else:
            r['freight_origin'] = provenance(None, r['freight'], day.isoformat())
        r.update(insurance=None, rizhao=None, rizhao_date='')
    if country == '巴西':
        from agri_research_agent.sugar_import_profit.prefill import (
            SOURCE, apply_prefill, build_candidates, load_vhp_rows, quote_dates)
        try:
            vhp_rows = load_vhp_rows()
        except (ValueError, TypeError, KeyError) as exc:
            vhp_rows = []
            st.warning('文华VHP报价暂不可用：' + str(exc))
        dates = quote_dates(vhp_rows)
        if dates:
            st.caption(f"文华 VHP 最新报价日 {dates[0]}，切换到相同测算日可核对预填。")
        if day.isoformat() in dates:
            # The source quote date is bound to the selected measurement day;
            # never let a user apply another day's quote to this session.
            current_vhp = [r for r in vhp_rows if r["date"] == day.isoformat()]
            candidates = build_candidates(current_vhp, month_periods(day), day.isoformat(), quotes)
            st.caption('报价日严格对应当前测算日；来源：' + SOURCE + '；仅可预填未来12个月船期。预填只改当前会话，不自动保存；海运费不变。')
            display = pd.DataFrame([dict(船期=c['shipment'], 卖价=c['quote'],
                文华ICE挂靠合约=c['source_ice_contract'] or '缺值', 系统默认ICE合约=c['default_ice_contract'] or '不适用',
                当前实际ICE合约=c['actual_ice_contract'] or '缺值',
                合约差异=('一致' if c['contract_match'] else '不一致'), 状态=('可预填' if c['eligible'] else c['reason']),
                报价日=c['source_date'], 发布日=c['published'] or '') for c in candidates])
            st.dataframe(display, hide_index=True, width='stretch')
            blanks = [c['period'] for c in candidates if c['eligible'] and c.get('existing_quote') is None]
            chosen = st.multiselect('确认预填空白船期（逐项选择）', blanks, key=key + ':vhp-blank')
            conflicts = [c for c in candidates if c.get('existing_quote') is not None and c['contract_match']]
            confirmed_conflicts = []
            for c in conflicts:
                if st.checkbox(f"保留人工报价并确认冲突：{c['period']}（原 {c['existing_quote']} / 文华 {c['quote']}）",
                               key=key + ':vhp-conflict:' + c['period']):
                    confirmed_conflicts.append(c['period'])
            if st.button('确认VHP预填（仅会话，不保存）', key=key + ':vhp-apply', disabled=not chosen):
                staged, audit = apply_prefill(quotes, candidates, chosen, confirmed_conflicts, day.isoformat())
                staged_payload = dict(initial, quotes=staged)
                staged_payload['vhp_prefill_audit'] = audit
                from agri_research_agent.sugar_import_profit.prefill import append_source_notes
                try:
                    staged_payload['source'] = append_source_notes(st.session_state.get(key + ':source', initial.get('source')), audit)
                    st.session_state[key + ':source'] = staged_payload['source']
                except ValueError as exc:
                    st.warning(str(exc))
                    return
                st.session_state[key + ':initial'] = staged_payload
                st.session_state[key + ':editor-generation'] = editor_generation + 1
                st.rerun()
    params = dict(initial['parameters'])
    with st.expander('固定参数与计算公式（可修改）'):
        st.caption('按你提供的参考图设定，不需每日重复填写；每次保存同时保留参数。税费为研究假设。')
        st.markdown('FOB =（原糖价格 + 升贴水）×22.046；CIF = [FOB×(1+保险费率)+海运费]×汇率。\n\n成本 = CIF×(1+关税)×(1+增值税)×(1+损耗)×(1+银行手续费率)×(1+代理费率)×旋光度系数 + 利息劳务费 + 加工费 + 其他费用。')
        columns = st.columns(3)
        for i, (field, value) in enumerate(params.items()):
            if field == 'loss_mode':
                params[field] = st.selectbox('损耗口径', ('成本加成', '实际损耗'), index=0 if value == '成本加成' else 1, key=key + ':loss-mode')
            else:
                percent = field in ('tariff_in', 'tariff_out', 'vat', 'loss', 'insurance_rate', 'bank_rate', 'agency_rate')
                v = columns[i % 3].number_input(('加工及国内运杂费' if field == 'processing' else LABELS[field]) + ('（%）' if percent else ''), value=float(value) * (100 if percent else 1), min_value=0., format='%.6f', key=key + ':' + field)
                params[field] = v / 100 if percent else v
        st.session_state.setdefault(key + ':source', initial['source'])
        source = st.text_area('报价备注（选填）', key=key + ':source')
    payload = dict(schema_version=RESEARCH_VERSION, date=day.isoformat(), country=country, quote_mode=mode,
                   source=source or '人工录入升贴水及海运费', parameters=params, quotes=quotes, market=st.session_state[key + ':market'])
    if initial.get('historical_market') is not None and payload['market'] is None:
        payload['historical_market'] = initial['historical_market']
    if initial.get('historical_cfets_market') is not None and payload['market'] is None:
        payload['historical_cfets_market'] = initial['historical_cfets_market']
    if initial.get('fx_override') is not None:
        payload['fx_override'] = initial['fx_override']
    if st.session_state.get(key + ':archive-version') is not None:
        payload['market_archive_version'] = st.session_state[key + ':archive-version']
    elif initial.get('market_archive_version') is not None:
        payload['market_archive_version'] = initial['market_archive_version']
    # Validate edits before calculating or saving; page actions never fetch market data.
    try:
        validate_monthly(dict(payload, source=source or '会话试算，来源待填写'))
    except (ValueError, TypeError, KeyError) as exc:
        st.info(str(exc))
        skeleton = dict(initial, market=None, quotes=[dict(r, quote=None) for r in initial['quotes']])
        st.iframe(monthly_html(monthly_rows(skeleton), country, day), height=650, width='stretch')
        return
    if apply_uniform:
        for row in quotes:
            row.update(freight=uniform_freight,
                       freight_origin=provenance(None, uniform_freight, day.isoformat()))
        st.session_state[key + ':initial'] = payload
        st.session_state[key + ':editor-generation'] = editor_generation + 1
        st.rerun()
    refresh = st.button('载入该日已归档行情', key=key + ':refresh', disabled=archived is None)
    if refresh:
        st.session_state[key + ':market'] = archived['payload']
        st.session_state[key + ':archive-version'] = archived['version']
    payload['market'] = st.session_state[key + ':market']
    if st.session_state.get(key + ':archive-version') is not None:
        payload['market_archive_version'] = st.session_state[key + ':archive-version']
    elif initial.get('market_archive_version') is not None and payload['market'] == initial['market']:
        payload['market_archive_version'] = initial['market_archive_version']
    if payload['market'] is not None:
        payload.pop('historical_market', None)
        payload.pop('historical_cfets_market', None)
    import csv
    import zlib
    from agri_research_agent.sugar_import_profit import runtime
    settlements = {}
    if runtime.deployed():
        try:
            settlements = runtime.czapp_settlements(runtime.ROOT / '01_data', date.fromisoformat(today()))
        except (OSError, EOFError, ValueError, TypeError, KeyError, ArithmeticError, csv.Error, zlib.error):
            st.warning('Czapp 结算价快照校验失败，保留原归档行情，缺价船期留空。')
    rows = monthly_rows(payload, settlements=settlements)
    used = {r['ice_contract']: r for r in rows if r.get('settlement_url')}
    if used:
        first = next(iter(used.values()))
        st.info(f"原糖缺价合约 {', '.join(sorted(used))} 采用 {first['ice_quote_date']} 的 "
                f"[Czapp 结算价]({first['settlement_url']}) 补算。原始行情归档保持不变。")
    if payload['market'] and payload['market'].get('archive_policy'):
        st.info('已匹配' + day.isoformat() + '归档行情，实际获取时间：' + payload['market']['captured_at'] +
                ('；待录报价。' if all(r['quote'] is None for r in quotes) else '；计算使用该日已存行情。'))
        if any(r['quote'] is not None and r['margin_out'] is None for r in rows):
            st.warning('部分船期仍缺少测算输入，详见“行情时间、来源与缺失原因”。')
    elif payload['market'] is None and historical_input(payload) is None:
        st.info('尚无该日已归档行情。报价可先保存，待行情补齐后再载入计算；不会获取今天价格代替。')
    if payload['market'] and payload['market'].get('ice_carry_forward'):
        st.info('原糖接口暂不可用，沿用最近7天内已验证的同一合约报价；保留原始来源时间，实际日期见“原糖价格日期”，不是本日新报价。')
    if payload['market'] and payload['market'].get('ice_close_backfill'):
        st.caption('原糖历史收盘价于' + payload['market']['ice_close_backfill']['performed_at'] +
            '补录，按该日原归档时点之前已经完成的交易日校验；原缺失版本保留，未使用事后价格。')
    if ((payload.get('historical_market') or {}).get('fx_policy') == 'ECB_SPOT_ESTIMATE'
            and payload.get('fx_override') is None):
        st.info('即期汇率估算：各船期统一采用当日ECB参考即期交叉汇率，未计远期掉期点。原糖采用中国报价日结束前已完成的日线；郑糖采用同日报价日收盘价。')
    st.iframe(monthly_html(rows, country, day), height=650, width='stretch')
    st.caption('配额内与配额外分别计算；保险按FOB×费率自动计入，无须逐月填保险金额。')
    market = payload['market']
    if historical_input(payload) is not None:
        from agri_research_agent.sugar_import_profit.runtime import historical_market
        market = historical_market(historical_input(payload), day)
    with st.expander('行情时间、来源与缺失原因'):
        if market:
            if used:
                st.dataframe(pd.DataFrame([dict(合约=c, 价格=r['ice'], 价格口径=r['ice_price_kind'],
                    交易日=r['ice_quote_date'], 来源=r['settlement_url'], 快照校验值=r['settlement_sha256'])
                    for c, r in used.items()]), hide_index=True)
            st.caption('原始行情获取时间：' + market['captured_at'] + '；报价最多7天。原糖收盘价标注实际交易日；原糖最新价时间为供应商更新时间。')
            for kind in ('ice', 'domestic'):
                items = {c: ice_quote(market, c) for c in market[kind]} if kind == 'ice' else market[kind]
                st.dataframe(pd.DataFrame([dict(合约=c, 价格=r.get('price'),
                    价格口径='缺报价' if r.get('price') is None else ('收盘价' if r.get('time_kind') == 'daily_close' else '最新价'),
                    来源=r.get('provider'), 来源时间=r.get('quoted_at')) for c, r in items.items()]), hide_index=True)
            remaining = [f'{c}: {e}' for c, e in market['errors'].items() if c not in used]
            if remaining:
                st.warning('原归档缺项：' + '；'.join(remaining))
            if historical_input(payload) is not None:
                historical = historical_input(payload)
                st.json(dict(原糖历史凭证=historical['ice'], 郑糖历史凭证=historical['domestic'])
                    if payload.get('fx_override') is not None else historical)
            else:
                st.json(dict(在岸汇率曲线=market['fx_curve'], CFETS原始凭证=market['fx_raw']))
        if payload.get('fx_override') is not None:
            fx = payload['fx_override']
            st.json(dict(在岸汇率曲线=fx['fx_curve'], CFETS原始凭证=fx['fx_raw']))
        elif not market: st.info('尚无当日已存或新获取的行情；历史日期不获取当前价格。')
        st.dataframe(pd.DataFrame([dict(船期=r['period'], 状态=r['status']) for r in rows]), hide_index=True)
        st.dataframe(pd.DataFrame([dict(船期=r['period'], **_freight_source(r)) for r in rows]), hide_index=True)
    if st.button('保存当日报价与测算', key=key + ':save', disabled=not enabled):
        try:
            st.session_state[key + ':version'] = store.save_monthly(payload, expected_version=st.session_state[key + ':version'])
            records = store.monthly_records()
            st.success('月份报价已保存，原始行情、参数和来源随记录保留。' +
                       ('Czapp 结算价按已发布快照补算，未写回原归档。' if used else ''))
        except (ValueError, TypeError, KeyError, sqlite3.Error) as exc: st.warning(str(exc))
    exported = monthly_table(rows)
    if used:
        exported['结算价来源'] = [r.get('settlement_url', '') for r in rows]
        exported['结算价快照校验值'] = [r.get('settlement_sha256', '') for r in rows]
    exported = pd.concat([exported, pd.DataFrame([_freight_source(r) for r in rows])], axis=1)
    for name, value in reversed([('报价日', day.isoformat()), ('国家', country), ('报价口径', mode), ('人工来源', source)]):
        exported.insert(0, name, value)
    st.download_button('导出月份盘面表 CSV', _csv(exported), 'sugar-monthly.csv', 'text/csv', key=key + ':export')
    observations = [dict(r, date=item['payload']['date']) for item in records
                    if item['payload']['country'] == country and item['payload']['date'] <= day.isoformat() and item['payload']['schema_version'] == RESEARCH_VERSION
                    for r in monthly_rows(item['payload'], settlements=settlements)]
    _seasonal_charts(observations, country, key)
    if observations:
        frame = pd.DataFrame(observations)
        st.subheader('历史报价与利润')
        recent = frame[frame.date.isin(sorted(frame.date.unique(), reverse=True)[:12])].copy()
        recent['船期月'] = recent.period.str[-2:] + '月'
        recent['日期口径'] = recent.date + recent.fx_kind.map(lambda v: '（即期估算）' if v == '即期汇率估算' else '')
        for metric, title in (('quote', '升贴水（美分/磅）'), ('freight', '海运费（美元/吨）'), ('margin_in', '配额内进口利润'), ('margin_out', '配额外进口利润')):
            with st.expander(title):
                values = recent.pivot(index='日期口径', columns='船期月', values=metric).sort_index(ascending=False)
                if metric.startswith('margin_'):
                    marks = recent.pivot(index='日期口径', columns='船期月', values='ice_price_kind')
                    if (marks == 'Czapp 结算价').any().any():
                        st.caption('带 * 的利润采用同日同合约 Czapp 结算价补算。')
                        values = values.apply(lambda column: [
                            '—' if pd.isna(v) else f'{v:,.2f}' + (' *' if marks.at[idx, column.name] == 'Czapp 结算价' else '')
                            for idx, v in column.items()])
                st.dataframe(values, width='stretch')


def _seasonal_x(stamp, shipment_year):
    """Leap-safe day axis; each relative year has the same 366-day template."""
    return (stamp.year - shipment_year) * 366 + (date(2000, stamp.month, stamp.day) - date(2000, 1, 1)).days


@cache_computation
def build_sugar_seasonal_figure(observations, month, quota):
    from agri_research_agent.shared.chart_style import (CURRENT_YEAR_COLOR, CURRENT_LINE_WIDTH,
        HISTORY_LINE_WIDTH, GRID_COLOR, historical_year_color)
    metric = 'margin_out' if quota == '配额外' else 'margin_in'
    figure = go.Figure()
    selected = [r for r in observations if int(r['period'][-2:]) == month]
    periods = sorted({r['period'] for r in selected})
    groups = [(period, estimated) for period in periods for estimated in (False, True)
              if any(r['period'] == period and (r.get('fx_kind') == '即期汇率估算') == estimated for r in selected)]
    for period, estimated in groups:
        shipment_year = int(period[:4])
        x, y, labels, last = [], [], [], None
        for row in sorted((r for r in selected if r['period'] == period and (r.get('fx_kind') == '即期汇率估算') == estimated), key=lambda r: r['date']):
            stamp = date.fromisoformat(row['date'])
            # Normalize relative to shipment year, retaining the original date in hover.
            anchor = _seasonal_x(stamp, shipment_year)
            if last and (stamp - last).days > 10:
                x.append(anchor); y.append(None); labels.append('')
            label = row['date'] + (' · 即期汇率估算' if estimated else '')
            if row.get('settlement_url'):
                label += ' · Czapp 结算价 ' + row['ice_quote_date']
            x.append(anchor); y.append(row[metric]); labels.append(label); last = stamp
        latest = period == periods[-1]
        figure.add_trace(go.Scatter(x=x, y=y, customdata=labels, name=period[:4] + (' · 即期估算' if estimated else ''), mode='lines+markers', connectgaps=False,
            marker=dict(symbol='diamond' if estimated else 'circle'),
            line=dict(color=CURRENT_YEAR_COLOR if latest else historical_year_color(shipment_year),
                      width=CURRENT_LINE_WIDTH if latest else HISTORY_LINE_WIDTH),
            hovertemplate='%{customdata}<br>%{y:.2f}元/吨<extra>%{fullData.name}年船期</extra>'))
    figure.update_layout(title=f'{month}月船期 · {quota}', height=280, yaxis_title='元/吨',
        plot_bgcolor='white', xaxis=dict(gridcolor=GRID_COLOR, tickmode='array',
            tickvals=[offset * 366 + (date(2000, m, 1) - date(2000, 1, 1)).days for offset in (-1, 0) for m in range(1, 13, 2)],
            ticktext=[f'{m:02}/01' for _ in (-1, 0) for m in range(1, 13, 2)]),
        yaxis=dict(gridcolor=GRID_COLOR, zeroline=True), legend=dict(orientation='h'),
        margin=dict(l=35, r=10, t=45, b=30))
    return figure


def _seasonal_charts(observations, country, key):
    st.subheader('白糖进口利润 · ' + country)
    quota = st.radio('利润口径', ('配额外', '配额内'), horizontal=True, key=key + ':chart-quota')
    if not observations:
        st.info('尚无新公式的已存历史；从实际录价日开始积累，缺失数据留空。')
    for start in range(1, 13, 3):
        for month, column in zip(range(start, start + 3), st.columns(3)):
            figure = build_sugar_seasonal_figure(observations, month, quota)
            with column:
                st.plotly_chart(figure, width='stretch', key=key + f':chart-{month}')


def _csv(frame):
    frame = frame.copy()
    for column in frame.columns:
        frame[column] = frame[column].map(lambda value: "'" + value if isinstance(value, str)
                                          and value.lstrip().startswith(("=", "+", "-", "@")) else value)
    return frame.to_csv(index=False).encode("utf-8-sig")



def render_sugar_import_profit_page():
    st.title('中国进口白糖盘面利润')
    try:
        path, history_root, authorize, enabled = storage_context()
        store = Store(path, authorize)
        _monthly(store, enabled, history_root / 'hisugar_freight')
        with st.expander('旧版自算记录（原公式，只读）'):
            old = store.records()
            from agri_research_agent.sugar_import_profit.model import MONTHLY_VERSION
            monthly = [r for r in store.monthly_records() if r['payload']['schema_version'] == MONTHLY_VERSION]
            st.caption('旧记录保留原参数和结果，不进入新公式的历史图。')
            st.download_button('导出旧版自算记录', json.dumps(dict(daily=old, monthly=monthly), ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8'),
                'sugar-legacy-own-records.json', 'application/json')
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        st.warning('白糖进口利润数据暂不可用：' + str(exc))
