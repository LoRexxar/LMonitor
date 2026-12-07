#!/usr/bin/env python
# encoding: utf-8
'''
@author: LoRexxar
@contact: lorexxar@gmail.com
@file: utils.py.py
@time: 2023/5/10 18:34
@desc:

'''

from botend.controller.BaseScan import BaseScan
from botend.controller.plugins.bili.BiliMonitor import BiliMonitor
from botend.controller.plugins.bili.BiliOnlionMonitor import BiliOnlionMonitor
from botend.controller.plugins.info.wechatMonitor import WechatMonitor
from botend.controller.plugins.info.wechatArticleScan import WechatArticleScan
from botend.controller.plugins.vuln.aliyunAvdMonitor import AliyunAvdMonitor
from botend.controller.plugins.vuln.aliyunAvdScan import AliyunAvdScan
from botend.controller.plugins.vuln.oscsMonitor import OscsMonitor
from botend.controller.plugins.vuln.oscsScan import OscsScan
from botend.controller.plugins.vuln.qaxMonitor import QaxMonitor
from botend.controller.plugins.vuln.qaxScan import QaxScan
from botend.controller.plugins.vuln.seebugMonitor import SeebugMonitor
from botend.controller.plugins.info.RssMonitor import RssArticleMonitor
from botend.controller.plugins.wow.lhfszsMonitor import LhfszsMonitor
from botend.controller.plugins.wow.ngaMonitor import ngaMonitor
from botend.controller.plugins.wow.wowheadMonitor import wowheadMonitor
from botend.controller.plugins.wow.DeprecatedWowPortalMonitor import DeprecatedWowPortalMonitor
from botend.controller.plugins.portal.PortalPostMonitor import PortalPostMonitor
from botend.controller.plugins.portal.PortalEventMonitor import PortalEventMonitor
from botend.controller.plugins.portal.PortalMplusRunMonitor import PortalMplusRunMonitor
from botend.controller.plugins.portal.PortalMplusCutoffMonitor import PortalMplusCutoffMonitor
from botend.controller.plugins.portal.PortalPeakSpecRankMonitor import PortalPeakSpecRankMonitor
from botend.controller.plugins.portal.PortalVideoMonitor import PortalVideoMonitor
from botend.controller.plugins.portal.PortalMythicstatsDpsMonitor import PortalMythicstatsDpsMonitor
from botend.controller.plugins.portal.PortalArticleTranslateMonitor import PortalArticleTranslateMonitor
from botend.controller.plugins.wow.WagoSkillDiffMonitor import WagoSkillDiffMonitor
from botend.controller.plugins.wow.WowDailyReportMonitor import WowDailyReportMonitor
from botend.controller.plugins.wow.WowTodayMonitor import WowTodayMonitor
from botend.controller.plugins.wow.MaxrollClassGuideMonitor import MaxrollClassGuideMonitor
from botend.controller.plugins.wow.AdventureJournalMonitor import AdventureJournalMonitor
from botend.controller.plugins.wow.MythicRouteMonitor import MythicRouteMonitor
from botend.controller.plugins.wow.MythicDungeonToolsMonitor import MythicDungeonToolsMonitor
from botend.controller.plugins.wow.WowDataVersionMonitor import WowDataVersionMonitor

from botend.controller.plugins.portal.SpecDetailSeasonMonitor import SpecDetailSeasonMonitor
from botend.controller.plugins.portal.SpecDetailPlayerMonitor import SpecDetailPlayerMonitor
from botend.controller.plugins.portal.SpecDetailRankingMonitor import SpecDetailRankingMonitor
from botend.controller.plugins.portal.SpecDetailAggregationMonitor import SpecDetailAggregationMonitor
from botend.controller.plugins.portal.RaidBurstAggregationMonitor import RaidBurstAggregationMonitor
from botend.controller.plugins.portal.SpecDungeonDpsRankingMonitor import SpecDungeonDpsRankingMonitor
from botend.controller.plugins.portal.PlayerRaiderIOActivityMonitor import PlayerRaiderIOActivityMonitor
from botend.controller.plugins.portal.RioStatisticsMonitor import RioStatisticsMonitor
from botend.controller.plugins.portal.PtrMplusMonitor import PtrMplusMonitor

class DedicatedSimcWorkerSlot(BaseScan):
    """保留历史 MonitorTask.type=15 索引；SimC 仅由 simc_worker 消费。"""

    def scan(self, url=None):
        return True

Monitor_Type_BaseObject_List = [
    BaseScan,
    BiliMonitor,
    BiliOnlionMonitor,
    WechatMonitor,
    WechatArticleScan,
    AliyunAvdMonitor,
    AliyunAvdScan,
    OscsMonitor,
    OscsScan,
    QaxMonitor,
    QaxScan,
    SeebugMonitor,
    RssArticleMonitor,
    LhfszsMonitor,
    ngaMonitor,
    DedicatedSimcWorkerSlot,
    wowheadMonitor,
    DeprecatedWowPortalMonitor,
    PortalPostMonitor,
    PortalEventMonitor,
    PortalMplusRunMonitor,
    PortalVideoMonitor,
    PortalMythicstatsDpsMonitor,
    WagoSkillDiffMonitor,
    PortalPeakSpecRankMonitor,
    PortalMplusCutoffMonitor,
    PortalArticleTranslateMonitor,
    WowDailyReportMonitor,
    SpecDetailSeasonMonitor,
    SpecDetailPlayerMonitor,
    SpecDetailRankingMonitor,
    SpecDetailAggregationMonitor,
    WowTodayMonitor,
    SpecDungeonDpsRankingMonitor,
    MaxrollClassGuideMonitor,
    AdventureJournalMonitor,
    MythicDungeonToolsMonitor,
    WowDataVersionMonitor,
    RaidBurstAggregationMonitor,
    PlayerRaiderIOActivityMonitor,
    RioStatisticsMonitor,
    MythicRouteMonitor,
    PtrMplusMonitor,
]
