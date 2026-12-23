"""Bounded, verified Wago Hotfix search and exact-scope collection.

Wago's filter[...] parameters may be ignored. Search narrows candidates; the
inertia total, every page, source ID, and requested identity are checked.
"""

from urllib.parse import urlencode
import hashlib


def source_ids_sha256(rows):
    """Stable identity digest for one exact region/locale Hotfix interval."""
    ids = sorted(int(row['id']) for row in rows)
    return hashlib.sha256(('\n'.join(map(str, ids)) + '\n').encode('ascii')).hexdigest()



class HotfixSourceIncomplete(RuntimeError):
    pass


class HotfixHistoryTargetUnverified(HotfixSourceIncomplete):
    pass


class _HotfixQueryBudgetExceeded(HotfixSourceIncomplete):
    pass


class _HotfixLiveTotalsDrift(HotfixSourceIncomplete):
    """Wago added/updated rows mid-partition so child totals diverged from parent."""


DEFAULT_PUSH_MAX_QUERIES = 2048


def _search_rows(fetch_text, extract_props, query, *, max_pages, timeout, max_attempts=3):
    """Retry unstable pagination; accept only a complete unique source-ID set."""
    max_pages = max(1, int(max_pages))
    expected_total = None
    for attempt in range(max_attempts):
        # A retry is a fresh pagination snapshot. Never combine distinct
        # incomplete attempts into an apparently complete set of source IDs.
        unique = {}
        last_page = None
        fetched = 0
        page = 1
        while page <= max_pages:
            url = 'https://wago.tools/hotfixes?' + urlencode({'search': query, 'page': page})
            text = fetch_text(url, timeout=timeout)
            props = extract_props(text)
            payload = props.get('hotfixes') if isinstance(props, dict) else None
            if not isinstance(payload, dict):
                raise HotfixSourceIncomplete(f'Hotfix incomplete query={query} page={page}: no payload')
            try:
                total = int(payload['total'])
                current = int(payload['current_page'])
                pages = int(payload['last_page'])
                per_page = int(payload['per_page'])
            except (KeyError, ValueError, TypeError, OverflowError):
                raise HotfixSourceIncomplete(f'Hotfix incomplete query={query} page={page}: no page metadata')
            rows = payload.get('data')
            if (not isinstance(rows, list) or current != page or pages < 1 or pages > max_pages
                    or total < 0 or per_page < 1 or len(rows) > per_page
                    or total > pages * per_page or (expected_total is not None and total != expected_total)
                    or (last_page is not None and pages != last_page)):
                raise HotfixSourceIncomplete(f'Hotfix incomplete query={query} page={page}: inconsistent pagination')
            expected_total = total
            last_page = pages
            fetched += len(rows)
            for row in rows:
                if not isinstance(row, dict):
                    raise HotfixSourceIncomplete(f'Hotfix incomplete query={query} page={page}: invalid row')
                try:
                    source_id = int(row['id'])
                except (KeyError, ValueError, TypeError, OverflowError):
                    raise HotfixSourceIncomplete(f'Hotfix incomplete query={query} page={page}: missing source ID')
                if source_id <= 0:
                    raise HotfixSourceIncomplete(f'Hotfix incomplete query={query}: invalid source ID')
                prior = unique.get(source_id)
                if prior is not None and prior != row:
                    raise HotfixSourceIncomplete(f'Hotfix duplicate conflicting source ID={source_id} query={query}')
                unique[source_id] = row
            if page == pages:
                break
            page += 1
        if fetched < (expected_total or 0):
            raise HotfixSourceIncomplete(f'Hotfix incomplete query={query}: rows={fetched} total={expected_total}')
        if len(unique) == expected_total:
            return [unique[source_id] for source_id in sorted(unique)]
        if len(unique) > expected_total:
            raise HotfixSourceIncomplete(f'Hotfix inconsistent query={query}: unique IDs exceed total')
    raise HotfixSourceIncomplete(f'Hotfix duplicate/incomplete query={query}: unique={len(unique)} total={expected_total}')


