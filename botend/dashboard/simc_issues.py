"""模拟资料的版本问题登记与手动复查。"""
from datetime import timedelta

from django import forms
from django.core.paginator import Paginator
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect

from botend.constants.hero_talents import HERO_SUBTREE_ID_TO_NAME, hero_subtree_name_zh, spec_hero_subtree_ids
from botend.dashboard.permissions import DashboardPermissionRequiredMixin, effective_dashboard_permissions, permission_catalog
from botend.models import SimcKnownIssue
from botend.services.simc_reference import reference_spec_catalog


class IssueForm(forms.ModelForm):
    note = forms.CharField(label='本次复核记录（仅管理可见）', max_length=400)
    build = forms.RegexField(r'^(?:\d+\.)*\d+$', label='受影响游戏构建', max_length=32,
                             help_text='填完整版本或末尾构建号，如 71601。')
    revision = forms.RegexField(r'^[0-9a-fA-F]{7,40}$', required=False, label='受影响 SimC 修订',
                                help_text='至少 7 位。仅游戏问题可留空表示不限修订。')

    digest = forms.RegexField(r'^[0-9a-fA-F]{8,64}$', required=False, label='受影响二进制 SHA256',
                              help_text='可选，至少 8 位。用于区分同修订的不同补丁。')

    class Meta:
        model = SimcKnownIssue
        exclude = ['use_ptr', 'state', 'fixed_in', 'fix_url']
        widgets = {**{k: forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}) for k in ('checked', 'review')},
                   'impact': forms.Textarea(attrs={'rows': 3}), 'targets': forms.NumberInput(attrs={'min': 1})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.specs = reference_spec_catalog()[1]
        self.fields['spec'] = forms.ChoiceField(label='专精', choices=[('', '选择专精')] + [
            (k, v['label']) for k, v in self.specs.items()])
        self.fields['hero'] = forms.TypedChoiceField(label='英雄树', required=False, coerce=int, empty_value=None,
            choices=[('', '该专精全部英雄树')] + [(k, hero_subtree_name_zh(v)) for k, v in HERO_SUBTREE_ID_TO_NAME.items()])
        self.fields['kind'].label = '最初登记类型（公开分类随核验状态变化）'
        self.fields['targets'].help_text = '留空匹配全部目标数。'
        self.fields['checked'].initial = timezone.localdate()
        self.fields['review'].initial = timezone.localdate() + timedelta(days=7)

    def clean(self):
        data = super().clean()
        spec = self.specs.get(data.get('spec'))
        if spec and data.get('hero') and data['hero'] not in spec_hero_subtree_ids(spec['class_name'], spec['spec_name']):
            self.add_error('hero', '英雄树与专精不符。')
        if data.get('targets') == 0:
            self.add_error('targets', '请填写正整数。')
        for key in ('url', 'game_url', 'simc_url'):
            if data.get(key) and not data[key].lower().startswith(('https://', 'http://')):
                self.add_error(key, '请填写网页链接。')
        if (data.get('simc_state') == 'affected' and data.get('game_state') != 'affected'
                and not data.get('revision')):
            self.add_error('revision', '请填写受影响的 SimC 修订。')
        if data.get('checked') and data['checked'] > timezone.localdate():
            self.add_error('checked', '核验日期不能晚于今天。')
        for side in ('game', 'simc'):
            if data.get(side + '_state') in SimcKnownIssue.CLEAR:
                for key in ('_version', '_url'):
                    if not data.get(side + key):
                        self.add_error(side + key, '请填写核验版本和依据，不能仅凭工单关闭判定。')
        if data.get('magnitude'):
            if not data.get('measurement_basis'):
                self.add_error('measurement_basis', '请提供可复核的量化依据。')
            if data.get('direction') == 'unknown':
                self.add_error('direction', '请说明影响方向或选择随条件变化。')
        if all(data.get(side + '_state') in SimcKnownIssue.CLEAR for side in ('game', 'simc')):
            data['review'] = None
        elif not data.get('review'):
            self.add_error('review', '未解决问题请排定下次复查。')
        return data


def record_review(form, actor, **audit):
    item = form.save(commit=False)
    item.state = ('fixed' if item.resolved else 'confirmed'
                  if 'affected' in (item.game_state, item.simc_state) else 'pending')
    item.history = [*item.history, dict(
        actor=actor.pk, time=timezone.now().isoformat(), state=item.status_label,
        game_state=item.game_state, simc_state=item.simc_state,
        checked=item.checked.isoformat(), note=form.cleaned_data['note'], visible=item.visible,
        game_version=item.game_version, game_url=item.game_url, simc_version=item.simc_version,
        simc_url=item.simc_url, mitigation=item.mitigation, **audit)]
    item.save()
    return item


@method_decorator([csrf_protect, never_cache], name='dispatch')
class IssueView(DashboardPermissionRequiredMixin, View):
    dashboard_permission = 'frontend.simulations'

    def get(self, request):
        return self.page(request)

    @transaction.atomic
    def post(self, request):
        return self.page(request)

    def page(self, request):
        from .dashboard import DashboardView
        ptr = request.GET.get('branch') == 'ptr'
        base = reverse('simc_issues') + ('?branch=ptr' if ptr else '?branch=retail')
        records = SimcKnownIssue.objects.filter(use_ptr=ptr)
        post = request.method == 'POST'
        key = request.GET.get('edit')
        item = None
        if post or key:
            item = SimcKnownIssue(use_ptr=ptr) if key == 'new' else get_object_or_404(
                records.select_for_update() if post else records, pk=int(key) if key and key.isdecimal() else 0)
        form = IssueForm(request.POST if post else None, instance=item) if item else None
        if post and form.is_valid():
            record_review(form, request.user)
            return redirect(base + '&saved=1')
        status = request.GET.get('status')
        if status == 'due':
            records = records.exclude(game_state__in=SimcKnownIssue.CLEAR, simc_state__in=SimcKnownIssue.CLEAR).filter(review__lte=timezone.localdate())
        elif status == 'pending':
            from django.db.models import Q
            records = records.filter(Q(game_state='unknown') | Q(simc_state='unknown'))
        elif status in dict(SimcKnownIssue.STATES):
            records = records.filter(state=status)
        page = Paginator(records.defer('history').order_by('-updated_at'), 30).get_page(request.GET.get('page'))
        specs = reference_spec_catalog()[1]
        for obj in page:
            obj.label = specs.get(obj.spec, {}).get('label', obj.spec)
            obj.hero_name = hero_subtree_name_zh(HERO_SUBTREE_ID_TO_NAME.get(obj.hero, ''))
        dash = DashboardView()
        dash.setup(request)
        ctx = dash.get_context_data(title='模拟已知问题', page_name='frontend-results', include_stats=False)
        ctx.update(dashboard_permissions=sorted(effective_dashboard_permissions(request.user)),
                   dashboard_permission_catalog=permission_catalog(), dashboard_default_section='frontend-results',
                   module_section='issues', admin_ranking=True, use_ptr=ptr, issues=page, item=item, form=form,
                   base=base, status=status, states=[("pending", "待复查"), ("confirmed", "已确认"), ("fixed", "已解决")], management_url=base)
        return render(request, 'dashboard/simc_issues.html', ctx)
