#!/usr/bin/env python3
"""No-key, no-AI-API official source collector. Observations are review candidates.

A fetched page is never proof of exhaustive brand coverage. Unavailable/unsupported
pages stay in the unresolved queue; old products are never deleted on absence.
"""
import argparse
import brand_direct_adapters as adapters
import brand64_listing_order as listing_order
from jun_care_labels import ASSET_ORIGIN, REVIEWED_PATHS, care_from_strip
from official_care_text import add_world_listing_features, dot_detail, dot_detail_request, read_care_detail
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import gzip
import hashlib
from html.parser import HTMLParser
import json
import pathlib
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, parse_qs, urlencode

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / 'data/brand-md-monitoring/direct-scans'
UA = 'KnitCompassOfficialMonitor/1.0'
OFFICIAL_HOSTS = {host for meta in json.loads((ROOT/'config/brand64-free-direct-sources.json').read_text())['brands'].values() for host in ([urlsplit(u).hostname for u in meta.get('entry_urls',[]) + meta.get('watch_product_urls',[])] + meta.get('official_redirect_hosts',[]))}
MAX_BYTES = 4_000_000
ONWARD_LISTING_BYTES = 8_000_000

def source_byte_limit(url):
    # Current Onward category HTML is ~7.5 MB even with ten cards. Give only
    # verified women/brand/category listings a bounded exception, not all hosts.
    p = urlsplit(url); q = parse_qs(p.query)
    if (p.hostname == 'crosset.onward.co.jp' and p.path == '/items' and
            q.get('bc') in (['002'], ['003']) and q.get('gc') == ['2'] and
            q.get('du') == ['2'] and q.get('pp') == ['10'] and
            q.get('scc') in (['1004'], ['1005'])):
        return ONWARD_LISTING_BYTES
    return MAX_BYTES

