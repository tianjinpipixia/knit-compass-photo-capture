"""Durable flash observations, bounded recovery, and independent detail enrichment.

Coverage is certified only for an explicitly audited source scope. Merely finding
cards or exhausting an unrecognised pagination widget never certifies a brand.
"""
import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import json
import hashlib
import pathlib
import re
import time

import run_brand64_free_direct_scan as scan
import brand64_listing_order as listing_order
from jun_care_labels import CARE_REVIEW_VERSION
from official_care_text import CARE_TEXT_ADAPTERS, detail_adapter

REQUIRED_SURFACES = {'NEW', 'PREORDER', 'KNIT', 'CARDIGAN'}
COVERAGE_INCOMPLETE_EXIT = 3  # Saved result is valid, but registered-scope coverage remains incomplete.
FUNCTION = re.compile(r'冷感|遮熱|調温|吸水|速乾|抗菌|防臭|制電|帯電防止|抗ピル|抗起球|アンチピリング|洗濯機|マシンウォッシャブル|UV|UPF|PCM', re.I)
SUPPORTED_CARE = CARE_TEXT_ADAPTERS | {'jun'}
EXPANDED_DETAIL_ADAPTERS = {'baycrews', 'urbanresearch', 'stripe', 'pal', 'jun'}
DETAIL_PARSE_VERSION = 2
STATE_FILES = ('known-products.json', 'coverage-state.json', 'deep-dive-queue.json',
               'flash-history.json', 'detail-results.json')


def read(path, fallback):
    # Corrupt state must fail visibly, never silently become an empty baseline.
    return json.loads(path.read_text()) if path.exists() else fallback


def archive_superseded_sources(row, meta, date):
    """Retain explicitly replaced source failures outside the active queue."""
    retired = set(meta.get('superseded_entry_urls', [])) - set(meta.get('entry_urls', []))
    if not retired: return row
    active = meta.get('entry_urls', [])
    retired = {url for url in recovery_urls(row)
               if (url in retired or listing_order.page_family(url, meta, retired))
               and not listing_order.page_family(url, meta, active)}
    for url in sorted(retired):
        errors = [e for e in row.get('errors', []) if e.get('url') == url]
        pending = url in row.get('pending_page_urls', [])
        if not errors and not pending: continue
        archive = row.setdefault('superseded_sources', {}).setdefault(url, {
            'superseded_at': date, 'replacement_entry_urls': meta.get('entry_urls', []),
            'errors': [], 'was_pending': False})
        archive['errors'].extend(e for e in errors if e not in archive['errors'])
        archive['was_pending'] = archive['was_pending'] or pending
    row['errors'] = [e for e in row.get('errors', []) if e.get('url') not in retired]
    row['pending_page_urls'] = [u for u in row.get('pending_page_urls', []) if u not in retired]
    return row


def recovery_urls(row):
    return list(dict.fromkeys(row.get('pending_page_urls', []) +
                             [e['url'] for e in row.get('errors', []) if e.get('url')]))


def retryable_urls(row):
    # A saved pending page may have failed with a permanent/access error in
    # flash. Keep it durable, but do not hammer it again in the same run.
    blocked = {e.get('url') for e in row.get('errors', []) if
               re.search(r'HTTP Error (?:401|403|404|429)|SOURCE_ACCESS_CHALLENGE|NO_SUPPORTED_PRODUCT_CARDS|Source exceeds size limit|redirect error', e['reason'])}
    urls = [u for u in row.get('pending_page_urls', []) if u not in blocked]
    for error in row.get('errors', []):
        reason = error['reason']
        if re.search(r'Timeout|timed out|HTTP Error: 5\d\d|HTTPError: HTTP Error 5\d\d|Connection|URLError|OSError|BUDGET_EXHAUSTED', reason):
            if error.get('url') and error['url'] not in blocked: urls.append(error['url'])
    return list(dict.fromkeys(urls))


