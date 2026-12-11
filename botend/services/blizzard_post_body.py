"""Extract a Blizzard tracker *post*, never an arbitrary body from its topic."""
import json
import re

from bs4 import BeautifulSoup

from botend.services.article_content_service import extract_structured_article
from botend.services.blizzard_forum import forum_post_identity


_YOUTUBE_VIDEO = re.compile(r'https://www\.youtube\.com/watch\?v=[A-Za-z0-9_-]{11}')


def _replace_video_cards(fragment):
    soup = BeautifulSoup(fragment, 'html.parser')
    for card in soup.select('div.youtube-onebox.lazy-video-container'):
        urls = {link['href'] for link in card.select('a[href]') if _YOUTUBE_VIDEO.fullmatch(link['href'])}
        if len(urls) != 1:
            card.decompose()
            continue
        link = soup.new_tag('a', href=urls.pop(), attrs={'class': 'wh-external-embed blizzard-video-link',
                            'rel': 'noopener noreferrer', 'target': '_blank'})
        link.string = (card.get('data-video-title') or '').strip() or '在 YouTube 观看视频'
        card.replace_with(link)
    return str(soup)


def _topic_post(topic, topic_id, number):
    if type(topic['id']) is not int or topic['id'] != topic_id:
        raise ValueError('topic_identity')
    posts = topic['post_stream']['posts']
    if not isinstance(posts, list):
        raise ValueError('post_stream')
    matches = [post for post in posts if post['post_number'] == number]
    if len(matches) != 1:
        raise ValueError('post_number')
    post = matches[0]
    if (type(post['post_number']) is not int or type(post['topic_id']) is not int
            or post['topic_id'] != topic_id):
        raise ValueError('post_identity')
    return post


def extract_post_blocks(html, url):
    try:
        forum_url, topic_id, number = forum_post_identity(url)
        if number is None:
            return []
        soup = BeautifulSoup(html, 'html.parser')
        scripts = soup.select('script#data-preloaded')
        if scripts:
            if len(scripts) != 1:
                return []
            data = json.loads(scripts[0].string or '')
            topic = json.loads(data[f'topic_{topic_id}'])
            fragment = _topic_post(topic, topic_id, number)['cooked']
        else:
            canonical = soup.select('link[rel~=canonical][href]')
            if len(canonical) != 1 or forum_post_identity(canonical[0]['href'])[:2] != (forum_url, topic_id):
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

    return _fragment_blocks(fragment, url)


def extract_archived_post(document, url, post_id):
    _, topic_id, number = forum_post_identity(url)
    try:
        post = _topic_post(json.loads(document), topic_id, number)
        if type(post['id']) is not int or post['id'] != post_id:
            raise ValueError('post_id')
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError('主题 JSON 未提供唯一匹配的指定楼层') from exc
    return post, _fragment_blocks(post.get('cooked'), url)


def _fragment_blocks(fragment, url):
    if not isinstance(fragment, str) or not fragment.strip():
        return []
    # Use the usual HTML/lightbox cleanup after isolating the post.
    fragment = _replace_video_cards(fragment)
    return extract_structured_article(f'<div class="article-content">{fragment}</div>',
                                      base_url=url, source='blizzard_tracker')
