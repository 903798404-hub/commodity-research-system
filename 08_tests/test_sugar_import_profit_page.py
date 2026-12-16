from pathlib import Path
from datetime import date
from streamlit.testing.v1 import AppTest
from agri_research_agent.sugar_import_profit.model import today, RESEARCH_VERSION
from agri_research_agent.sugar_import_profit.store import Store


def page(tmp_path, monkeypatch, *, formal=False):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / '05_apps'))
    import sugar_import_profit_page
    db = tmp_path / 'own.sqlite3'
    monkeypatch.setattr(sugar_import_profit_page, 'storage_context', lambda: (db, tmp_path / 'absent', lambda _: None, True))
    if formal:
        app = AppTest.from_file(str(root / '05_apps/streamlit_app.py'), default_timeout=30)
        app.query_params['workspace_page'] = 'sugar_import_profit'
    else:
        app = AppTest.from_string('from sugar_import_profit_page import render_sugar_import_profit_page\nrender_sugar_import_profit_page()', default_timeout=30)
    return app.run(), db


def test_real_page_four_charts_switch_sources_and_country_without_writes(tmp_path, monkeypatch):
    """Retain the original read-only/switching test identity for the replacement twelve-chart page."""
    app, db = page(tmp_path, monkeypatch)
    assert not app.exception and not db.exists()
    assert any('汇率同大豆自动选择' in e.value and '3个月起用对应期限远期' in e.value for e in app.caption)
    assert len(app.get('plotly_chart')) == 12
    assert len(app.tabs) == 0
    assert not any('钢联' in str(e.value) for e in list(app.caption) + list(app.info))
    app.radio(key='sugar-month-country').set_value('泰国').run()
    assert not app.exception and len(app.get('plotly_chart')) == 12 and not db.exists()


def test_formal_route_save_idempotence_and_stale_widget_cas(tmp_path, monkeypatch):
    app, db = page(tmp_path, monkeypatch, formal=True)
    assert not app.exception and len(app.get('plotly_chart')) == 12
    key = 'sugar-month:巴西:' + today()
    app.button(key=key + ':save').click().run()
    store = Store(db, lambda _: None)
    first = store.monthly_records()[0]
    assert first['payload']['schema_version'] == RESEARCH_VERSION
    app.button(key=key + ':save').click().run()
    assert store.monthly_records()[0] == first
    raw = first['payload']
    raw['parameters']['processing'] = 510.
    store.save_monthly(raw, expected_version=first['version'])
    latest = store.monthly_records()[0]
    app.number_input(key=key + ':processing').set_value(520.).run()
    app.button(key=key + ':save').click().run()
    assert not app.exception and store.monthly_records()[0] == latest
    assert any('另一会话' in w.value for w in app.warning)
    app.date_input(key='sugar-month-day').set_value(date(2025, 1, 2)).run()
    assert not app.exception
    assert app.button(key='sugar-month:巴西:2025-01-02:refresh').disabled


def test_manual_zero_quote_triggers_once_clearing_remains_null(tmp_path, monkeypatch):
    """Retain the regression identity: quote edits now read archives and never fetch."""
    from agri_research_agent.sugar_import_profit import runtime
    calls = []
    monkeypatch.setattr(runtime, 'capture_monthly_market', lambda day, quotes: calls.append((day, quotes)))
    app, db = page(tmp_path, monkeypatch)
    key = 'sugar-month:巴西:' + today()
    state = dict(edited_rows={'0': {'升贴水（美分/磅）': 0., '海运费（美元/吨）': 54.}}, added_rows=[], deleted_rows=[])
    for _ in range(2):
        app.session_state[key + ':editor'] = state
        app.run()
    assert not app.exception and len(calls) == 0
    app.session_state[key + ':editor'] = state
    app.button(key=key + ':save').click().run()
    saved = Store(db, lambda _: None).monthly_records()[0]['payload']
    assert any(r['quote'] == 0. and r['freight'] == 54. for r in saved['quotes'])
    app.session_state[key + ':editor'] = dict(edited_rows={'0': {'升贴水（美分/磅）': None}}, added_rows=[], deleted_rows=[])
    app.run()
    app.button(key=key + ':save').click().run()
    assert not app.exception and len(calls) == 0
    assert all(r['quote'] is None for r in Store(db, lambda _: None).monthly_records()[0]['payload']['quotes'])


def test_seasonal_alignment_retains_leap_day_and_relative_year(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / '05_apps'))
    from sugar_import_profit_page import _seasonal_x
    assert _seasonal_x(date(2024, 2, 29), 2025) == _seasonal_x(date(2028, 2, 29), 2029)
    assert _seasonal_x(date(2024, 3, 1), 2025) - _seasonal_x(date(2024, 2, 29), 2025) == 1
    assert _seasonal_x(date(2023, 12, 31), 2024) + 1 == _seasonal_x(date(2024, 1, 1), 2024)