def merge_row(previous, row, date):
    same_day = previous and previous.get('observed_date') == date
    old = previous if same_day else {}
    successful = row.get('successful_page_urls', [])
    attempted = row.get('attempted_page_urls', [])
    merged = {**row, 'observed_date': date, 'last_attempt_at_utc': scan.now()}
    if previous and previous.get('superseded_sources'):
        merged['superseded_sources'] = previous['superseded_sources']
    merged['successful_page_urls'] = list(dict.fromkeys(old.get('successful_page_urls', []) + successful))
    merged['attempted_page_urls'] = list(dict.fromkeys(old.get('attempted_page_urls', []) + attempted))
    merged['errors'] = [e for e in old.get('errors', []) if e.get('url') not in attempted] + row['errors']
    outstanding = [u for u in recovery_urls(previous or {}) if u not in successful and u not in attempted]
    merged['pending_page_urls'] = list(dict.fromkeys(outstanding + row['pending_page_urls']))
    items = {}
    for item in old.get('surface_items', []) + row['surface_items']:
        identity = scan.product_identity(item)
        items[identity] = scan.merge_product(items.get(identity), item)
    merged['surface_items'] = list(items.values())
    links = {i['product_url']: i for i in old.get('unverified_link_candidates', [])}
    links.update({i['product_url']: i for i in row.get('unverified_link_candidates', [])})
    merged['unverified_link_candidates'] = list(links.values())
    merged['sources'] = old.get('sources', []) + row.get('sources', [])
    if any(i.get('scope_status') == 'BRAND_AND_KNIT_PATH_MATCHED' for i in items.values()):
        merged['scan_status'] = 'PRODUCTS_OBSERVED'
    return merged


def coverage(row, meta, date):
    reasons = []
    if row.get('observed_date') != date: reasons.append('NOT_CHECKED_TODAY')
    entries = meta.get('entry_urls', [])
    if not entries: reasons.append('NO_CONFIGURED_SOURCES')
    if set(entries) - set(row.get('successful_page_urls', [])): reasons.append('ENTRY_NOT_VERIFIED')
    if row.get('errors'): reasons.append('FETCH_OR_EXTRACTION_FAILED')
    if row.get('pending_page_urls'): reasons.append('PAGES_PENDING')
    # Existing source adapters have no completeness audit. Keep them unverified.
    audit = meta.get('coverage_audit', {})
    if not (audit.get('reviewed_at') and audit.get('evidence_url') and
            audit.get('pagination_verified') is True and
            set(audit.get('entry_urls', [])) == set(entries) and
            REQUIRED_SURFACES <= set(audit.get('surfaces', []))):
        reasons.append('SOURCE_SCOPE_AUDIT_REQUIRED')
    if row.get('unverified_link_candidates'): reasons.append('PRODUCT_SCOPE_REVIEW_REQUIRED')
    return {'status': 'COMPLETE_REGISTERED_SCOPE' if not reasons else 'INCOMPLETE', 'reasons': reasons}


def build_summary(active, sources, rows, date):
    statuses = []
    for bid, name in active.items():
        row = rows.get(bid, {})
        check = coverage(row, sources.get(bid, {}), date)
        current = row.get('observed_date') == date
        count = sum(i.get('scope_status') == 'BRAND_AND_KNIT_PATH_MATCHED' for i in row.get('surface_items', [])) if current else 0
        statuses.append({'brand_id': bid, 'brand_name': name, 'coverage': check,
                         'newest_order': listing_order.status(sources.get(bid, {}), row, date),
                         'product_count': count, 'last_attempt_at_utc': row.get('last_attempt_at_utc'),
                         'pending_page_urls': row.get('pending_page_urls', []),
                         'errors': row.get('errors', []),
                         'unverified_link_candidate_count': len(row.get('unverified_link_candidates', [])) if current else 0})
    incomplete = [r['brand_id'] for r in statuses if r['coverage']['status'] != 'COMPLETE_REGISTERED_SCOPE']
    missing = [b for b in active if rows.get(b, {}).get('observed_date') != date]
    return {'format': 'KC_BRAND64_FREE_DIRECT_SCAN', 'schema_version': '2.0',
            'collector': 'CHATGPT_OFFICIAL_DIRECT', 'collection_method': 'DIRECT_HTTP_NO_AI_API',
            'observed_date': date, 'generated_at_utc': scan.now(),
            'active_brand_count': len(active), 'attempted_brand_count': len(active)-len(missing),
            'product_observed_brand_count': sum(r['product_count'] > 0 for r in statuses),
            'product_count': sum(r['product_count'] for r in statuses),
            'complete_brand_count': len(active)-len(incomplete), 'unresolved_brand_ids': incomplete,
            'not_attempted_brand_ids': missing, 'pending_page_count': sum(len(r['pending_page_urls']) for r in statuses),
            'scan_status': 'COMPLETE_REGISTERED_SCOPE' if not incomplete else 'PARTIAL_COVERAGE',
            'newest_configured_brand_count': sum(bool(r['newest_order']['entry_urls']) for r in statuses),
            'newest_observed_brand_count': sum(r['newest_order']['state'] == 'OBSERVED' for r in statuses),
            'ai_api_request_count': 0, 'billing_enabled_by_this_job': False,
            'publication_status': 'PUBLISH_HOLD', 'human_review_required': True,
            'sales_quantity_estimation': 'FORBIDDEN', 'brands': statuses}


