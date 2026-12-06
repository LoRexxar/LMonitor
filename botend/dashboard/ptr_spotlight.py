"""Server-rendered editor for the homepage PTR overlay, never the source archive."""
import hashlib
import json
import logging

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import DatabaseError, IntegrityError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from botend.dashboard.permissions import DashboardPermissionRequiredMixin
from botend.models import PtrSpotlightItem, PtrSpotlightSettings, validate_ptr_spotlight_url
from botend.services.ptr_spotlight import SPOTLIGHT_TIMEZONE, automatic_rows

logger = logging.getLogger(__name__)
TEMPLATE = 'dashboard/ptr_spotlight.html'


class BeijingDateTimeField(forms.DateTimeField):
    def to_python(self, value):
        with timezone.override(SPOTLIGHT_TIMEZONE):
            return super().to_python(value)


class SettingsForm(forms.ModelForm):
    countdown_target = BeijingDateTimeField(
        required=False,
        label='倒计时目标时间（北京时间）',
        help_text='留空则首页隐藏倒计时。按北京时间填写，例如 2027-01-21 07:00。',
        input_formats=['%Y-%m-%dT%H:%M', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M'],
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        target = self.instance.countdown_target
        if target is not None:
            self.initial['countdown_target'] = timezone.localtime(target, SPOTLIGHT_TIMEZONE).strftime('%Y-%m-%dT%H:%M')

    class Meta:
        model = PtrSpotlightSettings
        fields = ('title', 'news_heading', 'tools_heading', 'enabled', 'auto_news',
                  'countdown_label', 'countdown_target', 'countdown_done_text')
        labels = {'title': '专区标题', 'news_heading': '新闻栏标题', 'tools_heading': '工具栏标题',
                  'enabled': '在首页显示专区', 'auto_news': '用自动新闻补足六条',
                  'countdown_label': '倒计时标题', 'countdown_done_text': '到期后显示文案'}
        help_texts = {
            'countdown_label': '例如「距 12.2 预计上线」或「距团本测试开启」。留空显示「测试服倒计时」。',
            'countdown_done_text': '倒计时归零后显示的文案。留空显示「已开启」。',
        }


class ItemForm(forms.ModelForm):
    class Meta:
        model = PtrSpotlightItem
        fields = ('title', 'description', 'url', 'icon', 'position', 'enabled')
        labels = {'title': '标题', 'description': '说明', 'url': '链接地址', 'icon': '图标',
                  'position': '排序', 'enabled': '在专区显示'}
        help_texts = {'url': '填写以 / 开头的站内路径，或 HTTPS 链接。', 'position': '数字越小越靠前；相同数字按创建顺序排列。'}
        widgets = {'description': forms.Textarea(attrs={'rows': 2})}


class EditConflict(Exception):
    pass


def _form_context(request, *, locked=False):
    """Resolve identity from one selector; POST cannot reassign a kind or source ID."""
    if len(request.GET) != 1:
        raise Http404
    key, value = next(iter(request.GET.items()))
    items = PtrSpotlightItem.objects.all()
    settings = PtrSpotlightSettings.objects.all()
    if locked:
        items = items.select_for_update()
        settings = settings.select_for_update()
    form_class = ItemForm
    original = None
    used_reader = False
    if key == 'settings' and value == '1':
        instance = settings.filter(pk=1).first() or PtrSpotlightSettings(pk=1)
        form_class = SettingsForm
        heading = '编辑专区设置'
    elif key == 'new' and value in PtrSpotlightItem.Kind.values:
        instance = PtrSpotlightItem(kind=value)
        heading = '添加工具' if value == 'tool' else '添加手动新闻'
    elif key in ('edit', 'source') and value.isascii() and value.isdecimal() and len(value) <= 19 and 0 < int(value) < 2**63:
        pk = int(value)
        if key == 'edit':
            instance = items.filter(pk=pk).first()
            if instance is None:
                raise EditConflict('条目已删除。')
            heading = '编辑' + ('自动新闻覆盖' if instance.source_article_id else instance.get_kind_display())
        else:
            original = next((row for row in automatic_rows() if row['id'] == pk), None)
            if original is None or items.filter(source_article_id=pk).exists():
                raise EditConflict('自动新闻列表或覆盖记录已变化。')
            url = original['href']
            try:
                validate_ptr_spotlight_url(url)
            except ValidationError:
                # Archived HTTP/missing links can still be hidden without entering a URL.
                url = reverse('portal_article', args=[pk])
                used_reader = True
            instance = PtrSpotlightItem(kind='news', source_article_id=pk,
                                        title=original.get('title_cn') or original['title'], url=url)
            heading = '覆盖自动新闻'
    else:
        raise Http404

    form = form_class(request.POST if locked else None, instance=instance)
    # No version column: compare the displayed fields and target under the row lock.
    initial = dict(form.initial)
    if isinstance(instance, PtrSpotlightSettings) and instance.countdown_target is not None:
        initial['countdown_target'] = instance.countdown_target.isoformat()
    state = [key, value, instance._state.adding, initial]
    revision = hashlib.sha256(json.dumps(state, cls=DjangoJSONEncoder, sort_keys=True).encode()).hexdigest()
    return {'form': form, 'heading': heading, 'revision': revision, 'original': original,
            'source_id': getattr(instance, 'source_article_id', None), 'used_reader': used_reader,
            'can_delete': key == 'edit'}


@method_decorator(never_cache, name='dispatch')
class PtrSpotlightEditor(DashboardPermissionRequiredMixin, View):
    dashboard_permission = 'portal.navigation'

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not (request.user.is_staff or request.user.is_superuser):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        if request.GET:
            try:
                return render(request, TEMPLATE, _form_context(request))
            except EditConflict as exc:
                return render(request, TEMPLATE, {'error': str(exc)}, status=409)
        items = list(PtrSpotlightItem.objects.order_by('position', 'pk'))
        overrides = {item.source_article_id: item for item in items if item.source_article_id}
        return render(request, TEMPLATE, {
            'overview': True, 'config': PtrSpotlightSettings.objects.filter(pk=1).first(),
            'tools': [item for item in items if item.kind == 'tool'],
            'news': [item for item in items if item.kind == 'news'],
            'sources': [(row, overrides.get(row['id'])) for row in automatic_rows()],
        })

    def post(self, request):
        try:
            with transaction.atomic():
                context = _form_context(request, locked=True)
                action = request.POST.get('action')
                form = context['form']
                if request.POST.get('revision') != context['revision']:
                    raise EditConflict('内容已变化，请重新打开编辑页后再保存。')
                if action == 'delete' and context['can_delete']:
                    form.instance.delete()
                    notice = '已删除覆盖，恢复自动规则。' if context['source_id'] else '已删除条目。'
                elif action == 'save':
                    if not form.is_valid():
                        return render(request, TEMPLATE, {**context, 'error': '未保存，请检查标出的字段。'}, status=400)
                    if isinstance(form.instance, PtrSpotlightSettings) and form.instance._state.adding:
                        # Two recovery forms must not overwrite a newly restored singleton.
                        form.save(commit=False).save(force_insert=True)
                    else:
                        form.save()
                    notice = '已保存。'
                else:
                    return render(request, TEMPLATE, {'error': '未保存：无效的操作。'}, status=400)
        except EditConflict as exc:
            return render(request, TEMPLATE, {'error': f'未保存：{exc}'}, status=409)
        except IntegrityError:
            return render(request, TEMPLATE, {'error': '未保存：记录冲突，请返回列表检查当前内容。'}, status=409)
        except DatabaseError:
            logger.exception('PTR spotlight dashboard write failed')
            return render(request, TEMPLATE, {'error': '未保存：数据库暂不可用，请稍后重试。'}, status=503)
        messages.success(request, notice)
        return redirect('dashboard_ptr_spotlight')
