from unittest import TestCase

from botend.services.home_news_version import home_news_version


class HomeNewsVersionTests(TestCase):
    def test_dated_headlines_and_category_evidence(self):
        cases = (
            ('blizzard_tracker', 'WoW: Forever Hotfixes', {'game_version': 'test'}, 'test'),
            ('blizzard_tracker', 'PTR Notes', {'game_version': 'forever'}, 'forever'),
            ('blizzard_tracker', 'WoW: Forever Updates', {'game_version': 'retail'}, 'retail'),
            ('blizzard_tracker', 'WoW: Forever Updates', {}, 'forever'),
            ('blizzard_cn', '《魔兽世界》：“无限”违规插件及其它处罚公告', {}, 'forever'),
            ('blizzard_cn', '12月4日“至暗之夜”第二赛季PvE处罚公告', {}, 'retail'),
            ('exwind', '观看《魔兽世界：永恒》短篇小说《不屈》', {}, 'forever'),
            ('exwind', '至暗之夜：临界蚀刻PTR开发笔记', {}, 'test'),
            ('exwind', '《魔兽世界：至暗之夜》Beta 测试补丁说明', {}, 'test'),
            ('nga', '测试服周报', {}, 'test'),
            ('exwind', '无限服每周动态', {}, 'forever'),
            ('nga', '正式服周报', {}, 'retail'),
            ('exwind', '反馈：至暗之夜第3赛季地下城测试，12月3日', {}, 'test'),
            ('wowhead', '[Live]Retail Team Discussing Lighting and Water Improvements from WoW: Forever', {}, 'retail'),
            ('wowhead', '[无限]Blizzard Fixed Game Time Purchasing Issue', {}, 'forever'),
            ('wowhead', 'Tuning', {'url': 'https://www.wowhead.com/forever/news/tuning'}, 'forever'),
            ('icy_veins', '[无限]Class tuning', {}, 'forever'),
            ('icy_veins', '[正式服]Patch 12.2 PTR Development Notes', {}, 'test'),
            ('nga', '[PTR] 12.2全职业套装名称', {}, 'test'),
            ('nga', '12.1.7PTR奇闻之境装备神话宝匣奖励变更', {}, 'test'),
            ('nga', '', {'title_cn': '【正式服】近期改动汇总'}, 'retail'),
        )
        for source, title, metadata, expected in cases:
            with self.subTest(title=title, metadata=metadata):
                self.assertEqual(home_news_version(dict(source=source, title=title, **metadata)), expected)

    def test_mixed_unsupported_or_generic_evidence_stays_other(self):
        for row in (
            {'source': 'blizzard_tracker', 'title': 'Subscription Purchase Issue'},
            {'source': 'blizzard_cn', 'title': '无限派对最终开票！'},
            {'source': 'blizzard_cn', 'title': 'Holly Longdale与Ion Hazzikostas致玩家的一封信'},
            {'source': 'exwind', 'title': '在线修正 - 10月23日'},
            {'source': 'exwind', 'title': '魔兽世界每周亮点：至暗之夜、世界核心、魔兽世界：永恒，以及更多'},
            {'source': 'nga', '_board': '310', 'author': 'nga前瞻区', 'title': '[数据挖掘] 玩具预览'},
            {'source': 'nga', 'title': '无限刷本路线测试'},
            {'source': 'nga', 'title': '正式服和测试服的更新对比'},
            {'source': 'nga', 'title': '测试服与无限服周报'},
            {'source': 'wowhead', 'title': '[WoW]PTR Update & WoW: Forever Podcast'},
            {'source': 'wowhead', 'title': '[Classic] WoW Remix'},
            {'source': 'wowhead', 'title': 'Legion Remix'},
            {'source': 'wowhead', 'title': 'Watch Live', 'url': 'https://www.wowhead.com/news/watch'},
            {'source': 'wowhead', 'url': 'https://www.wowhead.com/news/article?next=/forever/news/a'},
            {'source': 'wowhead', 'url': 'https://example.org/forever/news/article'},
            {'source': 'wowhead', 'title': '[PTR] Changes', 'title_cn': '[正式服]改动'},
            {'source': 'icy_veins', 'title': '[怀旧服]Classic update'},
            {'source': 'icy_veins', 'title': '[正式服/怀旧服/无限]Weekly news'},
            {'source': 'icy_veins', 'title': '[魔兽世界]Class tuning'},
            {'source': 'unknown', 'title': '[Live] Announcement'},
        ):
            with self.subTest(row=row):
                self.assertEqual(home_news_version(row), 'other')