VOID = {'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}

class Node:
    def __init__(self, tag='', attrs=(), parent=None):
        self.tag, self.attrs, self.parent = tag, dict(attrs), parent
        self.children = []
    def walk(self):
        yield self
        for x in self.children:
            if isinstance(x, Node): yield from x.walk()
    def text(self):
        if self.tag in {'script','style','noscript'}: return ''
        return ' '.join(x.text() if isinstance(x, Node) else x for x in self.children).strip()
    def has_class(self, name): return name in self.attrs.get('class','').split()
    def cls(self, name): return next((n for n in self.walk() if n.has_class(name)), None)

class Document(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.root = Node(); self.current = self.root
        self.feed(html)
    def handle_starttag(self, tag, attrs):
        n = Node(tag, attrs, self.current); self.current.children.append(n)
        if tag not in VOID: self.current = n
    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID: self.handle_endtag(tag)
    def handle_endtag(self, tag):
        n = self.current
        while n.parent:
            if n.tag == tag: self.current = n.parent; return
            n = n.parent
    def handle_data(self, data): self.current.children.append(data)


def clean(text): return re.sub(r'\s+', ' ', str(text or '')).strip()
def norm(text): return re.sub(r'[^\w]', '', unicodedata.normalize('NFKD', text).casefold())
def now(): return dt.datetime.now(dt.timezone.utc).isoformat()
def today(): return dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date().isoformat()
def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix+'.tmp')
    temporary.write_text(json.dumps(obj, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    temporary.replace(path)
def canonical(url):
    p = urlsplit(url)
    # Preserve product identity in query parameters; only remove known tracking/color variants.
    q = [(k,v) for k,v in parse_qsl(p.query) if not k.startswith('utm_') and k not in {'cc','color','srsltid'}]
    return urlunsplit((p.scheme,p.netloc,p.path,urlencode(q),''))
def public_url(url):
    p = urlsplit(url)
    if p.scheme != 'https' or not p.hostname or p.username or p.password or p.port not in (None,443):
        raise ValueError('Only public HTTPS sources are supported')
    if p.hostname not in OFFICIAL_HOSTS:
        raise ValueError('Redirect/source host is not in the configured official source allowlist')

class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        public_url(newurl)
        return super().redirect_request(req,fp,code,msg,headers,newurl)

class Fetcher:
    def __init__(self, evidence_root, deadline=None, request_timeout=15):
        if not 0 < request_timeout <= 30:
            raise ValueError('Request timeout must be in (0, 30] seconds')
        self.root = evidence_root
        self.deadline = deadline
        self.request_timeout = request_timeout
        self.guard = threading.Lock(); self.locks = {}; self.last = {}; self.count = 0
        self.care_image_hashes = {}
    def care_image_sha(self, url):
        if url in self.care_image_hashes:
            return self.care_image_hashes[url]
        if not any(url == ASSET_ORIGIN + path for path in REVIEWED_PATHS):
            raise ValueError('Unreviewed JUN care image URL')
        remaining = self.request_timeout if self.deadline is None else self.deadline-time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Care image request exceeds run budget')
        request = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'image/gif'})
        with urllib.request.build_opener(SafeRedirect()).open(request, timeout=min(remaining, 5)) as response:
            data = response.read(32769)
            if response.url != url or len(data) > 32768 or not data.startswith((b'GIF87a', b'GIF89a')):
                raise ValueError('Unexpected JUN care image')
        digest = hashlib.sha256(data).hexdigest()
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / (digest+'.gif')).write_bytes(data)
        self.care_image_hashes[url] = digest
        return digest
    def __call__(self, url):
        public_url(url)
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise TimeoutError('BUDGET_EXHAUSTED: resume from saved queue')
        host = urlsplit(url).hostname
        with self.guard: lock = self.locks.setdefault(host,threading.Lock())
        with lock:
            time.sleep(max(0,1.5-(time.monotonic()-self.last.get(host,0))))
            if self.deadline is not None and time.monotonic() >= self.deadline:
                raise TimeoutError('BUDGET_EXHAUSTED: resume from saved queue')
            self.last[host] = time.monotonic()
            with self.guard: self.count += 1
            headers = {'User-Agent': UA, 'Accept': 'text/html'}
            parts = urlsplit(url)
            if parts.hostname == 'www.dot-st.com' and parts.path == '/async/cb/item/sub/':
                params = parse_qs(parts.query)
                referer = params.get('ga_url', [])
                if len(referer) != 1 or not re.fullmatch(r'/[\w-]+/disp/item/[0-9]+/', referer[0]):
                    raise ValueError('Unexpected and ST product detail parameters')
                headers.update(Accept='application/json')
                headers['X-Requested-With'] = 'XMLHttpRequest'
                headers['Referer'] = 'https://www.dot-st.com' + referer[0]
            req = urllib.request.Request(url, headers=headers)
            timeout = self.request_timeout
            if self.deadline is not None:
                timeout = min(timeout, self.deadline-time.monotonic())
                if timeout <= 0: raise TimeoutError('BUDGET_EXHAUSTED: resume from saved queue')
            with urllib.request.build_opener(SafeRedirect()).open(req,timeout=timeout) as r:
                byte_limit = min(source_byte_limit(url), source_byte_limit(r.url))
                data = r.read(byte_limit+1)
                if len(data)>byte_limit: raise ValueError('Source exceeds size limit')
                if not any(t in r.headers.get('Content-Type','') for t in ('html','json')): raise ValueError('Not an HTML/JSON source')
                html = data.decode(r.headers.get_content_charset() or 'utf-8',errors='replace')
                final_url = r.url
        sha = hashlib.sha256(data).hexdigest()
        path = self.root / (sha+'.html.gz'); path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(gzip.compress(data,mtime=0))
        return html, {'requested_url':url,'url':final_url,'retrieved_at_utc':now(),'sha256':sha,'evidence_path':str(path)}


