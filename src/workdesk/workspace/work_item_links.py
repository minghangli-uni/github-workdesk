"""Find an issue or pull request for a Daily Work title using GitHub's read API."""

from difflib import SequenceMatcher
import re


WORK_LINK = re.compile(r'https://github\.com/([\w.-]+/[\w.-]+)/(issues|pull)/([1-9][0-9]{0,9})(?!\w)', re.ASCII)
STOP_WORDS = set('a an and add configuration config fix for help in investigate log of on task the to update work'.split())


def words(value):
    value = value.casefold()
    terms = []
    previous = None
    for token in re.finditer(r'[^\W_]+', value):
        term = token.group()
        if (previous and term == 'km' and previous.group().isdecimal()
                and value[previous.end():token.start()].isspace()
                and (previous.start() == 0 or value[previous.start()-1] != '_')
                and (token.end() == len(value) or value[token.end()] != '_')):
            terms[-1] += term
        else:
            terms.append(term)
        previous = token
    return ['optimisation' if term.startswith(('optimis', 'optimiz')) else term.removesuffix('m')
            if re.fullmatch(r'\d+km', term) else term for term in terms]


def search_terms(title):
    return list(dict.fromkeys(term for term in words(title) if len(term) > 1 and term not in STOP_WORDS))[:8]


def query_words(terms):
    yield terms
    distances = [term for term in terms if re.fullmatch(r'\d+k', term)]
    anchors = [term for term in terms if term not in distances][:2]
    nearby = anchors + [f'"{term[:-1]} km"' for term in distances]
    if len(nearby) >= 2 and nearby != terms:
        yield nearby


def match_score(term, candidate):
    if term in candidate:
        return 2
    if len(term) >= 6 and any(other[:3] == term[:3] and SequenceMatcher(None, term, other).ratio() >= .77
                              for other in candidate):
        return 1
    return 0


def best_link(terms, candidates):
    ranked = []
    for url, item in candidates.items():
        title = set(words(item.get('title') or ''))
        body = set(words((item.get('body') or '')[:6000]))
        title_hits = [match_score(term, title) for term in terms]
        if any(title_hits) and all(hit or match_score(term, body) for term, hit in zip(terms, title_hits)):
            ranked.append((sum(hit * 2 or match_score(term, body) for term, hit in zip(terms, title_hits)), url))
    ranked.sort(reverse=True)
    if ranked and (len(ranked) == 1 or ranked[0][0] >= ranked[1][0] + 2):
        return ranked[0][1]
    return ''


def github_url(item):
    url = item.get('html_url') if isinstance(item, dict) else None
    return url if isinstance(url, str) and WORK_LINK.fullmatch(url) else ''


def find(title, client, focus_orgs=()):
    """Return a verified URL, or an empty string if results are absent or ambiguous."""
    links = {match[0]: match.groups() for match in WORK_LINK.finditer(title)}
    if links:
        if len(links) > 1:
            return ''
        repo, _, number = next(iter(links.values()))
        return github_url(client.get(f'/repos/{repo}/issues/{number}'))

    terms = search_terms(title)
    if len(terms) < 2:
        return ''
    scope = f' org:{focus_orgs[0]}' if len(focus_orgs) == 1 and re.fullmatch(r'[\w-]+', focus_orgs[0]) else ''
    candidates = {}
    for keywords in query_words(terms):
        query = ' '.join(keywords) + ' in:title,body' + scope
        for kind in ('issue', 'pr'):
            result = client.get('/search/issues', {'q':f'{query} is:{kind}', 'per_page':12})
            if not isinstance(result, dict) or not isinstance(result.get('items'), list) or result.get('incomplete_results'):
                raise ValueError('GitHub returned incomplete work item search results.')
            for item in result['items']:
                url = github_url(item)
                if url:
                    candidates[url] = item
        match = best_link(terms, candidates)
        if match:
            return match
    return ''
