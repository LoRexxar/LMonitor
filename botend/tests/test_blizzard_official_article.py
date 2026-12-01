"""Offline contract tests. Structure and identity forms reduced from news 24316984."""
from bs4 import BeautifulSoup
from django.test import SimpleTestCase

from botend.services.blizzard_official_article import (
    official_news_blocks, official_news_id, official_news_link,
)

REQUEST = 'https://worldofwarcraft.com/en-us/news/24316984'
FINAL = 'https://worldofwarcraft.blizzard.com:443/en-us/news/24316984/reward-changes'
CANONICAL = 'http://worldofwarcraft.blizzard.com/news/24316984/reward-changes'
IMAGE = 'https://bnetcmsus-a.akamaihd.net/cms/content_entry_media/L4MSNC3AQJHZ1796063462511.png'
BODY = ('<p>Intro.</p><h2>Fabled Items</h2><aside class="gallery"><figure>'
        f'<img alt="First item" src="{IMAGE}"></figure></aside><h2>Ascendant Mantlestones</h2>'
        '<table><thead><tr><th>Content Type</th><th>Quantity</th></tr></thead>'
        '<tbody><tr><td>Mythic Raid Bosses</td><td>4</td></tr></tbody></table>'
        '<h2>Looking Ahead</h2><p>End of the Eclipse update.</p>')


def page(body=BODY, canonical=CANONICAL):
    return (f'<html><head><link rel="canonical" href="{canonical}"><meta property="og:url" content="{FINAL}">'
            '<meta name="description" content="Reward preview."></head><body><main><article><header>Share</header>'
            '<div id="blog"><div class="Blog margin-bottom-medium"><div class="detail">'
            f'{body}</div></div></div></article></main><footer>Follow Warcraft</footer></body></html>')


def blocks(html, requested=REQUEST, final=FINAL):
    return official_news_blocks(html, requested_url=requested, final_url=final)


def link(html):
    return official_news_link([{'type': 'html', 'html': html}])


class OfficialNewsTests(SimpleTestCase):
    def test_post_cta_only(self):
        cta = f'<a href="{REQUEST}">View <strong>Full</strong> Article</a>'
        other = f'<a href="{REQUEST}0">other news</a>'
        self.assertEqual(link(other + cta), REQUEST)
        self.assertEqual(link(other), '')
        self.assertEqual(link('<blockquote>' + cta + '</blockquote>'), '')
        self.assertEqual(link(cta + cta.replace(REQUEST, FINAL)), REQUEST)
        self.assertIsNone(link(cta + cta.replace('24316984', '24316985')))
        self.assertIsNone(link(cta + '<a>View Full Article</a>'))
        self.assertFalse(official_news_link([{'type': 'paragraph', 'text': cta}]))

    def test_fetch_identity_is_stricter_than_canonical_metadata(self):
        self.assertEqual(official_news_id(REQUEST), '24316984')
        self.assertEqual(official_news_id(FINAL), '24316984')
        for bad in (CANONICAL, REQUEST.replace('.com/', '.com.invalid/'), REQUEST.replace('.com/', '.com:444/'),
                    REQUEST.replace('.com/', '.com@other.invalid/'), REQUEST.replace('https:', ''),
                    REQUEST + '/../24316985', REQUEST + '?redirect=elsewhere', REQUEST + '/%2fmore',
                    REQUEST.replace('warcraft', 'war\ncraft')):
            with self.subTest(bad=bad):
                self.assertFalse(official_news_id(bad))
                self.assertIsNone(link(f'<a href="{bad}">View Full Article</a>'))

    def test_real_root_preserves_order_and_structure(self):
        result = blocks(page().encode())
        self.assertEqual([b['type'] for b in result], ['html'])
        doc = BeautifulSoup(result[0]['html'], 'html.parser')
        self.assertEqual([x.name for x in doc.find_all(recursive=False)],
                         ['p', 'h2', 'aside', 'h2', 'table', 'h2', 'p'])
        self.assertEqual(doc.select_one('aside figure img').attrs, {'src': IMAGE, 'alt': 'First item'})
        self.assertEqual([c.text for c in doc.select('tbody tr td')], ['Mythic Raid Bosses', '4'])
        self.assertEqual(doc.find_all('p')[-1].text, 'End of the Eclipse update.')
        self.assertNotIn('Follow Warcraft', doc.text)

    def test_all_identity_evidence_must_agree(self):
        wrong = FINAL.replace('/24316984/', '/24316985/')
        offsite = FINAL.replace('worldofwarcraft.blizzard.com', 'not-blizzard.invalid')
        for url in (wrong, offsite, '', CANONICAL):
            with self.subTest(url=url):
                self.assertFalse(blocks(page(), final=url))
                self.assertFalse(blocks(page(), requested=url))
        for html in (page(canonical=wrong), page(canonical=offsite), page(canonical=''),
                     page().replace('rel="canonical"', 'rel="alternate"'),
                     page().replace(f'content="{FINAL}"', f'content="{wrong}"'),
                     page().replace('</head>', f'<link rel="canonical" href="{wrong}"></head>')):
            with self.subTest(html=html[:200]):
                self.assertFalse(blocks(html))

    def test_no_fallback_to_summary_page_or_ambiguous_root(self):
        for html in (page().replace('class="detail"', 'class="summary"'), page(''),
                     page('<p>Reward preview.</p>'), page('<h2>Title</h2><p>An unmarked teaser.</p>'),
                     page().replace('<div id="blog">', '<div id="blog" hidden>'),
                     page(f'<p>Summary</p><a href="{REQUEST}">View Full Article</a>'),
                     page().replace('<div class="detail">', '<div class="detail">wrong</div><div class="detail">')):
            with self.subTest(html=html[-320:]):
                self.assertFalse(blocks(html))

    def test_only_public_cms_images_reach_the_oss_stage(self):
        attack = ('<script>bad()</script><iframe src="https://other.invalid">bad()</iframe>'
                  '<picture><source srcset="https://other.invalid/x.png"><img src="https://other.invalid/x.png"></picture>'
                  f'<img src="{IMAGE}?token=secret"><a href="https://other.invalid/y.png">image link</a>'
                  f'<a href="https://other.invalid/z.png"><img src="{IMAGE}" onload="bad()" '
                  'srcset="https://other.invalid/alt.png" style="color:red" data-source-src="unsafe"></a>'
                  '<a href="javascript:bad()">label</a><!--unsafe-->')
        fragment = blocks(page('<p>Start</p>' + attack + '<p>End</p>'))[0]['html']
        doc = BeautifulSoup(fragment, 'html.parser')
        self.assertEqual([img.get('src') for img in doc.select('img')], [IMAGE])
        for forbidden in ('srcset', 'data-source', 'style=', 'onload', 'other.invalid', '?token', 'bad()', 'unsafe'):
            self.assertNotIn(forbidden, fragment)