def jun_items(doc, source, meta):
    items = {}
    pattern = re.compile(r'^/'+re.escape(meta['slug'])+r'/product/tops/(?:knit-sweater|cardigan)/([^/]+)$')
    for n in doc.root.walk():
        if not n.has_class('content-cassette'): continue
        link = next((a.attrs.get('href') for a in n.walk() if a.tag=='a' and a.has_class('content-cassette__link')),None)
        if not link: continue
        url = canonical(urljoin(source,link)); match = pattern.match(urlsplit(url).path)
        if not match or urlsplit(url).hostname!=urlsplit(source).hostname: continue
        name = n.cls('item-name'); brand = n.cls('brand-name'); price = n.cls('item-price'); tags = n.cls('item-tag')
        if name is None or brand is None or not adapters.matches(clean(brand.text()),meta): continue
        if re.search(r'KIDS|キッズ|メンズ', name.text(), re.I): continue
        items[url] = {'product_name':clean(name.text()),'product_code':match[1], 'product_url':url,
            'display_price':clean(price.text()) if price else '',
            'status_labels':[clean(x.text()) for x in tags.walk() if x.tag=='span' and clean(x.text())] if tags else [],
            'evidence_level':'OFFICIAL_LISTING_CARD','scope_status':'BRAND_AND_KNIT_PATH_MATCHED',
            'source_url':source}
    return list(items.values())


def generic_items(doc, source, meta):
    # Conservative discovery only: a brand home page may link other brands/men.
    # These links require scope verification and do not count as confirmed products.
    items = {}
    for a in doc.root.walk():
        if a.tag!='a' or not a.attrs.get('href'): continue
        url = canonical(urljoin(source,a.attrs['href']))
        if urlsplit(url).hostname != urlsplit(source).hostname: continue
        if not re.search(r'/products?/|/item/|/goods/|/commodity/', url): continue
        text = clean(a.text()) or clean(' '.join(n.attrs.get('alt','') for n in a.walk() if n.tag=='img'))
        if not re.search(r'ニット|セーター|カーディガン|knit|cardigan',text,re.I): continue
        if re.search(r'KIDS|キッズ|メンズ|MEN\b',text,re.I): continue
        if len(text)>500 or not text: continue
        items[url]={'product_name':text,'product_url':url,'display_price':'','status_labels':[],
                    'evidence_level':'OFFICIAL_PAGE_LINK','scope_status':'BRAND_AND_GENDER_REVIEW_REQUIRED','source_url':source}
    return list(items.values())


# J'aDoRe JUN ONLINE's product icon legend: /help/detail05-7.html#anker3
JUN_FUNCTION_ICONS = {
    '/common/img/sustainable/MMJ-02.png': '手洗い可',
    '/common/img/sustainable/MMJ-01.png': '洗濯機洗い可',
    '/common/img/sustainable/MFC-900.png': '抗ピリング',
    '/common/img/sustainable/MFC-904.png': '帯電防止',
    '/common/img/sustainable/MFC-300.png': 'UVカット',
    '/common/img/sustainable/MFC-301.png': 'UVカット',
    '/common/img/sustainable/MFC-302.png': 'UVカット',
    '/common/img/sustainable/MFC-303.png': '遮熱',
    '/common/img/sustainable/MFC-400.png': '吸水速乾',
    '/common/img/sustainable/MFC-401.png': '吸水',
    '/common/img/sustainable/MFC-402.png': '速乾',
    '/common/img/sustainable/MFC-504.png': '接触冷感',
    '/common/img/sustainable/MFC-601.png': '抗菌',
    '/common/img/sustainable/MFC-602.png': '消臭',
    '/common/img/sustainable/MFC-700.png': '防シワ',
    '/common/img/sustainable/MFC-902.png': 'はっ水',
}
JUN_DESCRIPTION_CLAIMS = (
    (r'(?:^|[・。])\s*手洗い可能\s*(?:。|$)', '手洗い可'),
    (r'(?:^|・)\s*洗濯機OK[:：]\s*ご自宅でマシンウォッシュが可能\s*(?:。|$)', '洗濯機洗い可'),
    (r'(?:^|・)\s*アンチピリング[:：]\s*毛羽立ちや毛玉になりにくいアンチピリング加工素材\s*(?:。|$)', '抗ピリング'),
    (r'(?:^|・)\s*帯電防止[:：]\s*静電気の発生を抑え、着脱時のストレスを軽減\s*(?:。|$)', '帯電防止'),
)