def queue_deep(changes, queue, tier, sources, date):
    for item in changes:
        if item['delta_type'] != 'FIRST_OBSERVED_CANDIDATE': continue
        bid = item['brand_id']
        reasons = []
        if bid in tier: reasons.append('PRIORITY_BRAND')
        if FUNCTION.search(item['product_name']): reasons.append('FUNCTION_SIGNAL')
        if not reasons: continue
        key = bid+'|'+item['product_url']
        queue.setdefault(key, {'brand_id': bid, 'product_url': item['product_url'],
                              'product_name': item['product_name'], 'queued_date': date,
                              'reasons': reasons, 'status': 'PENDING', 'attempts': 0})
    for bid, meta in sources.items():
        for url in meta.get('watch_product_urls', []):
            key = bid+'|'+url
            task = queue.setdefault(key, {'brand_id': bid, 'product_url': url,
                                         'queued_date': date, 'reasons': [], 'status': 'PENDING', 'attempts': 0})
            if 'OWNER_WATCH' not in task['reasons']:
                task['reasons'].append('OWNER_WATCH')
    return queue


def retry_expanded_detail(task, meta):
    return (detail_adapter(meta) in EXPANDED_DETAIL_ADAPTERS
            and task.get('status') == 'REVIEW_REQUIRED'
            and task.get('error') == 'ValueError: No matching official product detail found'
            and task.get('detail_parse_version', 1) < DETAIL_PARSE_VERSION)


def care_gap_keys(rows, details, queue, selected, sources, date, limit=8, history=()):
    """Give existing listings a bounded turn on supported storefronts."""
    candidates = {}
    last_brand_attempt = {}
    current_keys = set()
    for task in queue.values():
        brand_id, attempt = task.get('brand_id'), task.get('care_attempt_date') or ''
        last_brand_attempt[brand_id] = max(last_brand_attempt.get(brand_id, ''), attempt)
    preserved = {}
    for item in history:
        preserved.setdefault(item.get('brand_id'), []).append(item)
    for brand_id in selected:
        row = rows.get(brand_id, {})
        if detail_adapter(sources.get(brand_id, {})) not in SUPPORTED_CARE:
            continue
        current = row.get('surface_items', []) if row.get('observed_date') == date else []
        current_keys.update(brand_id+'|'+item['product_url'] for item in current if item.get('product_url'))
        for item in [*current, *preserved.get(brand_id, [])]:
            url = item.get('product_url')
            if not url or item.get('scope_status') not in {
                    'BRAND_AND_KNIT_PATH_MATCHED', 'OFFICIAL_REGULAR_LINE_WOMENS_KNIT_CONFIRMED'}:
                continue
            key = brand_id+'|'+url
            task = queue.get(key, {})
            if (details.get(key, {}).get('care_review_version') == CARE_REVIEW_VERSION
                    or (task.get('last_attempt_date') == date and not retry_expanded_detail(task, sources[brand_id]))):
                continue
            candidates.setdefault(brand_id, set()).add((key, brand_id, url))

    keys = []
    brands = sorted(candidates, key=lambda brand: (last_brand_attempt.get(brand, ''), brand))
    storefronts = {}
    for brand in brands:
        storefronts.setdefault(detail_adapter(sources[brand]), deque()).append(brand)
    buckets = deque()
    while any(storefronts.values()):
        for storefront in storefronts.values():
            if storefront:
                brand = storefront.popleft()
                buckets.append(deque(sorted(candidates[brand], key=lambda row: (
                    queue.get(row[0], {}).get('last_attempt_date', ''), row[0] not in current_keys, row[0]))))
    while buckets and len(keys) < limit:
        bucket = buckets.popleft()
        key, brand_id, url = bucket.popleft()
        queue.setdefault(key, {'brand_id': brand_id, 'product_url': url, 'queued_date': date,
                               'reasons': ['CARE_LABEL_GAP'], 'status': 'PENDING', 'attempts': 0})
        keys.append(key)
        if bucket:
            buckets.append(bucket)
    return keys


