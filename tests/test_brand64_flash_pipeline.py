import json
import pathlib
import os
import re
import subprocess
import textwrap
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]/'scripts'))
import brand64_flash_pipeline as pipeline
import publish_brand64_flash_feed as publisher
import run_brand64_free_direct_scan as scan

URL = 'https://www.junonline.jp/rope-picnic/product/tops/knit-sweater/'
META = {'brand_name': 'ROPÉ PICNIC', 'adapter': 'jun', 'slug': 'rope-picnic', 'entry_urls': [URL]}
DATE = scan.today()


def card(code='GDM66000'):
    return f'<div class="content-cassette"><p class="brand-name">ROPÉ PICNIC</p><p class="item-name">冷感ニット</p><a class="content-cassette__link" href="{URL}{code}"></a></div>'


def fetch(url):
    page = int(dict(scan.parse_qsl(scan.urlsplit(url).query)).get('page', 1))
    more = f'<a rel="next" href="?page={page+1}">次へ</a>' if page < 6 else ''
    return card('GDM'+str(page))+more, {'url': url, 'sha256': 'fixture', 'retrieved_at_utc': scan.now()}


class FlashPipelineTests(unittest.TestCase):
    def test_feed_omits_duplicate_identity_archive_and_preserves_full_history(self):
        from brand64_history_store import read_history

        brand = 'BR-00004'
        url = URL+'GDM66000'
        event = {'delta_type': 'OBSERVED_FIELD_CHANGE', 'brand_id': brand,
                 'brand_name': META['brand_name'], 'product_url': url, 'product_name': '冷感ニット',
                 'observed_date': DATE, 'previous_values': {'display_price': '4990'},
                 'source_sha256': 'a'*64, 'legacy_identity_records': [{'product_url': url+'?old=1'}]}
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            pipe = pipeline.Pipeline(root, {brand: META['brand_name']}, {brand: META}, set(), DATE, 'flash')
            pipe.history['event'] = event
            pipe.checkpoint()
            self.assertEqual(read_history(root)['event'], event)
            expected = {k: v for k, v in event.items() if k != 'legacy_identity_records'}
            for file, key in ((root/'feed.json', 'candidates'), (root/'flash-latest.json', 'candidates'),
                              (pipe.run_dir/'scan.json', 'candidate_deltas')):
                self.assertEqual(json.loads(file.read_text())[key], [expected])

    def test_detail_batches_obey_limit_and_one_per_host(self):
        urls = [URL+'A', URL+'B', 'https://www.dot-st.com/item/1',
                'https://www.palcloset.jp/display/item/A', 'https://www.dot-st.com/item/2']
        tasks = [(n, {'product_url': url}) for n, url in enumerate(urls)]
        result = list(pipeline.detail_batches(tasks, 4))
        self.assertEqual([[n for n, _ in group] for group in result], [[0, 2, 3], [1]])

    def test_care_gap_selection_rotates_brands_reopens_legacy_and_skips_reviewed(self):
        def item(code):
            return {'product_url':URL+code,'scope_status':'BRAND_AND_KNIT_PATH_MATCHED'}
        def key(brand,code):
            return brand+'|'+URL+code
        cases = {'BR-00004':['A','B','C','D','E'], 'BR-00005':['F','G'], 'BR-OTHER':['H']}
        rows = {b:{'observed_date':DATE,'surface_items':[item(c) for c in codes]} for b,codes in cases.items()}
        sources = {'BR-00004':META,'BR-00005':META,'BR-OTHER':{'adapter':'generic'}}
        legacy = key('BR-00004','B')
        queue = {legacy:{'status':'COMPLETE','reasons':['OWNER_WATCH']},
                 key('BR-00004','C'):{'last_attempt_date':DATE}}
        detail = {key('BR-00004','A'):{'care_review_version':pipeline.CARE_REVIEW_VERSION}}
        chosen = pipeline.care_gap_keys(rows, detail, queue, list(cases), sources, DATE, limit=3)
        self.assertEqual(chosen,[legacy,key('BR-00005','F'),key('BR-00004','D')])
        self.assertEqual(queue[legacy]['status'],'COMPLETE')
        self.assertEqual(queue[key('BR-00005','F')]['reasons'],['CARE_LABEL_GAP'])

    def test_care_gap_moves_to_brand_that_has_waited_longest(self):
        ids = ['BR-00004', 'BR-00018']
        urls = [URL+'A', 'https://www.doclasse.com/item/detail/1_1_33200']
        sources = {ids[0]: META, ids[1]: {'adapter':'doclasse'}}
        rows = {b:{'observed_date': DATE,'surface_items':[{'product_url':u,
                  'scope_status':'BRAND_AND_KNIT_PATH_MATCHED'}]} for b,u in zip(ids,urls)}
        queue = {ids[0]+'|'+urls[0]:{'brand_id':ids[0],'care_attempt_date':'2026-01-01'}}
        self.assertEqual(pipeline.care_gap_keys(rows,{},queue,ids,sources,DATE,limit=1),
                         [ids[1]+'|'+urls[1]])

    def test_slow_source_recovers_once_in_scheduled_retry_with_longer_timeout(self):
        from unittest.mock import MagicMock
        from email.message import Message
        headers=Message();headers['Content-Type']='text/html; charset=utf-8'
        response=MagicMock();response.__enter__.return_value=response
        response.url=URL;response.headers=headers;response.read.return_value=card().encode()
        timeouts=[]
        def open_source(request,timeout):
            timeouts.append(timeout)
            if timeout<20:raise TimeoutError('read timed out')
            response.url=request.full_url
            return response
        with tempfile.TemporaryDirectory() as tmp, patch.object(scan.urllib.request,'build_opener') as opener, patch.object(scan.time,'sleep'):
            opener.return_value.open.side_effect=open_source
            args=['--brand','BR-00004','--output-root',tmp,'--budget-seconds','60']
            self.assertEqual(pipeline.run(args+['--stage','flash']),0)
            first=json.loads((pathlib.Path(tmp)/'latest.json').read_text())
            self.assertEqual(first['product_count'],0)
            self.assertEqual(pipeline.run(args+['--stage','retry']),0)
            after=json.loads((pathlib.Path(tmp)/'latest.json').read_text())
            self.assertEqual(timeouts,[15,15,30,30])
            self.assertEqual(after['product_count'],1)
            self.assertEqual(after['complete_brand_count'],0)
            self.assertEqual(after['publication_status'],'PUBLISH_HOLD')

    def test_grove_official_cardigan_entry_replaces_only_incorrect_cutsew_entry(self):
        meta=json.loads((scan.ROOT/'config/brand64-free-direct-sources.json').read_text())['brands']['BR-00015']
        old='https://store.world.co.jp/s/brand/grove/category/WB/WB02/'
        new=old.replace('WB02','WB06')+'?so=NEW'
        self.assertIn(new,meta['entry_urls']);self.assertNotIn(old,meta['entry_urls'])
        row={'errors':[{'url':old,'reason':'NO_SUPPORTED_PRODUCT_CARDS_OR_DYNAMIC_PAGE'},
                       {'url':new,'reason':'HTTPError: HTTP Error 403: Forbidden'}],
             'pending_page_urls':[old,new]}
        pipeline.archive_superseded_sources(row,meta,DATE)
        self.assertEqual(row['pending_page_urls'],[new])
        self.assertEqual([e['url'] for e in row['errors']],[new])
        self.assertEqual(row['superseded_sources'][old]['errors'][0]['reason'],
                         'NO_SUPPORTED_PRODUCT_CARDS_OR_DYNAMIC_PAGE')
        self.assertEqual(pipeline.coverage(row,meta,DATE)['status'],'INCOMPLETE')

    def test_recovery_timeout_is_bounded_and_access_failures_stay_unresolved(self):
        from unittest.mock import MagicMock
        from email.message import Message
        headers=Message();headers['Content-Type']='text/html; charset=utf-8'
        response=MagicMock();response.__enter__.return_value=response
        response.url=URL;response.headers=headers;response.read.return_value=b'<html></html>'
        with tempfile.TemporaryDirectory() as tmp, patch.object(scan.urllib.request,'build_opener') as opener:
            opener.return_value.open.return_value=response
            with patch.object(scan.time,'monotonic',return_value=100):
                scan.Fetcher(pathlib.Path(tmp),deadline=107,request_timeout=30)(URL)
            self.assertEqual(opener.return_value.open.call_args.kwargs['timeout'],7)
        for invalid in [0,31,-1]:
            with self.assertRaises(ValueError):scan.Fetcher(pathlib.Path('.'),request_timeout=invalid)
        rows={'pending_page_urls':[URL,URL+'?page=2'], 'errors':[
            {'url':URL,'reason':'TimeoutError: read timed out'},
            {'url':URL+'?page=2','reason':'HTTPError: HTTP Error 403: Forbidden'}]}
        retry=pipeline.retryable_urls(rows)
        self.assertEqual(retry,[URL])
        seen=[]
        def timeout(url):seen.append(url);raise TimeoutError('read timed out')
        failed=scan.scan_brand('B',META,timeout,page_urls=retry)
        self.assertEqual(seen,[URL])  # no unbounded in-request retries
        state=pipeline.merge_row({**rows,'observed_date':DATE},failed,DATE)
        self.assertEqual(len(state['errors']),2)
        self.assertEqual(set(pipeline.recovery_urls(state)),set(rows['pending_page_urls']))
        self.assertEqual(pipeline.coverage(state,META,DATE)['status'],'INCOMPLETE')

    def test_doclasse_config_recovers_five_pending_pages_without_deleting_history(self):
        meta=json.loads((scan.ROOT/'config/brand64-free-direct-sources.json').read_text())['brands']['BR-00018']
        self.assertIn('https://www.doclasse.com/ladies/feature/newarrival',meta['entry_urls'])
        self.assertEqual(pipeline.page_budget(meta,4),16)
        from test_brand64_doclasse_recovery import card as doclasse_card
        pending=[f'https://www.doclasse.com/item?brand_id=1&category_id=12&page={i}' for i in [2,3,4,6,8]]
        def fetch_page(url):
            page=scan.parse_qs(scan.urlsplit(url).query)['page'][0]
            return doclasse_card(code='3300'+page),{'url':url,'sha256':'page'+page}
        with tempfile.TemporaryDirectory() as tmp:
            pipe=pipeline.Pipeline(pathlib.Path(tmp),{'BR-00018':'DoCLASSE'},{'BR-00018':meta},[],DATE,'retry')
            pipe.known={'old':{'brand_id':'BR-00018','product_url':'https://www.doclasse.com/item/detail/1_1_12345/010',
                               'first_seen_date':'2026-09-01','composition':'cotton','sales_start_date':'2026-08-01'}}
            pipe.rows['BR-00018']={'observed_date':DATE,'surface_items':[],'pending_page_urls':pending,'errors':[]}
            short=scan.scan_brand('BR-00018',meta,fetch_page,page_urls=pending,max_pages=4)
            self.assertEqual(short['pending_page_urls'],[pending[-1]])
            row=scan.scan_brand('BR-00018',meta,fetch_page,page_urls=pipeline.retryable_urls(pipe.rows['BR-00018']),
                                max_pages=pipeline.page_budget(meta,4))
            pipe.accept(row)
            self.assertEqual(pipe.rows['BR-00018']['pending_page_urls'],[])
            self.assertEqual(len(pipe.known),6)
            self.assertEqual(pipe.known['old']['composition'],'cotton')
            self.assertEqual(pipe.known['old']['first_seen_date'],'2026-09-01')
            pipe.accept(row)
            self.assertEqual(len(pipe.known),6)
            self.assertEqual(pipe.checkpoint()['publication_status'],'PUBLISH_HOLD')
            self.assertEqual(pipe.checkpoint()['complete_brand_count'],0)

    def test_first_four_pages_then_recovery_collects_pages_five_and_six(self):
        first = scan.scan_brand('B', META, fetch)
        state = pipeline.merge_row(None, first, DATE)
        second = scan.scan_brand('B', META, fetch, page_urls=pipeline.retryable_urls(state), max_pages=12)
        state = pipeline.merge_row(state, second, DATE)
        self.assertEqual(len(state['surface_items']), 6)
        self.assertEqual(state['pending_page_urls'], [])
        # No assumption that the absence of a next link proves all new/preorder surfaces.
        self.assertEqual(pipeline.coverage(state, META, DATE)['status'], 'INCOMPLETE')

    def test_source_page_budget_can_exhaust_techichi_catalog(self):
        url = 'https://www.canshop.jp/ise/select?rows=100&fq=bd%3ACAN02'
        meta = {'adapter': 'canshop', 'brand_name': 'Te chichi',
                'entry_urls': [url], 'max_pages_per_stage': 16}
        def json_fetch(source):
            start = int(dict(scan.parse_qsl(scan.urlsplit(source).query)).get('start', 0))
            docs = [{'bd': 'CAN02', 'bdName': 'Te chichi', 'cd': 'X'+str(start+i),
                     'name': 'ニット', 'price': 4990} for i in range(min(100, 650-start))]
            return json.dumps({'response': {'numFound': 650, 'start': start, 'docs': docs}}), {
                'url': source, 'sha256': 'fixture'}
        row = scan.scan_brand('B', meta, json_fetch,
                              max_pages=pipeline.page_budget(meta, 2))
        self.assertEqual(len(row['attempted_page_urls']), 7)
        self.assertEqual(len(row['surface_items']), 650)
        self.assertEqual(row['pending_page_urls'], [])
        self.assertEqual(pipeline.page_budget({'max_pages_per_stage': 99}, 2), 16)

    def test_four_configured_pending_brands_expand_retry_only_and_preserve_fail_closed(self):
        sources=json.loads((scan.ROOT/'config/brand64-free-direct-sources.json').read_text())['brands']
        affected={'BR-00005':'VIS','BR-00035':'AMERICAN HOLIC',
                  'BR-00039':'23区','BR-00042':'組曲'}
        configured={k for k,v in sources.items() if 'max_retry_pages' in v}
        self.assertEqual(configured,set(affected))
        for bid,brand in affected.items():
            meta=sources[bid]
            self.assertEqual(meta['brand_name'],brand)
            self.assertEqual(meta['max_retry_pages'],8)
            self.assertEqual(pipeline.page_budget(meta,2,'flash'),2)
            self.assertEqual(pipeline.page_budget(meta,4,'retry'),8)
            self.assertEqual(pipeline.page_budget(meta,4),4)
        self.assertEqual(pipeline.page_budget({'max_retry_pages':999},4,'retry'),16)
        self.assertEqual(pipeline.page_budget({'max_retry_pages':999},2,'flash'),2)
        self.assertEqual(pipeline.page_budget({'max_pages_per_stage':16,
                                               'max_retry_pages':8},4,'retry'),16)
        # Pending URLs stay confined to the same allowed first-party host.
        short=scan.scan_brand('B',META,fetch,max_pages=4)
        self.assertEqual(short['pending_page_urls'],[URL+'?page=5'])
        long=scan.scan_brand('B',META,fetch,
                             page_urls=pipeline.retryable_urls(short),
                             max_pages=pipeline.page_budget({'max_retry_pages':8},4,'retry'))
        self.assertEqual(long['pending_page_urls'],[])
        self.assertEqual(len(long['attempted_page_urls']),2)
        denied={'pending_page_urls':[URL+'?page=2'],'errors':[
            {'url':URL+'?page=2','reason':'HTTPError: HTTP Error 403: Forbidden'}]}
        self.assertEqual(pipeline.retryable_urls(denied),[])

    def test_resume_survives_new_process_and_new_day(self):
        first = pipeline.merge_row(None, scan.scan_brand('B', META, fetch), DATE)
        old_date = (scan.dt.date.fromisoformat(DATE)-scan.dt.timedelta(days=1)).isoformat()
        first['observed_date'] = old_date
        today_row = scan.scan_brand('B', META, lambda u: (card(), {'url': u, 'sha256': 'today'}))
        state = pipeline.merge_row(json.loads(json.dumps(first)), today_row, DATE)
        self.assertIn(URL+'?page=5', pipeline.recovery_urls(state))
        self.assertEqual(len(state['surface_items']), 1)  # Yesterday's cards are not today's observations.

    def test_flash_never_fetches_watched_product_detail(self):
        seen = []
        meta = {**META, 'watch_product_urls': [URL+'GDM66000']}
        def local_fetch(url):
            seen.append(url)
            return card(), {'url': url, 'sha256': 'fixture'}
        scan.scan_brand('B', meta, local_fetch)
        self.assertEqual(seen, [URL])

    def test_transient_failure_recovers_but_access_challenge_is_not_retried_same_run(self):
        row = {'errors': [{'url': URL, 'reason': 'URLError: timed out'},
                          {'url': URL+'?page=2', 'reason': 'SOURCE_ACCESS_CHALLENGE'}], 'pending_page_urls': []}
        self.assertEqual(pipeline.retryable_urls(row), [URL])
        self.assertEqual(len(pipeline.recovery_urls(row)), 2)
        previous = {**row, 'observed_date': DATE, 'surface_items': []}
        success = scan.scan_brand('B', META, lambda u: (card(), {'url': u, 'sha256': 'fixture'}))
        merged = pipeline.merge_row(previous, success, DATE)
        self.assertEqual(len(merged['errors']), 1)
        self.assertIn('SOURCE_ACCESS_CHALLENGE', merged['errors'][0]['reason'])

    def test_39_or_64_brands_with_cards_cannot_pass_without_source_scope_audit(self):
        active = {str(i): str(i) for i in range(64)}
        rows = {bid: {'observed_date': DATE, 'surface_items': [{'scope_status': 'BRAND_AND_KNIT_PATH_MATCHED'}], 'successful_page_urls': [URL]} for bid in active}
        summary = pipeline.build_summary(active, {bid: META for bid in active}, rows, DATE)
        self.assertEqual(summary['collector'], 'CHATGPT_OFFICIAL_DIRECT')
        self.assertEqual(summary['product_observed_brand_count'], 64)
        self.assertEqual(summary['complete_brand_count'], 0)
        self.assertEqual(len(summary['unresolved_brand_ids']), 64)

    def test_audit_cannot_cover_a_different_set_of_urls_or_stale_day(self):
        row = pipeline.merge_row(None, scan.scan_brand('B', META, lambda u: (card(), {'url': u, 'sha256': 'fixture'})), DATE)
        audit = {'reviewed_at': DATE, 'evidence_url': URL, 'pagination_verified': True,
                 'entry_urls': [URL], 'surfaces': ['NEW', 'PREORDER', 'KNIT', 'CARDIGAN']}
        meta = {**META, 'coverage_audit': audit}
        self.assertEqual(pipeline.coverage(row, meta, DATE)['status'], 'COMPLETE_REGISTERED_SCOPE')
        self.assertEqual(pipeline.coverage(row, meta, '2099-01-01')['status'], 'INCOMPLETE')
        self.assertEqual(pipeline.coverage(row, {**meta, 'entry_urls': [URL, URL+'?page=2']}, DATE)['status'], 'INCOMPLETE')

    def test_partial_checkpoint_restores_flash_baseline_and_deep_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp)
            # An explicit empty baseline means collection is initialized and a
            # newly observed product may be emitted as a candidate.
            (out/'known-products.json').write_text('{}')
            p = pipeline.Pipeline(out, {'B': 'ROPÉ PICNIC', 'C': 'Other'}, {'B': META}, ['B'], DATE, 'flash')
            row = scan.scan_brand('B', META, lambda u: (card(), {'url': u, 'sha256': 'fixture'}))
            p.accept(row)
            restarted = pipeline.Pipeline(out, p.active, p.sources, p.tier, DATE, 'retry')
            restarted.accept(row)
            self.assertEqual(len(restarted.history), 1)
            self.assertEqual(len(restarted.queue), 1)
            report = json.loads((out/'latest.json').read_text())
            self.assertEqual(report['not_attempted_brand_ids'], ['C'])
            self.assertEqual(report['first_observed_candidate_count'], 1)
            self.assertEqual(next(iter(restarted.known.values()))['first_seen_date'], DATE)
            self.assertFalse(next(iter(restarted.history.values()))['is_new_release_confirmed'])
            self.assertIn('GDM66000', (out/'summary.md').read_text())

    def test_failures_do_not_delete_md_baseline_or_report_no_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pipeline.Pipeline(pathlib.Path(tmp), {'B': 'ROPÉ PICNIC'}, {'B': META}, [], DATE, 'flash')
            p.known = {'old': {'first_seen_date': '2026-08-01', 'composition': 'cotton'}}
            row = scan.scan_brand('B', META, lambda u: (_ for _ in ()).throw(OSError('offline')))
            p.accept(row)
            self.assertIn('old', p.known)
            summary = p.checkpoint()
            self.assertEqual(summary['scan_status'], 'PARTIAL_COVERAGE')
            self.assertEqual(summary['product_count'], 0)
            self.assertIn(URL, pipeline.recovery_urls(p.rows['B']))

    def test_details_do_not_filter_nonpriority_flash(self):
        changes = [{'brand_id': 'B', 'product_url': URL+'one', 'product_name': '通常ニット', 'delta_type': 'FIRST_OBSERVED_CANDIDATE'},
                   {'brand_id': 'C', 'product_url': URL+'two', 'product_name': '冷感ニット', 'delta_type': 'FIRST_OBSERVED_CANDIDATE'}]
        queue = pipeline.queue_deep(changes, {}, [], {}, DATE)
        self.assertEqual(list(queue), ['C|'+URL+'two'])
        self.assertEqual(len(changes), 2)

    def test_budget_exhaustion_keeps_pending_pages_without_network(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(scan.urllib.request, 'build_opener', side_effect=AssertionError('network')):
            row = scan.scan_brand('B', META, scan.Fetcher(pathlib.Path(tmp), deadline=0))
            self.assertIn(URL, pipeline.retryable_urls(row))
            self.assertEqual(row['scan_status'], 'UNRESOLVED')

    def test_json_pagination_does_not_stop_at_first_100_rows(self):
        url = 'https://www.canshop.jp/ise/select?rows=100&fq=bd%3ACAN02'
        def json_fetch(source):
            start = int(dict(scan.parse_qsl(scan.urlsplit(source).query)).get('start', 0))
            body = json.dumps({'response': {'numFound': 2, 'start': start, 'docs': [{'bd': 'CAN02', 'bdName': 'Te chichi', 'cd': 'X'+str(start), 'name': 'ニット', 'price': 4990}]}})
            return body, {'url': source, 'sha256': 'fixture'}
        meta = {'adapter': 'canshop', 'brand_name': 'Te chichi', 'entry_urls': [url]}
        row = scan.scan_brand('B', meta, json_fetch)
        self.assertEqual(len(row['surface_items']), 2)
        self.assertEqual(len(row['attempted_page_urls']), 2)
        self.assertEqual(row['pending_page_urls'], [])

    def test_unverified_links_are_saved_in_flash_without_inflating_md_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pipeline.Pipeline(pathlib.Path(tmp), {'B': 'Example'}, {}, [], DATE, 'flash')
            row = {'brand_id': 'B', 'brand_name': 'Example', 'scan_status': 'LINK_CANDIDATES_OBSERVED',
                   'surface_items': [], 'unverified_link_candidates': [{'product_url': URL+'X', 'product_name': 'ニット'}],
                   'errors': [], 'pending_page_urls': []}
            p.accept(row)
            summary = p.checkpoint()
            self.assertEqual(summary['product_count'], 0)
            self.assertEqual(len(p.history), 1)
            self.assertEqual(len(p.known), 0)
            self.assertIn(URL+'X', (pathlib.Path(tmp)/'summary.md').read_text())

    def test_entrypoint_stages_persist_and_deep_failure_does_not_lose_flash(self):
        with tempfile.TemporaryDirectory() as tmp:
            (pathlib.Path(tmp)/'known-products.json').write_text('{}')
            def stub_fetch(url):
                if url.rstrip('/').split('/')[-1].startswith('GDM'):
                    raise ValueError('Detail unavailable')
                return fetch(url)
            args = ['--brand', 'BR-00004', '--output-root', tmp]
            with patch.object(scan, 'Fetcher', return_value=stub_fetch):
                self.assertEqual(pipeline.run(args+['--stage', 'flash']), 0)
                first = json.loads((pathlib.Path(tmp)/'flash-latest.json').read_text())
                self.assertGreater(len(first['candidates']), 0)
                self.assertEqual(pipeline.run(args+['--stage', 'retry', '--max-pages', '12']), 0)
                before_deep = (pathlib.Path(tmp)/'flash-latest.json').read_text()
                self.assertEqual(pipeline.run(args+['--stage', 'deep']), 0)
                self.assertEqual((pathlib.Path(tmp)/'flash-latest.json').read_text(), before_deep)
                queue = json.loads((pathlib.Path(tmp)/'deep-dive-queue.json').read_text())
                self.assertTrue(any(q['status']=='REVIEW_REQUIRED' for q in queue.values()))
                with patch('builtins.print'):
                    self.assertEqual(pipeline.run(args+['--stage', 'check']), pipeline.COVERAGE_INCOMPLETE_EXIT)
                summary = json.loads((pathlib.Path(tmp)/'latest.json').read_text())
                self.assertEqual(len(summary['brands']), 65)
                self.assertEqual(len(summary['not_attempted_brand_ids']), 64)
                self.assertEqual(summary['scan_status'], 'PARTIAL_COVERAGE')
                self.assertEqual(summary['publication_status'], 'PUBLISH_HOLD')
                self.assertTrue(summary['human_review_required'])

    def workflow_step(self, name):
        workflow = (pathlib.Path(__file__).resolve().parents[1]/'.github/workflows/run-brand64-official-direct-scan.yml').read_text()
        return workflow.split('      - name: '+name+'\n', 1)[1].split('      - name:', 1)[0]

    def test_workflow_softens_only_the_expected_partial_coverage_exit(self):
        step = self.workflow_step('Check every brand for unresolved coverage')
        script = textwrap.dedent(step.split('        run: |\n', 1)[1])
        # Execute the real workflow shell with a controllable collector exit.
        for rc, expected, state in [(0, 0, 'COMPLETE_REGISTERED_SCOPE'),
                                    (3, 0, 'PARTIAL_COVERAGE'),
                                    (1, 1, 'CHECK_ERROR'), (2, 2, 'CHECK_ERROR'),
                                    (4, 4, 'CHECK_ERROR'), (127, 127, 'CHECK_ERROR')]:
            with self.subTest(rc=rc), tempfile.TemporaryDirectory() as tmp:
                out = pathlib.Path(tmp)
                stub = out/'python'
                stub.write_text('#!/bin/sh\nexit '+str(rc)+'\n')
                stub.chmod(0o755)
                result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', script],
                    env={**os.environ, 'PATH': tmp+os.pathsep+os.environ['PATH'],
                         'GITHUB_OUTPUT': str(out/'output')}, capture_output=True, text=True)
                self.assertEqual(result.returncode, expected)
                self.assertEqual((out/'output').read_text(), 'state='+state+'\n')
                self.assertEqual('::warning' in result.stdout, rc == 3)

    def test_check_complete_scope_keeps_publication_hold(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root/'config').mkdir()
            audited = {**META, 'coverage_audit': {
                'reviewed_at': DATE, 'evidence_url': URL, 'entry_urls': [URL],
                'pagination_verified': True, 'surfaces': sorted(pipeline.REQUIRED_SURFACES)}}
            for name, value in [
                ('brand64-active-brands.json', {'active_brands': {'B': 'ROPÉ PICNIC'}}),
                ('brand64-free-direct-sources.json', {'brands': {'B': audited}}),
                ('brand64-md-monitoring.json', {'tiered_analysis': {'tier_a_deep_dive_brand_ids': []}})]:
                (root/'config'/name).write_text(json.dumps(value))
            out = root/'out'
            out.mkdir()
            (out/'coverage-state.json').write_text(json.dumps({'B': {
                'observed_date': DATE, 'successful_page_urls': [URL],
                'errors': [], 'pending_page_urls': [], 'surface_items': []}}))
            with patch.object(scan, 'ROOT', root), patch('builtins.print'):
                self.assertEqual(pipeline.run(['--stage', 'check', '--output-root', str(out)]), 0)
            summary = json.loads((out/'latest.json').read_text())
            self.assertEqual(summary['scan_status'], 'COMPLETE_REGISTERED_SCOPE')
            self.assertEqual(summary['publication_status'], 'PUBLISH_HOLD')
            self.assertTrue(summary['human_review_required'])

    def test_check_corrupt_state_and_failed_checkpoint_do_not_return_soft_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp)
            (out/'coverage-state.json').write_text('{broken')
            with self.assertRaises(json.JSONDecodeError):
                pipeline.run(['--stage', 'check', '--output-root', tmp])
            (out/'coverage-state.json').unlink()
            real_save = scan.save
            for failed in [*pipeline.STATE_FILES, 'scan.json', 'feed.json', 'latest.json', 'flash-latest.json']:
                if failed == 'flash-history.json':
                    with patch('brand64_history_store.atomic_write', side_effect=OSError('history unavailable')):
                        with self.assertRaises(OSError):
                            pipeline.run(['--stage', 'check', '--output-root', tmp])
                    continue
                def fail_save(path, value):
                    if path.name == failed:
                        raise OSError('checkpoint unavailable')
                    return real_save(path, value)
                with self.subTest(failed=failed), patch.object(scan, 'save', side_effect=fail_save):
                    with self.assertRaises(OSError):
                        pipeline.run(['--stage', 'check', '--output-root', tmp])
            with patch.object(pathlib.Path, 'write_text', side_effect=OSError('summary unavailable')):
                with self.assertRaises(OSError):
                    pipeline.run(['--stage', 'check', '--output-root', tmp])

    def test_workflow_operational_failures_block_saved_success_and_hard_fail(self):
        steps = ['restore', 'retro_feed', 'flash', 'artifact_flash', 'feed_flash',
                 'retry', 'deep', 'coverage', 'feed_final', 'bind_snapshot',
                 'artifact_final', 'preserve']
        summary = self.workflow_step('Record saved-result coverage hold')
        final = self.workflow_step('Fail visibly when the collection pipeline itself is broken')
        def condition(step, outcomes):
            expression = next(line.strip()[4:] for line in step.splitlines() if line.strip().startswith('if: '))
            expression = expression.replace('always()', 'True')
            expression = expression.replace('steps.coverage.outputs.state', repr('PARTIAL_COVERAGE'))
            expression = re.sub(r'steps\.(\w+)\.outcome', lambda m: repr(outcomes[m[1]]), expression)
            return eval(expression.replace('&&', ' and ').replace('||', ' or '), {'__builtins__': {}})
        success = dict.fromkeys(steps, 'success')
        self.assertTrue(condition(summary, success))
        self.assertFalse(condition(final, success))
        for step in steps:
            for outcome in ['failure', 'skipped', 'cancelled']:
                with self.subTest(step=step, outcome=outcome):
                    outcomes = {**success, step: outcome}
                    self.assertFalse(condition(summary, outcomes))
                    self.assertTrue(condition(final, outcomes))
        self.assertIn('exit 1', final)
        workflow = (pathlib.Path(__file__).resolve().parents[1]/'.github/workflows/run-brand64-official-direct-scan.yml').read_text()
        self.assertLess(workflow.index('id: preserve'), workflow.index('name: Record saved-result coverage hold'))

    def test_missing_baseline_initializes_without_false_new_product_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp)
            p = pipeline.Pipeline(out, {'B': 'ROPÉ PICNIC'}, {'B': META}, ['B'], DATE, 'flash')
            row = scan.scan_brand('B', META, lambda u: (card(), {'url': u, 'sha256': 'fixture'}))
            p.accept(row)
            report = json.loads((out/'latest.json').read_text())
            feed = json.loads((out/'feed.json').read_text())
            self.assertEqual(report['baseline_initialization_count'], 1)
            self.assertEqual(report['first_observed_candidate_count'], 0)
            self.assertEqual(report['candidate_delta_count'], 0)
            self.assertEqual(feed['candidates'], [])
            self.assertEqual(next(iter(p.history.values()))['delta_type'], 'BASELINE_INITIALIZATION')

    def test_hosts_are_interleaved_without_dropping_brands(self):
        ids=['A','B','C','D','E']
        sources={b:{'entry_urls':['https://'+host+'/']} for b,host in zip(ids,['one.example','one.example','one.example','two.example','three.example'])}
        order=pipeline.interleave_hosts(ids,sources)
        self.assertEqual(order,['A','D','E','B','C'])
        self.assertEqual(set(order),set(ids))

    def test_observed_product_export_preserves_count_without_formal_promotion(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp)
            old_date = (scan.dt.date.fromisoformat(DATE)-scan.dt.timedelta(days=1)).isoformat()
            coverage = {
                'BR-00004': {
                    'brand_id': 'BR-00004',
                    'brand_name': 'ROPÉ PICNIC',
                    'observed_date': DATE,
                    'surface_items': [
                        {'product_name': '冷感ニット', 'product_url': URL+'GDM66000', 'product_code': 'GDM66000',
                         'display_price': '¥4,994', 'status_labels': ['NEW'], 'source_url': URL,
                         'evidence_level': 'OFFICIAL_LISTING_CARD', 'scope_status': 'BRAND_AND_KNIT_PATH_MATCHED'},
                        {'product_name': 'UVカーディガン', 'product_url': URL+'GDK00001', 'product_code': 'GDK00001',
                         'display_price': '¥5,489', 'status_labels': [], 'source_url': URL,
                         'evidence_level': 'OFFICIAL_LISTING_CARD', 'scope_status': 'BRAND_AND_KNIT_PATH_MATCHED'},
                        {'product_name': '判定待ちリンク', 'product_url': URL+'WAIT', 'scope_status': 'PRODUCT_SCOPE_REVIEW_REQUIRED'},
                    ],
                },
                'BR-OLD': {
                    'brand_id': 'BR-OLD',
                    'brand_name': 'OLD',
                    'observed_date': old_date,
                    'surface_items': [
                        {'product_name': '昨日の商品', 'product_url': URL+'OLD', 'scope_status': 'BRAND_AND_KNIT_PATH_MATCHED'},
                    ],
                },
            }
            (out/'coverage-state.json').write_text(json.dumps(coverage))
            (out/'latest.json').write_text(json.dumps({
                'observed_date': DATE,
                'active_brand_count': 64,
                'attempted_brand_count': 64,
                'product_observed_brand_count': 1,
                'product_count': 2,
                'scan_status': 'PARTIAL_COVERAGE',
            }))
            generated = publisher.build_observed_product_shards(out)
            self.assertIn('observed-products/manifest.json', generated)
            manifest = json.loads((out/'observed-products/manifest.json').read_text())
            brand = json.loads((out/'observed-products/BR-00004.json').read_text())
            self.assertEqual(manifest['observed_product_count'], 2)
            self.assertEqual(manifest['product_observed_brand_count'], 1)
            self.assertFalse(manifest['formal_product_registration'])
            self.assertEqual(brand['product_count'], 2)
            self.assertFalse(brand['formal_product_registration'])
            self.assertIsNone(brand['records'][0].get('sales_start_date'))
            self.assertFalse((out/'observed-products/BR-OLD.json').exists())
            self.assertNotIn('WAIT', json.dumps(brand, ensure_ascii=False))

    def test_observed_product_export_refuses_count_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp)
            (out/'coverage-state.json').write_text(json.dumps({
                'BR-00004': {
                    'brand_name': 'ROPÉ PICNIC',
                    'observed_date': DATE,
                    'surface_items': [
                        {'product_name': '冷感ニット', 'scope_status': 'BRAND_AND_KNIT_PATH_MATCHED'},
                    ],
                },
            }))
            (out/'latest.json').write_text(json.dumps({
                'observed_date': DATE,
                'active_brand_count': 64,
                'attempted_brand_count': 64,
                'product_observed_brand_count': 1,
                'product_count': 2,
                'scan_status': 'PARTIAL_COVERAGE',
            }))
            with self.assertRaisesRegex(ValueError, 'Observed product export mismatch'):
                publisher.build_observed_product_shards(out)

    def test_corrupt_baseline_is_not_silently_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp)
            (out/'known-products.json').write_text('{broken')
            with self.assertRaises(json.JSONDecodeError):
                pipeline.Pipeline(out, {}, {}, [], DATE, 'flash')


if __name__ == '__main__': unittest.main()