def jun_description_function_claims(url, description):
    if urlsplit(url).hostname != 'www.junonline.jp' or not isinstance(description, str):
        return []
    return [claim for pattern, claim in JUN_DESCRIPTION_CLAIMS if re.search(pattern, description)]


def jun_product_tables(doc, url):
    if urlsplit(url).hostname != 'www.junonline.jp':
        return
    code = urlsplit(url).path.rstrip('/').rsplit('/', 1)[-1]
    for table in (node for node in doc.root.walk() if node.tag == 'table'):
        rows = {}
        for row in (node for node in table.walk() if node.tag == 'tr'):
            cells = {node.tag: node for node in row.children
                     if isinstance(node, Node) and node.tag in ('th', 'td')}
            if 'th' in cells and 'td' in cells:
                rows[re.sub(r'\s+', '', cells['th'].text())] = cells['td']
        if rows.get('品番') and clean(rows['品番'].text()) == code:
            yield rows


def jun_function_icons(doc, url):
    claims = []
    for rows in jun_product_tables(doc, url):
        functions = rows.get('サステナブル・機能')
        if functions:
            for icon in functions.walk():
                if icon.tag != 'img':
                    continue
                path = icon.attrs.get('data-src') or icon.attrs.get('src')
                claim = JUN_FUNCTION_ICONS.get(path)
                if claim and claim not in claims:
                    claims.append(claim)
    return claims


def product_detail(html, url, meta, *, read_care_image_sha=None):
    doc = Document(html)
    care_detail = read_care_detail(doc, url, meta)
    def objects(obj):
        if isinstance(obj,dict):
            yield obj
            for v in obj.values(): yield from objects(v)
        elif isinstance(obj,list):
            for v in obj: yield from objects(v)
    for n in doc.root.walk():
        if n.tag!='script' or n.attrs.get('type')!='application/ld+json': continue
        try: data=json.loads(''.join(x for x in n.children if isinstance(x,str)))
        except (ValueError,TypeError): continue
        for obj in objects(data):
            if obj.get('@type') not in {'Product', 'ProductGroup'}: continue
            brand=obj.get('brand') or {}; brand=brand.get('name','') if isinstance(brand,dict) else str(brand)
            if not adapters.matches(brand, meta): continue
            # ProductGroup pages (used by USAGI/SNIDEL) keep colour variants and
            # their Offers below hasVariant rather than at the group root.  Do
            # not recurse through the whole product object: related/accessory
            # products may carry unrelated offers.
            offer_branches=[obj.get('offers')]
            variants=obj.get('hasVariant') or []
            if isinstance(variants,dict): variants=[variants]
            offer_branches.extend(v.get('offers') for v in variants if isinstance(v,dict))
            offers=[o for branch in offer_branches for o in objects(branch)
                    if o.get('@type')=='Offer']
            target=canonical(url).rstrip('/')
            group_matches=canonical(obj.get('url','')).rstrip('/')==target
            offers=[o for o in offers if group_matches or
                    (o.get('url') and canonical(o.get('url','')).rstrip('/')==target)]
            if not offers: continue
            result={'product_name':clean(obj.get('name')), 'product_url':canonical(url),
                    'description':clean(obj.get('description')), 'offers':offers,
                    'evidence_level':'OFFICIAL_PRODUCT_JSONLD','source_url':url}
            if care_detail:
                for field in ('care_label','function_source_text'):
                    if field in care_detail:
                        result[field] = care_detail[field]
            icon_claims = jun_function_icons(doc, url)
            text_claims = jun_description_function_claims(url, result['description'])
            care_claims = {'手洗い可', '洗濯機洗い可'}
            if care_claims.intersection(icon_claims):
                text_claims = [claim for claim in text_claims if claim not in care_claims]
            claims = list(dict.fromkeys([*icon_claims, *text_claims, *(care_detail or {}).get('function_claims', [])]))
            if claims:
                result['function_claims'] = claims
            images = set()
            composition = set()
            for table in jun_product_tables(doc, url):
                cell = table.get('洗濯表示')
                if cell:
                    images.update(node.attrs.get('data-src') or node.attrs.get('src') for node in cell.walk()
                                  if node.tag == 'img' and node.has_class('laundryicon'))
                if table.get('素材') and clean(table['素材'].text()):
                    composition.add(clean(table['素材'].text()))
            if len(images) == 1:
                care = care_from_strip(next(iter(images)), read_care_image_sha)
                if care:
                    result['care_label'] = care
            elif len(images) > 1:
                result['care_label'] = {'status': 'unresolved'}
            if urlsplit(url).hostname == ASSET_ORIGIN.removeprefix('https://'):
                if len(composition) == 1:
                    result['composition'] = composition.pop()
                    result['composition_evidence'] = 'OFFICIAL_MATCHING_PRODUCT_TABLE'
            else:
                for row in doc.root.walk():
                    if row.tag!='tr':continue
                    th=next((x for x in row.walk() if x.tag=='th'),None);td=next((x for x in row.walk() if x.tag=='td'),None)
                    if th and td and clean(th.text())=='素材':result['composition']=clean(td.text())
            return result
    if care_detail:
        return care_detail
    raise ValueError('No matching official product detail found')


