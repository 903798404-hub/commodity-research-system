"""Real append transport, source replay, byte preservation and zero-full-copy no-op."""
from copy import deepcopy
from datetime import date
from pathlib import Path

import pytest

from agri_research_agent.positions import delivery as codec
from agri_research_agent.automation import positions_scheduled_collection as collection
from test_positions_delivery import archive, ROOT
from test_server_collection import Source


def increment(baseline, changed=True):
    builder = codec.IncrementBuilder(baseline, ROOT)
    if changed:
        rows, raw, url = Source().holdings(date(2026, 10, 9), ('M', 'Y', 'P'))
        for domain, varieties in (('soybean', {'M', 'Y'}), ('palm', {'P'})):
            fresh = [r for r in rows if r['scope'].rstrip('0123456789') in varieties]
            builder.publish(Path(domain), [], fresh, [('stockapi_DCE_20261009', raw, url, 'json')], [])
    document, semantic = builder.finish(ROOT)
    return document, codec.resolve_increment(document, baseline)


def test_increment_contains_new_rows_once_and_deduplicated_evidence():
    baseline = archive(day='2026-10-08')
    original = codec.canonical(baseline)
    document, candidate = increment(baseline)
    old = codec.validate_archive(baseline, ROOT)[0]
    new = codec.validate_archive(candidate, ROOT)[0]
    assert len(document['objects']) == 1  # DCE raw shared by soybean and palm.
    assert set(document['updates']) == {'soybean', 'palm'}
    for domain in codec.DOMAINS:
        assert new[domain]['foreign'] == old[domain]['foreign']
        assert all(r in new[domain]['domestic'] for r in old[domain]['domestic'])
    assert all(r['report_date']=='2026-10-09' for u in document['updates'].values() for r in u['domestic'])
    assert len(codec.canonical(document)) < len(codec.canonical(candidate))
    assert codec.canonical(baseline) == original
    assert not codec.observations(candidate, baseline, ROOT)['revised_partitions']


def test_shared_objects_fit_resolved_view_and_remain_verifiable(monkeypatch):
    baseline = archive(day="2026-10-08")
    document, expected = increment(baseline)
    files = codec.decode(expected)
    unique = sum(map(len, set(files.values())))
    logical = sum(map(len, files.values()))
    assert unique < logical
    monkeypatch.setattr(codec, "MAX_TOTAL", unique)
    monkeypatch.setattr(codec, "MAX_LOGICAL", logical)
    with pytest.raises(ValueError, match="total size"):
        codec.resolve_increment(expected, baseline)
    candidate = codec.resolve_increment(document, baseline)
    assert codec.canonical(candidate) == codec.canonical(expected)
    assert not codec.observations(candidate, baseline, ROOT)["revised_partitions"]
    assert increment(candidate, changed=False)[1] is candidate
    monkeypatch.setattr(codec, "MAX_LOGICAL", logical - 1)
    with pytest.raises(ValueError, match="total size"):
        codec.resolve_increment(document, baseline)
    monkeypatch.setattr(codec, "MAX_LOGICAL", logical)
    monkeypatch.setattr(codec, "MAX_TOTAL", unique - 1)
    with pytest.raises(ValueError, match="unique total size"):
        codec.decode(candidate, resolved=True)


def test_capacity_warning_counts_shared_sources_once(monkeypatch):
    monkeypatch.setattr(codec, "MAX_TOTAL", 100)
    monkeypatch.setattr(codec, "MAX_LOGICAL", 200)
    shared = b"x" * 85
    archive = codec.encode({"palm/raw/a": shared, "soybean/raw/a": shared}, resolved=True)
    usage = codec.archive_capacity(archive)
    assert usage["used"]["unique_bytes"] == 85
    assert usage["used"]["logical_bytes"] == 170
    assert usage["warnings"] == ["unique_bytes", "logical_bytes"]


def test_shared_bytes_do_not_allow_mismatched_identity():
    files = {"sugar/raw/a": b"abc", "soybean/raw/a": b"abc"}
    candidate = codec.encode(files, resolved=True)
    item = candidate["files"]["soybean/raw/a"]
    item["sha256"] = codec.digest(b"xyz")
    with pytest.raises(ValueError, match="identity differs"):
        codec.decode(candidate, resolved=True)
    item["sha256"] = codec.digest(b"abc")
    item["bytes_base64"] = "eHl6"
    with pytest.raises(ValueError, match="identity differs"):
        codec.decode(candidate, resolved=True)


def test_noop_proof_has_no_objects_or_rows_and_reconstructs_exact_baseline():
    baseline = archive()
    document, resolved = increment(baseline, changed=False)
    assert document['updates'] == document['objects'] == {}
    assert len(codec.canonical(document)) < 256
    assert resolved is baseline
    assert codec.canonical(resolved) == codec.canonical(baseline)


def publish_palm_day(builder):
    rows, raw, url = Source().holdings(date(2026, 10, 9), ('M', 'Y', 'P'))
    fresh = [row for row in rows if row['scope'].rstrip('0123456789') == 'P']
    builder.publish(Path('palm'), [], fresh, [('stockapi_DCE_20261009', raw, url, 'json')], [])


