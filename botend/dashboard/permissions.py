from collections import OrderedDict
from functools import wraps

from django.core.exceptions import ValidationError
from django.http import JsonResponse


PTR_SPOTLIGHT_SECTIONS = ('ptr-spotlight-settings', 'ptr-spotlight-news', 'ptr-spotlight-tools')


DASHBOARD_PAGE_PERMISSIONS = OrderedDict((item['code'], item) for item in (
    {'code': 'dashboard.home', 'label': '首页', 'section': 'dashboard-home', 'parent': '概览'},
    {'code': 'dashboard.user-management', 'label': '用户管理', 'section': 'user-management', 'parent': '系统', 'superuser_only': True},
    {'code': 'dashboard.user-groups', 'label': '用户组管理', 'section': 'user-groups', 'parent': '系统', 'superuser_only': True},
    {'code': 'news.index', 'label': '新闻资讯', 'section': 'news', 'parent': '内容'},
    {'code': 'content.class-guides', 'label': '攻略与免责声明', 'section': 'class-guides', 'sections': ['guide-disclaimers'], 'parent': '职业攻略'},
    {'code': 'reports.wow-daily', 'label': 'WoW 日报', 'section': 'wow-daily-reports', 'parent': '内容'},
    {'code': 'reports.wow-today-settings', 'label': '今日魔兽板块', 'section': 'wow-today-settings', 'parent': '内容'},
    {'code': 'portal.navigation', 'label': '首页导航', 'section': 'portal-navigation', 'sections': PTR_SPOTLIGHT_SECTIONS, 'parent': '内容'},
    {'code': 'reports.hotfix', 'label': 'Hotfix 报告', 'section': 'wago-hotfix-reports', 'parent': '内容'},
    {'code': 'system.ai-management', 'label': 'AI 管理', 'section': 'ai-management', 'parent': '系统', 'superuser_only': True},
    {'code': 'system.player-analyses', 'label': '角色分析管理', 'section': 'player-analyses', 'parent': '内容', 'superuser_only': True},
    {'code': 'system.alerts', 'label': '系统报警', 'section': 'error-logs', 'parent': '系统'},
    {'code': 'system.logs', 'label': '日志文件', 'section': 'log-files', 'parent': '系统'},
    {'code': 'system.combat-upload-policy', 'label': '日志上传与回收', 'section': 'combat-upload-policy', 'parent': '系统', 'superuser_only': True},
    {'code': 'system.combat-public-roles', 'label': '公开角色关联管理', 'section': 'combat-public-roles', 'parent': '系统', 'superuser_only': True},
    {'code': 'system.analytics', 'label': '站内统计', 'section': 'site-analytics', 'parent': '系统'},
    {'code': 'tools.mythic-composition', 'label': '五人阵容查询', 'section': 'mythic-composition', 'parent': '工具箱'},
    {'code': 'mythic.config', 'label': '规划器设置', 'section': 'mythic-planner-config', 'parent': '大秘境规划器'},
    {'code': 'mythic.positions', 'label': '位置标记', 'section': 'mythic-planner-positions', 'parent': '大秘境规划器'},
    {'code': 'mythic.routes', 'label': '路线管理', 'section': 'mythic-planner-routes', 'parent': '大秘境规划器'},
    {'code': 'gear-builder.manage', 'label': '职业配装管理', 'section': 'gear-builder-management', 'parent': '职业配装器'},
    {'code': 'simc.workflow', 'label': '工作流', 'section': 'simc-workflow', 'parent': 'SimC'},
    {'code': 'simc.history', 'label': '历史任务', 'section': 'simc-history', 'parent': 'SimC'},
    {'code': 'simc.advanced', 'label': '高级设置', 'section': 'simc-advanced', 'parent': 'SimC'},
    {'code': 'simc.skill-damage', 'label': '技能伤害快照', 'section': 'simc-skill-damage', 'parent': 'SimC'},
    {'code': 'simc.benchmarks', 'label': '基准测试', 'section': 'simc-benchmarks', 'parent': 'SimC'},
    {'code': 'frontend.simulations', 'label': '前台数据模拟管理', 'section': 'frontend-publication', 'sections': ['frontend-settings', 'frontend-results', 'frontend-rankings'], 'parent': '前台数据'},
    {'code': 'tools.wow-localization', 'label': '游戏名称管理', 'section': 'wow-localization', 'parent': '职业攻略'},
    {'code': 'tools.wcl-analysis', 'label': 'WCL 分析', 'section': 'wcl-analysis-entry', 'parent': '工具箱'},
    {'code': 'tools.wago-rerun', 'label': 'Wago 指定版本重跑', 'section': 'wago-skill-diff-rerun', 'parent': '工具箱'},
    {'code': 'database.tables', 'label': '数据库', 'section': 'database-tables', 'parent': '系统', 'superuser_only': True},
    {'code': 'database.central-data', 'label': '装备与天赋查询', 'section': 'central-data', 'parent': '系统'},
))