def fetch_product_detail(fetch, url, meta):
    html, evidence = fetch(url)
    if meta.get('adapter') == 'dot':
        endpoint = dot_detail_request(html, evidence['url'].rstrip('/'), meta)
        if not endpoint:
            raise ValueError('Product-bound and ST detail request unavailable')
        payload, evidence = fetch(endpoint)
        if evidence['url'] != endpoint:
            raise ValueError('Unexpected redirect for and ST detail')
        detail = dot_detail(payload, url, endpoint, meta)
        if not detail:
            raise ValueError('and ST product identity or care evidence unavailable')
        return detail, evidence
    return product_detail(html, url, meta, read_care_image_sha=getattr(fetch, 'care_image_sha', None)), evidence


def source_error(url, exc):
    record = {'url': url, 'reason': type(exc).__name__+': '+str(exc)[:300]}
    if isinstance(exc, urllib.error.HTTPError):
        record['http_status'] = exc.code
        edge = (exc.headers.get('Server') or '').casefold() if exc.headers else ''
        if edge == 'akamaighost' and exc.code in (403, 429):
            record['access_provider'] = 'AKAMAI'
            record['reason'] += ' (Akamai)'
    return record


def jun_next_url(node, source, meta):
    """Translate the official pager's data-page without running JavaScript."""
    p = urlsplit(source)
    if (meta.get('adapter') != 'jun' or not meta.get('slug') or
            p.scheme != 'https' or p.hostname != 'www.junonline.jp' or
            p.path not in {f"/{meta['slug']}/product/tops/{category}/" for category in ('knit-sweater', 'cardigan')} or
            node.attrs.get('href') != 'javascript:' or
            not adapters.parent_with(node, lambda n: n.has_class('pager-area'), max_depth=6)):
        return None
    params = parse_qsl(p.query, keep_blank_values=True)
    current = [v for k,v in params if k == 'page'] or ['1']
    target = node.attrs.get('data-page', '')
    if (len(current) != 1 or not current[0].isdigit() or int(current[0]) < 1 or
            not target.isdigit() or int(target) != int(current[0])+1):
        return None
    return urlunsplit((p.scheme,p.netloc,p.path,
                       urlencode([(k,v) for k,v in params if k != 'page']+[('page',target)]),''))