def _exact_rows(rows, *, region_id, locale, table_name=None, record_id=None, push_id=None, build_number=None):
    # None explicitly means all builds, not a guessed/latest build. Pagination
    # completeness is established before selecting this coordinate.
    if build_number is not None and (not str(build_number).isdigit() or int(build_number) <= 0):
        raise HotfixSourceIncomplete(f'Hotfix invalid requested build identity: {build_number}')
    selected = {}
    for row in rows:
        try:
            matched = (int(row.get('region_id') or 0) == int(region_id)
                       and str(row.get('locale') or '') == locale
                       and (push_id is None or int(row.get('push_id') or 0) == int(push_id))
                       and (record_id is None or int(row.get('record_id') or 0) == int(record_id))
                       and (table_name is None or str(row.get('table_name') or '').lower() == table_name.lower()))
        except (TypeError, ValueError):
            matched = False
        if not matched:
            continue
        table = str(row.get('table_name') or '').strip()
        try:
            rid = int(row.get('record_id') or 0)
            pid = int(row.get('push_id') or 0)
        except (TypeError, ValueError):
            rid = pid = 0
        if not table or rid <= 0 or pid <= 0:
            raise HotfixSourceIncomplete(f'Hotfix incomplete region={region_id} locale={locale}: missing record identity')
        build = row.get('build')
        if not str(build).isdigit() or int(build) <= 0:
            raise HotfixSourceIncomplete(f'Hotfix incomplete source ID={row.get("id")}: missing build identity')
        if build_number is not None and int(build) != int(build_number):
            continue
        key = (pid, int(build), table.lower(), rid)
        previous = selected.get(key)
        if previous is not None:
            raise HotfixSourceIncomplete(
                f'Hotfix duplicate record {key} region={region_id}: distinct source IDs '
                f'{previous.get("id")} and {row.get("id")}'
            )
        selected[key] = row
    return sorted(selected.values(), key=lambda row: (int(row['push_id']), int(row['id'])))