def needs_watched_care(task, detail, sources):
    return ('OWNER_WATCH' in task['reasons']
            and detail_adapter(sources[task['brand_id']]) in SUPPORTED_CARE
            and (detail.get('care_label') or {}).get('status') != 'verified')


def markdown(summary, events, deep_queue):
    lines = ['# 新商品速報・巡回確認', f"観測日：{summary['observed_date']}", '',
             f"登録範囲の確認完了：{summary['complete_brand_count']}/{summary['active_brand_count']}ブランド。",
             f"本日観測した商品：{summary['product_count']}件。MD用の蓄積として保持します。",
             '初回発見と発売日は区別します。未確認・未取得を「新商品なし」と判定しません。', '',
             '## 本日初めて見つけた商品（発売日未確認）', '',
             '|ブランド|商品|掲載価格|取得元|', '|---|---|---|---|']
    def safe(value): return str(value or '未確認').replace('|', '／').replace('\n', ' ')
    fresh = [e for e in events if e['delta_type'] == 'FIRST_OBSERVED_CANDIDATE']
    for e in fresh:
        lines.append(f"|{safe(e['brand_name'])}|{safe(e['product_name'])}|{safe(e.get('display_price'))}|[公式商品]({e['product_url']})|")
    if not fresh: lines.append('本日の初回発見記録はありません。巡回未完了の場合、新商品がないことを意味しません。')
    lines += ['', '## ブランド・婦人対象の判定待ちリンク', '']
    for event in events:
        if event['delta_type'] == 'UNVERIFIED_LISTING_CANDIDATE':
            lines.append('- '+safe(event['brand_name'])+'：[候補商品]('+event['product_url']+') '+safe(event['product_name']))
    states = {'OBSERVED': '取得済', 'NOT_CONFIRMED': '取得未確認',
              'NOT_ATTEMPTED': '未巡回', 'UNVERIFIED': '並び順未確認'}
    lines += ['', '## ブランド別の確認状況', '',
              '|ブランド|新着順|確認|本日観測商品|残ページ|', '|---|---|---|---:|---:|']
    for r in summary['brands']:
        label = '登録範囲を確認' if r['coverage']['status'] == 'COMPLETE_REGISTERED_SCOPE' else '未完了'
        order = states[r.get('newest_order', {}).get('state', 'UNVERIFIED')]
        lines.append(f"|{r['brand_name']}|{order}|{label}|{r['product_count']}|{len(r['pending_page_urls'])}|")
    labels = {'NOT_CHECKED_TODAY': '当日未確認', 'NO_CONFIGURED_SOURCES': '確認先未設定',
              'ENTRY_NOT_VERIFIED': '入口の取得・解析未完了', 'FETCH_OR_EXTRACTION_FAILED': '取得または解析失敗',
              'PAGES_PENDING': '未取得ページあり', 'SOURCE_SCOPE_AUDIT_REQUIRED': '新着・予約・ニット・カーディガンとページ送りの範囲検証待ち',
              'PRODUCT_SCOPE_REVIEW_REQUIRED': 'ブランド・婦人対象の判定待ち'}
    lines += ['', '## 未確認箇所・再取得対象']
    for r in summary['brands']:
        if not r['coverage']['reasons']: continue
        lines += ['', '### '+r['brand_name'], '／'.join(labels[x] for x in r['coverage']['reasons'])]
        lines += ['- '+u for u in r['pending_page_urls']]
        lines += ['- '+e['reason']+'：'+e.get('url', '未設定') for e in r['errors']]
    waiting = sum(v['status'] != 'COMPLETE' for v in deep_queue.values())
    lines += ['', f'深掘り待ち：{waiting}件。速報は詳細調査の完了を待たず保存します。',
              '詳細・混率・発売日等の不明点は未確認。正式マスター・顧客公開は確認後。']
    return '\n'.join(lines)+'\n'


