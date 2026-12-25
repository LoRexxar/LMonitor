from ..core import require

TITLE = '手册、回放与战斗日志'


def register(s):
    s.pages('/portal/adventure-journal/', '/portal/raid-replays/', '/portal/combat-logs/')
    base = '/portal/api/adventure-journal/'

    def detail(key):
        s.client.get_text('/portal/adventure-journal/' + key + '/')
        data = s.client.get_json(base + key + '/')
        instance = data['instance']
        require(str(instance['id']) == key and data['bosses'], '副本身份不符或缺少首领')
        art = instance.get('image_url') or instance.get('background_url')
        if not art and instance.get('image'):
            art = f"/portal/adventure-journal/art/{int(instance['image'])}/"
        if art:
            s.client.head_or_get_ok(art)

    def catalog():
        rows = s.client.get_json(base)['instances']
        require(rows, '手册目录为空')
        key = str(rows[0]['id'])
        require(key.isdigit(), '无效手册编号')
        s.add('L2', '副本、首领与美术资源', detail, key)

    s.add('L2' if s.layer == 'l2' else 'L1', '手册目录', catalog)