def scan_brand(bid,meta,fetch, *, page_urls=None, max_pages=4, include_details=False):
    row={'brand_id':bid,'brand_name':meta['brand_name'],'collector':'CHATGPT_OFFICIAL_DIRECT',
         'collection_method':'DIRECT_HTTP_NO_AI_API',
         'scan_status':'UNRESOLVED','coverage_status':'PARTIAL_NOT_EXHAUSTIVE',
         'sources':[],'errors':[],'surface_items':[],'product_details':[]}
    unique={}
    queue=list(dict.fromkeys(meta.get('entry_urls',[]) if page_urls is None else page_urls)); seen=set(); row['pending_page_urls']=[]
    row['successful_page_urls']=[]
    row['attempted_page_urls']=[]
    while queue and len(seen)<max_pages:
        url=queue.pop(0)
        if url in seen:continue
        seen.add(url); row['attempted_page_urls'].append(url)
        try:
            html,evidence=fetch(url); row['sources'].append(evidence)
            doc=Document(html)
            if any(marker in html for marker in ('bm-verify=', '/_Incapsula_Resource', 'cf-chl-')):
                row['errors'].append({'url':url,'reason':'SOURCE_ACCESS_CHALLENGE: verification page returned; no bypass attempted'})
                continue
            if listing_order.newest(url, meta) and not listing_order.same_request(url, evidence['url'], meta):
                row['errors'].append({'url': url, 'reason': 'NEWEST_LISTING_SCOPE_CHANGED'})
                continue
            if meta.get('adapter') == 'baycrews' and listing_order.newest(url, meta):
                selected = next((n for n in doc.root.walk() if n.tag == 'select'
                                 and n.attrs.get('id') == 'sort-select'), None)
                if selected and not any(n.tag == 'option' and 'selected' in n.attrs and n.attrs.get('value') == 'new'
                                        for n in selected.walk()):
                    row['errors'].append({'url': url, 'reason': 'NEWEST_LISTING_ORDER_NOT_SELECTED'})
                    continue
            items=jun_items(doc,evidence['url'],meta) if meta.get('adapter')=='jun' else adapters.extract(doc,evidence['url'],meta)
            if meta.get('adapter')=='canshop':items=adapters.extract_json(html,evidence['url'],meta)
            if not items:items=generic_items(doc,evidence['url'],meta)
            for a in doc.root.walk():
                if a.tag!='a' or not a.attrs.get('href'):continue
                jun_next = jun_next_url(a, evidence['url'], meta)
                if jun_next:
                    if jun_next not in seen and jun_next not in queue: queue.append(jun_next)
                    continue
                label=clean(a.text())
                baycrews_next=meta.get('adapter')=='baycrews' and a.has_class('next')
                onward_next=meta.get('adapter')=='onward-listing' and a.has_class('c-pagination__next')
                source_parts=urlsplit(evidence['url'])
                stripe_listing=(meta.get('adapter')=='stripe' and meta.get('slug') and
                    source_parts.scheme=='https' and source_parts.hostname=='stripe-club.com' and
                    source_parts.path==f"/brand/{meta['slug']}/search")
                stripe_next=stripe_listing and (not label or label.isdigit())
                if 'next' not in a.attrs.get('rel','').split() and not re.fullmatch(r'次へ|次のページ|NEXT|Next|次',label) and not baycrews_next and not onward_next and not stripe_next:continue
                next_url=listing_order.safe_next(evidence['url'], urljoin(evidence['url'],a.attrs['href']), meta)
                if not next_url:continue
                if stripe_listing and urlsplit(next_url).scheme!='https':continue
                if meta.get('adapter') in {'doclasse', 'onward-listing'} or stripe_listing:
                    page_key = 'cp' if meta['adapter']=='onward-listing' else 'page'
                    current_params=parse_qs(urlsplit(evidence['url']).query)
                    next_params=parse_qs(urlsplit(next_url).query)
                    current_pages=current_params.pop(page_key,['1']);next_pages=next_params.pop(page_key,[])
                    if len(current_pages)!=1 or len(next_pages)!=1:continue
                    if (not current_pages[0].isdigit() or not next_pages[0].isdigit() or
                        int(next_pages[0])!=int(current_pages[0])+1 or current_params!=next_params):continue
                if meta.get('adapter')=='baycrews':
                    # The storefront next arrow has no text/rel. Accept it only
                    # when qPage advances and every scope filter is unchanged.
                    current_params=parse_qs(urlsplit(evidence['url']).query)
                    next_params=parse_qs(urlsplit(next_url).query)
                    current_pages=current_params.pop('qPage',['0']);next_pages=next_params.pop('qPage',[])
                    if len(current_pages)!=1 or len(next_pages)!=1:continue
                    current_page=current_pages[0];next_page=next_pages[0]
                    if (not current_page.isdigit() or not next_page.isdigit() or
                        int(next_page)!=int(current_page)+1 or current_params!=next_params):continue
                if urlsplit(next_url).hostname==urlsplit(evidence['url']).hostname and urlsplit(next_url).path==urlsplit(evidence['url']).path and next_url not in seen and next_url not in queue:
                    queue.append(next_url)
            if meta.get('adapter')=='canshop':
                response=json.loads(html).get('response',{})
                params=dict(parse_qsl(urlsplit(evidence['url']).query))
                start=int(response.get('start',params.get('start',0)))
                count=len(response.get('docs',[])); total=response.get('numFound')
                if isinstance(total,int) and count and start+count<total:
                    params['start']=str(start+count)
                    p=urlsplit(evidence['url']); next_url=urlunsplit((p.scheme,p.netloc,p.path,urlencode(params),'')).replace('+','%20')
                    if next_url not in seen and next_url not in queue:queue.append(next_url)
            if items:row['successful_page_urls'].append(url)
            for item in items:
                item['source_sha256']=evidence['sha256']
                add_world_listing_features(item, meta)
                identity=product_identity(item)
                unique[identity]=merge_product(unique.get(identity),item)
            if not items:row['errors'].append({'url':url,'reason':'NO_SUPPORTED_PRODUCT_CARDS_OR_DYNAMIC_PAGE'})
        except (OSError,ValueError,TimeoutError) as exc:
            row['errors'].append(source_error(url, exc))
    row['pending_page_urls']=[u for u in queue if u not in seen]
    verified=[i for i in unique.values() if i.get('scope_status')=='BRAND_AND_KNIT_PATH_MATCHED']
    row['unverified_link_candidates']=[i for i in unique.values() if i.get('scope_status')!='BRAND_AND_KNIT_PATH_MATCHED']
    row['surface_items']=verified or row['unverified_link_candidates']
    for url in (meta.get('watch_product_urls',[])[:2] if include_details else []):
        try:
            html,evidence=fetch(url);row['sources'].append(evidence)
            detail=product_detail(html,evidence['url'],meta,
                                  read_care_image_sha=getattr(fetch,'care_image_sha',None))
            detail['source_sha256']=evidence['sha256']
            detail['discovered_in_listing']=product_identity({'product_url':url}) in unique
            row['product_details'].append(detail)
        except (OSError,ValueError,TimeoutError) as exc:
            row['errors'].append({'url':url,'reason':type(exc).__name__+': '+str(exc)[:300]})
    if verified:row['scan_status']='PRODUCTS_OBSERVED'
    elif unique:row['scan_status']='LINK_CANDIDATES_OBSERVED'
    elif row['product_details']:row['scan_status']='WATCH_PRODUCT_ONLY'
    elif row['sources']:row['scan_status']='SOURCE_OBSERVED_EXTRACTION_PENDING'
    if not unique and any('SOURCE_ACCESS_CHALLENGE' in e['reason'] or '403' in e['reason'] for e in row['errors']):row['scan_status']='SOURCE_ACCESS_LIMITED'
    row['next_action']='Verify remaining listing pages, new/preorder/sale surfaces and unresolved sources; never infer no-change.'
    print(json.dumps({'brand_id':bid,'brand_name':meta['brand_name'],'status':row['scan_status'],'products':len(verified),'errors':len(row['errors'])},ensure_ascii=False),flush=True)
    return row


