import json
import pathlib
import sys
import unittest
from urllib.parse import parse_qs, urlsplit

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
import brand64_flash_pipeline as pipeline
import brand64_listing_order as order
import run_brand64_free_direct_scan as scan

SOURCES = json.loads((ROOT/'config/brand64-free-direct-sources.json').read_text())['brands']
ACTIVE = json.loads((ROOT/'config/brand64-active-brands.json').read_text())['active_brands']
IENA = SOURCES['BR-00057']
REGULAR, CARDIGAN, OUTLET = IENA['entry_urls']
DAY = '2026-12-07'


def bay_card(price, status='', name='ウォッシャブルウールシルク Vネックプルオーバー'):
    return ('<li class="item"><a href="/item/detail/iena/cutsew/26080900350030"></a>'
            '<p class="brand">IENA</p>'
            f'<p class="itemName">{name}</p><span class="price">{price}</span>'
            f'<span class="status">{status}</span></li>')


def response(url, html):
    return html, {'url': url, 'sha256': 'test'}


class ListingOrderTests(unittest.TestCase):
    def test_policy_covers_all_brands_and_distinguishes_unverified(self):
        self.assertEqual(set(ACTIVE), set(SOURCES))
        self.assertEqual({b for b, m in SOURCES.items() if not any(order.newest(u,m) for u in m['entry_urls'])},
                         {'BR-00003','BR-00017','BR-00051','BR-00052','BR-00055','BR-00060','BR-00075'})
        summary = pipeline.build_summary(ACTIVE, SOURCES, {'BR-00057': {'observed_date':DAY,
            'successful_page_urls':[OUTLET]}}, DAY)
        self.assertEqual(summary['active_brand_count'], 65)
        self.assertEqual(summary['newest_configured_brand_count'], 58)
        self.assertEqual(summary['newest_observed_brand_count'], 1)
        self.assertEqual(summary['complete_brand_count'], 0)
        self.assertEqual(summary['publication_status'], 'PUBLISH_HOLD')

    def test_five_baycrews_shops_preserve_women_and_category_filters(self):
        for bid, shop in {'BR-00053':'0749','BR-00054':'0999','BR-00056':'0284','BR-00057':'0997','BR-00077':'0498'}.items():
            with self.subTest(shop=shop):
                first, second = SOURCES[bid]['entry_urls'][:2]
                for u, cat in [(first, '231'), (second, '223')]:
                    self.assertEqual(parse_qs(urlsplit(u).query), {
                        'q_mtype':['1'],'q_mccate':[cat],'q_mshop':[shop],'q_ssort':['new']})
        self.assertEqual(OUTLET, 'https://baycrews.jp/item/list?q_mtype=1&q_mccate=231&q_mshop=0997&q_soutlet=1&q_ssort=new')
        self.assertEqual(pipeline.page_budget(IENA, 2, 'flash'), 3)
        self.assertEqual(pipeline.page_budget(SOURCES['BR-00053'], 2, 'flash'), 2)

    def test_outlet_scope_and_sort_do_not_change_on_next_page(self):
        old_pager = OUTLET.replace('&q_ssort=new', '&qPage=1')
        for dest, accepted in [(old_pager, True), (old_pager+'&q_ssort=new', True),
                               (old_pager+'&q_ssort=popular', False),
                               (old_pager.replace('&q_soutlet=1',''), False),
                               (old_pager.replace('231','223'), False),
                               (old_pager.replace('0997','0999'), False),
                               (old_pager.replace('qPage=1','qPage=2'), False)]:
            with self.subTest(dest=dest):
                row = scan.scan_brand('BR-00057', IENA,
                    lambda url: response(url, bay_card('¥7,920')+f'<a class="next" href="{dest}"></a>'),
                    page_urls=[OUTLET], max_pages=1)
                self.assertEqual(bool(row['pending_page_urls']),accepted)
                if accepted:
                    pending = parse_qs(urlsplit(row['pending_page_urls'][0]).query)
                    self.assertEqual(pending['q_ssort'], ['new'])
                    self.assertEqual(pending['q_soutlet'], ['1'])

    def test_newest_status_does_not_use_unsorted_redirect_or_stale_page(self):
        for u, html in [(REGULAR.replace('&q_ssort=new',''),bay_card('¥10,000')),
                        (REGULAR,'<select id="sort-select"><option value="recommend" selected>おすすめ順</option>'
                                 '<option value="new">新着順</option></select>'+bay_card('¥10,000'))]:
            row = scan.scan_brand('BR-00057', IENA, lambda _: response(u,html), page_urls=[REGULAR])
            self.assertEqual(row['surface_items'], [])
            self.assertEqual(order.status(IENA, {**row,'observed_date':DAY},DAY)['state'],'NOT_CONFIRMED')
        row = {'observed_date':'2026-12-06','successful_page_urls':[REGULAR]}
        self.assertEqual(order.status(IENA,row,DAY)['state'],'NOT_ATTEMPTED')

    def test_outlet_does_not_replace_same_day_regular_price_or_claim_a_new_release(self):
        cards = {REGULAR:bay_card('¥12,000','NEW'), OUTLET:bay_card('¥7,920','再入荷')}
        outlet = scan.scan_brand('BR-00057', IENA, lambda url: response(url,cards[url]), page_urls=[OUTLET])
        self.assertEqual(outlet['surface_items'][0]['listing_channel'],'OUTLET')
        known, changes = scan.update_baseline([outlet],{},DAY)
        self.assertFalse(changes[0]['is_new_release_confirmed'])
        for urls in ([REGULAR,OUTLET],[OUTLET,REGULAR]):
            row = scan.scan_brand('BR-00057', IENA, lambda url: response(url,cards[url]), page_urls=urls)
            self.assertEqual(len(row['surface_items']), 1)
            self.assertEqual(row['surface_items'][0]['listing_channel'],'REGULAR')
            self.assertEqual(row['surface_items'][0]['display_price'],'¥12,000')
            self.assertEqual(len(row['sources']),2)
            known, changes = scan.update_baseline([row],known,DAY)
            self.assertFalse(changes)

    def test_legacy_pending_pages_are_archived_not_deleted(self):
        meta = SOURCES['BR-00077']
        old = meta['superseded_entry_urls'][0] + '&qPage=2'
        new = meta['entry_urls'][0] + '&qPage=2'
        row = {'pending_page_urls':[old,new], 'errors':[{'url':old,'reason':'Timeout'}]}
        pipeline.archive_superseded_sources(row,meta,DAY)
        self.assertEqual(row['pending_page_urls'],[new])
        self.assertEqual(row['superseded_sources'][old]['errors'],[{'url':old,'reason':'Timeout'}])
        self.assertTrue(row['superseded_sources'][old]['was_pending'])


if __name__ == '__main__':
    unittest.main()
