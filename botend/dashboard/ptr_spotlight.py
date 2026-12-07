"""Server-rendered editor for the homepage PTR overlay, never the source archive."""
import hashlib
import json
import logging
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import DatabaseError, IntegrityError, transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from botend.dashboard.dashboard import DashboardView
from botend.dashboard.permissions import DashboardPermissionRequiredMixin, effective_dashboard_permissions, permission_catalog
from botend.models import PtrSpotlightItem, PtrSpotlightSettings, validate_ptr_spotlight_url
from botend.services.ptr_spotlight import SPOTLIGHT_TIMEZONE, automatic_rows

logger = logging.getLogger(__name__)
TEMPLATE = 'dashboard/ptr_spotlight.html'
AREAS = {'settings', 'news', 'tools'}
KIND_AREA = {'tool': 'tools', 'news': 'news'}
FORM_GROUPS = {
    'settings': (
        ('板块标题与栏目名称', 'headings', ('title', 'news_heading', 'tools_heading')),
        ('首页展示与补位开关', 'visibility', ('enabled', 'auto_news')),
        ('倒计时设置', 'countdown', ('countdown_label', 'countdown_target', 'countdown_done_text')),
    ),
    'news': (
        ('新闻内容', 'news', ('title', 'url', 'position', 'description')),
        ('展示状态', 'visibility', ('enabled',)),
    ),
    'tools': (
        ('入口内容', 'tools', ('title', 'description', 'url', 'icon', 'position')),
        ('展示状态', 'visibility', ('enabled',)),
    ),
}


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
            'enabled': '将本专区展示给首页访问者。',
            'auto_news': '手动新闻不足六条时，从当前自动新闻补足。',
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


def _selector(query):
    if len(query) != 1:
        raise Http404
    key, values = next(iter(query.lists()))
    if len(values) != 1:
        raise Http404
    value = values[0]
    if (key == 'settings' and value == '1') or (key == 'new' and value in KIND_AREA):
        return key, value
    if (key in ('edit', 'source') and value.isascii() and value.isdecimal()
            and len(value) <= 19 and 0 < int(value) < 2**63):
        return key, value
    raise Http404


def _target_area(key, value, items):
    if key == 'edit':
        item = items.filter(pk=int(value)).first()
        if item is None:
            raise EditConflict('条目已删除。')
        return KIND_AREA[item.kind], item
    if key == 'new':
        return KIND_AREA[value], None
    return ('news' if key == 'source' else 'settings'), None


def _shell_url(area, target=None):
    params = {'section': f'ptr-spotlight-{area}'}
    if target:
        params['ptr_target'] = ':'.join(target)
    return reverse('dashboard') + '?' + urlencode(params)


def _source_row(pk):
    return next((row for row in automatic_rows() if row['id'] == pk), None)


def _form_context(request, area, *, locked=False):
    """Resolve the target from the URL, never from editable fields."""
    key, value = _selector(request.GET)
    items = PtrSpotlightItem.objects.all()
    settings = PtrSpotlightSettings.objects.all()
    if locked:
        items = items.select_for_update()
        settings = settings.select_for_update()
    target_area, item = _target_area(key, value, items)
    if area is not None and target_area != area:
        raise Http404
    form_class = ItemForm
    original = None
    used_reader = False
    if key == 'settings':
        instance = settings.filter(pk=1).first() or PtrSpotlightSettings(pk=1)
        form_class = SettingsForm
        heading = '编辑专区设置'
    elif key == 'new':
        instance = PtrSpotlightItem(kind=value)
        heading = '添加工具' if value == 'tool' else '添加手动新闻'
    elif item is not None:  # Existing manual item or source override.
        instance = item
        heading = '编辑' + ('自动新闻覆盖' if instance.source_article_id else instance.get_kind_display())
        if instance.source_article_id and not locked:
            original = _source_row(instance.source_article_id)
    else:  # Newly selected automatic source.
        pk = int(value)
        original = _source_row(pk)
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

    form = form_class(request.POST if locked else None, instance=instance, auto_id=f'ptr-{target_area}-%s')
    # No version column: compare the displayed fields and target under the row lock.
    initial = dict(form.initial)
    if isinstance(instance, PtrSpotlightSettings) and instance.countdown_target is not None:
        initial['countdown_target'] = instance.countdown_target.isoformat()
    state = [key, value, instance._state.adding, initial]
    revision = hashlib.sha256(json.dumps(state, cls=DjangoJSONEncoder, sort_keys=True).encode()).hexdigest()
    groups = [(label, layout, [form[name] for name in fields])
              for label, layout, fields in FORM_GROUPS[target_area]]
    return {'form': form, 'form_groups': groups, 'heading': heading, 'revision': revision, 'original': original,
            'source_id': getattr(instance, 'source_article_id', None), 'used_reader': used_reader,
            'can_delete': key == 'edit', 'area': target_area, 'shell_url': _shell_url(target_area)}


def _error(message, status):
    return JsonResponse({'message': message}, status=status, json_dumps_params={'ensure_ascii': False})