def product_identity(item):
    """DoCLASSE common goods IDs span colours and official listing sources."""
    parsed = urlsplit(item.get('product_url', ''))
    match = re.fullmatch(r'/item/detail/1_1_(\d+)(?:/\d+)?/?', parsed.path)
    if parsed.scheme == 'https' and parsed.hostname == 'www.doclasse.com' and match:
        code = str(item.get('product_code') or match[1])
        if code == match[1]:
            return 'doclasse:' + code
    return canonical(item.get('product_url', '')).rstrip('/')


def merge_product(previous, item, *, prefer_regular=True):
    # Keep the standard listing as the same-day primary record if both
    # channels contain the same SKU. Source-page evidence remains separate.
    if (prefer_regular and previous and previous.get('listing_channel') == 'REGULAR'
            and item.get('listing_channel') == 'OUTLET'):
        return previous.copy()
    merged = {**(previous or {}), **item}
    if not product_identity(item).startswith('doclasse:'):
        return merged
    evidence = []
    for record in (previous or {}, item):
        observations = list(record.get('listing_evidence', []))
        if not observations and record.get('product_url'):
            observations.append({k: record[k] for k in
                                 ('product_url', 'source_url', 'source_sha256')
                                 if k in record})
        for observation in observations:
            if observation not in evidence:
                evidence.append(observation)
    merged['listing_evidence'] = evidence
    aliases = []
    for record in (previous or {}, item):
        for url in list(record.get('source_url_aliases', [])) + [record.get('product_url')]:
            if url and url not in aliases: aliases.append(url)
    merged['source_url_aliases'] = aliases
    if previous and previous.get('product_url') != item.get('product_url'):
        retained = list(previous.get('legacy_identity_records', []))
        for record in [*item.get('legacy_identity_records', []), previous, item]:
            snapshot = {k:v for k,v in record.items() if k not in ('legacy_identity_records','source_url_aliases')}
            if snapshot not in retained: retained.append(snapshot)
        merged['legacy_identity_records'] = retained
        for field, operation in [('first_seen_date', min), ('last_seen_date', max)]:
            dates = [r[field] for r in (previous, item) if r.get(field)]
            if dates: merged[field] = operation(dates)
    return merged


