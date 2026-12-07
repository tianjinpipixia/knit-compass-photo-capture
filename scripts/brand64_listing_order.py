"""Official newest-listing parameters, separate from product release evidence."""
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit


# Only combinations verified against the storefront or already-used feed.
ORDERS = {
    'baycrews': ('q_ssort', 'new'),
    'canshop': ('sort', 'fsdt desc'),
    'doclasse': ('order_by', '1'),
    'dot': ('sort', '01'),
    'fr': ('sort', '1'),
    'ikka': ('sort', 'latest'),
    'jun': ('orderby', 'date'),
    'onward-listing': ('st', '1'),
    'pal': ('SearchItem.SORT_KEY', 'RELEASE_DM'),
    'stripe': ('so', 'NEW'),
    'usagi': ('so', 'NEW'),
    'world': ('so', 'NEW'),
}

# Remove only known page selectors, retaining every gender/category/channel filter.
PAGE_KEY = {
    'baycrews': 'qPage', 'canshop': 'start', 'doclasse': 'page', 'dot': 'p',
    'jun': 'page', 'onward-listing': 'cp', 'pal': 'g', 'stripe': 'page',
}


def surface(url, meta):
    p = urlsplit(url)
    params = parse_qs(p.query, keep_blank_values=True)
    page = PAGE_KEY.get(meta.get('adapter'), 'page')
    params.pop(page, None)
    return p.scheme, p.netloc, p.path.rstrip('/'), params


def page_family(url, meta, urls):
    return any(surface(url, meta) == surface(entry, meta) for entry in urls)


def newest(url, meta):
    order = ORDERS.get(meta.get('adapter'))
    if not order:
        return False
    key, value = order
    p = urlsplit(url)
    return p.scheme == 'https' and parse_qs(p.query, keep_blank_values=True).get(key) == [value]


def same_request(request, response, meta):
    if not page_family(response, meta, [request]):
        return False
    key = PAGE_KEY.get(meta.get('adapter'), 'page')
    default = ['0' if key in {'qPage', 'start'} else '1']
    def page(url):
        return parse_qs(urlsplit(url).query, keep_blank_values=True).get(key, default)
    return page(request) == page(response)


def safe_next(source, candidate, meta):
    """Preserve sort and scope. Baycrews' next href may omit its sort key."""
    if not newest(source, meta):
        return candidate
    if meta.get('adapter') == 'baycrews':
        p = urlsplit(candidate)
        key, value = ORDERS['baycrews']
        params = parse_qsl(p.query, keep_blank_values=True)
        if not any(k == key for k, _ in params):
            candidate = urlunsplit(p._replace(query=urlencode(params + [(key, value)])))
    return candidate if surface(source, meta) == surface(candidate, meta) else None


def status(meta, row, date):
    entries = [u for u in meta.get('entry_urls', []) if newest(u, meta)]
    confirmed = [u for u in row.get('successful_page_urls', [])
                 if newest(u, meta) and page_family(u, meta, entries)] if row.get('observed_date') == date else []
    if not entries:
        state = 'UNVERIFIED'
    elif confirmed:
        state = 'OBSERVED'
    elif row.get('observed_date') == date:
        state = 'NOT_CONFIRMED'
    else:
        state = 'NOT_ATTEMPTED'
    return {'state': state, 'entry_urls': entries, 'observed_page_count': len(confirmed)}