@pytest.mark.parametrize('changed', [False, True])
def test_collector_reuses_verified_unchanged_boards_and_matches_offline_replay(monkeypatch, changed):
    baseline = archive(day='2026-10-08')
    replay = codec._replay_source
    domains = []

    def tracked(key, source, raw, domain, spec, project_root=None):
        domains.append(domain)
        return replay(key, source, raw, domain, spec, project_root)

    monkeypatch.setattr(codec, '_replay_source', tracked)
    builder = codec.IncrementBuilder(baseline, ROOT)
    assert tuple(domains) == codec.DOMAINS
    domains.clear()
    if changed:
        publish_palm_day(builder)
    document, observed = builder.finish(ROOT)

    assert set(domains) == ({'palm'} if changed else set())
    resolved = codec.resolve_increment(document, baseline)
    assert observed == codec.observations(resolved, baseline, ROOT)
    assert observed['business_changed'] is changed


def test_collector_rejects_changed_board_when_rows_differ_from_captured_source():
    builder = codec.IncrementBuilder(archive(day='2026-10-08'), ROOT)
    publish_palm_day(builder)
    builder.document['updates']['palm']['domestic'][0]['positions'] += 1
    with pytest.raises(ValueError, match='source replay differs'):
        builder.finish(ROOT)


@pytest.mark.parametrize("value", [
    {"地区": "柳州", "price": 0, "missing": None, "flag": False},
    {"b": [{"value": 1.25e-12}, "引号\"与换行\n"], "a": -0.0},
])
def test_streaming_archive_digest_is_the_exact_existing_canonical_identity(value):
    assert codec.canonical_sha256(value) == codec.digest(codec.canonical(value))


def test_streaming_archive_digest_rejects_nonfinite_payload():
    with pytest.raises(ValueError):
        codec.canonical_sha256({"value": float("nan")})


def test_noop_replays_the_pinned_archive_once_without_skipping_validation(monkeypatch):
    baseline=archive()
    document,resolved=increment(baseline,changed=False)
    validate=codec.validate_archive
    calls=[]
    def checked(value,root):
        calls.append(value)
        return validate(value,root)
    monkeypatch.setattr(codec,'validate_archive',checked)
    assert not codec.observations(resolved,baseline,ROOT)['business_changed']
    assert len(calls)==1 and calls[0] is baseline
    corrupted=deepcopy(baseline)
    next(iter(corrupted['files'].values()))['sha256']='0'*64
    with pytest.raises(ValueError):codec.observations(corrupted,corrupted,ROOT)


@pytest.mark.parametrize('mutation', ['stale', 'missing_evidence', 'hash', 'extra_object', 'extra_field', 'overwrite', 'traversal'])
def test_increment_fail_closed(mutation):
    baseline = archive(day='2026-10-08')
    document, candidate = increment(baseline)
    update = document['updates']['palm']
    if mutation == 'stale': document['baseline_sha256'] = '0'*64
    if mutation == 'missing_evidence': document['objects'] = {}
    if mutation == 'hash': next(iter(document['objects'].values()))['sha256'] = '0'*64
    if mutation == 'extra_object':
        document['objects']['0'*64] = deepcopy(next(iter(document['objects'].values())))
    if mutation == 'extra_field': document['delete'] = ['history']
    if mutation == 'overwrite': update['domestic'] = codec.validate_archive(baseline, ROOT)[0]['palm']['domestic']
    if mutation == 'traversal': next(iter(update['sources'].values()))['raw_file'] = '../outside'
    with pytest.raises(ValueError): codec.resolve_increment(document, baseline)


def test_rehashed_business_mutation_still_requires_offline_source_replay():
    baseline = archive(day='2026-10-08')
    document, _ = increment(baseline)
    document['updates']['palm']['domestic'][0]['positions'] += 1
    with pytest.raises(ValueError):
        codec.validate_archive(codec.resolve_increment(document, baseline), ROOT)


def test_collection_nochange_never_materializes_history_or_bundle(tmp_path, monkeypatch):
    monkeypatch.setattr(collection.delivery, '_module', lambda *a: type('Collector', (), {
        'collect': staticmethod(lambda *a, **k: ([], [], [], [{'status':'not_published'}]))}))
    monkeypatch.setattr(codec, 'materialize', lambda *a: pytest.fail('full history written'))
    document, attempts = collection.collect_bundle(archive(), tmp_path, markets='domestic',
        today=date(2026,10,9), incremental=True)
    assert document['updates'] == {}
    assert not (tmp_path/'collection').exists() and not (tmp_path/'bundle').exists()
    assert sum(p.stat().st_size for p in tmp_path.rglob('*') if p.is_file()) < 4096