def _fragment(request, context, status=200):
    response = render(request, TEMPLATE, context, status=status)
    response['X-Ptr-Panel'] = context['area']
    return response


def _post_error(request, area, context, message, status, *, invalid_form=False):
    if invalid_form and context['source_id'] and context['original'] is None:
        context['original'] = _source_row(context['source_id'])
    if area is not None:  # Canonical panel protocol.
        if invalid_form:
            return _fragment(request, {**context, 'error': message}, status=status)
        return _error(message, status)

    selector = _selector(request.GET)
    # A deleted legacy edit ID has no remaining area; a vanished source belongs to news.
    area = context['area'] if context else ('news' if selector[0] == 'source' else 'settings')
    target = selector if context else None
    dashboard = DashboardView()
    dashboard.setup(request)
    shell = dashboard.get_context_data(include_stats=False)
    shell.update(
        dashboard_permissions=sorted(effective_dashboard_permissions(request.user)),
        dashboard_permission_catalog=permission_catalog(), dashboard_default_section=f'ptr-spotlight-{area}',
        ptr_recovery_area=area, ptr_recovery_target=':'.join(target) if target else '',
        ptr_recovery_url=_shell_url(area, target),
    )
    if invalid_form:
        shell['ptr_recovery_form'] = render_to_string(TEMPLATE, {**context, 'error': message}, request=request)
    else:
        shell['ptr_recovery_error'] = message
    return render(request, 'dashboard/index.html', shell, status=status)


@method_decorator(never_cache, name='dispatch')
class PtrSpotlightEditor(DashboardPermissionRequiredMixin, View):
    dashboard_permission = 'portal.navigation'

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not (request.user.is_staff or request.user.is_superuser):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, area=None):
        if area is None:
            if not request.GET:
                return redirect(_shell_url('settings'))
            target = _selector(request.GET)
            try:
                area, _ = _target_area(*target, PtrSpotlightItem.objects.all())
            except EditConflict as exc:
                messages.warning(request, str(exc))
                return redirect(_shell_url('settings'))  # Deleted legacy ID; no target left.
            return redirect(_shell_url(area, target))
        if area not in AREAS:
            raise Http404
        context = {'area': area, 'shell_url': _shell_url(area)}
        if request.GET:
            try:
                context.update(_form_context(request, area))
            except EditConflict as exc:
                return _error(str(exc), 409)
        elif area == 'settings':
            context['config'] = PtrSpotlightSettings.objects.filter(pk=1).first()
            items = list(PtrSpotlightItem.objects.order_by('position', 'pk'))
            news = [item for item in items if item.kind == 'news']
            tools = [item for item in items if item.kind == 'tool']
            visible_tools = [item for item in tools if item.enabled]
            news_enabled = sum(item.enabled for item in news)
            context.update(news_total=len(news), news_enabled=news_enabled, news_hidden=len(news) - news_enabled,
                           tools_total=len(tools), visible_tools=visible_tools)
        else:
            kind = 'tool' if area == 'tools' else 'news'
            items = list(PtrSpotlightItem.objects.filter(kind=kind).order_by('position', 'pk'))
            context.update(items=items, kind=kind, enabled_count=sum(item.enabled for item in items))
            if area == 'news':
                overrides = {item.source_article_id: item for item in items if item.source_article_id}
                context['sources'] = [(row, overrides.get(row['id'])) for row in automatic_rows()]
        return _fragment(request, context)

    def post(self, request, area=None):
        if area is not None and area not in AREAS:
            raise Http404
        context = None
        try:
            with transaction.atomic():
                context = _form_context(request, area, locked=True)
                action = request.POST.get('action')
                form = context['form']
                if request.POST.get('revision') != context['revision']:
                    raise EditConflict('内容已变化，请重新打开编辑页后再保存。')
                if action == 'delete' and context['can_delete']:
                    form.instance.delete()
                    notice = '已删除覆盖，恢复自动规则。' if context['source_id'] else '已删除条目。'
                elif action == 'save' and form.is_valid():
                    if isinstance(form.instance, PtrSpotlightSettings) and form.instance._state.adding:
                        # Two recovery forms must not overwrite a newly restored singleton.
                        form.save(commit=False).save(force_insert=True)
                    else:
                        form.save()
                    notice = '已保存。'
                else:
                    notice = None
            if notice is None:  # Render the document only after releasing the row lock.
                invalid_form = action == 'save'
                message = '未保存，请检查标出的字段。' if invalid_form else '未保存：无效的操作。'
                return _post_error(request, area, context, message, 400, invalid_form=invalid_form)
        except EditConflict as exc:
            return _post_error(request, area, context, f'未保存：{exc}', 409)
        except IntegrityError:
            return _post_error(request, area, context, '未保存：记录冲突，请返回列表检查当前内容。', 409)
        except DatabaseError:
            logger.exception('PTR spotlight dashboard write failed')
            return _post_error(request, area, context, '未保存：数据库暂不可用，请稍后重试。', 503)
        if area is None:
            messages.success(request, notice)
            return redirect(context['shell_url'])
        return JsonResponse({'message': notice}, json_dumps_params={'ensure_ascii': False})
