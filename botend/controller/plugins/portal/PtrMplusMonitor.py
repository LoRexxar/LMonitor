"""通过公共监控调度采集 PTR 大秘境原始池。"""

import json
import logging

from botend.services.ptr_mplus_atlas.follow import follow_ptr

from botend.controller.plugins.portal.SpecDetailBase import SpecDetailBase
from botend.services.ptr_mplus_atlas.observations import ZONE
from botend.services.ptr_mplus_atlas.storage import refresh_discovered
from botend.services.ptr_mplus_collector import sync_ptr_mplus
from botend.services.ptr_mplus_selection import get_ptr_mplus_config
from botend.services.ptr_mplus_spec_stats import publish_ptr_mplus_snapshots


class PtrMplusMonitor(SpecDetailBase):
    default_is_active = True
    default_target = ''
    requires_browser = False

    def scan(self, url=None):
        if not get_ptr_mplus_config(persist=False).enabled:
            return True
        # 客户端资料不依赖本轮 WCL 结果或日志每日额度。缺源时仍采集，下一轮再试。
        try:
            catalog = follow_ptr()
        except Exception as error:
            logging.getLogger(__name__).exception('PTR 图鉴资料跟进失败')
            catalog = {'retry': True, 'error': type(error).__name__}
        result = sync_ptr_mplus(client=self)
        result['atlas_source'] = catalog
        if result['enabled']:
            result['publish'] = publish_ptr_mplus_snapshots()
            if result.get('zone_id') == ZONE:
                result['atlas'] = refresh_discovered(client=self, daily=True)
            self.task.flag = json.dumps(result, ensure_ascii=False)
            self.task.save(update_fields=['flag'])
        return True