SECTION_PERMISSION_CODES = {
    section: code for code, item in DASHBOARD_PAGE_PERMISSIONS.items()
    for section in [item['section'], *item.get('sections', [])]
}


def validate_permission_codes(codes):
    if not isinstance(codes, list) or any(not isinstance(code, str) for code in codes):
        raise ValidationError({'permission_codes': ['必须是权限 code 字符串数组']})
    if len(codes) != len(set(codes)):
        raise ValidationError({'permission_codes': ['不能包含重复 code']})
    unknown = sorted(set(codes) - set(DASHBOARD_PAGE_PERMISSIONS))
    if unknown:
        raise ValidationError({'permission_codes': [f'未知权限：{", ".join(unknown)}']})
    restricted = [DASHBOARD_PAGE_PERMISSIONS[code]['label'] for code in codes
                  if DASHBOARD_PAGE_PERMISSIONS[code].get('superuser_only')]
    if restricted:
        raise ValidationError({'permission_codes': [f'仅超级管理员可用：{"、".join(restricted)}']})
    return list(codes)


def effective_dashboard_permissions(user):
    if not user or not user.is_authenticated or not user.is_active:
        return set()
    if user.is_superuser:
        return set(DASHBOARD_PAGE_PERMISSIONS)
    codes = set()
    for group in user.dashboard_user_groups.filter(is_active=True).only('permission_codes'):
        codes.update(code for code in group.permission_codes
                     if code in DASHBOARD_PAGE_PERMISSIONS
                     and not DASHBOARD_PAGE_PERMISSIONS[code].get('superuser_only', False))
    return codes


def has_dashboard_permission(user, code):
    if code not in DASHBOARD_PAGE_PERMISSIONS:
        raise ValueError(f'Unknown dashboard permission: {code}')
    return code in effective_dashboard_permissions(user)


def dashboard_permission_required(code):
    if code not in DASHBOARD_PAGE_PERMISSIONS:
        raise ValueError(f'Unknown dashboard permission: {code}')

    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if not has_dashboard_permission(request.user, code):
                return JsonResponse({'status': 'error', 'message': '无权访问该 Dashboard 页面'}, status=403)
            return view_func(request, *args, **kwargs)
        return wrapped
    return decorator


class DashboardPermissionRequiredMixin:
    dashboard_permission = None

    def get_dashboard_permissions(self, request):
        return (self.dashboard_permission,)

    def dispatch(self, request, *args, **kwargs):
        required = self.get_dashboard_permissions(request)
        if not required or any(code not in DASHBOARD_PAGE_PERMISSIONS for code in required):
            raise ValueError('dashboard_permission is required')
        if effective_dashboard_permissions(request.user).isdisjoint(required):
            return JsonResponse({'status': 'error', 'message': '无权访问该 Dashboard 页面'}, status=403)
        return super().dispatch(request, *args, **kwargs)


def permission_catalog():
    return [dict(item) for item in DASHBOARD_PAGE_PERMISSIONS.values()]