def _partition_push_rows(fetch_text, extract_props, push_id, locale, *, timeout, max_queries=DEFAULT_PUSH_MAX_QUERIES,
                         checkpoint=None, proof=None, max_pages=40):
    """Use Wago's record-ID prefix search when its page ordering repeats IDs.

    Each split must conserve the parent's total; leaves must fit on one page.
    A change in the site's search semantics fails closed.
    """
    push_id = int(push_id)
    query_count = 0
    terminal_hint_uses = 0
    selected = {}
    leaves = []

    def fetch_bounded(url, **kwargs):
        nonlocal query_count
        query_count += 1
        if query_count > max_queries:
            raise _HotfixQueryBudgetExceeded(f'Hotfix prefix search limit push={push_id} queries={max_queries}')
        return fetch_text(url, **kwargs)

    def verify_partition(prefix, build_prefix, rows, pending, pending_leaves):
        for row in rows:
            source_id = 0
            try:
                record_id = int(row['record_id'])
                source_id = int(row['id'])
                matches = (source_id > 0 and record_id > 0
                           and str(record_id).startswith(prefix)
                           and int(row['push_id']) == push_id
                           and row['locale'] == locale)
                if build_prefix is not None:
                    matches = (matches and str(record_id) == prefix
                               and int(row['build']) > 0
                               and str(row['build']).startswith(build_prefix))
            except (KeyError, TypeError, ValueError, OverflowError):
                matches = False
            if not matches:
                raise HotfixSourceIncomplete(f'Hotfix prefix row mismatched push={push_id} prefix={prefix}')
            if source_id in selected or source_id in pending:
                raise HotfixSourceIncomplete(f'Hotfix prefix duplicate source ID={source_id}')
            pending[source_id] = row
        if rows:
            pending_leaves.append({'prefix': prefix, 'build_prefix': build_prefix, 'rows': rows})

    def store_partition(rows, prefix, build_prefix=None):
        pending = {}
        pending_leaves = []
        verify_partition(prefix, build_prefix, rows, pending, pending_leaves)
        selected.update(pending)
        leaves.extend(pending_leaves)

    def search(query):
        def verified_props(text):
            props = extract_props(text)
            filters = props.get('filters') or {} if isinstance(props, dict) else {}
            if not isinstance(filters, dict) or filters.get('search') != query:
                raise HotfixSourceIncomplete(f'Hotfix terminal search not applied query={query}')
            return props
        return _search_rows(fetch_bounded, verified_props, query, max_pages=max_pages,
                            timeout=timeout, max_attempts=1)

    def terminal_rows(prefix, remaining, digits):
        # Wago trims a trailing space. Include the next token (build) to
        # select record_id == prefix, never the longer digit descendants.
        pending = {}
        pending_leaves = []
        for digit in digits:
            rows = search(f'{locale} {push_id} {prefix} {digit}')
            # Reject a bad partition before issuing the next digit request.
            verify_partition(prefix, digit, rows, pending, pending_leaves)
            if len(pending) >= remaining:
                break
        # A failed speculative batch must not mutate the proof.
        selected.update(pending)
        leaves.extend(pending_leaves)
        return len(pending)

    def page_one(prefix):
        query = f'{locale} {push_id}' + (f' {prefix}' if prefix else '')
        url = 'https://wago.tools/hotfixes?' + urlencode({'search': query, 'page': 1})
        props = extract_props(fetch_bounded(url, timeout=timeout))
        payload = props.get('hotfixes') if isinstance(props, dict) else None
        if not isinstance(payload, dict):
            raise HotfixSourceIncomplete(f'Hotfix prefix missing data query={query}')
        filters = props.get('filters') or {}
        if not isinstance(filters, dict) or filters.get('search') != query:
            raise HotfixSourceIncomplete(f'Hotfix prefix incomplete: search not applied query={query}')
        try:
            total, current, pages, per_page = (int(payload[key]) for key in
                                               ('total', 'current_page', 'last_page', 'per_page'))
        except (KeyError, ValueError, TypeError):
            raise HotfixSourceIncomplete(f'Hotfix prefix missing pagination query={query}')
        rows = payload.get('data')
        if (not isinstance(rows, list) or current != 1 or pages < 1 or per_page < 1
                or total < 0 or len(rows) > per_page or total > pages * per_page):
            raise HotfixSourceIncomplete(f'Hotfix prefix inconsistent pagination query={query}')
        return total, pages, rows

    def visit(prefix, depth, first=None):
        nonlocal terminal_hint_uses
        if depth > 16:
            raise HotfixSourceIncomplete(f'Hotfix prefix search limit push={push_id}')
        total, pages, rows = first if first is not None else page_one(prefix)
        query = f'{locale} {push_id}' + (f' {prefix}' if prefix else '')
        if pages == 1 and len(rows) == total:
            store_partition(rows, prefix)
            return total
        if total == 0 or depth >= 16:
            raise HotfixSourceIncomplete(f'Hotfix prefix incomplete: cannot split query={query}')
        # An observed exact record can be queried directly via the build
        # token rather than first walking ten potentially empty descendants.
        # The first page only changes query order; it never proves a branch.
        observed = set()
        terminal_digits = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            record_id = str(row.get('record_id', ''))
            if record_id.startswith(prefix) and len(record_id) > len(prefix):
                observed.add(record_id[len(prefix)])
            elif prefix and record_id == prefix:
                build = str(row.get('build', ''))
                if build and build[0] in '123456789':
                    terminal_digits.add(build[0])
        child_total = 0
        hints_before_subtree = terminal_hint_uses
        if terminal_digits:
            try:
                observed_total = terminal_rows(prefix, total, sorted(terminal_digits))
            except _HotfixQueryBudgetExceeded:
                raise
            except HotfixSourceIncomplete:
                # No accepted rows yet. Run the normal split under the same
                # budget; a required malformed partition still fails.
                terminal_digits.clear()
            else:
                child_total = observed_total
                terminal_hint_uses += bool(observed_total)
        for digit in sorted('0123456789', key=lambda digit: digit not in observed):
            # Each child is complete, disjoint and source-ID unique. Once
            # they account for the full parent total, no rows remain to find.
            if child_total >= total:
                break
            child_total += visit(prefix + digit, depth + 1)
        if prefix and child_total < total:
            child_total += terminal_rows(prefix, total - child_total, (d for d in '0123456789' if d not in terminal_digits))
        if child_total != total:
            raise _HotfixLiveTotalsDrift(
                f'Hotfix prefix totals differ query={query}: children={child_total} parent={total}'
            )
        # Evidence at any ancestor can contradict a plausible-looking terminal
        # response. Check those pages as recursion unwinds, not just the root.
        if prefix and terminal_hint_uses != hints_before_subtree and not sample_matches(rows):
            raise HotfixSourceIncomplete(f'Hotfix prefix sample changed during collection query={query}')
        return total

    def sample_matches(rows):
        try:
            return all(selected.get(int(row['id'])) == row for row in rows)
        except (KeyError, TypeError, ValueError, OverflowError):
            return False

    root = page_one('')
    reused = False
    # There is no upstream whole-push revision/immutability contract. A root
    # page hash or TTL cannot validate unseen rows. Recheck every nonempty
    # complete leaf against the live source, then conserve the live root total.
    # This reuses the verified partition proof, skipping empty/internal probes;
    # it deliberately does NOT promise zero-HTTP reuse of an old push.
    if (isinstance(checkpoint, dict) and checkpoint.get('total') == root[0]
            and root[1] > 1 and isinstance(checkpoint.get('leaves'), list)):
        try:
            for leaf in checkpoint['leaves']:
                prefix, build_prefix = leaf['prefix'], leaf['build_prefix']
                if (not isinstance(prefix, str) or not prefix.isascii() or not prefix.isdigit()
                        or len(prefix) > 16 or (build_prefix is not None
                        and build_prefix not in tuple('0123456789'))):
                    raise HotfixSourceIncomplete('Hotfix checkpoint invalid prefix')
                cached = leaf['rows']
                if not isinstance(cached, list) or not cached:
                    raise HotfixSourceIncomplete('Hotfix checkpoint invalid leaf')
                if build_prefix is None:
                    count, pages, fresh = page_one(prefix)
                    if pages != 1 or len(fresh) != count:
                        raise HotfixSourceIncomplete('Hotfix checkpoint leaf no longer complete')
                else:
                    fresh = search(f'{locale} {push_id} {prefix} {build_prefix}')
                if sorted(fresh, key=lambda r: int(r['id'])) != sorted(cached, key=lambda r: int(r['id'])):
                    raise HotfixSourceIncomplete('Hotfix checkpoint source changed')
                store_partition(cached, prefix, build_prefix)
            if len(selected) != root[0]:
                raise HotfixSourceIncomplete('Hotfix checkpoint root total changed')
            reused = True
        except (HotfixSourceIncomplete, KeyError, TypeError, ValueError):
            # Discard the ENTIRE attempted proof, never combine old and new
            # incomplete sets. Failed revalidation consumes the same budget.
            selected.clear()
            leaves.clear()
    if reused:
        total = root[0]
    else:
        for attempt in range(2):
            try:
                total = visit('', 0, root)
                break
            except _HotfixLiveTotalsDrift:
                if attempt >= 1:
                    raise
                # Wago 正在实时写入该 push；整次丢弃未闭合结果并基于同一查询预算重取干净快照。
                selected.clear()
                leaves.clear()
                terminal_hint_uses = 0
                root = page_one('')
    if len(selected) != total:
        raise HotfixSourceIncomplete(f'Hotfix prefix unique IDs={len(selected)} total={total} push={push_id}')
    # Ordering can change between requests, but all observed root records
    # must still be present with the same payload in the complete proof.
    if not sample_matches(root[2]):
        raise HotfixSourceIncomplete(f'Hotfix root sample changed during collection push={push_id}')
    if proof is not None:
        proof.update(total=total, leaves=leaves, reused=reused)
    return [selected[source_id] for source_id in sorted(selected)]