class Pipeline:
    def __init__(self, out, active, sources, tier, date, stage):
        self.out, self.active, self.sources, self.tier, self.date, self.stage = out, active, sources, tier, date, stage
        # If the durable product baseline is missing, the first successful run is
        # a recovery baseline. Its products must not be reported as newly found.
        self.baseline_initialization = not (out/'known-products.json').exists()
        self.known = read(out/'known-products.json', {})
        self.rows = read(out/'coverage-state.json', {})
        for bid, row in self.rows.items():
            archive_superseded_sources(row, sources.get(bid, {}), date)
        self.queue = read(out/'deep-dive-queue.json', {})
        from brand64_history_store import read_history
        self.history = read_history(out)
        self.details = read(out/'detail-results.json', {})
        stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        self.run_dir = out/date/(stamp+'-'+stage)
        self.run_dir.mkdir(parents=True, exist_ok=True)

    def checkpoint(self):
        for row in self.rows.values():
            if row.get('observed_date') == self.date:
                row['collector'] = 'CHATGPT_OFFICIAL_DIRECT'
                row['collection_method'] = 'DIRECT_HTTP_NO_AI_API'
        summary = build_summary(self.active, self.sources, self.rows, self.date)
        summary['stage'] = self.stage
        summary['artifact_path'] = str(self.run_dir/'scan.json')
        # History first: a crash before baseline save may duplicate a detection, but
        # must never suppress an event already incorporated into the baseline.
        from brand64_history_store import write_history
        write_history(self.out, self.history)
        for name, value in [('known-products.json', self.known),
                            ('coverage-state.json', self.rows), ('deep-dive-queue.json', self.queue),
                            ('detail-results.json', self.details)]:
            scan.save(self.out/name, value)
        events = [self.history[key] for key in sorted(self.history) if self.history[key]['observed_date'] == self.date]
        # Full legacy identity records are already in the checksummed history and
        # canonical records. Repeating them in each exported event can exceed
        # Git's file size limit even when each saved history shard is valid.
        exported_events = [{k: v for k, v in e.items() if k != 'legacy_identity_records'} for e in events]
        candidates = [e for e in exported_events if e['delta_type'] != 'BASELINE_INITIALIZATION']
        summary['first_observed_candidate_count'] = sum(e['delta_type'] == 'FIRST_OBSERVED_CANDIDATE' for e in events)
        summary['candidate_delta_count'] = len(candidates)
        summary['baseline_initialization_count'] = sum(e['delta_type'] == 'BASELINE_INITIALIZATION' for e in events)
        scan.save(self.run_dir/'scan.json', {**summary, 'observations': self.rows, 'candidate_deltas': exported_events})
        scan.save(self.out/'feed.json', {'format': 'KC_BRAND64_OWNER_FLASH', 'schema_version': '1.0',
                  'summary': summary, 'candidates': candidates,
                  'deep_dive_pending_count': sum(v['status'] != 'COMPLETE' for v in self.queue.values())})
        scan.save(self.out/'latest.json', summary)
        scan.save(self.out/'flash-latest.json', {'observed_date': self.date,
                  'collector': 'CHATGPT_OFFICIAL_DIRECT', 'collection_method': 'DIRECT_HTTP_NO_AI_API',
                  'candidates': candidates,
                  'publication_status': 'PUBLISH_HOLD', 'human_review_required': True})
        text = markdown(summary, events, self.queue)
        (self.out/'summary.md').write_text(text)
        (self.run_dir/'summary.md').write_text(text)
        return summary

    def accept(self, row):
        bid = row['brand_id']
        self.rows[bid] = merge_row(self.rows.get(bid), row, self.date)
        self.known, changes = scan.update_baseline(
            [row], self.known, self.date,
            baseline_initialization=self.baseline_initialization)
        for item in row.get('unverified_link_candidates', []):
            identity = 'UNVERIFIED|'+bid+'|'+item['product_url']
            self.history.setdefault(identity, {**item, 'brand_id': bid, 'brand_name': row['brand_name'],
                'observed_date': self.date, 'discovered_at_utc': scan.now(),
                'delta_type': 'UNVERIFIED_LISTING_CANDIDATE', 'is_new_release_confirmed': False,
                'publication_status': 'PUBLISH_HOLD', 'human_review_required': True})
        for change in changes:
            record = {**change, 'observed_date': self.date, 'discovered_at_utc': scan.now(),
                      'research_status': 'FLASH_UNCONFIRMED_DETAILS'}
            identity = self.date+'|'+bid+'|'+change['product_url']+'|'+change['delta_type']
            if change['delta_type'] == 'OBSERVED_FIELD_CHANGE':
                identity += '|'+hashlib.sha256(json.dumps(change, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
            self.history.setdefault(identity, record)
        # Rebuild pending work from the durable event history if an earlier process
        # died after baseline persistence but before queue persistence.
        queue_deep(list(self.history.values()), self.queue, self.tier, self.sources, self.date)
        self.checkpoint()


def page_budget(meta, default, stage=None):
    """Keep the default flash and retry limits, with explicit per-brand exceptions.

    Brand-specific max_retry_pages is not a new crawl. It is used by the
    existing same-run retry stage for already-discovered official listing URLs.
    Existing max_pages_per_stage (e.g. DoCLASSE) stays effective as before.
    """
    configured = int(meta.get('max_pages_per_stage', default))
    if stage == 'flash':
        configured = max(configured, int(meta.get('max_flash_pages', default)))
    if stage == 'retry':
        configured = max(configured, int(meta.get('max_retry_pages', default)))
    return min(16, max(default, configured))


def interleave_hosts(selected, sources):
    # Do not let four workers wait behind the same host's rate-limit lock.
    groups = {}
    for bid in selected:
        entry = sources.get(bid, {}).get('entry_urls', [''])
        host = scan.urlsplit(entry[0] if entry else '').hostname or bid
        groups.setdefault(host, deque()).append(bid)
    order = []
    while any(groups.values()):
        for queue in groups.values():
            if queue: order.append(queue.popleft())
    return order


def detail_batches(tasks, limit, workers=4):
    """Keep at most one product in flight per official host."""
    by_host = {}
    for task in tasks:
        hostname = scan.urlsplit(task[1]['product_url']).hostname
        by_host.setdefault(hostname, deque()).append(task)
    ready = deque(by_host.values())
    while ready and limit > 0:
        batch = []
        for _ in range(min(workers, limit, len(ready))):
            queue = ready.popleft()
            batch.append(queue.popleft())
            if queue:
                ready.append(queue)
        limit -= len(batch)
        yield batch


def run(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--brand', action='append')
    parser.add_argument('--output-root', default=str(scan.OUT))
    parser.add_argument('--date', default=scan.today())
    parser.add_argument('--stage', choices=['flash', 'retry', 'deep', 'check'], default='flash')
    parser.add_argument('--budget-seconds', type=int, default=180)
    parser.add_argument('--max-pages', type=int, default=4)
    parser.add_argument('--detail-limit', type=int, default=16)
    args = parser.parse_args(argv)
    if args.date != scan.today(): parser.error('Live observations cannot be backdated')
    if not 1 <= args.max_pages <= 16 or not 1 <= args.budget_seconds <= 300: parser.error('Bounded execution limits required')
    if not 1 <= args.detail_limit <= 96: parser.error('Detail limit must be between 1 and 96')
    active = read(scan.ROOT/'config/brand64-active-brands.json', {})['active_brands']
    sources = read(scan.ROOT/'config/brand64-free-direct-sources.json', {})['brands']
    tier = read(scan.ROOT/'config/brand64-md-monitoring.json', {})['tiered_analysis']['tier_a_deep_dive_brand_ids']
    if args.brand and set(args.brand)-set(active): parser.error('Unknown brand')
    selected = [b for b in active if not args.brand or b in args.brand]
    selected.sort(key=lambda b: (b != 'BR-00004', b not in tier, list(active).index(b)))
    pipe = Pipeline(pathlib.Path(args.output_root), active, sources, tier, args.date, args.stage)
    if args.stage == 'check':
        summary = pipe.checkpoint()
        print(json.dumps(summary, ensure_ascii=False))
        return 0 if summary['complete_brand_count'] == len(active) else COVERAGE_INCOMPLETE_EXIT
    deadline = time.monotonic()+args.budget_seconds
    # The one scheduled recovery pass gives slow sources up to 30 seconds.
    # No in-request loop; access errors remain excluded by retryable_urls.
    fetch = scan.Fetcher(pipe.run_dir/'evidence', deadline=deadline,
                         request_timeout=30 if args.stage == 'retry' else 15)
    pipe.checkpoint()  # All 64 brands are visible even before the first request.
    if args.stage in {'flash', 'retry'}:
        def collect(bid):
            meta = sources.get(bid, {'brand_name': active[bid]})
            old = pipe.rows.get(bid, {})
            urls = list(dict.fromkeys(meta.get('entry_urls', [])+recovery_urls(old))) if args.stage == 'flash' else retryable_urls(old)
            # Python's stable sort keeps category/brand source order within each priority.
            urls.sort(key=lambda url: not listing_order.newest(url, meta))
            try:
                return scan.scan_brand(bid, meta, fetch, page_urls=urls, max_pages=page_budget(meta, args.max_pages, args.stage))
            except Exception as exc:
                # Preserve this brand as failed without losing other brands' results.
                return {'brand_id': bid, 'brand_name': active[bid], 'scan_status': 'UNRESOLVED',
                        'surface_items': [], 'sources': [], 'errors': [{'url': u, 'reason': 'UNEXPECTED_COLLECTOR_ERROR: '+str(exc)[:300]} for u in urls],
                        'pending_page_urls': urls, 'successful_page_urls': [], 'attempted_page_urls': []}
        if args.stage == 'retry': selected = [b for b in selected if retryable_urls(pipe.rows.get(b, {}))]
        selected = interleave_hosts(selected, sources)
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(collect, bid) for bid in selected]
            for future in as_completed(futures): pipe.accept(future.result())
    else:
        queue_deep(list(pipe.history.values()), pipe.queue, tier, sources, args.date)
        gap_keys = care_gap_keys(pipe.rows, pipe.details, pipe.queue, selected, sources, args.date,
                                 limit=max(8, args.detail_limit*3//4), history=pipe.known.values())
        priority = {key: index for index, key in enumerate(gap_keys)}
        ordered = sorted(pipe.queue.items(), key=lambda kv: ('OWNER_WATCH' not in kv[1]['reasons'],
                         not retry_expanded_detail(kv[1], sources.get(kv[1]['brand_id'], {})),
                         priority.get(kv[0], len(priority)), kv[1].get('last_attempt_date', ''),
                         kv[1]['queued_date'], kv[0]))
        eligible = []
        for key, task in ordered:
            if (task['brand_id'] not in selected
                    or (task['status'] == 'COMPLETE' and key not in priority
                        and not needs_watched_care(task, pipe.details.get(key, {}), sources))
                    or (task.get('last_attempt_date') == args.date
                        and not retry_expanded_detail(task, sources[task['brand_id']]))):
                continue
            eligible.append((key, task))

        def collect_detail(entry):
            key, task = entry
            try:
                detail, evidence = scan.fetch_product_detail(fetch, task['product_url'], sources[task['brand_id']])
                return key, task, detail, evidence, None
            except (OSError, ValueError, TimeoutError) as exc:
                return key, task, None, None, scan.source_error(task['product_url'], exc)

        pending_checkpoint = 0
        with ThreadPoolExecutor(max_workers=4) as pool:
            for batch in detail_batches(eligible[:args.detail_limit], args.detail_limit):
                if time.monotonic() >= deadline:
                    break
                for key, task, detail, evidence, error in pool.map(collect_detail, batch):
                    if error and 'BUDGET_EXHAUSTED' in error['reason']:
                        continue
                    task['attempts'] += 1
                    task['last_attempt_date'] = args.date
                    task['detail_parse_version'] = DETAIL_PARSE_VERSION
                    supported = detail_adapter(sources[task['brand_id']]) in SUPPORTED_CARE
                    if supported:
                        task['care_attempt_date'] = args.date
                    if error:
                        task['status'] = 'REVIEW_REQUIRED'
                        task['error'] = error['reason']
                    else:
                        detail.update({'source_sha256': evidence['sha256'], 'retrieved_at_utc': evidence['retrieved_at_utc'],
                                       'publication_status': 'PUBLISH_HOLD', 'human_review_required': True})
                        if supported:
                            detail['care_review_version'] = CARE_REVIEW_VERSION
                        pipe.details[key] = detail
                        task['status'] = 'COMPLETE'
                        task.pop('error', None)
                    pending_checkpoint += 1
                if pending_checkpoint >= 8:
                    pipe.checkpoint()
                    pending_checkpoint = 0
    summary = pipe.checkpoint()
    print(json.dumps({k: summary[k] for k in ('stage', 'product_count', 'complete_brand_count', 'pending_page_count')}, ensure_ascii=False))
    # Transport/extraction gaps are recorded; coverage is a separate, strict gate.
    return 0