def test_monthly_table_and_export_visibly_identify_close_date(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / '05_apps'))
    from sugar_import_profit_page import monthly_table, monthly_html
    row = dict(period='2026-11', ice_contract='SBH27', ice=19.2, ice_price_kind='收盘价',
        ice_quote_date='2026-10-27', quote=-.85, freight=54.5, fx=6.66685, sr_contract='SR2701',
        sr=5278., sr_price_kind='收盘价', cost_in=4000., cost_out=5000., margin_in=1278., margin_out=278.)
    table = monthly_table([row])
    assert table.iloc[0]['原糖口径'] == '收盘价' and table.iloc[0]['原糖价格日期'] == '2026-10-27'
    assert table.iloc[0]['郑糖口径'] == '收盘价'
    html = monthly_html([row], day='2026-10-28')
    assert '收盘价' in html and '2026-10-27' in html and '不代表实时价格' in html
    for removed in ('原糖口径', '汇率口径', '汇率日期', '郑糖日期', '郑糖口径'):
        assert '<th>' + removed + '</th>' not in html
    for retained in ('原糖价格日期', '汇率', '郑糖合约', '郑糖（元/吨）', '配额内进口利润', '配额外进口利润'):
        assert '<th>' + retained + '</th>' in html
    assert '2026-10-27' in table.to_csv(index=False)


def test_historical_spot_estimate_is_visible_and_survives_page_resave(tmp_path, monkeypatch):
    from test_sugar_import_profit import historical_evidence, monthly_payload
    from agri_research_agent.sugar_import_profit.model import RESEARCH_PARAMETERS, monthly_rows
    app, db = page(tmp_path, monkeypatch)
    payload=monthly_payload(date(2026,10,29))
    payload.update(schema_version=RESEARCH_VERSION,parameters=dict(RESEARCH_PARAMETERS),market=None,
                   historical_market=historical_evidence())
    store=Store(db,lambda _:None)
    store.save_monthly(payload,expected_version=None)
    app.date_input(key='sugar-month-day').set_value(date(2026,10,29)).run()
    assert not app.exception
    assert any('即期汇率估算' in str(e.value) and '未计远期掉期点' in str(e.value) for e in app.info)
    app.button(key='sugar-month:巴西:2026-10-29:save').click().run()
    assert not app.exception
    saved=next(r['payload'] for r in store.monthly_records() if r['payload']['date']=='2026-10-29')
    assert saved['historical_market']==payload['historical_market']
    import sugar_import_profit_page
    frame=sugar_import_profit_page.monthly_table(monthly_rows(saved))
    assert set(frame['汇率口径'])=={'即期汇率估算'}
    assert set(frame['汇率日期'])=={'2026-10-29'}
    assert frame.iloc[0]['郑糖日期']=='2026-10-29'
    observations=[dict(r,date='2026-10-29') for r in monthly_rows(saved)]
    figure=sugar_import_profit_page.build_sugar_seasonal_figure(observations,11,'配额外')
    assert len(figure.data)==1 and '即期估算' in figure.data[0].name
    assert figure.data[0].marker.symbol=='diamond'
    assert all('即期汇率估算' in text for text in figure.data[0].customdata)


def test_authorized_current_fx_is_preserved_on_page_save_without_estimate_notice(tmp_path, monkeypatch):
    from test_sugar_import_profit import historical_evidence, monthly_payload, month_end_fx_evidence
    from agri_research_agent.sugar_import_profit.model import RESEARCH_PARAMETERS, monthly_rows
    app, db = page(tmp_path, monkeypatch)
    payload = monthly_payload(date(2026, 10, 29))
    payload.update(schema_version=RESEARCH_VERSION, parameters=dict(RESEARCH_PARAMETERS),
        historical_market=historical_evidence(), fx_override=month_end_fx_evidence())
    for row in payload['quotes']:
        row['freight_origin'] = dict(kind='manual', basis='user_entered')
    payload['quotes'].sort(key=lambda row: row['period'])
    store = Store(db, lambda _: None)
    store.save_monthly(payload, expected_version=None)
    app.date_input(key='sugar-month-day').set_value(date(2026, 10, 29)).run()
    assert not app.exception
    assert not any('即期汇率估算' in str(e.value) for e in app.info)
    app.button(key='sugar-month:巴西:2026-10-29:save').click().run()
    assert not app.exception
    saved = next(r['payload'] for r in store.monthly_records() if r['payload']['date'] == '2026-10-29')
    assert saved['fx_override'] == payload['fx_override']
    assert saved['historical_market'] == payload['historical_market']
    assert saved['quotes'] == payload['quotes']
    assert monthly_rows(saved) == monthly_rows(payload)


