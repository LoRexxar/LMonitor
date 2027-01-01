"""管理独立的 PTR 大秘境采集口径及离线快照。"""

from contextlib import nullcontext
from datetime import datetime, timezone as utc_timezone

from django.db import transaction
from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views import View

from botend.dashboard.permissions import DashboardPermissionRequiredMixin
from botend.dashboard.ptr_spotlight import BeijingDateTimeField
from botend.models import MonitorTask, MonitorTaskLeaseLost, PtrMplusConfig, PtrMplusFight, PtrMplusSample
from botend.portal.ptr_mplus import snapshot_timestamp
from botend.services.monitor_task_execution import MonitorTaskAdmissionBusy, monitor_task_execution
from botend.services.ptr_mplus_selection import DEFAULT_PTR_DUNGEON_TIMERS, DEFAULT_PTR_ZONE_ID, dungeon_par_time_ms, get_ptr_mplus_config
from botend.services.ptr_spotlight import SPOTLIGHT_TIMEZONE


class PtrMplusConfigForm(forms.Form):
    enabled = forms.BooleanField(label='启用定时采集', required=False)
    season_name = forms.CharField(label='赛季名称', max_length=120)
    min_keystone_level = forms.IntegerField(label='最低钥石层数', min_value=2, max_value=30)
    min_item_level = forms.IntegerField(
        label='最低装等', required=False, min_value=1, max_value=2000,
        help_text='仅入选达到该装等的样本，过滤未缩放或异常低装等日志；留空不限制。',
    )
    sample_cap_per_spec = forms.IntegerField(label='每专精样本上限', min_value=1, max_value=100)
    decay_factor = forms.FloatField(label='日衰减系数', min_value=0.1, max_value=1.0)
    decay_cap_days = forms.IntegerField(
        label='衰减封顶天数', required=False, min_value=0, max_value=365,
        help_text='留空表示不封顶，按实际距今天数持续衰减。',
    )
    cutoff_at = BeijingDateTimeField(
        label='样本截止时间（北京时间）', required=False,
        help_text='只选取此时刻及之后开始的战斗。留空时不按日期淘汰样本。',
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
    )

    def __init__(self, config, data=None):
        initial = {name: getattr(config, name) for name in self.base_fields}
        if config.cutoff_at:
            initial['cutoff_at'] = timezone.localtime(config.cutoff_at, SPOTLIGHT_TIMEZONE).strftime('%Y-%m-%dT%H:%M')
        super().__init__(data, initial=initial)
        self.timer_rows = []
        self.timers = dict(config.dungeon_timers_json or {})
        for encounter, row in (self.timers or DEFAULT_PTR_DUNGEON_TIMERS).items():
            default = dict(DEFAULT_PTR_DUNGEON_TIMERS.get(encounter, {}))
            if isinstance(row, dict):
                default.update(row)
            default.setdefault('name_zh', encounter)
            default.setdefault('par_time_ms', 0)
            field = f'par_time_seconds_{encounter}'
            self.fields[field] = forms.IntegerField(
                label=f'{default["name_zh"]}限时（秒）', min_value=1, max_value=2147483,
                initial=(dungeon_par_time_ms(encounter, self.timers) or default['par_time_ms']) // 1000,
            )
            self.timer_rows.append((encounter, default, self[field]))

    def save(self):
        values = {name: self.cleaned_data[name] for name in self.base_fields}
        for encounter, default, field in self.timer_rows:
            saved = self.timers.get(encounter)
            self.timers[encounter] = dict(
                default, **(saved if isinstance(saved, dict) else {}),
            )
            timer = self.timers[encounter]
            milliseconds = self.cleaned_data[field.name] * 1000
            if milliseconds != dungeon_par_time_ms(encounter, {encounter: saved}):
                timer['manual'] = milliseconds != timer.get('source_ms', DEFAULT_PTR_DUNGEON_TIMERS.get(
                    encounter, {}).get('par_time_ms'))
            timer['par_time_ms'] = milliseconds
        return PtrMplusConfig.objects.update_or_create(pk=1, defaults=dict(values, dungeon_timers_json=self.timers))[0]


def _render(request, config, form, status=200):
    from botend.services.ptr_mplus_spec_stats import load_ptr_spec_index

    index = load_ptr_spec_index() or {}
    return render(request, 'dashboard/ptr_mplus_config.html', {
        'dashboard_section': True, 'config': config, 'form': form,
        'settings_fields': [form[name] for name in form.base_fields if name not in ('enabled', 'cutoff_at')],
        'fight_count': PtrMplusFight.objects.filter(zone_id=config.zone_id).count(),
        'sample_count': PtrMplusSample.objects.filter(fight__zone_id=config.zone_id).count(),
        'covered': index.get('covered_specs', 0), 'generated': snapshot_timestamp(index.get('generated_at')),
        'report_watermark': datetime.fromtimestamp(config.last_report_watermark_ms / 1000, tz=utc_timezone.utc)
        if config.last_report_watermark_ms else None,
    }, status=status)


class PtrMplusConfigView(DashboardPermissionRequiredMixin, View):
    dashboard_permission = 'portal.navigation'

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not (request.user.is_staff or request.user.is_superuser):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        config = get_ptr_mplus_config(persist=False)
        return _render(request, config, PtrMplusConfigForm(config))

    def post(self, request):
        action = request.POST.get('action')
        if action == 'recompute':
            from botend.services.ptr_mplus_spec_stats import publish_ptr_mplus_snapshots

            registered = MonitorTask.objects.filter(name='PtrMplusMonitor').exists()
            try:
                with (monitor_task_execution('PtrMplusMonitor') if registered else nullcontext()):
                    result = publish_ptr_mplus_snapshots()
            except (MonitorTaskAdmissionBusy, MonitorTaskLeaseLost):
                messages.warning(request, '采集任务正在占用发布权限，请稍后重试。')
            else:
                messages.success(request, f'已更新快照，当前覆盖 {result["covered_specs"]}/{result["total_specs"]} 个专精。')
            return redirect('dashboard_ptr_mplus_config')
        config = get_ptr_mplus_config(persist=False)
        if action != 'save':
            return _render(request, config, PtrMplusConfigForm(config), status=400)
        with transaction.atomic():
            config = PtrMplusConfig.objects.select_for_update().filter(pk=1).first() or config
            return self.save_config(request, config)

    def save_config(self, request, config):
        data = request.POST.copy()
        if data.get('clear_cutoff') == '1':
            data['cutoff_at'] = ''
        form = PtrMplusConfigForm(config, data)
        if not form.is_valid():
            return _render(request, config, form, status=400)
        if data.get('timer_zone', str(DEFAULT_PTR_ZONE_ID)) != str(config.zone_id):
            form.add_error(None, '轮换已更新，请刷新后重新填写。')
            return _render(request, config, form, status=409)
        form.save()
        messages.success(request, '已保存采集与限时配置。')
        return redirect('dashboard_ptr_mplus_config')