def collect_hotfix_push_rows(fetch_text, extract_props, push_id, *, region_id, locale, build_number=None,
                             max_pages=40, timeout=60, checkpoint=None, proof=None,
                             max_queries=DEFAULT_PUSH_MAX_QUERIES):
    # Avoid three doomed pagination sweeps on Wago's unstable ordering. The
    # first root page is also the single-page fast path; larger pushes split
    # immediately under the existing parent/child and unique-ID conservation.
    candidate = {}
    rows = _partition_push_rows(fetch_text, extract_props, push_id, locale, timeout=timeout, max_queries=max_queries,
                                max_pages=max_pages, checkpoint=checkpoint, proof=candidate)
    selected = _exact_rows(rows, region_id=region_id, locale=locale, push_id=push_id, build_number=build_number)
    if proof is not None:
        proof.update(candidate)
    return selected


def collect_hotfix_record_history(fetch_text, extract_props, record_id, *, table_name, region_id, locale,
                                  build_number=None, max_pages=40, timeout=60, search_cache=None,
                                  prefer_narrow=False, target=None):
    # Caller owns a single resolution's cache, never a persistent page cache.
    # Reuse complete raw results across scopes; check the collected target in
    # each scope before a narrow result can establish usable history.
    def search(query, *, narrow=False):
        key = ('https://wago.tools/hotfixes', query, max_pages, timeout)
        cached = search_cache.get(key) if search_cache is not None else None
        if cached is not None:
            if cached[0] == 'incomplete':
                raise HotfixSourceIncomplete(cached[1])
            if cached[0] == 'transport_error':
                raise OSError(cached[1])
            return cached[1]

        def verified_props(text):
            props = extract_props(text)
            if narrow:
                filters = props.get('filters') if isinstance(props, dict) else None
                if not isinstance(filters, dict) or filters.get('search') != query:
                    raise HotfixSourceIncomplete(f'Hotfix history search not applied query={query}')
                payload = props.get('hotfixes')
                data = payload.get('data') if isinstance(payload, dict) else None
                if isinstance(data, list):
                    for row in data:
                        try:
                            row_table = row['table_name'].lower()
                            expected_table = table_name.lower()
                            # Wago searches substrings: "spell" also matches
                            # "spellname". Validate that collision against the
                            # returned search_text, then let _exact_rows discard
                            # it only AFTER all pages pass the completeness proof.
                            table_matches = row_table == expected_table or (
                                row_table.startswith(expected_table)
                                and isinstance(row.get('search_text'), str)
                                and query in row['search_text'].lower())
                            matches = (int(row['record_id']) == int(record_id)
                                       and int(row['build']) == int(build_number)
                                       and table_matches)
                        except (KeyError, TypeError, ValueError, AttributeError):
                            matches = False
                        if not matches:
                            raise HotfixSourceIncomplete(f'Hotfix history row identity mismatch query={query}')
            return props

        try:
            rows = _search_rows(fetch_text, verified_props, query, max_pages=max_pages, timeout=timeout)
        except (HotfixSourceIncomplete, OSError) as exc:
            if search_cache is not None:
                # Do not turn a cached transport failure into an incomplete
                # proof that would authorize a different source query.
                state = 'incomplete' if isinstance(exc, HotfixSourceIncomplete) else 'transport_error'
                search_cache[key] = (state, str(exc))
            raise
        if search_cache is not None:
            search_cache[key] = ('complete', rows)
        return rows

    def scoped(raw):
        rows = _exact_rows(raw, region_id=region_id, locale=locale, table_name=table_name,
                           record_id=record_id, build_number=build_number)
        if target is not None and not any(
            int(row['id']) == int(target['id']) and int(row['push_id']) == int(target['push_id'])
            and row.get('data') == target.get('data') and row.get('status') == target.get('status')
            for row in rows
        ):
            raise HotfixHistoryTargetUnverified(
                f"Hotfix history missing collected target ID={target['id']} push={target['push_id']} "
                f"region={region_id} locale={locale} build={build_number} table={table_name} record={record_id}"
            )
        return rows

    broad = str(int(record_id))
    if build_number is None:
        return scoped(search(broad))
    _exact_rows([], region_id=region_id, locale=locale, build_number=build_number)
    exact = f'{broad} {int(build_number)} {table_name.lower()}'
    if target is not None:
        # A complete page can still omit a row proven by the push collector.
        # Check presence after exact-scope filtering, before trusting history.
        if prefer_narrow:
            try:
                return scoped(search(exact, narrow=True))
            except HotfixSourceIncomplete:
                return scoped(search(broad))
        return scoped(search(broad))
    searches = ((exact, True), (broad, False)) if prefer_narrow else ((broad, False), (exact, True))
    try:
        rows = search(searches[0][0], narrow=searches[0][1])
    except HotfixSourceIncomplete:
        rows = search(searches[1][0], narrow=searches[1][1])
    # Scope conflicts do not poison the complete search for other coordinates.
    return scoped(rows)


def collect_hotfix_build_rows(fetch_text, extract_props, build_number, *, region_id, locale, max_pages=200, timeout=60):
    """Discover a build's latest regional push only after its search is exhaustive."""
    build_number = int(build_number)
    rows = _search_rows(fetch_text, extract_props, str(build_number), max_pages=max_pages, timeout=timeout)
    return _exact_rows(rows, region_id=region_id, locale=locale, build_number=build_number)