def test_full_cfets_history_survives_page_save_without_estimate_notice_or_network(tmp_path, monkeypatch):
    from copy import deepcopy
    from test_sugar_import_profit import cfets_historical_evidence, monthly_payload
    from agri_research_agent.sugar_import_profit.model import RESEARCH_PARAMETERS, monthly_rows
    from agri_research_agent.sugar_import_profit import runtime
    calls = []
    monkeypatch.setattr(runtime, 'capture_monthly_market', lambda *args: calls.append(args))
    app, db = page(tmp_path, monkeypatch)
    h = cfets_historical_evidence()
    payload = monthly_payload(date(2026, 10, 30))
    payload.update(schema_version=RESEARCH_VERSION, parameters=dict(RESEARCH_PARAMETERS),
        historical_cfets_market=h, fx_override=deepcopy(h['fx']))
    for r in payload['quotes']: r.update(quote=None, freight_origin=dict(kind='manual', basis='user_entered'))
    payload['quotes'].sort(key=lambda r: r['period'])
    store = Store(db, lambda _: None); store.save_monthly(payload, expected_version=None)
    app.date_input(key='sugar-month-day').set_value(date(2026, 10, 30)).run()
    assert not app.exception and not calls
    assert not any('即期汇率估算' in str(e.value) or '尚无该日已归档行情' in str(e.value) for e in app.info)
    app.button(key='sugar-month:巴西:2026-10-30:save').click().run()
    assert not app.exception and not calls
    saved = next(r['payload'] for r in store.monthly_records() if r['payload']['date'] == '2026-10-30')
    assert saved == payload
    assert monthly_rows(saved)[0]['ice'] == 19.52 and monthly_rows(saved)[0]['sr'] == 5263.


def _seed_public_freight(tmp_path, value=54.):
    import hashlib, json
    from agri_research_agent.sugar_import_profit.freight import SCHEMA, DEFINITION
    root = tmp_path / 'absent/hisugar_freight'
    root.mkdir(parents=True, exist_ok=True)
    source = dict(article_url='https://www.hisugar.com/home/articleContent?id=2025010308000000000000',
        image_url='https://www.hisugar.com/image/20250103/table.png', image_sha256='a'*64,
        published_at='2025-01-03T08:00:00+08:00')
    row = dict(date='2025-01-02', country='巴西', freight_usd_per_tonne=value, sources=[source])
    raw = json.dumps(dict(schema_version=SCHEMA, provider='HiSugar', unit='USD/tonne',
        definition=DEFINITION, observations=[row]), ensure_ascii=False).encode()
    (root / 'freight.json').write_bytes(raw)
    (root / 'current.json').write_text(json.dumps(dict(schema_version=SCHEMA, file='freight.json',
        sha256=hashlib.sha256(raw).hexdigest(), row_count=1)), encoding='utf-8')
    return row


def test_public_reference_does_not_overwrite_saved_zero_or_clear_and_never_fills_next_day(tmp_path, monkeypatch):
    """Keep the existing regression ID; only freight may carry under the new policy."""
    row = _seed_public_freight(tmp_path)
    app, db = page(tmp_path, monkeypatch)
    assert not app.exception and len(app.get('plotly_chart')) == 13
    app.date_input(key='sugar-month-day').set_value(date(2025, 1, 2)).run()
    key = 'sugar-month:巴西:2025-01-02'
    app.button(key=key + ':save').click().run()
    store = Store(db, lambda _: None)
    saved = store.monthly_records()[0]['payload']
    assert all(r['freight'] == 54. and r['freight_origin']['kind'] == 'hisugar_reference' for r in saved['quotes'])
    assert all(r['cost_in'] is None for r in __import__('agri_research_agent.sugar_import_profit.model', fromlist=['monthly_rows']).monthly_rows(saved))
    app.session_state[key + ':editor'] = dict(edited_rows={'0': {'海运费（美元/吨）':0.}, '1': {'海运费（美元/吨）':None}}, added_rows=[], deleted_rows=[])
    app.button(key=key + ':save').click().run()
    _seed_public_freight(tmp_path, value=56.)
    app, _ = page(tmp_path, monkeypatch)
    app.date_input(key='sugar-month-day').set_value(date(2025, 1, 2)).run()
    app.button(key=key + ':save').click().run()
    saved = store.monthly_records()[0]['payload']
    assert saved['quotes'][0]['freight'] == 0. and saved['quotes'][0]['freight_origin']['kind'] == 'manual'
    assert saved['quotes'][1]['freight'] is None and saved['quotes'][1]['freight_origin']['kind'] == 'missing'
    assert all(r['freight'] == 54. for r in saved['quotes'][2:])
    app.date_input(key='sugar-month-day').set_value(date(2025, 1, 3)).run()
    app.button(key='sugar-month:巴西:2025-01-03:save').click().run()
    missing = next(r['payload'] for r in store.monthly_records() if r['payload']['date'] == '2025-01-03')
    assert missing['quotes'][0]['freight'] == 0.
    assert missing['quotes'][1]['freight'] is None
    assert all(r['freight'] == 56. for r in missing['quotes'][2:])
    assert all(r['quote'] is None for r in missing['quotes'])
    assert missing['quotes'][2]['freight_origin']['quote_date'] == '2025-01-02'
    from sugar_import_profit_page import _freight_grid, _freight_source
    grid = _freight_grid([row])
    assert grid.iloc[0].freight_usd_per_tonne == 54. and grid.iloc[1].isna().freight_usd_per_tonne
    assert _freight_source(saved['quotes'][0])['运费来源'] == '人工'
    assert _freight_source(saved['quotes'][2])['运费来源链接'] == row['sources'][0]['article_url']


