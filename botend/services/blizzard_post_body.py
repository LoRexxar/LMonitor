"""Extract a Blizzard tracker *post*, never an arbitrary body from its topic."""
import json
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from botend.services.article_content_service import extract_structured_article
from botend.services.blizzard_forum import topic_id_from_url


def extract_post_blocks(html, url):
    try:
        topic_id = topic_id_from_url(url)  # validates host and both Discourse URL forms
        path = urlsplit(url).path.rstrip('/').split('/t/', 1)[1].split('/')
        coords = path if path[0].isdigit() else path[1:]
        if len(coords) != 2:  # tracker links identify a post explicitly
            return []
        number = int(coords[1])
        soup = BeautifulSoup(html, 'html.parser')
        scripts = soup.select('script#data-preloaded')
        if scripts:
            if len(scripts) != 1:
                return []
            data = json.loads(scripts[0].string or '')
            topic = json.loads(data[f'topic_{topic_id}'])
            if type(topic['id']) is not int or topic['id'] != topic_id:
                return []
            posts = topic['post_stream']['posts']
            if not isinstance(posts, list):
                return []
            matches = [p for p in posts if p['post_number'] == number]
            if len(matches) != 1:
                return []
            post = matches[0]
            if (type(post['post_number']) is not int or type(post['topic_id']) is not int
                    or post['topic_id'] != topic_id):
                return []
            fragment = post['cooked']
        else:
            canonical = soup.select('link[rel~=canonical][href]')
            if len(canonical) != 1 or topic_id_from_url(canonical[0]['href']) != topic_id:
                return []
            roots = soup.select(f'.topic-body.crawler-post#post_{number}')
            if len(roots) != 1:
                return []
            bodies = roots[0].select(':scope > .post[itemprop="text"]')
            if len(bodies) != 1:
                return []
            fragment = bodies[0].decode_contents()
    except (KeyError, TypeError, ValueError):
        return []

    if not isinstance(fragment, str) or not fragment.strip():
        return []
    # Reuse the normal HTML/lightbox cleanup only *after* isolating the post.
    return extract_structured_article(f'<div class="article-content">{fragment}</div>',
                                      base_url=url, source='blizzard_tracker')