def update_baseline(rows, known, date, *, baseline_initialization=False):
    known=json.loads(json.dumps(known)); changes=[]
    identity_index = {}
    for key, record in list(known.items()):
        identity = record.get('brand_id', '')+'|'+product_identity(record)
        existing = identity_index.get(identity)
        if existing and product_identity(record).startswith('doclasse:'):
            merged = merge_product(known[existing], record)
            merged['product_url'] = known[existing]['product_url']
            merged['first_seen_date'] = min(known[existing]['first_seen_date'], record['first_seen_date'])
            known[existing] = merged
            del known[key]
        else:
            identity_index[identity] = key
    for row in rows:
        for item in row['surface_items']:
            if item.get('scope_status')!='BRAND_AND_KNIT_PATH_MATCHED': continue
            identity=row['brand_id']+'|'+product_identity(item)
            key=identity_index.get(identity, row['brand_id']+'|'+item['product_url']); before=known.get(key)
            item=merge_product(before, item, prefer_regular=bool(before and before.get('last_seen_date') == date))
            if before: item={**item, 'product_url':before['product_url']}
            identity_index[identity]=key
            record={**(before or {}),**item,'brand_id':row['brand_id'],'brand_name':row['brand_name'],
                    'first_seen_date':before['first_seen_date'] if before else date,'last_seen_date':date,
                    'sales_start_date':before.get('sales_start_date') if before else None,'publication_status':'PUBLISH_HOLD','human_review_required':True}
            if before is None:
                changes.append({**record,
                    'delta_type':'BASELINE_INITIALIZATION' if baseline_initialization else 'FIRST_OBSERVED_CANDIDATE',
                    'is_new_release_confirmed':False})
            elif (not (before.get('listing_channel') and item.get('listing_channel')
                       and before['listing_channel'] != item['listing_channel'])
                  and any(before.get(k)!=item.get(k) for k in ('display_price','status_labels','product_name'))):
                changes.append({**record,'delta_type':'OBSERVED_FIELD_CHANGE','previous_values':{k:before.get(k) for k in ('display_price','status_labels','product_name')}})
            known[key]=record
    return known,changes


def main():
    # Keep this entrypoint for the existing daily schedule and execution history.
    from brand64_flash_pipeline import run
    return run()

if __name__=='__main__':raise SystemExit(main())