def test_uniform_freight_applies_twelve_months_preserves_unsaved_inputs_and_allows_exceptions(tmp_path, monkeypatch):
    app, db = page(tmp_path, monkeypatch, formal=True)
    key = 'sugar-month:巴西:' + today()
    assert app.button(key=key + ':apply-uniform-freight').disabled
    app.session_state[key + ':editor'] = dict(
        edited_rows={'0': {'升贴水（美分/磅）': -.9}}, added_rows=[], deleted_rows=[])
    app.number_input(key=key + ':processing').set_value(510.).run()
    app.text_area(key=key + ':source').set_value('本周统一运费，保留逐月升贴水').run()
    app.number_input(key=key + ':uniform-freight').set_value(54.5).run()
    app.session_state[key + ':editor'] = dict(
        edited_rows={'0': {'升贴水（美分/磅）': -.9}}, added_rows=[], deleted_rows=[])
    app.button(key=key + ':apply-uniform-freight').click().run()
    assert not app.exception and not db.exists()
    staged = app.session_state[key + ':initial']
    assert len(staged['quotes']) == 12 and all(r['freight'] == 54.5 for r in staged['quotes'])
    assert staged['quotes'][0]['quote'] == -.9
    assert staged['parameters']['processing'] == 510.
    assert staged['source'] == '本周统一运费，保留逐月升贴水'
    assert all(r['freight_origin']['kind'] == 'manual' and r['freight_origin']['quote_date'] == today()
               for r in staged['quotes'])
    app.button(key=key + ':save').click().run()
    store = Store(db, lambda _: None)
    assert all(r['freight'] == 54.5 for r in store.monthly_records()[0]['payload']['quotes'])
    app.session_state[key + ':editor:1'] = dict(
        edited_rows={'0': {'海运费（美元/吨）': 53.}}, added_rows=[], deleted_rows=[])
    app.button(key=key + ':save').click().run()
    saved = store.monthly_records()[0]
    assert saved['payload']['quotes'][0]['freight'] == 53.
    assert all(r['freight'] == 54.5 for r in saved['payload']['quotes'][1:])
    app.session_state[key + ':editor:1'] = dict(
        edited_rows={'0': {'海运费（美元/吨）': 53.}}, added_rows=[], deleted_rows=[])
    app.button(key=key + ':save').click().run()
    assert store.monthly_records()[0] == saved


def test_uniform_freight_zero_country_isolation_and_stale_save_protection(tmp_path, monkeypatch):
    app, db = page(tmp_path, monkeypatch)
    key = 'sugar-month:巴西:' + today()
    app.number_input(key=key + ':uniform-freight').set_value(0.).run()
    assert not app.button(key=key + ':apply-uniform-freight').disabled
    app.button(key=key + ':apply-uniform-freight').click().run()
    app.button(key=key + ':save').click().run()
    store = Store(db, lambda _: None)
    current = store.monthly_records()[0]
    assert all(r['freight'] == 0. for r in current['payload']['quotes'])
    concurrent = current['payload']
    concurrent['parameters']['processing'] = 520.
    store.save_monthly(concurrent, expected_version=current['version'])
    latest = store.monthly_records()[0]
    app.number_input(key=key + ':uniform-freight').set_value(55.).run()
    app.button(key=key + ':apply-uniform-freight').click().run()
    app.button(key=key + ':save').click().run()
    assert not app.exception and store.monthly_records()[0] == latest
    assert any('另一会话' in w.value for w in app.warning)
    app.radio(key='sugar-month-country').set_value('泰国').run()
    thailand = 'sugar-month:泰国:' + today()
    assert app.number_input(key=thailand + ':uniform-freight').value is None
    assert app.button(key=thailand + ':apply-uniform-freight').disabled
    assert all(r['freight'] is None for r in app.session_state[thailand + ':initial']['quotes'])