def test_second_domestic_check_skips_complete_dce_day_and_writes_no_full_copy(tmp_path, monkeypatch):
    _, baseline = increment(archive(day='2026-10-08'))
    monkeypatch.setattr(collection.delivery, '_module', lambda *a: type('Collector', (), {
        'collect': staticmethod(lambda *a, **k: ([], [], [], []))}))
    class MustNotFetch:
        def holdings(self,*a,**k): pytest.fail('already complete day was downloaded again')
    document, attempts = collection.collect_bundle(baseline, tmp_path, markets='domestic',
        today=date(2026,10,9), stock_source=MustNotFetch(), incremental=True)
    assert document['updates'] == {} and len(attempts) == 2
    assert not (tmp_path/'collection').exists() and not (tmp_path/'bundle').exists()


def test_changed_collection_uses_delta_only(tmp_path, monkeypatch):
    monkeypatch.setattr(collection.delivery, '_module', lambda *a: type('Collector', (), {
        'collect': staticmethod(lambda *a, **k: ([], [], [], []))}))
    document, attempts = collection.collect_bundle(archive(day='2026-10-08'), tmp_path, markets='domestic',
        today=date(2026,10,9), stock_source=Source(), incremental=True)
    assert set(document['updates']) == {'soybean','palm'}
    assert len(document['objects']) == 1
    assert not (tmp_path/'collection').exists() and not (tmp_path/'bundle').exists()


def test_newer_single_contract_does_not_advance_whole_variety_watermark(tmp_path):
    snapshots={'soybean':{'domestic':[{'scope':s,'report_date':'2026-10-08'} for s in ('M','Y')]+[
        {'scope':'M2701','report_date':'2026-10-09'},{'scope':'Y2701','report_date':'2026-10-09'}]},
        'palm':{'domestic':[{'scope':'P','report_date':'2026-10-08'},{'scope':'P2701','report_date':'2026-10-09'}]}}
    from agri_research_agent.oilseed_positions.sources import SourceNotPublished
    calls=[]
    class Missing:
        def holdings(self,day,*a):
            calls.append(day)
            raise SourceNotPublished('not published')
    _,window=collection.collect_dce(Missing(),snapshots,tmp_path,date(2026,10,10),incremental=True)
    assert calls==[date(2026,10,9)] and window['start']=='2026-10-09'


@pytest.mark.parametrize('today,start_year',[(date(2026,10,17),2026),(date(2027,1,10),2026)])
def test_annual_window_avoids_closed_year_downloads_but_keeps_rollover(tmp_path,monkeypatch,today,start_year):
    from agri_research_agent.positions.cftc_annual import AnnualSources
    from agri_research_agent.sugar_positions import ice_weekly

    monkeypatch.setattr(ice_weekly, 'collect_missing', lambda *args: ([], [], []))
    seen=[]
    def collect(*a,**k):
        assert k['start_year']==start_year
        assert k['include_cftc'] is False
        return [],[],[],[]
    monkeypatch.setattr(collection.delivery,'_module',lambda *a:type('Collector',(),{'collect':staticmethod(collect)}))
    def annual(self,domain,spec,previous,year):
        seen.append(year)
        return [],[],[]
    monkeypatch.setattr(AnnualSources,'collect',annual)
    document,_=collection.collect_bundle(archive(),tmp_path,markets='foreign',today=today,cftc_annual=True,incremental=True)
    assert seen==[start_year]*3 and document['updates']=={}


@pytest.mark.parametrize('changed',[False,True])
def test_offline_worker_validates_increment_against_real_materialized_baseline(tmp_path, monkeypatch, changed):
    from test_positions_delivery import producer, delta, write
    host=producer.delivery._host_contract()
    baseline=archive(day='2026-10-08')
    document,candidate_archive=increment(baseline,changed=changed)
    candidate,allocation=tmp_path/'candidate',tmp_path/'allocation'
    write(allocation/host.POSITIONS_STABLE,baseline)
    write(allocation/host.POSITIONS_STATUS,{'existing':True})
    codec.materialize(baseline,allocation/host.DOMAIN_CONTRACTS['commodity_positions']['domain_dir'])
    manifest=delta(candidate_archive,baseline)
    manifest['baseline']['files']={p:host._actual_identity(allocation/p) for p in manifest['baseline']['files']}
    manifest['payloads']['positions_archive.json']=host._actual_identity(write(candidate/'positions_archive.json',document))
    write(candidate/host.MANIFEST_NAME,manifest)
    original_read=host.read_json
    monkeypatch.setattr(host,'Path',lambda p:candidate if p=='/candidate' else allocation if p=='/allocation' else ROOT if p=='/app' else Path(p))
    monkeypatch.setattr(host,'read_json',lambda p:{'git_commit':'a'*40,'git_tree':'b'*40} if str(p)=='/app/RELEASE.json' else original_read(p))
    monkeypatch.setenv('MARKET_DATA_GIT_HEAD','a'*40)
    monkeypatch.setenv('MARKET_DATA_GIT_TREE','b'*40)
    assert host.worker_validate('commodity_positions','a'*40,'b'*40)['status']=='PASS'
    document['baseline_sha256']='0'*64
    manifest['payloads']['positions_archive.json']=host._actual_identity(write(candidate/'positions_archive.json',document))
    write(candidate/host.MANIFEST_NAME,manifest)
    with pytest.raises(ValueError,match='baseline differs'):
        host.worker_validate('commodity_positions','a'*40,'b'*40)
