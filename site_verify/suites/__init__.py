"""按模块登记，未来浏览器层可独立注册。"""
# 跨目录 unittest 发现会先以顶层 suites 导入此目录，此时尚未加载 test_self。
if __name__ == 'site_verify.suites':
    from . import (s01_portal_content, s02_talents, s03_simc, s04_gear_builder,
                   s05_specs_mplus, s06_mythic_planner, s07_journal_replays, s08_auth_access)

    SUITES = (s01_portal_content, s02_talents, s03_simc, s04_gear_builder,
              s05_specs_mplus, s06_mythic_planner, s07_journal_replays, s08_auth_access)
