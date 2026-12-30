from botend.localization_managers import TalentStructureManager
from botend.raiderio_identity import activity_identity_digest, normalized_name
import hashlib
import secrets
import uuid
import unicodedata
from urllib.parse import urlsplit
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, URLValidator
from django.db import connection, models, transaction
from django.utils import timezone


def validate_ptr_spotlight_url(value):
    error = ValidationError('请输入站内绝对路径或无登录信息的 HTTPS 链接。')
    if '\\' in value or any(c.isspace() or unicodedata.category(c) == 'Cc' for c in value):
        raise error
    if value.startswith('/') and not value.startswith('//'):
        return
    try:
        parts = urlsplit(value)
        if parts.scheme != 'https' or not parts.hostname or parts.username is not None:
            raise error
        _ = parts.port  # Reject non-numeric or out-of-range ports.
    except ValueError:
        raise error
    URLValidator(schemes=['https'])(value)


class PtrSpotlightSettings(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    title = models.CharField(max_length=120)
    news_heading = models.CharField(max_length=120)
    tools_heading = models.CharField(max_length=120)
    enabled = models.BooleanField(default=True)
    auto_news = models.BooleanField(default=True)
    countdown_label = models.CharField(max_length=80, blank=True, default='')
    countdown_target = models.DateTimeField(null=True, blank=True)
    countdown_done_text = models.CharField(max_length=80, blank=True, default='')

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name='ptr_spotlight_singleton')]


class PtrSpotlightItem(models.Model):
    class Kind(models.TextChoices):
        TOOL = 'tool', '工具'
        NEWS = 'news', '新闻'

    class Icon(models.TextChoices):
        GLOBE = 'globe', '地球'
        TOOLS = 'tools', '工具'
        CHART = 'chart', '图表'
        LINK = 'link', '链接'

    kind = models.CharField(max_length=4, choices=Kind.choices)
    title = models.CharField(max_length=240)
    description = models.CharField(max_length=500, blank=True)
    url = models.CharField(max_length=2048, validators=[validate_ptr_spotlight_url])
    icon = models.CharField(max_length=5, choices=Icon.choices, default=Icon.LINK)
    position = models.PositiveIntegerField(default=0)
    enabled = models.BooleanField(default=True)
    # Snapshot identity, not a foreign key: never query or change the article store.
    source_article_id = models.PositiveBigIntegerField(null=True, blank=True, unique=True,
                                                      validators=[MinValueValidator(1)])

    class Meta:
        ordering = ['position', 'pk']
        constraints = [models.CheckConstraint(
            condition=models.Q(source_article_id__isnull=True) | models.Q(kind='news', source_article_id__gt=0),
            name='ptr_spotlight_news_source',
        )]


class PtrMplusConfig(models.Model):
    """PTR 大秘境采集配置与增量水位。"""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    enabled = models.BooleanField(default=True)
    zone_id = models.IntegerField(default=64)
    season_name = models.CharField(max_length=120, default='12.2 测试服 · 午夜第 3 赛季 (PTR)')
    min_keystone_level = models.IntegerField(default=15)
    min_item_level = models.IntegerField(null=True, blank=True, default=380)
    sample_cap_per_spec = models.IntegerField(default=20)
    decay_factor = models.FloatField(default=0.8)
    decay_cap_days = models.IntegerField(null=True, blank=True, default=None)
    refresh_interval_hours = models.IntegerField(default=6)
    cutoff_at = models.DateTimeField(null=True, blank=True)
    dungeon_timers_json = models.JSONField(default=dict, blank=True)
    last_report_watermark_ms = models.BigIntegerField(null=True, blank=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_sync_summary = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name='ptr_mplus_singleton')]


class PtrMplusFight(models.Model):
    """PTR 限时战斗原始池，详情状态与入选名次分开。"""

    zone_id = models.IntegerField(default=64, db_index=True)
    report_code = models.CharField(max_length=50)
    fight_id = models.IntegerField()
    encounter_id = models.IntegerField(db_index=True)
    dungeon_name = models.CharField(max_length=120, blank=True, default='')
    keystone_level = models.IntegerField(db_index=True)
    keystone_time_ms = models.IntegerField(null=True, blank=True)
    par_time_ms = models.IntegerField(null=True, blank=True)
    keystone_bonus = models.IntegerField(null=True, blank=True)
    is_timed = models.BooleanField(default=True, db_index=True)
    rating = models.FloatField(null=True, blank=True)
    region = models.CharField(max_length=16, blank=True, default='')
    report_start_ms = models.BigIntegerField(null=True, blank=True)
    fight_started_at = models.DateTimeField(db_index=True)
    duration_ms = models.IntegerField(null=True, blank=True)
    fetch_status = models.CharField(max_length=24, default='pending', db_index=True)
    detail_fetched_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=120, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['report_code', 'fight_id'],
                                               name='uniq_ptr_mplus_fight_report_fight')]
        indexes = [
            models.Index(fields=['zone_id', 'fetch_status', 'keystone_level'], name='ptr_mplus_pending_idx'),
            models.Index(fields=['zone_id', 'is_timed', 'fight_started_at'], name='ptr_mplus_timed_start_idx'),
        ]


class PtrAtlasBuild(models.Model):
    """指定 PTR 客户端构建的本地资料。"""

    version = models.CharField(max_length=32, primary_key=True)
    zone_id = models.PositiveIntegerField()
    released_at = models.DateTimeField()
    sources = models.JSONField(default=dict)
    last_scan_at = models.DateTimeField(null=True, blank=True)
    translations = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)


class PtrAtlasDungeon(models.Model):
    build = models.ForeignKey(PtrAtlasBuild, on_delete=models.CASCADE, related_name='dungeons')
    map_id = models.PositiveIntegerField()
    encounter_id = models.PositiveIntegerField()
    name = models.CharField(max_length=120)
    client_data = models.JSONField(default=dict)
    projection = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['build', 'map_id'], name='ptr_atlas_build_map'),
            models.UniqueConstraint(fields=['build', 'encounter_id'], name='ptr_atlas_build_encounter'),
        ]


class PtrAtlasSample(models.Model):
    """单场事件的最小归集结果，保留去重所需的队伍身份，不保存原始事件。"""

    dungeon = models.ForeignKey(PtrAtlasDungeon, on_delete=models.CASCADE, related_name='samples')
    report_code = models.CharField(max_length=50)
    fight_id = models.PositiveIntegerField()
    started_at = models.DateTimeField()
    evidence = models.JSONField(default=dict)
    observations = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['dungeon', 'report_code', 'fight_id'], name='ptr_atlas_report_fight'),
        ]
        indexes = [models.Index(fields=['dungeon', 'started_at'], name='ptr_atlas_sample_time')]


class PtrAtlasAttempt(models.Model):
    """暂缓不可用的场次，并消除并发重复请求。"""

    build = models.ForeignKey(PtrAtlasBuild, on_delete=models.CASCADE)
    report_code = models.CharField(max_length=50)
    fight_id = models.PositiveIntegerField()
    retry_after = models.DateTimeField(null=True)
    status = models.CharField(max_length=24)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['build', 'report_code', 'fight_id'], name='ptr_atlas_attempt_fight'),
        ]


class PtrAtlasAsset(models.Model):
    """按内容摘要存储裁拼后的楼层图片和技能图标。"""

    digest = models.CharField(max_length=64, primary_key=True)
    media_type = models.CharField(max_length=16)
    content = models.BinaryField()


class WowInstanceSpellText(models.Model):
    """副本报告用的本地 DB2 投影及带原文的翻译缓存，独立于冻结报告。"""

    branch = models.CharField(max_length=32)
    build = models.CharField(max_length=32)
    spell_id = models.PositiveBigIntegerField()
    official = models.JSONField(default=dict)
    translations = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('branch', 'spell_id', 'build'), name='instance_spell_text_identity'),
        ]


class WowInstanceIcon(models.Model):
    """手册单位或技能的文件号证据。图片以内容摘要复用怪物库。"""

    branch = models.CharField(max_length=32)
    build = models.CharField(max_length=32)
    kind = models.CharField(max_length=8)
    entity_id = models.PositiveBigIntegerField()
    file_id = models.PositiveBigIntegerField()
    asset = models.ForeignKey(PtrAtlasAsset, null=True, on_delete=models.SET_NULL)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('branch', 'kind', 'entity_id', 'build'), name='instance_icon_identity'),
        ]


class PtrMplusSample(models.Model):
    """PTR 单场角色样本，持续保留供跨副本重选。"""

    fight = models.ForeignKey(PtrMplusFight, on_delete=models.CASCADE, related_name='samples')
    actor_id = models.IntegerField()
    class_name = models.CharField(max_length=40)
    spec_name = models.CharField(max_length=40)
    role = models.CharField(max_length=16)
    character_name = models.CharField(max_length=80)
    realm = models.CharField(max_length=80, blank=True, default='')
    region = models.CharField(max_length=16, blank=True, default='')
    total_healing = models.BigIntegerField(null=True, blank=True)
    hps = models.FloatField(null=True, blank=True)
    active_hps = models.FloatField(null=True, blank=True)
    total_damage = models.BigIntegerField(default=0)
    dps = models.FloatField(default=0.0)
    active_dps = models.FloatField(default=0.0)
    item_level = models.FloatField(null=True, blank=True)
    has_combatant_info = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['fight', 'actor_id'], name='uniq_ptr_mplus_sample_fight_actor')]
        indexes = [
            models.Index(fields=['class_name', 'spec_name', 'fight'], name='ptr_mplus_spec_fight_idx'),
            models.Index(fields=['role', 'class_name', 'spec_name'], name='ptr_mplus_role_spec_idx'),
        ]


class WclUserBinding(models.Model):
    """站内登录账号的 WCL 授权，凭据仅在服务端解密。"""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    wcl_id = models.PositiveBigIntegerField(null=True)
    name = models.CharField(max_length=255, blank=True)
    credentials = models.TextField(blank=True)
    expires_at = models.DateTimeField(null=True)
    refreshing_until = models.DateTimeField(null=True)
    challenge = models.CharField(max_length=64, blank=True)


class CombatPublicSource(models.Model):
    """账号关注的公开日志来源，与游戏角色所有权及 WCL 授权分开。"""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    kind = models.CharField(max_length=12)
    name = models.CharField(max_length=100)
    realm = models.CharField(max_length=100)
    region = models.CharField(max_length=4)
    class_name = models.CharField(max_length=30, blank=True)
    spec_name = models.CharField(max_length=30, blank=True)
    profile_realm = models.CharField(max_length=100, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user","kind","name","realm","region"],
                                               name="combat_unique_public_source")]


class CombatPublicReportPage(models.Model):
    source = models.ForeignKey(CombatPublicSource, on_delete=models.CASCADE)
    page = models.PositiveIntegerField()
    updated_at = models.DateTimeField(null=True)
    refresh_started = models.DateTimeField(null=True)
    has_more = models.BooleanField(default=False)
    codes = models.JSONField(default=list)
    revision = models.CharField(max_length=64, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["source", "page"], name="combat_public_page_unique")]


class CombatPublicReportEntry(models.Model):
    """公开报告的目录摘要；取消角色关联时随来源清除。"""
    source = models.ForeignKey(CombatPublicSource, on_delete=models.CASCADE)
    code = models.CharField(max_length=16)
    page = models.PositiveIntegerField()
    started_at = models.DateTimeField()
    observed_at = models.DateTimeField()
    labels = models.JSONField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["source", "code"], name="combat_public_entry_unique")]
        indexes = [models.Index(fields=["source", "page", "-started_at", "code"], name="combat_public_entry_list")]


class CombatPublicRolePolicy(models.Model):
    """公开角色名额，全站默认值及网站账号覆盖值。"""
    scope = models.CharField(max_length=32, primary_key=True)
    limit = models.PositiveSmallIntegerField(default=5)


class BilibiliBindingConfig(models.Model):
    """全站唯一的 B 站评论验证配置，不保存第三方登录凭据。"""

    enabled = models.BooleanField(default=False)
    require_for_registration = models.BooleanField(default=False)
    dynamic_url = models.URLField(max_length=500, blank=True, default='')
    challenge_minutes = models.PositiveSmallIntegerField(default=15)
    check_interval_seconds = models.PositiveSmallIntegerField(default=30)
    max_comment_pages = models.PositiveSmallIntegerField(default=5)
    instructions = models.CharField(max_length=500, blank=True, default='请在指定动态下发表一级评论，请勿回复其他评论。')
    revision = models.UUIDField(default=uuid.uuid4)
    updated_at = models.DateTimeField(auto_now=True)


class BilibiliAccountBinding(models.Model):
    """经过验证的账号关联；撤销后仍保留身份占用和历史。"""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='bilibili_binding')
    uid = models.CharField(max_length=20, unique=True)
    nickname = models.CharField(max_length=100, blank=True, default='')
    verified_at = models.DateTimeField(default=timezone.now)
    verification_method = models.CharField(max_length=20, default='comment')
    evidence_url = models.URLField(max_length=600)
    comment_id = models.CharField(max_length=30)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    revoke_reason = models.CharField(max_length=500, blank=True, default='')


class BilibiliBindingChallenge(models.Model):
    """验证码与网站会话、目标 UID、动态配置版本一同绑定。"""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE, related_name='bilibili_challenges')
    owner_hash = models.CharField(max_length=64, db_index=True)
    requester_hash = models.CharField(max_length=64, db_index=True)
    uid = models.CharField(max_length=20)
    code = models.CharField(max_length=64, unique=True)
    dynamic_url = models.URLField(max_length=500)
    config_revision = models.UUIDField()
    status = models.CharField(max_length=20, default='pending')
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    last_checked_at = models.DateTimeField(null=True, blank=True)
    check_count = models.PositiveIntegerField(default=0)
    last_message = models.CharField(max_length=300, blank=True, default='')
    comment_id = models.CharField(max_length=30, blank=True, default='')
    nickname = models.CharField(max_length=100, blank=True, default='')
    verified_at = models.DateTimeField(null=True, blank=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    verification_method = models.CharField(max_length=20, blank=True, default='')
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    review_note = models.CharField(max_length=500, blank=True, default='')

    class Meta:
        ordering = ('-created_at',)


class DashboardUserGroup(models.Model):
    """独立于 Django auth 权限体系的 Dashboard 业务用户组。"""

    name = models.CharField(max_length=150, unique=True)
    description = models.CharField(max_length=500, blank=True, default='')
    is_active = models.BooleanField(default=True)
    permission_codes = models.JSONField(default=list, blank=True)
    users = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        through='DashboardUserGroupMembership',
        related_name='dashboard_user_groups',
    )

    class Meta:
        ordering = ('name', 'pk')

    def __str__(self):
        return str(self.name)


class DashboardUserGroupMembership(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='dashboard_user_group_memberships',
    )
    group = models.ForeignKey(
        DashboardUserGroup,
        on_delete=models.CASCADE,
        related_name='memberships',
    )

    class Meta:
        ordering = ('user_id',)
        constraints = [
            models.UniqueConstraint(
                fields=('user', 'group'),
                name='unique_dashboard_user_group_membership',
            ),
        ]


class CharacterBindingQuota(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                               related_name='character_binding_quota')
    limit = models.PositiveSmallIntegerField(default=5)


class UserCharacterBinding(models.Model):
    """An account follows a character identity, independently of rank and season."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name='character_bindings')
    identity_digest = models.CharField(max_length=64, db_index=True)
    region = models.CharField(max_length=10)
    realm_slug = models.CharField(max_length=100)
    character_name = models.CharField(max_length=50)
    player = models.ForeignKey('PlayerSpecTopPlayer', on_delete=models.SET_NULL,
                               null=True, related_name='account_bindings')
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('created_at', 'pk')
        constraints = [models.UniqueConstraint(fields=['user', 'identity_digest'],
                                               name='unique_user_character_binding')]


class MonitorTaskLeaseLost(RuntimeError):
    """Raised when a claimed task instance attempts to save without its lease."""


class MonitorTask(models.Model):
    name = models.CharField(max_length=100)
    notes = models.TextField('任务备注', blank=True, default='')
    target = models.CharField(max_length=2000)
    type = models.IntegerField(default=0)
    env_limit = models.IntegerField(default=0)
    last_scan_time = models.DateTimeField(default=timezone.now)
    wait_time = models.IntegerField(default=3600)
    flag = models.CharField(max_length=2000, null=True, blank=True, default=None)
    is_active = models.BooleanField(default=True)
    proxy_enabled = models.BooleanField(default=False)

    def save(self, *args, **kwargs):
        lease_owner = getattr(self, '_monitor_task_lease_owner', None)
        if not lease_owner:
            return super().save(*args, **kwargs)
        if self._state.adding or self.pk is None:
            raise MonitorTaskLeaseLost('claimed MonitorTask instance has no persisted row')

        update_fields = kwargs.get('update_fields')
        if update_fields is not None:
            update_fields = set(update_fields)
            if not update_fields:
                return None
            if update_fields - {'flag'}:
                raise ValueError('claimed MonitorTask instances may only save flag')

        using = kwargs.get('using') or self._state.db or 'default'
        with transaction.atomic(using=using):
            task_exists = type(self).objects.using(using).select_for_update().filter(
                pk=self.pk,
            ).exists()
            if not task_exists:
                raise MonitorTaskLeaseLost('claimed MonitorTask row no longer exists')
            lease_exists = MonitorTaskLease.objects.using(using).select_for_update().filter(
                task_id=self.pk,
                owner=str(lease_owner),
                expires_at__gt=timezone.now(),
            ).exists()
            if not lease_exists:
                raise MonitorTaskLeaseLost(
                    'MonitorTask lease is missing, expired, or owned by another worker'
                )
            type(self).objects.using(using).filter(pk=self.pk).update(flag=self.flag)
        return None


class MonitorTaskLease(models.Model):
    """Short, renewable ownership record for one running monitor task."""

    task = models.OneToOneField(
        MonitorTask,
        on_delete=models.CASCADE,
        primary_key=True,
        related_name='execution_lease',
    )
    owner = models.CharField(max_length=64)
    is_manual = models.BooleanField(default=False, db_default=False)
    expires_at = models.DateTimeField(db_index=True)
    claimed_at = models.DateTimeField(default=timezone.now)


class TargetAuth(models.Model):
    domain = models.CharField(max_length=200)
    cookie = models.TextField(null=True)
    is_login = models.BooleanField(default=True)
    ext = models.CharField(max_length=100, null=True, default=None)


class MonitorWebhook(models.Model):
    task_id = models.IntegerField()
    task_name = models.CharField(max_length=200)
    is_active = models.BooleanField(default=True)


class WechatAccountTask(models.Model):
    biz = models.CharField(max_length=50)
    account = models.CharField(max_length=255, null=True)
    summary = models.CharField(max_length=500, null=True)
    last_publish_time = models.DateTimeField(auto_now_add=True, null=True)
    last_spider_time = models.DateTimeField(auto_now=True, null=True)
    is_zombie = models.IntegerField(default=0)


class WechatArticle(models.Model):
    account = models.CharField(max_length=255, null=True)
    title = models.CharField(max_length=255, default=None, null=True)
    url = models.CharField(max_length=2000, default=None, null=True)
    author = models.CharField(max_length=255, default=None, null=True)
    publish_time = models.DateTimeField(default=None, null=True)
    biz = models.CharField(max_length=50)
    digest = models.CharField(max_length=2000, default=None, null=True)
    cover = models.CharField(max_length=255, default=None, null=True)
    content_html = models.TextField(default=None, null=True)
    source_url = models.CharField(max_length=555, default=None, null=True)
    sn = models.CharField(max_length=50, default=None, null=True)
    state = models.IntegerField(default=0)


class VulnMonitorTask(models.Model):
    task_name = models.CharField(max_length=255)
    target = models.CharField(max_length=1000, null=True)
    last_spider_time = models.DateTimeField(auto_now=True)
    is_active = models.BooleanField(default=True)


class VulnData(models.Model):
    sid = models.CharField(max_length=200, null=True)
    cveid = models.CharField(max_length=200, null=True)
    title = models.CharField(max_length=500)
    type = models.CharField(max_length=100, null=True)
    score = models.CharField(max_length=10, default="0")
    severity = models.IntegerField(default=0)
    publish_time = models.DateTimeField()
    link = models.CharField(max_length=1000, null=True)
    description = models.TextField(null=True)
    solutions = models.TextField(null=True)
    source = models.CharField(max_length=1000, null=True)
    reference = models.CharField(max_length=1000, null=True)
    tag = models.CharField(max_length=200, null=True)
    is_poc = models.BooleanField(default=False)
    is_exp = models.BooleanField(default=False)
    is_verify = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    state = models.IntegerField(default=0)


class RssMonitorTask(models.Model):
    name = models.CharField(max_length=255)
    link = models.CharField(max_length=1000)
    tag = models.CharField(max_length=255, null=True)
    last_spider_time = models.DateTimeField(auto_now=True)
    is_active = models.BooleanField(default=True)


class RssArticle(models.Model):
    rss_id = models.IntegerField()
    title = models.CharField(max_length=500, default=None, null=True)
    url = models.CharField(max_length=2000, default=None, null=True)
    author = models.CharField(max_length=255, default=None, null=True)
    publish_time = models.DateTimeField(default=None, null=True)
    content_html = models.TextField(null=True)
    is_active = models.BooleanField(default=True)


class BlizzardForumCategory(models.Model):
    """Official forum category facts; channel labels describe boards, not exclusivity."""

    class GameVersion(models.TextChoices):
        RETAIL = 'retail', '正式服'
        FOREVER = 'forever', '无限服'
        TEST = 'test', '测试服'

    forum_url = models.CharField(max_length=255)
    external_id = models.PositiveBigIntegerField()
    name = models.CharField(max_length=255)
    slug = models.CharField(max_length=255)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL)
    url = models.CharField(max_length=2000)
    game_version = models.CharField(max_length=16, blank=True, default='', choices=GameVersion.choices)
    last_observed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['forum_url', 'external_id'], name='blizz_forum_category_identity')]


class BlizzardForumTopic(models.Model):
    forum_url = models.CharField(max_length=255)
    external_id = models.PositiveBigIntegerField()
    category = models.ForeignKey(BlizzardForumCategory, null=True, blank=True, on_delete=models.SET_NULL)
    last_observed_at = models.DateTimeField(null=True, blank=True)
    response_sha256 = models.CharField(max_length=64, blank=True, default='')
    source_url = models.CharField(max_length=2000, blank=True, default='')
    metadata_retry_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['forum_url', 'external_id'], name='blizz_forum_topic_identity')]


class WowArticleQuerySet(models.QuerySet):
    def update(self, **kwargs):
        if not self.model.PRESENTATION_FIELDS.intersection(kwargs):
            return super().update(**kwargs)

        from botend.services.article_presentation import enqueue_presentation

        self._for_write = True
        using = self.db
        with transaction.atomic(using=using):
            # bulk_update() 也按此入口写入。先锁定用于更新和失效的同一组文章。
            ids = list(self.order_by('pk').select_for_update().values_list('pk', flat=True))
            written = super(WowArticleQuerySet, self.filter(pk__in=ids)).update(**kwargs)
            for article_id in ids:
                enqueue_presentation(article_id, using=using)
        return written


class WowArticle(models.Model):
    PRESENTATION_FIELDS = frozenset({'content', 'content_cn', 'content_blocks', 'content_blocks_cn'})
    objects = WowArticleQuerySet.as_manager()
    blizzard_topic = models.ForeignKey(BlizzardForumTopic, null=True, blank=True, on_delete=models.SET_NULL)
    title = models.CharField(max_length=255, default=None, null=True)
    title_cn = models.CharField(max_length=255, default=None, null=True, blank=True)
    url = models.CharField(max_length=2000, default=None, null=True)
    url_hash = models.CharField(max_length=64, null=True, blank=True, unique=True)
    author = models.CharField(max_length=255, default=None, null=True)
    description = models.TextField(null=True)
    content = models.TextField(null=True, blank=True)
    content_cn = models.TextField(null=True, blank=True)
    content_blocks = models.TextField(null=True, blank=True)
    content_blocks_cn = models.TextField(null=True, blank=True)
    content_fetch_retry_at = models.DateTimeField(null=True, blank=True)
    publish_time = models.DateTimeField(default=timezone.now, null=True)
    reply_count = models.IntegerField(default=0)
    nga_board_id = models.CharField(max_length=32, blank=True, default='', db_index=True)
    nga_board_name = models.CharField(max_length=255, blank=True, default='')
    nga_replies_updated_at = models.DateTimeField(null=True, blank=True)
    source = models.CharField(max_length=32, default="unknown")
    category = models.CharField(max_length=32, default="unknown")
    is_active = models.BooleanField(default=True)

    class Meta:
        indexes = [
            models.Index(fields=['url_hash']),
            models.Index(fields=['source']),
            models.Index(fields=['category']),
            models.Index(fields=['publish_time']),
            models.Index(fields=['is_active', 'publish_time', 'id'], name='article_active_time_id'),
        ]

    def save(self, *args, **kwargs):
        if not self.url_hash and self.url:
            self.url_hash = hashlib.sha256(str(self.url).encode('utf-8')).hexdigest()
        fields = kwargs.get('update_fields')
        watched = sorted(self.PRESENTATION_FIELDS.intersection(self.__dict__ if fields is None else fields))
        if not watched:
            return super().save(*args, **kwargs)
        if self._state.adding and not any(getattr(self, field) for field in watched):
            return super().save(*args, **kwargs)

        from django.db import router
        from botend.services.article_presentation import enqueue_presentation

        using = kwargs.get('using') or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using):
            before = {} if self._state.adding else (
                type(self).objects.using(using).select_for_update().filter(pk=self.pk).values(*watched).first() or {}
            )
            super().save(*args, **kwargs)
            if any((before.get(field) or '') != (getattr(self, field) or '') for field in watched):
                enqueue_presentation(self.pk, using=using)


class WowArticlePresentation(models.Model):
    article = models.OneToOneField(WowArticle, primary_key=True, on_delete=models.CASCADE, related_name='presentation')
    generation = models.UUIDField(default=uuid.uuid4)
    due_at = models.DateTimeField(null=True, db_index=True)
    failures = models.PositiveSmallIntegerField(default=0)
    body_digest = models.CharField(max_length=64, default='')
    document = models.JSONField(default=dict)


class PortalEvent(models.Model):
    title = models.CharField(max_length=500)
    url = models.CharField(max_length=2000)
    url_hash = models.CharField(max_length=64, unique=True)
    source = models.CharField(max_length=32, default="unknown")
    tag = models.CharField(max_length=64, default="")
    start_at = models.DateTimeField(null=True, blank=True)
    end_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=32, null=True, blank=True)
    summary = models.TextField(default="", blank=True)
    image_url = models.CharField(max_length=2000, default="", blank=True)
    external_id = models.CharField(max_length=128, default="", blank=True)
    raw_data = models.JSONField(default=dict, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = 'wow_portal_event'
        indexes = [
            models.Index(fields=['url_hash']),
            models.Index(fields=['source', 'is_active']),
            models.Index(fields=['start_at']),
            models.Index(fields=['last_seen_at']),
        ]

    def save(self, *args, **kwargs):
        if not self.url_hash and self.url:
            self.url_hash = hashlib.sha256(str(self.url).encode('utf-8')).hexdigest()
        super().save(*args, **kwargs)


class WowSkillDiffReport(models.Model):
    id = models.BigAutoField(primary_key=True)
    branch = models.CharField(max_length=32, default="wow")
    locale = models.CharField(max_length=8, default="enUS")
    from_build = models.CharField(max_length=64)
    to_build = models.CharField(max_length=64)
    display_from_build = models.CharField(max_length=64, default="", blank=True)
    display_to_build = models.CharField(max_length=64, default="", blank=True)
    content_md = models.TextField(default="", blank=True)
    content_html_path = models.CharField(max_length=500, default="", blank=True)
    changed_tables_json = models.TextField(default="", blank=True)
    spell_count = models.IntegerField(default=0)
    class_count = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_skill_diff_report'
        unique_together = (('branch', 'locale', 'to_build'),)
        indexes = [
            models.Index(fields=['branch', 'locale'], name='wow_skill__branch__b59a5d_idx'),
            models.Index(fields=['to_build'], name='wow_skill__to_bui_1b98a9_idx'),
            models.Index(fields=['created_at'], name='wow_skill__created_0f2f07_idx'),
        ]


class WowHotfixReport(models.Model):
    """Wago Hotfix 原始事实与全量/职业阅读投影。"""
    id = models.BigAutoField(primary_key=True)
    branch = models.CharField(max_length=32, default="wow")
    locale = models.CharField(max_length=8, default="enUS")
    region_id = models.IntegerField(default=0)

    # 当前 build（Wago hotfix 列表返回的是 build number，例如 68016）
    build_num = models.CharField(max_length=32, default="", blank=True)
    build_str = models.CharField(max_length=64, default="", blank=True)

    from_push = models.BigIntegerField(default=0)
    to_push = models.BigIntegerField(default=0)

    summary_title = models.CharField(max_length=255, default="", blank=True)
    content_md = models.TextField(default="", blank=True)
    content_html_path = models.CharField(max_length=500, default="", blank=True)

    report_url = models.CharField(max_length=500, default="", blank=True)
    wago_url = models.CharField(max_length=500, default="", blank=True)

    changed_tables_json = models.TextField(default="", blank=True)
    table_count = models.IntegerField(default=0)
    entry_count = models.IntegerField(default=0)
    source_facts_json = models.TextField(default="", blank=True)
    collection_complete = models.BooleanField(default=False)
    class_content_html_path = models.CharField(max_length=500, default="", blank=True)
    class_spell_count = models.IntegerField(default=0)
    class_class_count = models.IntegerField(default=0)
    class_unresolved_count = models.IntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_hotfix_report'
        unique_together = (('branch', 'locale', 'region_id', 'to_push'),)
        indexes = [
            models.Index(fields=['branch', 'locale'], name='wow_hot__branch__8ad3c7_idx'),
            models.Index(fields=['to_push'], name='wow_hot__to_pus_9a4f12_idx'),
            models.Index(fields=['created_at'], name='wow_hot__created_7c3a19_idx'),
        ]


class WowTrinketChangeReport(models.Model):
    """手工发布的饰品数值对照，独立于职业构建报告和采集游标。"""
    branch = models.CharField(max_length=32)
    from_build = models.CharField(max_length=64)
    to_build = models.CharField(max_length=64)
    item_level = models.PositiveIntegerField()
    title = models.CharField(max_length=255)
    document = models.JSONField()
    search_text = models.TextField()
    published_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['branch', 'from_build', 'to_build', 'item_level'],
                                    name='wow_trinket_interval_level'),
        ]


class WowInstanceChangeReport(models.Model):
    """空范围保存来源领取记录和原始存档，两类副本各自领取及发布。"""

    channel = models.CharField(max_length=8)
    source_id = models.PositiveBigIntegerField()
    scope = models.CharField(max_length=8, default='', db_default='', blank=True)
    branch = models.CharField(max_length=32)
    status = models.CharField(max_length=16, default='pending')
    title = models.CharField(max_length=255, default='')
    has_dungeon = models.BooleanField(default=False)
    has_mplus = models.BooleanField(default=False)
    has_raid = models.BooleanField(default=False)
    document = models.JSONField(default=dict)
    search_text = models.TextField(default='')
    error = models.TextField(default='')
    queued_at = models.DateTimeField(auto_now_add=True)
    next_attempt_at = models.DateTimeField(null=True)
    published_at = models.DateTimeField(null=True)

    @classmethod
    def published(cls):
        # 大原件只读。两个分卷在同一个事务中提交后，原链接改作入口。
        children = cls.objects.filter(
            channel=models.OuterRef('channel'), source_id=models.OuterRef('source_id'), status='published',
        )
        return cls.objects.filter(status='published').exclude(
            models.Exists(children.filter(scope='dungeon')), models.Exists(children.filter(scope='raid')),
            scope='', has_dungeon=True, has_raid=True,
        )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['channel', 'source_id', 'scope'], name='wow_instance_scope_unique'),
        ]
        indexes = [
            models.Index(fields=['branch', 'channel', 'status', 'next_attempt_at'],
                         name='wow_instance_work_idx'),
            models.Index(fields=['-published_at'], name='wow_instance_public_idx'),
        ]


class WowDailyReport(models.Model):
    report_date = models.DateField(unique=True)
    md_path = models.CharField(max_length=500, default="")
    ext_json = models.TextField(default="", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_daily_report'
        indexes = [
            models.Index(fields=['report_date']),
            models.Index(fields=['updated_at']),
        ]


class WowTodaySnapshot(models.Model):
    """Wowhead Today in WoW 的北美正式服每日中文快照。"""

    id = models.BigAutoField(primary_key=True)
    snapshot_date = models.DateField()
    region = models.CharField(max_length=16, default='na')
    source_region = models.CharField(max_length=16, default='US')
    game_version = models.CharField(max_length=24, default='retail')
    expansion_id = models.PositiveSmallIntegerField(default=0)
    expansion_name = models.CharField(max_length=64, default='当前版本')
    source_url = models.CharField(max_length=500, default='https://www.wowhead.com/today-in-wow')
    content_hash = models.CharField(max_length=64, default='', blank=True)
    sections_json = models.JSONField(default=list, blank=True)
    raw_json = models.JSONField(default=list, blank=True)
    translation_missing = models.PositiveIntegerField(default=0)
    fetched_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_today_snapshot'
        ordering = ('-snapshot_date', '-fetched_at', '-id')
        constraints = [
            models.UniqueConstraint(
                fields=('snapshot_date', 'region', 'game_version'),
                name='uniq_wow_today_snapshot_scope_date',
            ),
        ]
        indexes = [
            models.Index(fields=['region', 'game_version', '-fetched_at'], name='wow_today_scope_fetch_idx'),
            models.Index(fields=['snapshot_date'], name='wow_today_date_idx'),
        ]


class WowTodaySectionSetting(models.Model):
    """Today in WoW 顶层板块的服务端显示配置。"""

    id = models.BigAutoField(primary_key=True)
    section_key = models.CharField(max_length=128, unique=True)
    source_name = models.CharField(max_length=150, default='', blank=True)
    display_name = models.CharField(max_length=150, default='', blank=True)
    is_visible = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_today_section_setting'
        ordering = ('sort_order', 'id')
        indexes = [
            models.Index(fields=['is_visible', 'sort_order'], name='wow_today_setting_order_idx'),
        ]


class WowTodayCardSnapshot(models.Model):
    """某次 Today in WoW 快照中的单张展示卡片。"""

    id = models.BigAutoField(primary_key=True)
    snapshot = models.ForeignKey(
        WowTodaySnapshot,
        on_delete=models.CASCADE,
        related_name='card_snapshots',
    )
    section_key = models.CharField(max_length=128)
    section_name = models.CharField(max_length=150, default='', blank=True)
    section_order = models.PositiveIntegerField(default=100)
    card_key = models.CharField(max_length=128)
    source_name = models.CharField(max_length=150, default='', blank=True)
    kind = models.CharField(max_length=40, default='lines', blank=True)
    source_url = models.CharField(max_length=500, default='', blank=True)
    payload_json = models.JSONField(default=dict, blank=True)
    card_order = models.PositiveIntegerField(default=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_today_card_snapshot'
        ordering = ('section_order', 'card_order', 'id')
        constraints = [
            models.UniqueConstraint(
                fields=('snapshot', 'section_key', 'card_key'),
                name='uniq_wow_today_snapshot_card',
            ),
        ]
        indexes = [
            models.Index(
                fields=['snapshot', 'section_order', 'card_order'],
                name='wow_tiw_card_snap_order_idx',
            ),
        ]


class WowTodayCardSetting(models.Model):
    """Today in WoW 单张卡片跨快照保留的显示配置。"""

    id = models.BigAutoField(primary_key=True)
    section_key = models.CharField(max_length=128)
    card_key = models.CharField(max_length=128)
    source_name = models.CharField(max_length=150, default='', blank=True)
    display_name = models.CharField(max_length=150, default='', blank=True)
    is_visible = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_today_card_setting'
        ordering = ('section_key', 'sort_order', 'id')
        constraints = [
            models.UniqueConstraint(
                fields=('section_key', 'card_key'),
                name='uniq_wow_today_card_setting',
            ),
        ]
        indexes = [
            models.Index(
                fields=['section_key', 'is_visible', 'sort_order'],
                name='wow_tiw_card_set_order_idx',
            ),
        ]


class WowWagoMonitorState(models.Model):
    id = models.BigAutoField(primary_key=True)
    branch = models.CharField(max_length=32, default="wow")
    locale = models.CharField(max_length=8, default="enUS")
    is_active = models.BooleanField(default=True)
    build = models.CharField(max_length=64, default="", blank=True)
    last_run_at = models.DateTimeField(null=True, blank=True)
    last_run_status = models.CharField(max_length=32, default="", blank=True)
    last_event_at = models.DateTimeField(null=True, blank=True)
    last_event_status = models.CharField(max_length=64, default="", blank=True)
    report_url = models.CharField(max_length=500, default="", blank=True)
    wago_diff_url = models.CharField(max_length=500, default="", blank=True)
    ext = models.TextField(default="", blank=True)
    hotfix_push_id = models.BigIntegerField(default=0)
    hotfix_last_run_at = models.DateTimeField(null=True, blank=True)
    hotfix_last_run_status = models.CharField(max_length=32, default="", blank=True)
    hotfix_last_event_at = models.DateTimeField(null=True, blank=True)
    hotfix_last_event_status = models.CharField(max_length=64, default="", blank=True)
    hotfix_report_url = models.CharField(max_length=500, default="", blank=True)
    hotfix_wago_url = models.CharField(max_length=500, default="", blank=True)
    hotfix_spell_count = models.IntegerField(default=0)
    hotfix_class_count = models.IntegerField(default=0)
    hotfix_summary_title = models.CharField(max_length=255, default="", blank=True)
    hotfix_region_id = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_wago_monitor_state'
        unique_together = (('branch', 'locale'),)
        indexes = [
            models.Index(fields=['is_active']),
            models.Index(fields=['branch', 'locale']),
            models.Index(fields=['build']),
            models.Index(fields=['last_run_at']),
            models.Index(fields=['last_event_at']),
            models.Index(fields=['hotfix_push_id']),
            models.Index(fields=['hotfix_last_run_at']),
            models.Index(fields=['hotfix_last_event_at']),
            models.Index(fields=['hotfix_region_id']),
        ]


class WowWagoBuildEvent(models.Model):
    """Wago build diff interval event for traceable processing."""
    id = models.BigAutoField(primary_key=True)
    branch = models.CharField(max_length=32, default="wow")
    locale = models.CharField(max_length=8, default="enUS")
    from_build = models.CharField(max_length=64)
    to_build = models.CharField(max_length=64)
    status = models.CharField(max_length=64, default="detected")
    wago_diff_url = models.CharField(max_length=500, default="", blank=True)
    report = models.ForeignKey(WowSkillDiffReport, null=True, blank=True, on_delete=models.SET_NULL)
    spell_count = models.IntegerField(default=0)
    class_count = models.IntegerField(default=0)
    changed_tables_json = models.TextField(default="", blank=True)
    summary_title = models.CharField(max_length=255, default="", blank=True)
    error_message = models.TextField(default="", blank=True)
    ext = models.TextField(default="", blank=True)
    detected_at = models.DateTimeField(default=timezone.now)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_wago_build_event'
        unique_together = (('branch', 'locale', 'from_build', 'to_build'),)
        indexes = [
            models.Index(fields=['branch', 'locale']),
            models.Index(fields=['to_build']),
            models.Index(fields=['status']),
            models.Index(fields=['detected_at']),
            models.Index(fields=['updated_at']),
        ]


class WowWagoHotfixEvent(models.Model):
    """Wago hotfix push event for traceable processing."""
    id = models.BigAutoField(primary_key=True)
    branch = models.CharField(max_length=32, default="wow")
    locale = models.CharField(max_length=8, default="enUS")
    region_id = models.IntegerField(default=0)
    from_push = models.BigIntegerField(default=0)
    to_push = models.BigIntegerField(default=0)
    push_id = models.BigIntegerField(default=0)
    build_num = models.CharField(max_length=32, default="", blank=True)
    build_str = models.CharField(max_length=64, default="", blank=True)
    status = models.CharField(max_length=64, default="detected")
    wago_url = models.CharField(max_length=500, default="", blank=True)
    report = models.ForeignKey(WowHotfixReport, null=True, blank=True, on_delete=models.SET_NULL)
    table_count = models.IntegerField(default=0)
    entry_count = models.IntegerField(default=0)
    changed_tables_json = models.TextField(default="", blank=True)
    summary_title = models.CharField(max_length=255, default="", blank=True)
    error_message = models.TextField(default="", blank=True)
    ext = models.TextField(default="", blank=True)
    detected_at = models.DateTimeField(default=timezone.now)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_wago_hotfix_event'
        unique_together = (('branch', 'locale', 'region_id', 'to_push'),)
        indexes = [
            models.Index(fields=['branch', 'locale']),
            models.Index(fields=['to_push']),
            models.Index(fields=['push_id']),
            models.Index(fields=['status']),
            models.Index(fields=['detected_at']),
            models.Index(fields=['updated_at']),
        ]


class WowSpellSnapshotState(models.Model):
    branch = models.CharField(max_length=32, default="wow")
    locale = models.CharField(max_length=8, default="enUS")
    snapshot_build = models.CharField(max_length=64, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_spell_snapshot_state'
        unique_together = (('branch', 'locale'),)
        indexes = [
            models.Index(fields=['branch', 'locale']),
            models.Index(fields=['snapshot_build']),
            models.Index(fields=['updated_at']),
        ]


class WowSpellSnapshot(models.Model):
    display_data = models.JSONField(default=dict, blank=True, help_text='后台合成的最终展示资料及专精差异；页面只读')
    branch = models.CharField(max_length=32, default="wow")
    locale = models.CharField(max_length=8, default="enUS")
    spell_id = models.BigIntegerField()
    name = models.CharField(max_length=255, default="", blank=True)
    name_zh = models.CharField(max_length=255, default="", blank=True)
    description = models.TextField(default="", blank=True)
    aura_description = models.TextField(default="", blank=True)
    icon = models.CharField(max_length=255, default="", blank=True)
    snapshot_build = models.CharField(max_length=64, default="", blank=True)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'wow_spell_snapshot'
        unique_together = (('branch', 'locale', 'spell_id'),)
        indexes = [
            models.Index(fields=['branch', 'locale']),
            models.Index(fields=['spell_id']),
            models.Index(fields=['updated_at']),
        ]


class WowSpellEffectSnapshot(models.Model):
    branch = models.CharField(max_length=32, default="wow")
    locale = models.CharField(max_length=8, default="enUS")
    spell_id = models.BigIntegerField()
    effect_index = models.IntegerField(default=0)
    effect = models.IntegerField(null=True, blank=True)
    effect_aura = models.IntegerField(null=True, blank=True)
    misc_value = models.IntegerField(null=True, blank=True, db_index=True, help_text="SpellEffect.EffectMiscValue_0；附魔效果关联 Enchantment ID")
    base_points = models.CharField(max_length=64, default="", blank=True)
    coefficient = models.CharField(max_length=64, default="", blank=True)
    pvp_multiplier = models.CharField(max_length=64, default="", blank=True)
    snapshot_build = models.CharField(max_length=64, default="", blank=True)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'wow_spell_effect_snapshot'
        unique_together = (('branch', 'locale', 'spell_id', 'effect_index'),)
        indexes = [
            models.Index(fields=['branch', 'locale']),
            models.Index(fields=['spell_id']),
            models.Index(fields=['spell_id', 'effect_index']),
            models.Index(fields=['updated_at']),
        ]


class WowSpecSpellMapSnapshot(models.Model):
    branch = models.CharField(max_length=32, default="wow")
    locale = models.CharField(max_length=8, default="enUS")
    spec_id = models.IntegerField()
    spell_id = models.BigIntegerField()
    snapshot_build = models.CharField(max_length=64, default="", blank=True)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'wow_spec_spell_map_snapshot'
        unique_together = (('branch', 'locale', 'spec_id', 'spell_id'),)
        indexes = [
            models.Index(fields=['branch', 'locale']),
            models.Index(fields=['spec_id']),
            models.Index(fields=['spell_id']),
            models.Index(fields=['updated_at']),
        ]


class PortalToolLink(models.Model):
    BADGE_TONE_CHOICES = (
        ('default', '常规'),
        ('new', '新内容（红色）'),
    )

    name = models.CharField(max_length=200)
    url = models.CharField(max_length=2000)
    url_hash = models.CharField(max_length=64, unique=True)
    desc = models.CharField(max_length=500, null=True, blank=True)
    source = models.CharField(max_length=32, default="manual")
    category = models.CharField(max_length=32, default="tools")
    icon_key = models.CharField(max_length=48, default="", blank=True)
    badge = models.CharField(max_length=32, default="", blank=True)
    badge_tone = models.CharField(max_length=16, choices=BADGE_TONE_CHOICES, default='default')
    sort_order = models.IntegerField(default=0)
    is_topbar = models.BooleanField(default=False)
    topbar_order = models.IntegerField(default=0)
    show_in_guide = models.BooleanField(default=False)
    show_in_tools = models.BooleanField(default=True)
    open_in_new_tab = models.BooleanField(default=True)
    icon_path = models.CharField(max_length=500, null=True, blank=True, default="")
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = 'wow_portal_tool_link'
        indexes = [
            models.Index(fields=['url_hash']),
            models.Index(fields=['is_active']),
            models.Index(fields=['is_topbar']),
            models.Index(fields=['category', 'is_active']),
            models.Index(fields=['sort_order']),
        ]

    def save(self, *args, **kwargs):
        if not self.url_hash and self.url:
            self.url_hash = hashlib.sha256(str(self.url).encode('utf-8')).hexdigest()
        super().save(*args, **kwargs)


class PortalNavigationGroup(models.Model):
    """Portal 站内导航分组；与外部快捷链接完全分离。"""

    key = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=300, default='', blank=True)
    icon_key = models.CharField(max_length=48, default='globe', blank=True)
    sort_order = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_portal_navigation_group'
        ordering = ('sort_order', 'id')


class PortalNavigationItem(models.Model):
    """Portal 站内页面或当前页面板块入口。"""

    BADGE_TONE_CHOICES = PortalToolLink.BADGE_TONE_CHOICES

    group = models.ForeignKey(PortalNavigationGroup, related_name='items', on_delete=models.CASCADE)
    name = models.CharField(max_length=200)
    subheading = models.CharField(max_length=64, default='', blank=True)
    url = models.CharField(max_length=1000)
    desc = models.CharField(max_length=500, default='', blank=True)
    icon_key = models.CharField(max_length=48, default='', blank=True)
    badge = models.CharField(max_length=32, default='', blank=True)
    badge_tone = models.CharField(max_length=16, choices=BADGE_TONE_CHOICES, default='default')
    sort_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_portal_navigation_item'
        ordering = ('sort_order', 'id')
        indexes = [
            models.Index(fields=['group', 'is_active', 'sort_order']),
        ]


class PortalMplusRun(models.Model):
    rank = models.IntegerField(default=0)
    dungeon = models.CharField(max_length=128, default="")
    dungeon_slug = models.CharField(max_length=128, null=True, blank=True)
    level = models.IntegerField(default=0)
    time_seconds = models.IntegerField(default=0)
    score = models.FloatField(null=True, blank=True)
    run_url = models.CharField(max_length=2000, null=True, blank=True)
    party_json = models.TextField(null=True, blank=True)
    tank = models.CharField(max_length=128, null=True, blank=True)
    healer = models.CharField(max_length=128, null=True, blank=True)
    dps_json = models.TextField(null=True, blank=True)
    source = models.CharField(max_length=32, default="unknown")
    region = models.CharField(max_length=32, null=True, blank=True)
    season = models.CharField(max_length=64, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = 'wow_portal_mplus_run'
        indexes = [
            models.Index(fields=['season', 'region']),
            models.Index(fields=['dungeon']),
            models.Index(fields=['dungeon_slug']),
        ]


class PortalMplusSeasonCutoff(models.Model):
    season = models.CharField(max_length=64, default="unknown")
    region = models.CharField(max_length=16, default="world")
    cutoff_0_1 = models.FloatField(null=True, blank=True)
    cutoff_1 = models.FloatField(null=True, blank=True)
    cutoff_0_1_prev = models.FloatField(null=True, blank=True)
    cutoff_1_prev = models.FloatField(null=True, blank=True)
    prev_updated_at = models.DateField(null=True, blank=True)
    source = models.CharField(max_length=32, default="raiderio")
    source_updated_at = models.CharField(max_length=128, default="", blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_portal_mplus_season_cutoff'
        unique_together = (('season', 'region'),)
        indexes = [
            models.Index(fields=['season', 'region']),
            models.Index(fields=['updated_at']),
        ]


class PortalPeakSpecRankRow(models.Model):
    season = models.CharField(max_length=64, default="unknown")
    region = models.CharField(max_length=32, default="world")

    class_slug = models.CharField(max_length=64, default="")
    class_name = models.CharField(max_length=128, default="")
    spec_slug = models.CharField(max_length=64, default="")
    spec_name = models.CharField(max_length=128, default="")
    spec_role = models.CharField(max_length=16, default="")

    rank = models.IntegerField(default=0)
    character_name = models.CharField(max_length=128, default="")
    character_path = models.CharField(max_length=500, default="", blank=True)
    score = models.FloatField(null=True, blank=True)
    score_color = models.CharField(max_length=16, default="", blank=True)

    rio_region_slug = models.CharField(max_length=16, default="", blank=True)
    realm_slug = models.CharField(max_length=64, default="", blank=True)
    realm_name = models.CharField(max_length=128, default="", blank=True)

    updated_at = models.DateTimeField(auto_now=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = 'wow_portal_peak_spec_rank_row'
        unique_together = (('season', 'region', 'class_slug', 'spec_slug', 'rank'),)
        indexes = [
            models.Index(fields=['season', 'region']),
            models.Index(fields=['spec_role']),
            models.Index(fields=['class_slug', 'spec_slug']),
            models.Index(fields=['updated_at']),
        ]


class PortalMythicstatsDpsRow(models.Model):
    season = models.CharField(max_length=64, default="unknown")
    period_id = models.IntegerField()
    period_label = models.CharField(max_length=64, default="")
    week = models.IntegerField(null=True, blank=True)
    dungeon_id = models.IntegerField(default=0)
    dungeon_name = models.CharField(max_length=128, default="")
    role = models.CharField(max_length=16, default="damage")
    rank = models.IntegerField(default=0)
    diff_raw = models.CharField(max_length=16, default="", blank=True)
    diff_value = models.IntegerField(null=True, blank=True)
    tier = models.CharField(max_length=4, default="", blank=True)
    avg_text = models.CharField(max_length=32, default="", blank=True)
    avg_value = models.FloatField(null=True, blank=True)
    top_text = models.CharField(max_length=32, default="", blank=True)
    top_value = models.FloatField(null=True, blank=True)
    runs_text = models.CharField(max_length=32, default="", blank=True)
    runs_value = models.IntegerField(null=True, blank=True)
    spec_name = models.CharField(max_length=128, default="")
    spec_slug = models.CharField(max_length=128, default="")
    spec_url = models.CharField(max_length=2000, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_portal_mythicstats_dps_row'
        unique_together = (('season', 'period_id', 'dungeon_id', 'role', 'spec_slug'),)
        indexes = [
            models.Index(fields=['season', 'period_id']),
            models.Index(fields=['season', 'period_id', 'dungeon_id', 'role']),
            models.Index(fields=['spec_slug']),
            models.Index(fields=['updated_at']),
        ]

class VideoMonitorTarget(models.Model):
    name = models.CharField(max_length=200)
    tag = models.CharField(max_length=64)
    platform = models.CharField(max_length=32, default="bilibili")
    target_url = models.CharField(max_length=2000)
    target_url_hash = models.CharField(max_length=64)
    last_seen_bvid = models.CharField(max_length=32, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    ext_json = models.TextField(null=True, blank=True)

    class Meta:
        db_table = 'wow_video_monitor_target'
        unique_together = (('platform', 'target_url_hash'),)
        indexes = [
            models.Index(fields=['tag']),
            models.Index(fields=['target_url_hash']),
        ]

    def save(self, *args, **kwargs):
        if not self.target_url_hash and self.target_url:
            self.target_url_hash = hashlib.sha256(str(self.target_url).encode('utf-8')).hexdigest()
        super().save(*args, **kwargs)

class PortalVideo(models.Model):
    title = models.CharField(max_length=500)
    url = models.CharField(max_length=2000)
    url_hash = models.CharField(max_length=64, unique=True)
    bvid = models.CharField(max_length=32, null=True, blank=True)
    cover_url = models.CharField(max_length=2000, null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    author_name = models.CharField(max_length=255, default="")
    author_url = models.CharField(max_length=2000, default="")
    tag = models.CharField(max_length=64, default="")
    target = models.ForeignKey(VideoMonitorTarget, on_delete=models.SET_NULL, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    extra_json = models.TextField(null=True, blank=True)

    class Meta:
        db_table = 'wow_portal_video'
        indexes = [
            models.Index(fields=['url_hash']),
            models.Index(fields=['tag']),
            models.Index(fields=['published_at']),
        ]

    def save(self, *args, **kwargs):
        if not self.url_hash and self.url:
            self.url_hash = hashlib.sha256(str(self.url).encode('utf-8')).hexdigest()
        super().save(*args, **kwargs)

class GeWechatAuth(models.Model):
    appId = models.CharField(max_length=100)
    qrImgBase64 = models.TextField(null=True)
    uuid = models.CharField(max_length=100, null=True)
    create_time = models.DateTimeField(auto_now_add=True)
    login_status = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

class GeWechatRoomList(models.Model):
    room_id = models.CharField(max_length=100)
    room_name = models.CharField(max_length=100, null=True)
    room_member_count = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

class GeWechatTask(models.Model):
    msg_type = models.IntegerField(default=1)
    content_regex = models.CharField(max_length=100, null=True)
    response = models.TextField(null=True)
    # 0: admin 1: all 2：self 3：room
    active_type = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)


class SimcResourceVersion(models.Model):
    """
    SimC 资源不可变版本快照 - 冻结 Profile/Template/APL 内容用于任务执行。

    每次创建任务时，根据 resource_type + resource_id + content_hash 生成或复用版本记录。
    版本行创建后禁止修改，确保历史任务可重现。
    """
    id = models.BigAutoField(primary_key=True)
    resource_type = models.CharField(max_length=20, help_text="资源类型: profile/template/apl/talent")
    resource_id = models.BigIntegerField(help_text="资源ID（对应 SimcProfile.id/SimcContentTemplate.id/SimcApl.id）")
    content_hash = models.CharField(max_length=64, help_text="内容SHA256，用于版本去重")
    payload = models.JSONField(help_text="冻结的资源内容和元数据")
    created_at = models.DateTimeField(auto_now_add=True, help_text="创建时间")

    class Meta:
        db_table = 'simc_resource_version'
        verbose_name = 'SimC资源版本'
        verbose_name_plural = 'SimC资源版本'
        unique_together = (('resource_type', 'resource_id', 'content_hash'),)
        indexes = [
            models.Index(fields=['resource_type', 'resource_id', '-created_at']),
            models.Index(fields=['content_hash']),
        ]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            try:
                existing = SimcResourceVersion.objects.get(pk=self.pk)
            except SimcResourceVersion.DoesNotExist:
                pass
            else:
                if (existing.resource_type != self.resource_type or
                    existing.resource_id != self.resource_id or
                    existing.content_hash != self.content_hash or
                    existing.payload != self.payload):
                    raise ValueError(
                        f"SimcResourceVersion {self.pk} is immutable and cannot be modified"
                    )
        super().save(*args, **kwargs)


class SimcAplSymbol(models.Model):
    """仅由 token 和类型唯一标识的无版本 SimC APL 字段。"""

    KIND_ACTION = 'action'
    KIND_PSEUDO_ACTION = 'pseudo_action'
    KIND_ACTION_OPTION = 'action_option'
    KIND_EXPRESSION = 'expression'
    KIND_OPTION = 'option'
    KIND_NAMESPACE = 'namespace'
    KIND_RESOURCE = 'resource'
    KIND_BUFF = 'buff'
    KIND_DEBUFF = 'debuff'
    KIND_DOT = 'dot'
    KIND_COOLDOWN = 'cooldown'
    KIND_TALENT = 'talent'
    KIND_HERO_TREE = 'hero_tree'
    SYMBOL_KIND_CHOICES = (
        (KIND_ACTION, 'Action'),
        (KIND_PSEUDO_ACTION, 'Pseudo action'),
        (KIND_ACTION_OPTION, 'Action option'),
        (KIND_EXPRESSION, 'Expression'),
        (KIND_OPTION, 'Option'),
        (KIND_NAMESPACE, 'Namespace'),
        (KIND_RESOURCE, 'Resource'),
        (KIND_BUFF, 'Buff'),
        (KIND_DEBUFF, 'Debuff'),
        (KIND_DOT, 'Damage over time'),
        (KIND_COOLDOWN, 'Cooldown'),
        (KIND_TALENT, 'Talent'),
        (KIND_HERO_TREE, 'Hero tree'),
    )

    SOURCE_SIMC_MANIFEST = 'simc_manifest'
    SOURCE_MANIFEST = SOURCE_SIMC_MANIFEST
    SOURCE_SYSTEM_APL = 'system_apl'
    SOURCE_WAGO = 'wago'
    SOURCE_MANUAL = 'manual'
    SOURCE_CHOICES = (
        (SOURCE_SIMC_MANIFEST, 'SimC manifest'),
        (SOURCE_SYSTEM_APL, 'System APL'),
        (SOURCE_WAGO, 'Wago'),
        (SOURCE_MANUAL, 'Verified manual fact'),
    )

    id = models.BigAutoField(primary_key=True)
    token = models.CharField(max_length=200)
    symbol_kind = models.CharField(
        max_length=32, choices=SYMBOL_KIND_CHOICES, default=KIND_ACTION,
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'simc_apl_symbol'
        verbose_name = 'SimC APL field'
        verbose_name_plural = 'SimC APL fields'
        ordering = ['symbol_kind', 'token', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['token', 'symbol_kind'], name='simc_symbol_token_kind_uniq',
            ),
        ]
        indexes = [
            models.Index(fields=['symbol_kind', 'token'], name='simc_sym_kind_token_idx'),
        ]

    def __str__(self):
        return f'{self.symbol_kind}:{self.token}'

    @classmethod
    def prepare(cls, instance):
        """统一普通写入与批量写入时的机器标识。"""
        instance.token = (instance.token or '').strip().lower()
        return instance

    def clean(self):
        super().clean()
        self.prepare(self)

    def save(self, *args, **kwargs):
        before_token = self.token
        self.prepare(self)
        if kwargs.get('update_fields') is not None and self.token != before_token:
            update_fields = set(kwargs['update_fields'])
            update_fields.add('token')
            kwargs['update_fields'] = update_fields
        return super().save(*args, **kwargs)

    @classmethod
    def sync_revision_catalog(cls, simc_revision, wow_build, facts):
        """同步当前目录，但不把版本作为字段或归属的数据库身份。

        ``simc_revision`` 和 ``wow_build`` 仅用于校验导出输入及追溯数据包，
        不持久化到字段主体或归属记录。
        """
        if not str(simc_revision or '').strip() or not str(wow_build or '').strip():
            raise ValueError('simc_revision and wow_build are required')
        fact_fields = (
            'class_name', 'spec', 'hero_tree', 'spell_id', 'trait_id', 'source',
            'identity_source', 'identity_reason', 'identity_candidates',
            'aliases', 'options',
        )
        prepared = {}
        for fact in facts:
            values = dict(fact)
            values.pop('is_active', None)
            symbol = cls.prepare(cls(
                token=values.pop('token', ''),
                symbol_kind=values.pop('symbol_kind', cls.KIND_ACTION),
            ))
            scope = SimcAplSymbolScope.prepare(SimcAplSymbolScope(**values))
            identity_key = (
                symbol.token, symbol.symbol_kind, scope.class_key,
                scope.spec_key, scope.hero_tree_key,
            )
            payload = {field: getattr(scope, field) for field in fact_fields}
            previous = prepared.get(identity_key)
            if previous is not None and previous != payload:
                raise ValueError(f'conflicting duplicate identity: {identity_key!r}')
            prepared[identity_key] = payload

        with transaction.atomic():
            symbol_keys = {(key[0], key[1]) for key in prepared}
            existing_symbols = {
                (row.token, row.symbol_kind): row
                for row in cls.objects.filter(
                    token__in={token for token, _kind in symbol_keys},
                    symbol_kind__in={kind for _token, kind in symbol_keys},
                )
                if (row.token, row.symbol_kind) in symbol_keys
            }
            missing_symbols = [
                cls(token=token, symbol_kind=kind, is_active=True)
                for token, kind in symbol_keys if (token, kind) not in existing_symbols
            ]
            if missing_symbols:
                cls.objects.bulk_create(missing_symbols, ignore_conflicts=True)
            symbols = {
                (row.token, row.symbol_kind): row
                for row in cls.objects.filter(
                    token__in={token for token, _kind in symbol_keys},
                    symbol_kind__in={kind for _token, kind in symbol_keys},
                )
                if (row.token, row.symbol_kind) in symbol_keys
            }
            rows = []
            for identity_key, payload in prepared.items():
                token, kind, class_key, spec_key, hero_tree_key = identity_key
                values = dict(payload)
                values.update(
                    symbol=symbols[(token, kind)], class_key=class_key,
                    spec_key=spec_key, hero_tree_key=hero_tree_key, is_active=True,
                )
                rows.append(SimcAplSymbolScope(**values))

            SimcAplSymbolScope.objects.filter(is_active=True).exclude(
                source=cls.SOURCE_MANUAL,
            ).update(is_active=False)
            if rows:
                bulk_kwargs = {
                    'update_conflicts': True,
                    'update_fields': (*fact_fields, 'is_active', 'updated_at'),
                    'batch_size': 1000,
                }
                if connection.features.supports_update_conflicts_with_target:
                    bulk_kwargs['unique_fields'] = (
                        'symbol', 'class_key', 'spec_key', 'hero_tree_key',
                    )
                SimcAplSymbolScope.objects.bulk_create(rows, **bulk_kwargs)
            active_ids = SimcAplSymbolScope.objects.filter(
                is_active=True,
            ).values_list('symbol_id', flat=True).distinct()
            cls.objects.update(is_active=False)
            cls.objects.filter(pk__in=active_ids).update(is_active=True)


class SimcAplSymbolScope(models.Model):
    """一个无版本字段的职业/专精归属及本地化元数据。"""

    id = models.BigAutoField(primary_key=True)
    symbol = models.ForeignKey(
        SimcAplSymbol, on_delete=models.CASCADE, related_name='scopes',
    )
    class_name = models.CharField(max_length=50, null=True, blank=True)
    spec = models.CharField(max_length=100, null=True, blank=True)
    hero_tree = models.CharField(max_length=100, null=True, blank=True)
    class_key = models.CharField(max_length=50, default='', editable=False)
    spec_key = models.CharField(max_length=100, default='', editable=False)
    hero_tree_key = models.CharField(max_length=100, default='', editable=False)
    spell_id = models.BigIntegerField(null=True, blank=True)
    trait_id = models.BigIntegerField(null=True, blank=True)
    source = models.CharField(
        max_length=32, choices=SimcAplSymbol.SOURCE_CHOICES,
        default=SimcAplSymbol.SOURCE_MANIFEST,
    )
    identity_source = models.CharField(max_length=64, default='', blank=True)
    identity_reason = models.CharField(max_length=128, default='', blank=True)
    identity_candidates = models.JSONField(default=list, blank=True)
    aliases = models.JSONField(default=list, blank=True)
    options = models.JSONField(default=dict, blank=True)
    name_en = models.CharField(
        max_length=255, default='', blank=True,
        help_text='当前归属下的 APL 英文名称；至少保留原始 token',
    )
    name_zh = models.CharField(
        max_length=255, default='', blank=True,
        help_text='当前归属下的 APL 简体中文名称',
    )
    localization_source = models.CharField(max_length=64, default='', blank=True)
    localization_status = models.CharField(max_length=32, default='', blank=True)
    metadata = models.JSONField(
        default=dict, blank=True,
        help_text='当前职业/专精下的表达式模板、Wowhead 与覆盖审计元数据',
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'simc_apl_symbol_scope'
        verbose_name = 'SimC APL field scope'
        verbose_name_plural = 'SimC APL field scopes'
        ordering = ['symbol__symbol_kind', 'symbol__token', 'class_key', 'spec_key', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['symbol', 'class_key', 'spec_key', 'hero_tree_key'],
                name='simc_scope_symbol_scope_uniq',
            ),
            models.CheckConstraint(
                condition=(models.Q(class_name__isnull=True, class_key='') |
                           (models.Q(class_name__isnull=False) &
                            ~models.Q(class_name='') &
                            models.Q(class_name=models.F('class_key')))),
                name='simc_scope_class_key_ck',
            ),
            models.CheckConstraint(
                condition=(models.Q(spec__isnull=True, spec_key='') |
                           (models.Q(spec__isnull=False) &
                            ~models.Q(spec='') &
                            models.Q(spec=models.F('spec_key')))),
                name='simc_scope_spec_key_ck',
            ),
            models.CheckConstraint(
                condition=(models.Q(hero_tree__isnull=True, hero_tree_key='') |
                           (models.Q(hero_tree__isnull=False) &
                            ~models.Q(hero_tree='') &
                            models.Q(hero_tree=models.F('hero_tree_key')))),
                name='simc_scope_hero_key_ck',
            ),
        ]
        indexes = [
            models.Index(
                fields=['class_name', 'spec', 'hero_tree', 'is_active'],
                name='simc_scope_visibility_idx',
            ),
            models.Index(fields=['spell_id'], name='simc_scope_spell_idx'),
            models.Index(fields=['trait_id'], name='simc_scope_trait_idx'),
        ]

    def __str__(self):
        scope = '/'.join(filter(None, (self.class_name, self.spec, self.hero_tree))) or 'global'
        return f'{self.symbol}:{scope}'

    @property
    def token(self):
        return self.symbol.token

    @property
    def symbol_kind(self):
        return self.symbol.symbol_kind

    @staticmethod
    def normalize_scope(value):
        value = value.strip().lower() if isinstance(value, str) else value
        value = value or None
        return value, value or ''

    @classmethod
    def prepare(cls, instance):
        for scope, key in (
            ('class_name', 'class_key'), ('spec', 'spec_key'),
            ('hero_tree', 'hero_tree_key'),
        ):
            value, canonical = cls.normalize_scope(getattr(instance, scope, None))
            setattr(instance, scope, value)
            setattr(instance, key, canonical)
        return instance

    def clean(self):
        super().clean()
        self.prepare(self)

    def save(self, *args, **kwargs):
        prepared_fields = (
            'class_name', 'class_key', 'spec', 'spec_key',
            'hero_tree', 'hero_tree_key',
        )
        before_prepare = {field: getattr(self, field) for field in prepared_fields}
        self.prepare(self)
        if kwargs.get('update_fields') is not None:
            update_fields = set(kwargs['update_fields'])
            update_fields.update(
                field for field in prepared_fields
                if getattr(self, field) != before_prepare[field]
            )
            kwargs['update_fields'] = update_fields
        return super().save(*args, **kwargs)


class SimcApl(models.Model):
    """
    SimC APL 统一存储：默认 APL（系统/个人维护）与个人 APL 共用一张表。
    通过 source/is_system/owner_user_id 区分。
    """
    id = models.BigAutoField(primary_key=True)
    SOURCE_SIMC_UPSTREAM = 'simc_upstream'
    SOURCE_SIMC_UPSTREAM_PTR = 'simc_upstream_ptr'
    SOURCE_PTR_PREPARED = 'ptr_prepared'
    SOURCE_PTR_RESULT = 'ptr_result'
    RESULT_SOURCES = (SOURCE_PTR_RESULT, 'retail_result')
    PTR_SOURCES = (SOURCE_SIMC_UPSTREAM_PTR, SOURCE_PTR_PREPARED, SOURCE_PTR_RESULT)
    PTR_HERO_COVERAGE = 'ptr_hero_coverage'
    SOURCE_SIMC_BUILTIN = 'simc_builtin'
    SOURCE_USER = 'user'
    SOURCE_CHOICES = (
        (SOURCE_SIMC_UPSTREAM, 'SimC源码同步'),
        (SOURCE_SIMC_BUILTIN, 'SimC内置APL'),
        (SOURCE_USER, '用户维护'),
    )
    VALIDATION_DRAFT = 'draft'
    VALIDATION_VALID = 'valid'
    VALIDATION_INVALID = 'invalid'
    VALIDATION_STALE = 'stale'
    VALIDATION_STATUS_CHOICES = (
        (VALIDATION_DRAFT, '草稿'), (VALIDATION_VALID, '有效'),
        (VALIDATION_INVALID, '无效'), (VALIDATION_STALE, '已过期'),
    )

    name = models.CharField(max_length=200, help_text="APL名称")
    snapshot_name = models.CharField(max_length=200, null=True, editable=False, help_text='改名前用于模拟快照的名称')
    spec = models.CharField(max_length=100, help_text="适用专精标识，如 warrior_fury")
    class_name = models.CharField(max_length=50, default='', blank=True, help_text="职业英文名，如 warrior")
    content = models.TextField(help_text="APL代码内容")
    source = models.CharField(max_length=32, choices=SOURCE_CHOICES, default=SOURCE_USER, help_text="内容来源")
    is_system = models.BooleanField(default=False, help_text="是否为系统默认APL（只读）")
    owner_user_id = models.BigIntegerField(null=True, blank=True, help_text="所属用户ID，NULL表示全局默认APL")
    is_active = models.BooleanField(default=True, help_text="是否启用")
    is_selectable = models.BooleanField(default=False, help_text="任务发起时是否可选择")
    sync_version = models.CharField(max_length=128, default='', blank=True, help_text="同步来源版本/提交")
    validation_status = models.CharField(max_length=16, choices=VALIDATION_STATUS_CHOICES, default=VALIDATION_DRAFT)
    validated_content_hash = models.CharField(max_length=64, default='', blank=True)
    validation_revision = models.CharField(max_length=128, default='', blank=True)
    validation_game_build = models.CharField(max_length=64, default='', blank=True)
    validation_stale_reason = models.CharField(max_length=64, default='', blank=True)
    validation_diagnostics = models.JSONField(default=list, blank=True)
    validated_at = models.DateTimeField(null=True, blank=True)
    active_unique_key = models.CharField(
        max_length=191, null=True, blank=True, unique=True,
        help_text="活跃 APL 唯一键；停用时为 NULL",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'simc_apl'
        verbose_name = 'SimC APL'
        verbose_name_plural = 'SimC APL'
        indexes = [
            models.Index(fields=['spec', 'is_active'], name='simc_apl_sp_ac_idx'),
            models.Index(fields=['owner_user_id', '-created_at'], name='simc_apl_ow_cr_idx'),
            models.Index(fields=['source', 'is_system'], name='simc_apl_so_sy_idx'),
        ]

    @classmethod
    def result_key(cls, original):
        return f'system:global:{cls.SOURCE_PTR_RESULT}:report:{int(original)}'

    def _compute_active_unique_key(self):
        if not self.is_active:
            return None
        owner = 'global' if self.owner_user_id is None else str(self.owner_user_id)
        spec = str(self.spec or 'unknown').strip().lower()
        if self.is_system:
            if self.source in self.RESULT_SOURCES and self.owner_user_id is None:
                for item in self.validation_diagnostics or []:
                    if item.get('code') == 'scheme_version':
                        return f"system:global:scheme:{int(item['version'])}"
            if self.source == self.SOURCE_PTR_RESULT and self.owner_user_id is None:
                # 原发布项没有报告标记，继续沿用按专精生成的旧键。
                for item in self.validation_diagnostics or []:
                    if item.get('code') == 'ptr_result_origin':
                        return self.result_key(item['report'])
            return f'system:{owner}:{self.source}:{spec}'
        normalized_name = ' '.join(str(self.name or '').strip().lower().split())
        name_hash = hashlib.sha256(normalized_name.encode('utf-8')).hexdigest()
        return f'user:{owner}:{spec}:{name_hash}'

    def save(self, *args, **kwargs):
        current_hash = hashlib.sha256(str(self.content or '').encode('utf-8')).hexdigest()
        update_fields = kwargs.get('update_fields')
        stale_reason = ''
        if self.validation_status == self.VALIDATION_VALID and self.validated_content_hash != current_hash:
            stale_reason = 'content_changed'
        elif self.pk and self.validation_status == self.VALIDATION_VALID:
            previous_spec = type(self).objects.filter(pk=self.pk).values_list('spec', flat=True).first()
            if previous_spec is not None and previous_spec != self.spec:
                stale_reason = 'spec_changed'
        if stale_reason:
            self.validation_status = self.VALIDATION_STALE
            self.validation_stale_reason = stale_reason
            self.is_selectable = False
            if update_fields is not None:
                kwargs['update_fields'] = list(set(update_fields) | {
                    'validation_status', 'validation_stale_reason', 'is_selectable'})
        self.active_unique_key = self._compute_active_unique_key()
        update_fields = kwargs.get('update_fields')
        if update_fields is not None and 'active_unique_key' not in update_fields:
            kwargs['update_fields'] = list(update_fields) + ['active_unique_key']
        super().save(*args, **kwargs)

    def validation_staleness(self, identity, *, content_hash=None):
        if self.validation_status != self.VALIDATION_VALID:
            return self.validation_stale_reason or 'not_validated'
        if content_hash is None:
            content_hash = hashlib.sha256(str(self.content or '').encode('utf-8')).hexdigest()
        if self.validated_content_hash != content_hash:
            return 'content_changed'
        if not identity:
            return 'revision_unavailable'
        if self.validation_revision != identity[0]:
            return 'revision_changed'
        # 二进制 revision 同时固定两个 DBC；全局 game_build 只记录正式服。
        if (self.source not in self.PTR_SOURCES
                and self.validation_game_build != identity[1]):
            return 'game_build_changed'
        return ''

    def has_current_validation(self, identity):
        return not self.validation_staleness(identity)

    def _ptr_hero_coverage(self):
        return next((row for row in self.validation_diagnostics if row.get('code') == self.PTR_HERO_COVERAGE), {})

    def ptr_prepared_allows_talent(self, code):
        scope = self._ptr_hero_coverage()
        # 双树均通过只证明这两份冻结配点可用，不能授权同树的任意新串。
        return hashlib.sha256(code.strip().encode()).hexdigest() in (scope.get('verified_talent_hashes') or ())

    def content_for_talent(self, code):
        if self.source == self.SOURCE_PTR_PREPARED and code:
            variants = self._ptr_hero_coverage().get('talent_content_variants') or {}
            if variants:
                return variants.get(hashlib.sha256(code.strip().encode()).hexdigest(), self.content)
        return self.content

    def __str__(self):
        return f'{self.name} ({self.spec})'



class SimcTask(models.Model):
    """
    SimC任务模型 - Phase 2重构：引用型任务保存模块引用和参数，不保存最终正文
    """
    user_id = models.IntegerField(help_text="用户ID")
    name = models.CharField(max_length=200, help_text="任务名称")
    simc_profile_id = models.IntegerField(help_text="用户ID")
    result_file = models.TextField(help_text="任务结果，多个文件以逗号分割", null=True)
    task_type = models.IntegerField(default=1, help_text="任务类型：1=常规模拟，2=属性模拟")
    ext = models.TextField(null=True, blank=True, help_text="扩展信息（legacy兼容）")

    candidate_label = models.CharField(max_length=200, default='', blank=True, help_text="对比任务标签，如 crit+1000")
    # Regular simulations deliberately use the fixed highest priority. Benchmark
    # executions only compete below that ceiling, using their frozen panel value.
    QUEUE_PRIORITY_NORMAL = 100
    QUEUE_PRIORITY_BENCHMARK_LOW = 10
    QUEUE_PRIORITY_BENCHMARK_NORMAL = 20
    QUEUE_PRIORITY_BENCHMARK_HIGH = 30
    queue_priority = models.PositiveSmallIntegerField(
        default=QUEUE_PRIORITY_NORMAL,
        help_text="领取队列优先级；普通模拟固定为最高值，Benchmark 创建时冻结",
    )
    is_benchmark_task = models.BooleanField(
        default=False,
        help_text='仅 Benchmark Execution 创建的任务；用于持久化校验队列优先级边界。',
    )

    # Reference-based fields (live resource FKs)
    profile = models.ForeignKey('SimcProfile', null=True, blank=True, on_delete=models.SET_NULL, related_name='tasks', help_text="引用的玩家配置")
    template = models.ForeignKey('SimcContentTemplate', null=True, blank=True, on_delete=models.SET_NULL, related_name='tasks', help_text="引用的基础模板")
    apl = models.ForeignKey('SimcApl', null=True, blank=True, on_delete=models.SET_NULL, related_name='tasks', help_text="引用的APL")

    # NEW: Version FKs (immutable snapshots)
    profile_version = models.ForeignKey('SimcResourceVersion', null=True, blank=True, on_delete=models.PROTECT, related_name='profile_tasks', help_text="Profile版本快照")
    template_version = models.ForeignKey('SimcResourceVersion', null=True, blank=True, on_delete=models.PROTECT, related_name='template_tasks', help_text="Template版本快照")
    apl_version = models.ForeignKey('SimcResourceVersion', null=True, blank=True, on_delete=models.PROTECT, related_name='apl_tasks', help_text="APL版本快照")
    talent_string = models.ForeignKey('SimcTalentString', null=True, blank=True, on_delete=models.SET_NULL, related_name='tasks', help_text="选择的天赋字符串")
    talent_version = models.ForeignKey('SimcResourceVersion', null=True, blank=True, on_delete=models.PROTECT, related_name='talent_tasks', help_text="天赋字符串版本快照")

    mode = models.CharField(max_length=50, default='normal', blank=True, help_text="任务模式：normal/comparison/attribute_sweep")
    simulation_params = models.JSONField(null=True, blank=True, help_text="模拟参数：iterations, fight_style等")
    mode_params = models.JSONField(null=True, blank=True, help_text="模式参数：对比项、寻优范围等")
    source_task = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='reruns', help_text="重跑来源任务")
    backend = models.ForeignKey(
        'SimcBackendBinary', on_delete=models.PROTECT,
        related_name='tasks', help_text="本任务显式指定的 SimC 执行后端",
    )
    EXECUTION_OWNER_UNASSIGNED = ''
    EXECUTION_OWNER_LOCAL = 'local'
    EXECUTION_OWNER_AGENT = 'agent'
    EXECUTION_OWNER_CHOICES = (
        (EXECUTION_OWNER_UNASSIGNED, '未分配'),
        (EXECUTION_OWNER_LOCAL, '本地 Worker'),
        (EXECUTION_OWNER_AGENT, '独立 Agent'),
    )
    execution_owner = models.CharField(
        max_length=8, choices=EXECUTION_OWNER_CHOICES,
        default=EXECUTION_OWNER_UNASSIGNED, blank=True,
        help_text="首次领取时原子确定的执行面；确定后不可跨执行面领取",
    )

    error_detail = models.TextField(null=True, blank=True, help_text="创建或执行错误详情")
    result_summary = models.TextField(null=True, blank=True, help_text="结果摘要JSON：DPS/HPS等关键指标")
    analysis_result = models.JSONField(default=dict, blank=True, help_text="请求级分析结果")

    modified_time = models.DateTimeField(auto_now=True, help_text="修改时间")
    current_status = models.IntegerField(default=0, help_text="当前状态：0=待执行,1=执行中,2=完成,3=失败")
    create_time = models.DateTimeField(auto_now_add=True, help_text="创建时间")
    started_at = models.DateTimeField(null=True, blank=True, help_text="开始执行时间")
    completed_at = models.DateTimeField(null=True, blank=True, help_text="完成时间")
    is_active = models.BooleanField(default=True, help_text="是否启用")

    class Meta:
        db_table = 'simc_task'
        verbose_name = 'SimC任务'
        verbose_name_plural = 'SimC任务'
        ordering = ['-modified_time']
        indexes = [
            models.Index(fields=['user_id', '-create_time']),
            models.Index(
                fields=['is_active', 'current_status', 'create_time', 'id'],
                name='simctask_pending_q_idx',
            ),
            models.Index(
                fields=['is_active', 'current_status', 'modified_time'],
                name='simctask_stale_q_idx',
            ),
            models.Index(
                fields=['execution_owner', 'is_active', 'current_status', '-queue_priority', 'create_time'],
                name='simctask_owner_queue_idx',
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(is_benchmark_task=False, queue_priority=100)
                    | models.Q(
                        is_benchmark_task=True,
                        queue_priority__in=(10, 20, 30),
                    )
                ),
                name='simctask_queue_priority_ck',
            ),
            models.CheckConstraint(
                condition=models.Q(execution_owner__in=('', 'local', 'agent')),
                name='simctask_execution_owner_ck',
            ),
        ]


class SimcTaskFavorite(models.Model):
    """账号级 SimC 任务收藏关系；不改变任务本身及其归属。"""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='simc_task_favorites',
    )
    task = models.ForeignKey(
        SimcTask,
        on_delete=models.CASCADE,
        related_name='favorite_relations',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'simc_task_favorite'
        ordering = ('-created_at', '-id')
        constraints = [
            models.UniqueConstraint(
                fields=('user', 'task'),
                name='unique_simc_task_favorite',
            ),
        ]
        indexes = [
            models.Index(
                fields=('user', '-created_at'),
                name='simctaskfav_user_created_idx',
            ),
        ]


class SimcTaskArtifact(models.Model):
    """SimC任务产物 - 分离存储HTML报告、JSON统计等文件路径"""
    task = models.ForeignKey(SimcTask, on_delete=models.CASCADE, related_name='artifacts')
    run = models.ForeignKey('SimulationRun', null=True, blank=True, on_delete=models.PROTECT,
                            related_name='artifacts', help_text="生成该产物的具体执行轮次")
    artifact_type = models.CharField(max_length=50, help_text="产物类型：html_report/json_stats/log")
    file_path = models.CharField(max_length=500, help_text="相对static/的文件路径")
    file_size = models.BigIntegerField(default=0, help_text="文件大小（字节）")
    content_hash = models.CharField(max_length=64, default='', blank=True,
                                    help_text="完成时验证的产物SHA-256")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'simc_task_artifact'
        verbose_name = 'SimC任务产物'
        verbose_name_plural = 'SimC任务产物'
        indexes = [
            models.Index(fields=['task', 'artifact_type']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['task', 'run', 'artifact_type'],
                name='simc_artifact_task_run_type_uniq',
            ),
        ]


class SimulationRun(models.Model):
    """
    SimulationRun - 单次 SimC 进程执行记录
    每个 Task 可能有多个 Run（多候选/多轮），每个 Run 是一次真实执行
    """
    task = models.ForeignKey(SimcTask, on_delete=models.CASCADE, related_name='simulation_runs', help_text="所属任务")
    sequence = models.IntegerField(default=1, help_text="执行序号（轮次/候选编号）")
    candidate_key = models.CharField(max_length=200, default='', blank=True, help_text="候选稳定标识")
    candidate_label = models.CharField(max_length=200, default='', blank=True, help_text="候选标签，如 baseline/crit+1000/apl_variant_2")
    round_number = models.PositiveIntegerField(default=1, help_text="候选轮次")
    candidate_params = models.JSONField(default=dict, blank=True, help_text="候选参数快照")
    display_metadata = models.JSONField(default=dict, blank=True, help_text="冻结的候选展示元数据")

    status = models.CharField(max_length=20, default='pending', help_text="状态：pending/running/completed/failed")
    input_hash = models.CharField(max_length=64, default='', blank=True, help_text="本次输入的SHA256")
    resource_manifest = models.JSONField(null=True, blank=True, help_text="本次执行时解析的资源版本元数据")
    lease_token_hash = models.CharField(max_length=80, default='', blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    lease_heartbeat_at = models.DateTimeField(null=True, blank=True)
    lease_instance_id = models.CharField(max_length=128, default='', blank=True)
    lease_agent = models.ForeignKey(
        'SimcAgent', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='leased_runs',
    )
    completion_id = models.CharField(max_length=64, default='', blank=True)

    result_summary = models.JSONField(null=True, blank=True, help_text="结果摘要：DPS/HPS等关键指标")
    error_detail = models.TextField(null=True, blank=True, help_text="执行错误详情")

    started_at = models.DateTimeField(null=True, blank=True, help_text="开始时间")
    completed_at = models.DateTimeField(null=True, blank=True, help_text="完成时间")
    created_at = models.DateTimeField(auto_now_add=True, help_text="创建时间")

    class Meta:
        db_table = 'simc_simulation_run'
        verbose_name = 'SimC执行记录'
        verbose_name_plural = 'SimC执行记录'
        ordering = ['task', 'sequence']
        indexes = [
            models.Index(fields=['task', 'sequence']),
            models.Index(fields=['status']),
            models.Index(fields=['input_hash']),
            models.Index(fields=['status', 'lease_expires_at'], name='simc_run_lease_q_idx'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['task', 'sequence'],
                name='simc_run_task_sequence_uniq',
            ),
        ]


class SimcProfile(models.Model):
    """
    SimC配置模型 - 玩家配置预设，绑定专精并保存 Battle.net 或手动装备块导入信息。
    """
    SOURCE_USER = 'user'
    SOURCE_SIMC_UPSTREAM = 'simc_upstream'
    SOURCE_WCL = 'wcl'
    SOURCE_PTR_PREPARED = 'ptr_prepared'
    PTR_REFERENCE_PREFIX = 'ptr_prepared:reference:'
    SYSTEM_PRESET_SOURCES = (SOURCE_SIMC_UPSTREAM, SOURCE_WCL)
    VISIBLE_SYSTEM_PRESET_SOURCES = (*SYSTEM_PRESET_SOURCES, SOURCE_PTR_PREPARED)
    SOURCE_CHOICES = (
        (SOURCE_USER, '用户维护'),
        (SOURCE_SIMC_UPSTREAM, 'SimC源码同步'),
    )

    user_id = models.IntegerField(null=True, blank=True, help_text="用户ID，NULL表示系统玩家配置")
    name = models.CharField(max_length=200, help_text="配置名称")
    snapshot_name = models.CharField(max_length=200, null=True, editable=False, help_text='改名前用于模拟快照的名称')
    source = models.CharField(max_length=32, choices=SOURCE_CHOICES, default=SOURCE_USER, help_text="配置来源")
    system_key = models.CharField(max_length=200, null=True, blank=True, unique=True, help_text="系统配置稳定标识")
    class_name = models.CharField(max_length=50, default='', blank=True, help_text="职业英文名，如 warrior")
    version = models.CharField(max_length=16, default='12.0', help_text="Profile 游戏版本，如 12.0")
    profile_set = models.CharField(max_length=16, default='MID1', help_text="SimC 上游 Profile 集合，如 MID1/MID2")
    use_ptr = models.BooleanField(default=False, help_text="模拟时使用 PTR 数据库")
    sync_version = models.CharField(max_length=128, default='', blank=True, help_text="同步来源版本/提交")
    spec = models.CharField(max_length=100, default="fury", help_text="专精标识，如 fury/arms/fire")
    player_config_mode = models.CharField(max_length=50, default="battlenet", help_text="玩家配置来源：battlenet/manual_equipment")
    battlenet_region = models.CharField(max_length=20, default="", blank=True)
    battlenet_realm = models.CharField(max_length=100, default="", blank=True)
    battlenet_character = models.CharField(max_length=100, default="", blank=True)
    player_equipment = models.TextField(default="", blank=True, help_text="手动装备/天赋玩家块")
    talent = models.CharField(max_length=2000, default="")
    # 仅在用户明确填写时保存属性覆盖；NULL 表示继承玩家装备/基线，不伪造默认值。
    gear_strength = models.IntegerField(null=True, blank=True)
    gear_crit = models.IntegerField(null=True, blank=True)
    gear_haste = models.IntegerField(null=True, blank=True)
    gear_mastery = models.IntegerField(null=True, blank=True)
    gear_versatility = models.IntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True, help_text="是否启用")
    
    class Meta:
        db_table = 'simc_profile'
        verbose_name = 'SimC配置'
        verbose_name_plural = 'SimC配置'

    @property
    def is_system_preset(self):
        return self.user_id is None and self.source in self.VISIBLE_SYSTEM_PRESET_SOURCES

    @property
    def is_ptr_reference(self):
        return (self.user_id is None and self.source == self.SOURCE_PTR_PREPARED
                and (self.system_key or '').startswith(self.PTR_REFERENCE_PREFIX))

    def save(self, *args, **kwargs):
        # The canonical key is derived rather than caller-controlled, so SQLite
        # and MySQL both enforce one active upstream baseline per spec and branch.
        if self.user_id is None and self.source == self.SOURCE_SIMC_UPSTREAM and self.is_active:
            prefix = 'simc_upstream:ptr:' if self.use_ptr else 'simc_upstream:'
            self.system_key = f'{prefix}{self.spec}'
            if kwargs.get('update_fields') is not None:
                kwargs['update_fields'] = set(kwargs['update_fields']) | {'system_key'}
        super().save(*args, **kwargs)


class SimcTalentString(models.Model):
    """可独立选择、按专精归属的 SimC 天赋字符串资源。"""
    PTR_PREPARED_PREFIX = 'ptr_prepared:'
    PTR_SYSTEM_KEY_PREFIXES = ('simc_upstream:ptr:', 'wcl_ptr:', PTR_PREPARED_PREFIX)
    PTR_REFERENCE_PREFIX = SimcProfile.PTR_REFERENCE_PREFIX
    SCENE_PREFIXES = ('scene:', 'wcl_ptr:scene:')

    use_ptr = models.BooleanField(default=False, help_text='是否为 PTR 分支天赋字符串')

    @property
    def is_ptr(self):
        return bool(self.use_ptr or (self.system_key or '').startswith(self.PTR_SYSTEM_KEY_PREFIXES))

    @classmethod
    def scene_candidates(cls):
        return (models.Q(system_key__startswith=cls.SCENE_PREFIXES[0]) |
                models.Q(system_key__startswith=cls.SCENE_PREFIXES[1]))

    name = models.CharField(max_length=200)
    snapshot_name = models.CharField(max_length=200, null=True, editable=False, help_text='改名前用于模拟快照的名称')
    spec = models.CharField(max_length=100, default='fury')
    talent = models.CharField(max_length=2000)
    hero_talent_names = models.JSONField(default=list, blank=True)
    # Authoritative fallback APL for this talent variant.  NULL deliberately
    # inherits the legacy specialization APL so old resources stay runnable.
    default_apl = models.ForeignKey(
        'SimcApl', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='default_for_talent_strings',
    )
    system_key = models.CharField(max_length=160, unique=True, null=True, blank=True)
    owner_user_id = models.IntegerField(null=True, blank=True)
    is_system = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    is_selectable = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    modified_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'simc_talent_string'
        ordering = ['name', 'id']
        indexes = [models.Index(fields=['spec', 'is_active', 'is_selectable'])]

    @property
    def is_ptr_reference(self):
        return self.is_system and self.owner_user_id is None and (self.system_key or '').startswith(self.PTR_REFERENCE_PREFIX)


class SimcSecondaryStatRule(models.Model):
    """
    SimC副属性绿字转换规则（按职业）
    crit/haste/mastery/virt 每1%所需绿字是职业级数据，同一职业所有专精共享。
    """
    class_name = models.CharField(max_length=50, unique=True, help_text="职业标识，如 warrior/mage/priest")
    crit_per_percent = models.FloatField(default=46, help_text="暴击每1%所需绿字")
    haste_per_percent = models.FloatField(default=44, help_text="急速每1%所需绿字")
    mastery_per_percent = models.FloatField(default=46, help_text="精通每1%所需绿字（系数前）")
    versatility_per_percent = models.FloatField(default=54, help_text="全能每1%所需绿字")

    class Meta:
        db_table = 'simc_secondary_stat_rule'
        verbose_name = 'SimC绿字转换规则'
        verbose_name_plural = 'SimC绿字转换规则'


class SimcMasteryCoefficient(models.Model):
    """
    SimC精通系数（按专精）
    mastery_coefficient 是专精级数据，同一职业不同专精不同。
    """
    spec = models.CharField(max_length=50, unique=True, help_text="规范专精标识，如 warrior_fury/mage_fire")
    mastery_coefficient = models.FloatField(default=1.4, help_text="精通系数（最终结果乘以该值）")

    class Meta:
        db_table = 'simc_mastery_coefficient'
        verbose_name = 'SimC精通系数'
        verbose_name_plural = 'SimC精通系数'


class SimcContentTemplate(models.Model):
    """
    SimC 基础输入模板。

    该表只保存用于拼装最终 SimC 输入的大基础模板；玩家配置和 APL
    分别使用 SimcProfile 与 SimcApl 表。
    """
    SOURCE_SIMC_UPSTREAM = 'simc_upstream'
    SOURCE_USER = 'user'
    SOURCE_CHOICES = (
        (SOURCE_SIMC_UPSTREAM, 'SimC源码同步'),
        (SOURCE_USER, '用户维护'),
    )

    name = models.CharField(max_length=200, default='', blank=True, help_text="展示名称")
    source = models.CharField(max_length=32, choices=SOURCE_CHOICES, default=SOURCE_USER, help_text="内容来源")
    spec = models.CharField(max_length=100, default="default", help_text="专精标识，如 warrior_fury/default")
    class_name = models.CharField(max_length=50, default='', blank=True, help_text="职业英文名，如 warrior")
    content = models.TextField(help_text="模板/APL内容")
    is_active = models.BooleanField(default=True, help_text="是否启用")
    is_selectable = models.BooleanField(default=True, help_text="任务发起时是否可选择")
    sync_version = models.CharField(max_length=128, default='', blank=True, help_text="同步来源版本/提交")
    owner_user_id = models.BigIntegerField(null=True, blank=True, help_text="所属用户ID，NULL表示全局模板")
    active_unique_key = models.CharField(max_length=200, null=True, blank=True, unique=True, help_text="活跃时唯一键，非活跃时为NULL")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'simc_content_template'
        verbose_name = 'SimC模板'
        verbose_name_plural = 'SimC模板'
        indexes = [
            models.Index(fields=['spec', 'is_active']),
            models.Index(fields=['source']),
        ]

    def _normalize_name(self):
        """Normalize the optional name used by active-template uniqueness keys."""
        if not self.name:
            return ''
        return self.name.lower().strip()

    def _compute_active_unique_key(self):
        """
        Compute active_unique_key based on owner and spec.
        Returns None if is_active=False.
        """
        if not self.is_active:
            return None

        owner = 'global' if self.owner_user_id is None else self.owner_user_id
        spec = self.spec or 'default'
        return f'base_template:{owner}:{spec}'

    def save(self, *args, **kwargs):
        self.active_unique_key = self._compute_active_unique_key()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name or self.spec or f'基础模板 {self.pk}'


class SimcSkillDamageSnapshot(models.Model):
    """One immutable skill-damage dataset per SimC/DBC/exporter identity."""

    DATA_BRANCH_RETAIL = 'retail'
    DATA_BRANCH_PTR = 'ptr'
    DATA_BRANCH_CHOICES = ((DATA_BRANCH_RETAIL, '正式服'), (DATA_BRANCH_PTR, 'PTR'))

    STATUS_PENDING = 'pending'
    STATUS_RUNNING = 'running'
    STATUS_SUCCEEDED = 'succeeded'
    STATUS_FAILED = 'failed'
    STATUS_CHOICES = (
        (STATUS_PENDING, '待生成'),
        (STATUS_RUNNING, '生成中'),
        (STATUS_SUCCEEDED, '已完成'),
        (STATUS_FAILED, '失败'),
    )

    simc_revision = models.CharField(max_length=40)
    game_build = models.CharField(max_length=64)
    data_branch = models.CharField(max_length=16, choices=DATA_BRANCH_CHOICES, default=DATA_BRANCH_RETAIL)
    schema_revision = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    payload = models.JSONField(default=dict, blank=True)
    error_text = models.TextField(default='', blank=True)
    generated_spec_count = models.PositiveIntegerField(default=0)
    generated_action_count = models.PositiveIntegerField(default=0)
    requested_by_id = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'simc_skill_damage_snapshot'
        ordering = ['-created_at', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['data_branch', 'simc_revision', 'game_build', 'schema_revision'],
                name='simc_skill_damage_dataset_identity_uniq',
            ),
        ]
        indexes = [
            models.Index(
                fields=['status', 'completed_at'],
                name='simc_skill_status_9a7808_idx',
            ),
            models.Index(
                fields=['data_branch', 'status', 'completed_at'],
                name='simc_skill_branch_status_idx',
            ),
        ]

    @classmethod
    def latest_success(cls, data_branch=None):
        snapshots = cls.objects.filter(status=cls.STATUS_SUCCEEDED)
        if data_branch is not None:
            snapshots = snapshots.filter(data_branch=data_branch)
        return snapshots.order_by('-completed_at', '-id').first()


class SimcSkillDamageSnapshotActor(models.Model):
    """One independently persisted product actor for a skill-damage snapshot."""

    snapshot = models.ForeignKey(
        SimcSkillDamageSnapshot,
        on_delete=models.CASCADE,
        related_name='actor_rows',
    )
    ordinal = models.PositiveIntegerField()
    class_name = models.CharField(max_length=64)
    specialization = models.CharField(max_length=64)
    actor_payload = models.JSONField(default=dict)
    unresolved_payload = models.JSONField(default=list, blank=True)
    payload_storage = models.JSONField(default=dict, db_default={}, blank=True)
    raw_action_count = models.PositiveIntegerField(default=0)
    display_action_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'simc_skill_damage_snapshot_actor'
        ordering = ['ordinal', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['snapshot', 'class_name', 'specialization'],
                name='simc_skill_snapshot_actor_identity_uniq',
            ),
            models.UniqueConstraint(
                fields=['snapshot', 'ordinal'],
                name='simc_skill_snapshot_actor_ordinal_uniq',
            ),
        ]



class SimcSkillDamageSnapshotPart(models.Model):
    """Bounded, ordered JSON text belonging to one snapshot actor document."""

    actor = models.ForeignKey(
        SimcSkillDamageSnapshotActor,
        on_delete=models.CASCADE,
        related_name='payload_parts',
    )
    document = models.CharField(
        max_length=32,
        choices=[
            ('actor_payload', 'Actor payload'),
            ('unresolved_payload', 'Unresolved payload'),
        ],
    )
    ordinal = models.PositiveIntegerField()
    text = models.TextField()

    class Meta:
        db_table = 'simc_skill_damage_snapshot_part'
        ordering = ['document', 'ordinal']
        constraints = [
            models.UniqueConstraint(
                fields=['actor', 'document', 'ordinal'],
                name='simc_skill_actor_doc_part_uniq',
            ),
        ]


class SimcBackendBinary(models.Model):
    identifier = models.SlugField(max_length=64, unique=True, help_text="稳定标识，如 production/ptr")
    name = models.CharField(max_length=100, help_text="展示名称，如 正式服/PTR")
    platform = models.CharField(max_length=32, default="linux64", help_text="平台标识，如 linux64/linuxarm64")
    simc_path = models.CharField(max_length=500, default="", help_text="SimC本地编译产物路径")
    is_active = models.BooleanField(default=True, help_text="是否允许新任务选择")
    local_worker_enabled = models.BooleanField(default=True, help_text="本地Worker是否接收新任务")
    current_version = models.CharField(max_length=128, default="", help_text="当前SimC版本号/构建标识")
    game_build = models.CharField(
        max_length=64, default="", blank=True,
        help_text="该后端二进制对应的 WoW 数据版本；不参与 APL 字段去重",
    )
    latest_version = models.CharField(max_length=128, default="", blank=True, help_text="检测到的源码上游版本/提交")
    auto_update = models.BooleanField(default=True, help_text="是否自动拉取并编译更新")
    maintenance_enabled = models.BooleanField(default=True, help_text="是否启用每日SimC维护窗口")
    maintenance_daily_time = models.CharField(max_length=5, default="03:00", help_text="每日维护开始时间（Asia/Shanghai，HH:MM）")
    maintenance_window_minutes = models.PositiveIntegerField(default=60, help_text="每日维护窗口分钟数")
    maintenance_policy_revision = models.PositiveIntegerField(default=1, help_text="Agent维护策略版本")
    is_updating = models.BooleanField(default=False, help_text="是否正在本地编译更新")
    update_progress = models.IntegerField(default=0, help_text="更新进度百分比 0-100")
    update_status = models.CharField(max_length=255, default="", blank=True, help_text="更新状态提示")
    last_error = models.CharField(max_length=500, default="", blank=True, help_text="最近更新错误")
    last_checked_at = models.DateTimeField(null=True, blank=True, help_text="上次检查时间")
    last_updated_at = models.DateTimeField(null=True, blank=True, help_text="上次更新时间")

    class Meta:
        db_table = 'simc_backend_binary'
        verbose_name = 'SimC后端软件'
        verbose_name_plural = 'SimC后端软件'

    def __str__(self):
        return f'{self.name} ({self.identifier})'


class SimcAgent(models.Model):
    STATUS_UNREGISTERED = 'unregistered'
    STATUS_ONLINE = 'online'
    STATUS_BUSY = 'busy'
    STATUS_DEGRADED = 'degraded'
    STATUS_CHOICES = (
        (STATUS_UNREGISTERED, 'Unregistered'), (STATUS_ONLINE, 'Online'),
        (STATUS_BUSY, 'Busy'), (STATUS_DEGRADED, 'Degraded'),
    )

    backend = models.ForeignKey(SimcBackendBinary, on_delete=models.PROTECT, related_name='agents')
    host_identifier = models.CharField(max_length=128, unique=True)
    name = models.CharField(max_length=100, default='', blank=True)
    is_active = models.BooleanField(default=True)
    TASK_SCOPE_ALL = 'all'
    TASK_SCOPE_REGULAR_ONLY = 'regular_only'
    TASK_SCOPE_BENCHMARK_ONLY = 'benchmark_only'
    TASK_SCOPE_CHOICES = (
        (TASK_SCOPE_ALL, '全部任务'),
        (TASK_SCOPE_REGULAR_ONLY, '仅普通模拟'),
        (TASK_SCOPE_BENCHMARK_ONLY, '仅 Benchmark'),
    )
    task_scope = models.CharField(
        max_length=16, choices=TASK_SCOPE_CHOICES, default=TASK_SCOPE_ALL,
        help_text='本 Agent 可领取的 Task 范围；只影响未来领取，不中断已租约 Run。',
    )
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_UNREGISTERED)
    platform = models.CharField(max_length=32, default='')
    agent_version = models.CharField(max_length=64, default='', blank=True)
    agent_revision = models.CharField(
        max_length=64, default='', blank=True,
        help_text='运行中的 LMonitor Agent Git commit',
    )
    protocol_version = models.PositiveIntegerField(default=1)
    capabilities = models.JSONField(default=dict, blank=True)
    scene_digest = models.CharField(max_length=64, blank=True, default='', editable=False)

    instance_id = models.CharField(max_length=128, default='', blank=True)
    current_version = models.CharField(max_length=128, default='', blank=True)
    binary_available = models.BooleanField(default=False)
    token_id = models.CharField(max_length=32, null=True, blank=True, unique=True)
    token_hash = models.CharField(max_length=255, default='', blank=True)
    registered_at = models.DateTimeField(null=True, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'simc_agent'
        constraints = [
            models.CheckConstraint(condition=models.Q(status__in=(
                'unregistered', 'online', 'busy', 'degraded',
            )), name='simc_agent_status_ck'),
            models.CheckConstraint(condition=models.Q(task_scope__in=(
                'all', 'regular_only', 'benchmark_only',
            )), name='simc_agent_task_scope_ck'),
            models.CheckConstraint(condition=(
                models.Q(token_hash='') & (models.Q(token_id__isnull=True) | models.Q(token_id=''))
            ) | (
                ~models.Q(token_hash='') & models.Q(token_id__isnull=False) & ~models.Q(token_id='')
            ), name='simc_agent_token_pair_ck'),
        ]

    def save(self, *args, **kwargs):
        fields = kwargs.get('update_fields')
        if fields is None or 'capabilities' in fields:
            caps = self.capabilities or {}
            scene = caps.get('scene_binary') if isinstance(caps, dict) else None
            digest = scene.get('binary_sha256') if isinstance(scene, dict) else None
            self.scene_digest = digest if isinstance(digest, str) and len(digest) == 64 else ''
            if fields is not None:
                kwargs['update_fields'] = set(fields) | {'scene_digest'}
        return super().save(*args, **kwargs)

    def is_online(self, timeout_seconds=90, now=None):
        if self.status not in {self.STATUS_ONLINE, self.STATUS_BUSY, self.STATUS_DEGRADED} or not self.last_seen_at:
            return False
        return self.last_seen_at >= (now or timezone.now()) - timedelta(seconds=timeout_seconds)


class SimcAgentMaintenanceTask(models.Model):
    """A Dashboard-requested, agent-polled one-off SimC maintenance operation."""
    STATUS_PENDING = 'pending'
    STATUS_RUNNING = 'running'
    STATUS_SUCCESS = 'success'
    STATUS_FAILED = 'failed'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = (
        (STATUS_PENDING, 'Pending'), (STATUS_RUNNING, 'Running'),
        (STATUS_SUCCESS, 'Success'), (STATUS_FAILED, 'Failed'), (STATUS_CANCELLED, 'Cancelled'),
    )

    agent = models.ForeignKey(SimcAgent, on_delete=models.PROTECT, related_name='maintenance_tasks')
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    requested_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=500, default='', blank=True)

    class Meta:
        db_table = 'simc_agent_maintenance_task'
        ordering = ['-requested_at', '-id']
        indexes = [models.Index(fields=['agent', 'status', 'id'], name='simc_agmaint_agent_state_idx')]
        constraints = [models.CheckConstraint(
            condition=models.Q(status__in=('pending', 'running', 'success', 'failed', 'cancelled')),
            name='simc_agmaint_status_ck',
        )]


class SimcAgentEnrollmentCode(models.Model):
    code_id = models.CharField(max_length=32, unique=True)
    secret_hash = models.CharField(max_length=255)
    backend = models.ForeignKey(
        SimcBackendBinary, on_delete=models.PROTECT, related_name='agent_enrollment_codes',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='created_simc_agent_enrollment_codes',
    )
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    consumed_by_agent = models.ForeignKey(
        SimcAgent, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='consumed_enrollment_codes',
    )
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'simc_agent_enrollment_code'
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(fields=['backend', 'expires_at'], name='simc_agcode_back_exp_idx'),
            models.Index(fields=['consumed_at', 'revoked_at'], name='simc_agcode_state_idx'),
        ]


def simc_reference_default_targets():
    """公开配置模拟默认覆盖单体和五目标。"""
    return [1, 5]


class SimcReferencePublication(models.Model):
    """专精资料的显式发布清单；新增共享资源不会自动公开。"""

    spec_key = models.CharField(max_length=100)
    use_ptr = models.BooleanField(default=False)
    is_published = models.BooleanField(default=False)
    profiles = models.ManyToManyField(SimcProfile, blank=True)
    talents = models.ManyToManyField(SimcTalentString, blank=True)
    apls = models.ManyToManyField(SimcApl, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['spec_key', 'use_ptr'], name='simc_ref_pub_spec_branch_uniq')]
        verbose_name = '前台专精公开范围'
        verbose_name_plural = '前台专精公开范围'


class SimcReferenceSimulationSettings(models.Model):
    """每个游戏环境唯一的中央模拟条件；不按专精复制。"""

    use_ptr = models.BooleanField(default=False, unique=True)
    backend = models.ForeignKey(SimcBackendBinary, null=True, blank=True, on_delete=models.PROTECT)
    template = models.ForeignKey(SimcContentTemplate, null=True, blank=True, on_delete=models.PROTECT)
    is_enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '公开资料全局模拟设置'
        verbose_name_plural = '公开资料全局模拟设置'


class SimcReferenceSimulationScenario(models.Model):
    """Stable scenario identity; execution freezes the extensible option set."""

    settings = models.ForeignKey(SimcReferenceSimulationSettings, on_delete=models.PROTECT, related_name='scenarios')
    name = models.CharField(max_length=200)
    simulation_params = models.JSONField(default=dict)
    is_enabled = models.BooleanField(default=True)
    display_order = models.IntegerField(default=0)

    class Meta:
        ordering = ['display_order', 'pk']
        verbose_name = '公开资料模拟场景'
        verbose_name_plural = '公开资料模拟场景'


class SimcReferenceSimulationConfig(models.Model):
    """保留稳定的专精/环境身份，模拟条件仅引用中央设置。"""

    spec_key = models.CharField(max_length=100)
    use_ptr = models.BooleanField(default=False)
    settings = models.ForeignKey(SimcReferenceSimulationSettings, on_delete=models.PROTECT, related_name='configs')

    # Read-only compatibility for consumers; ORM paths must use settings__.
    backend = property(lambda self: self.settings.backend)
    backend_id = property(lambda self: self.settings.backend_id)
    template = property(lambda self: self.settings.template)
    template_id = property(lambda self: self.settings.template_id)

    is_enabled = property(lambda self: self.settings.is_enabled)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['spec_key', 'use_ptr'], name='simc_ref_spec_branch_uniq')]
        verbose_name = '公开配置模拟引用'
        verbose_name_plural = '公开配置模拟引用'


class SimcSceneBatch(models.Model):
    """单次择优的不可变候选与完整输入，不从实时排名续办。"""
    key = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=80, db_index=True)
    coordinate = models.JSONField()
    plan = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)


class SimcReferenceSimulation(models.Model):
    """每次专用模拟独立留档，只有匹配当前输入的成功结果可供前台读取。"""

    config = models.ForeignKey(SimcReferenceSimulationConfig, on_delete=models.PROTECT, related_name='simulations')
    scenario = models.ForeignKey(SimcReferenceSimulationScenario, null=True, blank=True, on_delete=models.PROTECT, related_name='simulations')
    profile = models.ForeignKey(SimcProfile, null=True, on_delete=models.SET_NULL)
    talent = models.ForeignKey(SimcTalentString, null=True, on_delete=models.SET_NULL)
    apl = models.ForeignKey(SimcApl, null=True, on_delete=models.SET_NULL)
    task = models.OneToOneField(SimcTask, null=True, blank=True, on_delete=models.SET_NULL, related_name='reference_simulation')
    requested_by_id = models.PositiveBigIntegerField()
    signature = models.CharField(max_length=64, db_index=True)
    snapshot = models.JSONField(default=dict)
    selection = models.JSONField(null=True, blank=True, help_text='场景择优阶段、运行版本与发布依据')
    status = models.CharField(max_length=16, default='queued', choices=[
        ('queued', '等待派发'), ('preparing', '准备中'), ('submitted', '排队或运行中'),
        ('completed', '已完成'), ('failed', '失败'), ('cancelled', '已取消'),
    ], db_index=True)
    dps = models.FloatField(null=True, blank=True)
    error = models.TextField(default='', blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '公开配置模拟结果'
        verbose_name_plural = '公开配置模拟结果'
        indexes = [models.Index(fields=['config', 'profile', 'talent'], name='simc_ref_combination_idx')]


class SimcReferenceRankingEntry(models.Model):
    """Disposable current-input index; DPS and frozen evidence remain in result."""

    config = models.ForeignKey(SimcReferenceSimulationConfig, on_delete=models.CASCADE, related_name='ranking_entries')
    scenario = models.ForeignKey(SimcReferenceSimulationScenario, on_delete=models.CASCADE, related_name='ranking_entries')
    profile = models.ForeignKey(SimcProfile, on_delete=models.CASCADE)
    talent = models.ForeignKey(SimcTalentString, on_delete=models.CASCADE)
    apl = models.ForeignKey(SimcApl, on_delete=models.CASCADE)
    result = models.ForeignKey(SimcReferenceSimulation, on_delete=models.CASCADE, related_name='ranking_entries')
    class_key = models.CharField(max_length=50)
    spec_key = models.CharField(max_length=100)
    comparison_key = models.CharField(max_length=64, db_index=True)
    input_signature = models.CharField(max_length=64)
    talent_display_name = models.TextField(default='', blank=True)
    recommended_agent = models.ForeignKey(SimcAgent, null=True, on_delete=models.PROTECT)
    recommended_backend = models.CharField(max_length=128, default='', blank=True)
    recommended_sha256 = models.CharField(max_length=64, default='', blank=True)
    recommended_revision = models.CharField(max_length=40, default='', blank=True)
    recommended_build = models.CharField(max_length=32, default='', blank=True)
    is_current = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['config', 'profile', 'talent', 'apl', 'scenario'], name='simc_rank_current_slot_uniq')]
        indexes = [models.Index(fields=['comparison_key', 'is_current', 'spec_key'], name='simc_rank_cohort_idx')]


class ReferenceScheme(models.Model):
    config = models.ForeignKey(SimcReferenceSimulationConfig, on_delete=models.PROTECT)
    title = models.CharField(max_length=100)
    author = models.ForeignKey('auth.User', on_delete=models.PROTECT)
    created = models.DateTimeField(auto_now_add=True)


class SchemeScene(models.Model):
    scheme = models.ForeignKey(ReferenceScheme, related_name='slots', on_delete=models.PROTECT)
    scene = models.ForeignKey(SimcReferenceSimulationScenario, on_delete=models.PROTECT)
    current = models.OneToOneField(SimcReferenceSimulation, null=True, on_delete=models.PROTECT)
    generation = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['scheme', 'scene'], name='scheme_scene_once')]


class SchemeVersion(models.Model):
    slot = models.ForeignKey(SchemeScene, related_name='versions', on_delete=models.PROTECT)
    number = models.PositiveIntegerField()
    fingerprint = models.CharField(max_length=64)
    parent = models.ForeignKey('self', null=True, on_delete=models.PROTECT)
    author = models.ForeignKey('auth.User', on_delete=models.PROTECT)
    note = models.CharField(max_length=300)
    source_apl = models.ForeignKey(SimcApl, on_delete=models.PROTECT)
    content = models.TextField()
    inputs = models.JSONField()
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['slot', 'number'], name='scheme_version_no'),
            models.UniqueConstraint(fields=['slot', 'fingerprint'], name='scheme_version_input'),
        ]


class SchemeTrial(models.Model):
    version = models.ForeignKey(SchemeVersion, related_name='trials', on_delete=models.PROTECT)
    result = models.OneToOneField(SimcReferenceSimulation, related_name='scheme_trial', on_delete=models.PROTECT)
    baseline = models.ForeignKey(SimcReferenceSimulation, related_name='+', null=True, on_delete=models.PROTECT)
    generation = models.PositiveIntegerField()
    request_key = models.CharField(max_length=64, unique=True)
    input_hash = models.CharField(max_length=64)
    imported = models.BooleanField(default=False)
    published = models.BooleanField(default=False)
    declined = models.BooleanField(default=False)
    receipt = models.JSONField(default=dict)
    created = models.DateTimeField(auto_now_add=True)


class SchemeEvent(models.Model):
    slot = models.ForeignKey(SchemeScene, related_name='events', on_delete=models.PROTECT)
    actor = models.ForeignKey('auth.User', on_delete=models.PROTECT)
    action = models.CharField(max_length=24)
    previous = models.ForeignKey(SimcReferenceSimulation, related_name='+', null=True, on_delete=models.PROTECT)
    trial = models.ForeignKey(SchemeTrial, null=True, on_delete=models.PROTECT)
    reason = models.CharField(max_length=300)
    created = models.DateTimeField(auto_now_add=True)


class SimcBenchmarkPanel(models.Model):
    """A reusable benchmark definition; execution remains owned by SimcTask/SimulationRun."""

    BENCHMARK_TYPE_STANDARD = 'standard'
    BENCHMARK_TYPE_OPTION_GAIN = 'option_gain'
    BENCHMARK_TYPE_CHOICES = (
        (BENCHMARK_TYPE_STANDARD, '普通模拟'),
        (BENCHMARK_TYPE_OPTION_GAIN, '对比模拟'),
    )

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True)
    description = models.TextField(default='', blank=True)
    benchmark_type = models.CharField(
        max_length=24, choices=BENCHMARK_TYPE_CHOICES, default=BENCHMARK_TYPE_STANDARD,
    )
    comparison_option = models.CharField(max_length=50, default='', blank=True)
    comparison_config = models.JSONField(default=dict, blank=True)
    created_by_id = models.BigIntegerField()
    is_active = models.BooleanField(default=True)
    is_public = models.BooleanField(default=False)
    schedule_enabled = models.BooleanField(default=False)
    interval_seconds = models.PositiveIntegerField(
        default=86400, validators=[MinValueValidator(1)],
    )
    queue_priority = models.PositiveSmallIntegerField(
        default=SimcTask.QUEUE_PRIORITY_BENCHMARK_NORMAL,
        help_text='Benchmark 队列优先级；创建 Execution 时冻结到其 Task，始终低于普通模拟。',
    )
    next_run_at = models.DateTimeField(null=True, blank=True)
    last_scheduled_at = models.DateTimeField(null=True, blank=True)
    published_execution = models.ForeignKey(
        'SimcBenchmarkExecution', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='published_by_panels',
    )
    aggregate_baseline_execution = models.ForeignKey(
        'SimcBenchmarkExecution', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='aggregate_baseline_for_panels',
        help_text='Full rerun boundary; older Results remain auditable but are excluded from current aggregation.',
    )
    active_execution = models.OneToOneField(
        'SimcBenchmarkExecution', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='active_for_panel',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'simc_benchmark_panel'
        ordering = ['name', 'id']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(queue_priority__in=(10, 20, 30)),
                name='simc_bench_queue_priority_ck',
            ),
            models.CheckConstraint(
                condition=models.Q(interval_seconds__gt=0),
                name='simc_bench_interval_gt0_ck',
            ),
        ]
        indexes = [
            models.Index(
                fields=['schedule_enabled', 'is_active', 'next_run_at'],
                name='simc_bench_due_idx',
            ),
            models.Index(fields=['is_active', 'is_public'], name='simc_bench_vis_idx'),
        ]


class SimcBenchmarkPurgeTask(models.Model):
    """Durable, auditable background purge for one Benchmark panel graph."""

    STATUS_PENDING = 'pending'
    STATUS_RUNNING = 'running'
    STATUS_CLEANUP_PENDING = 'cleanup_pending'
    STATUS_CLEANING = 'cleaning'
    STATUS_RESTORE_PENDING = 'restore_pending'
    STATUS_RESTORING = 'restoring'
    STATUS_SUCCEEDED = 'succeeded'
    STATUS_FAILED = 'failed'
    STATUS_CHOICES = tuple((value, value.replace('_', ' ').title()) for value in (
        STATUS_PENDING, STATUS_RUNNING, STATUS_CLEANUP_PENDING, STATUS_CLEANING,
        STATUS_RESTORE_PENDING, STATUS_RESTORING,
        STATUS_SUCCEEDED, STATUS_FAILED,
    ))

    panel = models.ForeignKey(
        SimcBenchmarkPanel, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='purge_tasks',
    )
    panel_id_snapshot = models.BigIntegerField()
    panel_name = models.CharField(max_length=200)
    requested_by_id = models.BigIntegerField()
    status = models.CharField(
        max_length=24, choices=STATUS_CHOICES, default=STATUS_PENDING,
    )
    fingerprint = models.CharField(max_length=64)
    batch_id = models.CharField(max_length=40, unique=True)
    plan = models.JSONField(default=dict)
    quarantine_map = models.JSONField(default=dict, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    claim_token = models.CharField(max_length=64, default='', blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    error_detail = models.TextField(default='', blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'simc_benchmark_purge_task'
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(fields=['status', 'created_at'], name='simc_bench_purge_q_idx'),
        ]


class SimcBenchmarkSpec(models.Model):
    """Specialization and immutable-resource selection within a benchmark panel."""

    panel = models.ForeignKey(
        SimcBenchmarkPanel, on_delete=models.CASCADE, related_name='specs',
    )
    class_name = models.CharField(max_length=50)
    spec_key = models.CharField(max_length=100)
    label = models.CharField(max_length=200)
    apl = models.ForeignKey(
        SimcApl, on_delete=models.PROTECT, related_name='benchmark_specs',
    )
    template = models.ForeignKey(
        SimcContentTemplate, on_delete=models.PROTECT, related_name='benchmark_specs',
    )
    backend = models.ForeignKey(
        SimcBackendBinary, on_delete=models.PROTECT, related_name='benchmark_specs',
    )
    # Raw SimC directives shared by every case of this specialization. Scenario
    # input is appended after this baseline when a task is frozen.
    additional_simc_input = models.TextField(default='', blank=True)
    is_enabled = models.BooleanField(default=True)
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = 'simc_benchmark_spec'
        ordering = ['display_order', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['panel', 'spec_key'], name='simc_bench_panel_spec_uniq',
            ),
        ]
        indexes = [
            models.Index(fields=['panel', 'is_enabled'], name='simc_bench_spec_en_idx'),
        ]


class SimcBenchmarkProfile(models.Model):
    """Player profile selected for one specialization in a benchmark panel."""

    panel_spec = models.ForeignKey(
        SimcBenchmarkSpec, on_delete=models.CASCADE, related_name='profiles',
    )
    profile = models.ForeignKey(
        SimcProfile, on_delete=models.PROTECT, related_name='benchmark_profiles',
    )
    talent_string = models.ForeignKey(
        'SimcTalentString', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='benchmark_profiles',
    )
    # Explicit Panel-level APL override. NULL inherits talent.default_apl and,
    # only for legacy rows, the containing specialization APL.
    apl = models.ForeignKey(
        SimcApl, null=True, blank=True, on_delete=models.PROTECT,
        related_name='benchmark_profiles',
    )
    label = models.CharField(max_length=200)
    is_enabled = models.BooleanField(default=True)
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = 'simc_benchmark_profile'
        ordering = ['display_order', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['panel_spec', 'profile', 'talent_string'],
                name='simc_bench_spec_profile_talent_uniq',
            ),
        ]
        indexes = [
            models.Index(
                fields=['panel_spec', 'is_enabled'], name='simc_bench_prof_en_idx',
            ),
        ]


class SimcBenchmarkScenario(models.Model):
    """Simulation parameter coordinate configured for a panel."""

    panel = models.ForeignKey(
        SimcBenchmarkPanel, on_delete=models.CASCADE, related_name='scenarios',
    )
    key = models.CharField(max_length=100)
    name = models.CharField(max_length=200)
    simulation_params = models.JSONField(default=dict, blank=True)
    is_enabled = models.BooleanField(default=True)
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = 'simc_benchmark_scenario'
        ordering = ['display_order', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['panel', 'key'], name='simc_bench_panel_scenario_uniq',
            ),
        ]
        indexes = [
            models.Index(fields=['panel', 'is_enabled'], name='simc_bench_scen_en_idx'),
        ]


class SimcBenchmarkCandidate(models.Model):
    """A report candidate definition; it does not represent a SimC process run."""

    panel = models.ForeignKey(
        SimcBenchmarkPanel, on_delete=models.CASCADE, related_name='candidates',
    )
    key = models.CharField(max_length=100)
    label = models.CharField(max_length=200)
    candidate_type = models.CharField(max_length=50)
    params = models.JSONField(default=dict, blank=True)
    spec_keys = models.JSONField(default=list, blank=True)
    # Supports absolute remote URLs and application-local /static/... paths.
    icon_url = models.CharField(max_length=500, default='', blank=True)
    effect = models.TextField(default='', blank=True)
    source_label = models.CharField(max_length=200, default='', blank=True)
    is_enabled = models.BooleanField(default=True)
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = 'simc_benchmark_candidate'
        ordering = ['display_order', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['panel', 'key'], name='simc_bench_panel_candidate_uniq',
            ),
        ]
        indexes = [
            models.Index(fields=['panel', 'is_enabled'], name='simc_bench_cand_en_idx'),
        ]


class SimcBenchmarkExecution(models.Model):
    """Independent benchmark aggregate job; Tasks are internal execution details."""

    TRIGGER_MANUAL = 'manual'
    TRIGGER_SCHEDULE = 'schedule'
    TRIGGER_CHOICES = (
        (TRIGGER_MANUAL, 'Manual'),
        (TRIGGER_SCHEDULE, 'Schedule'),
    )
    STATUS_PENDING = 'pending'
    STATUS_RUNNING = 'running'
    STATUS_SUCCESS = 'success'
    STATUS_PARTIAL = 'partial'
    STATUS_FAILED = 'failed'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = tuple((value, value.title()) for value in (
        STATUS_PENDING, STATUS_RUNNING, STATUS_SUCCESS, STATUS_PARTIAL,
        STATUS_FAILED, STATUS_CANCELLED,
    ))

    panel = models.ForeignKey(
        SimcBenchmarkPanel, on_delete=models.CASCADE, related_name='executions',
    )
    trigger = models.CharField(
        max_length=16, choices=TRIGGER_CHOICES, default=TRIGGER_MANUAL,
    )
    scheduled_slot = models.DateTimeField(null=True, blank=True)
    config_snapshot = models.JSONField(default=dict, blank=True)
    display_metadata = models.JSONField(default=dict, blank=True)
    config_hash = models.CharField(max_length=64)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    result_hash = models.CharField(max_length=64, blank=True, default='')
    results_finalized_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'simc_benchmark_execution'
        ordering = ['-created_at', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['panel', 'scheduled_slot'], name='simc_bench_panel_slot_uniq',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(trigger='schedule', scheduled_slot__isnull=False)
                    | models.Q(trigger='manual', scheduled_slot__isnull=True)
                ),
                name='simc_bench_trigger_slot_ck',
            ),
        ]
        indexes = [
            models.Index(fields=['panel', '-created_at'], name='simc_bench_exec_cr_idx'),
            models.Index(fields=['panel', 'completed_at'], name='simc_bench_exec_co_idx'),
            models.Index(fields=['config_hash'], name='simc_bench_cfg_hash_idx'),
        ]


class SimcBenchmarkCase(models.Model):
    """Maps one benchmark coordinate to its durable SimcTask execution history."""

    execution = models.ForeignKey(
        SimcBenchmarkExecution, on_delete=models.CASCADE, related_name='cases',
    )
    task = models.OneToOneField(
        SimcTask, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='benchmark_case',
    )
    status = models.CharField(
        max_length=16, choices=SimcBenchmarkExecution.STATUS_CHOICES,
        default=SimcBenchmarkExecution.STATUS_PENDING,
    )
    error_detail = models.TextField(blank=True, default='')
    spec_key = models.CharField(max_length=100)
    scenario_key = models.CharField(max_length=100)
    profile_key = models.CharField(max_length=100)
    spec_label = models.CharField(max_length=200)
    scenario_label = models.CharField(max_length=200)
    profile_label = models.CharField(max_length=200)
    coordinate_hash = models.CharField(max_length=64)

    class Meta:
        db_table = 'simc_benchmark_case'
        ordering = ['execution', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['execution', 'spec_key', 'scenario_key', 'profile_key'],
                name='simc_bench_exec_keys_uniq',
            ),
        ]
        indexes = [
            models.Index(fields=['execution', 'spec_key'], name='simc_bench_case_spec_idx'),
            models.Index(fields=['coordinate_hash'], name='simc_bench_coord_hash_idx'),
        ]

    def clean(self):
        super().clean()
        if not self.task_id:
            return
        try:
            task = SimcTask.objects.only('mode').get(pk=self.task_id)
        except (SimcTask.DoesNotExist, ValueError, TypeError):
            raise ValidationError({
                'task': 'The selected SimC task does not exist.',
            })
        if task.mode != 'comparison':
            raise ValidationError({
                'task': 'Benchmark cases require a task in comparison mode.',
            })


class SimcBenchmarkResult(models.Model):
    """One immutable raw DPS value in a finalized benchmark aggregate."""

    case = models.ForeignKey(
        SimcBenchmarkCase, on_delete=models.CASCADE, related_name='results',
    )
    candidate_key = models.CharField(max_length=100)
    dps = models.FloatField()
    hero_talent_names = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'simc_benchmark_result'
        ordering = ['case_id', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['case', 'candidate_key'], name='simc_bench_result_cand_uniq',
            ),
            models.CheckConstraint(
                condition=models.Q(dps__gt=0), name='simc_bench_result_dps_gt0_ck',
            ),
        ]

class WclAnalysisTask(models.Model):
    wcl_url = models.CharField(max_length=2000, help_text="WCL原始链接")
    report_code = models.CharField(max_length=128, help_text="WCL报告ID", null=True, blank=True)
    fight_id = models.CharField(max_length=64, help_text="Fight ID", null=True, blank=True)
    access_token = models.CharField(max_length=64, help_text="公开报告访问令牌")
    status = models.IntegerField(default=0, help_text="状态 0待处理 1处理中 2成功 3失败")
    error_message = models.CharField(max_length=1000, null=True, blank=True, help_text="错误信息")
    source_snapshot_file = models.CharField(max_length=255, null=True, blank=True, help_text="源数据快照文件")
    report_html_file = models.CharField(max_length=255, null=True, blank=True, help_text="最终报告HTML文件")
    summary = models.CharField(max_length=1000, null=True, blank=True, help_text="摘要")
    benchmark_unavailable = models.BooleanField(default=False, help_text="排行榜基准是否不可用")
    is_active = models.BooleanField(default=True, help_text="是否启用")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wcl_analysis_task'
        verbose_name = 'WCL分析任务'
        verbose_name_plural = 'WCL分析任务'
        ordering = ['-created_at']


class SystemAlert(models.Model):
    category = models.CharField(max_length=64, help_text="报警分类，如 WECHAT_COOKIE_EXPIRED/SIMC_UPDATE_FAILED")
    subject = models.CharField(max_length=128, default="", blank=True, help_text="报警主体，如 wechat/api.bilibili.com/win64")
    dedup_key = models.CharField(max_length=220, unique=True, help_text="去重键 category@subject")
    level = models.IntegerField(default=3, help_text="级别 1=info 2=warning 3=fatal")
    title = models.CharField(max_length=200, help_text="标题")
    content = models.TextField(default="", blank=True, help_text="详细信息")
    count = models.IntegerField(default=1, help_text="累计触发次数")
    first_seen_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    is_read = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'system_alert'
        verbose_name = '系统报警'
        verbose_name_plural = '系统报警'
        indexes = [
            models.Index(fields=['is_read']),
            models.Index(fields=['category']),
            models.Index(fields=['last_seen_at']),
        ]



class SeasonMeta(models.Model):
    """赛季元数据"""
    season_key = models.CharField("赛季标识", max_length=30, unique=True, help_text="赛季标识，如 tww-s3")
    season_name = models.CharField("赛季名称", max_length=100, help_text="赛季名称")
    is_active = models.BooleanField("是否当前赛季", default=True, help_text="是否当前赛季")
    rio_season = models.CharField("Raider.IO赛季", max_length=30, null=True, blank=True, help_text="Raider.IO 赛季标识，如 season-tww-3")
    wcl_partition = models.IntegerField("WCL分区号", default=3, help_text="WCL 分区号")
    mplus_zone_id = models.IntegerField("M+区域ID", help_text="M+ 区域 ID")
    mplus_zone_name = models.CharField("M+区域名称", max_length=100, null=True, blank=True, help_text="M+ 区域名称")
    raid_zone_id = models.IntegerField("团本区域ID", help_text="团本区域 ID")
    raid_zone_name = models.CharField("团本区域名称", max_length=100, null=True, blank=True, help_text="团本区域名称")
    raid_zones = models.JSONField("团本区域列表", default=list, blank=True,
        help_text='[{"zone_id": 123, "zone_name": "Raid Name", "encounters": [{"id": 1, "name": "Boss"}]}]')
    mplus_encounters = models.JSONField("M+副本列表", default=list, blank=True, help_text="M+ 副本列表 [{id, name, short}, ...]")
    raid_encounters = models.JSONField("团本Boss列表", default=list, blank=True, help_text="团本 Boss 列表 [{id, name, index}, ...]")
    game_build = models.CharField("正式服构建", max_length=64, default="", blank=True)
    delve_sources = models.JSONField("地下堡来源", default=list, blank=True)
    gear_batch_key = models.CharField("装备目录批次", max_length=80, default="", blank=True)
    gear_sync_status = models.CharField("装备目录同步状态", max_length=32, default="", blank=True)
    gear_synced_at = models.DateTimeField("装备目录同步时间", null=True, blank=True)
    gear_sync_report = models.JSONField("装备目录同步报告", default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_spec_season_meta'
        app_label = 'botend'
        verbose_name = '赛季元数据'
        verbose_name_plural = '赛季元数据'

    def __str__(self):
        return self.season_key


class WowRealmDirectory(models.Model):
    """Canonical Raider.IO realm identity, shared by character link consumers."""
    region = models.CharField(max_length=10)
    slug = models.CharField(max_length=100)
    name = models.CharField(max_length=128)
    localized_name = models.CharField(max_length=128, blank=True, default='')
    locale = models.CharField(max_length=10)
    source_url = models.URLField(max_length=300, blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_realm_directory'
        constraints = [models.UniqueConstraint(fields=['region', 'slug'], name='wow_realm_region_slug_unique')]


class RaiderIOCharacterActivity(models.Model):
    """One season/character source fact, independent of ranking specialization."""
    season = models.ForeignKey(SeasonMeta, on_delete=models.CASCADE)
    region = models.CharField(max_length=10)
    realm_slug = models.CharField(max_length=100)
    character_name = models.CharField(max_length=100)
    identity_digest = models.CharField(max_length=64, editable=False)
    payload_json = models.JSONField(default=dict, blank=True)
    module_fetched_at = models.JSONField(default=dict, blank=True)
    scored_runs_json = models.JSONField(default=dict, blank=True,
        help_text='当前计分记录；独立于历史活动摘要，不表示通关当时的分数增量')
    scored_runs_fetched_at = models.DateTimeField(null=True, blank=True)
    fetched_at = models.DateTimeField(null=True, blank=True)
    source_updated_at = models.DateTimeField(null=True, blank=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=24, default='pending')
    failure_count = models.PositiveIntegerField(default=0)
    last_error = models.CharField(max_length=40, blank=True, default='')

    def save(self, *args, **kwargs):
        # Identity changes are persisted as a unit, including their exact key.
        identity_fields = {'region', 'realm_slug', 'character_name'}
        update_fields = kwargs.get('update_fields')
        if update_fields is None or (identity_fields | {'identity_digest'}).intersection(update_fields):
            self.region = self.region.strip().lower()
            self.realm_slug = self.realm_slug.strip().lower()
            self.character_name = normalized_name(self.character_name)
            self.identity_digest = activity_identity_digest(
                self.region, self.realm_slug, self.character_name)
            if update_fields is not None:
                kwargs['update_fields'] = set(update_fields) | identity_fields | {'identity_digest'}
        return super().save(*args, **kwargs)

    class Meta:
        db_table = 'wow_raiderio_character_activity'
        constraints = [models.UniqueConstraint(
            fields=['season', 'identity_digest'],
            name='uniq_rio_activity_character',
        )]


class PlayerObservationAnalysis(models.Model):
    """Central character analysis: immutable AI facts plus separate editorial state.

    ``player`` is a representative ranking row, NOT the cross-spec identity.
    Database defaults keep old, already-running AI workers insert-compatible.
    """
    activity = models.OneToOneField(RaiderIOCharacterActivity, on_delete=models.CASCADE,
        related_name='observation_analysis')
    player = models.ForeignKey('PlayerSpecTopPlayer', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='observation_analyses')
    recheck_json = models.JSONField(default=dict, db_default={}, blank=True)
    manual_json = models.JSONField(default=dict, db_default={}, blank=True)
    review_status = models.CharField(max_length=16, default='pending', db_default='pending',
        choices=[('pending', '待审核'), ('approved', '通过'), ('rejected', '拒绝')])
    review_note = models.TextField(blank=True, default='', db_default='')
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name='reviewed_player_analyses')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_evidence_hash = models.CharField(max_length=64, blank=True, default='', db_default='')
    reviewed_result_hash = models.CharField(max_length=64, blank=True, default='', db_default='')
    is_published = models.BooleanField(default=True, db_default=True)
    revision = models.PositiveIntegerField(default=0, db_default=0)
    updated_at = models.DateTimeField(null=True, blank=True)
    evidence_hash = models.CharField(max_length=64, blank=True, default='')
    evidence_json = models.JSONField(default=dict, blank=True)
    result_json = models.JSONField(default=dict, blank=True)
    prompt_version = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=24, default='pending')
    generated_at = models.DateTimeField(null=True, blank=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    lease_token = models.CharField(max_length=32, blank=True, default='')
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=40, blank=True, default='')

    class Meta:
        db_table = 'wow_player_observation_analysis'


class RaiderIORunRoster(models.Model):
    """Minimal run/roster facts shared by all characters, never a rank slot."""
    rio_season = models.CharField(max_length=64)
    run_id = models.PositiveBigIntegerField()
    payload_json = models.JSONField(default=dict, blank=True)
    fetched_at = models.DateTimeField(null=True, blank=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=24, default='pending')
    lease_token = models.CharField(max_length=32, blank=True, default='')
    roster_visible = models.BooleanField(default=True)
    failure_count = models.PositiveIntegerField(default=0)
    last_error = models.CharField(max_length=40, blank=True, default='')

    class Meta:
        db_table = 'wow_raiderio_run_roster'
        constraints = [models.UniqueConstraint(
            fields=['rio_season', 'run_id'], name='uniq_rio_run_roster')]


class SpecAggregationWorkCache(models.Model):
    """人物刷新、轻量榜单引用及旧缓存兼容；新的大块结果保存到私有文件。"""
    season = models.ForeignKey('SeasonMeta', on_delete=models.CASCADE)
    scope = models.CharField(max_length=240)
    fingerprint = models.CharField(max_length=64)
    payload = models.JSONField(default=dict)
    payload_hash = models.CharField(max_length=64)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wow_spec_aggregation_work_cache'
        constraints = [models.UniqueConstraint(
            fields=['season', 'scope'], name='spec_work_season_scope')]


class CharacterEnrichmentTask(models.Model):
    """按来源事实去重的持久化补采；与人物资料发布独立。"""
    season = models.ForeignKey(SeasonMeta, on_delete=models.CASCADE)
    kind = models.CharField(max_length=16)
    key = models.CharField(max_length=64)
    payload = models.JSONField(default=dict)
    revision = models.CharField(max_length=64)
    state = models.CharField(max_length=16, default='pending')
    due_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    lease_owner = models.CharField(max_length=32, default='', blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    failure_count = models.PositiveIntegerField(default=0)
    last_error = models.CharField(max_length=80, default='', blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['season', 'kind', 'key'], name='uniq_character_enrichment')]
        indexes = [models.Index(fields=['season', 'state', 'due_at'], name='idx_enrichment_due'),
                   models.Index(fields=['season', 'state', 'expires_at'], name='idx_enrichment_expiry')]


class RaiderIOSourceBackoff(models.Model):
    """人物资料和附加采集共用的来源冷却；不保存凭据或源响应。"""
    key = models.CharField(max_length=32, primary_key=True)
    until = models.DateTimeField()


class PlayerDailyCheckpoint(models.Model):
    """人物日更按任务保存可恢复进度；任务租约同时保护检查点写入。"""
    task = models.OneToOneField(MonitorTask, on_delete=models.CASCADE)
    day = models.DateField()
    scope = models.CharField(max_length=64)
    generation = models.CharField(max_length=32)
    stages = models.JSONField(default=dict)
    complete = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)


class RaiderIOProfileCache(models.Model):
    """跨专精复用角色详情；成功采集时间独立于内容变更时间。"""
    season = models.ForeignKey('SeasonMeta', on_delete=models.CASCADE)
    identity_digest = models.CharField(max_length=64)
    payload = models.JSONField(default=dict)
    ranking_signals = models.JSONField(default=dict)
    fetched_at = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    failure_count = models.PositiveIntegerField(default=0)
    lease_owner = models.CharField(max_length=32, blank=True, default='')
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    unchanged_count = models.PositiveIntegerField(default=0, db_default=0)
    scope_token = models.CharField(max_length=64, default='', db_default='')

    class Meta:
        db_table = 'wow_raiderio_profile_cache'
        constraints = [models.UniqueConstraint(
            fields=['season', 'identity_digest'], name='rio_profile_season_identity')]


class PlayerSpecTopPlayer(models.Model):
    """人物资料缓存（Raider.IO + Battle.net），每角色每专精每赛季 1 条"""
    season_id = models.IntegerField("赛季ID", help_text="赛季 ID")
    region = models.CharField("区域", max_length=10, help_text="区域 us/eu/kr/tw")
    realm = models.CharField("服务器", max_length=50, help_text="服务器")
    character_name = models.CharField("角色名", max_length=50, help_text="角色名")
    class_name = models.CharField("职业", max_length=30, help_text="职业名，如 DeathKnight")
    spec_name = models.CharField("专精", max_length=30, help_text="专精名，如 Frost")
    rank = models.IntegerField("排名", null=True, blank=True, help_text="排名")
    score = models.FloatField("M+分数", null=True, blank=True, help_text="M+ 分数")
    faction = models.CharField("阵营", max_length=10, null=True, blank=True, help_text="阵营")
    race = models.CharField("种族", max_length=30, null=True, blank=True, help_text="种族")
    gender = models.CharField("性别", max_length=10, null=True, blank=True, help_text="性别")
    guild_name = models.CharField("公会", max_length=100, null=True, blank=True, help_text="公会名")
    realm_rank = models.IntegerField("服内排名", null=True, blank=True, help_text="服务器排名")
    avatar_url = models.CharField("头像", max_length=500, null=True, blank=True, help_text="头像 URL")
    profile_url = models.CharField("角色主页", max_length=500, null=True, blank=True, help_text="Raider.IO 主页 URL")
    achievement_points = models.IntegerField("成就点数", null=True, blank=True, help_text="成就点数")
    item_level = models.FloatField("装等", null=True, blank=True, help_text="装等")
    gear_json = models.JSONField("装备", default=list, blank=True, help_text="装备列表")
    talents_json = models.JSONField("天赋", default=list, blank=True, help_text="天赋数据缓存")
    talent_build_code = models.TextField("天赋字符串", blank=True, default="", help_text="原始天赋导入字符串")
    stats_json = models.JSONField("属性面板", default=dict, blank=True, help_text="属性面板")
    stats_crawl_status = models.IntegerField("采集状态", default=0, help_text="0=待采集 1=已采集 -1=失败")
    last_updated = models.DateTimeField("更新时间", null=True, blank=True, help_text="数据更新时间")

    class Meta:
        db_table = 'wow_spec_top_player'
        app_label = 'botend'
        verbose_name = '专精人物榜'
        verbose_name_plural = '专精人物榜'
        unique_together = (('region', 'realm', 'character_name', 'spec_name', 'season_id'),)
        indexes = [
            models.Index(fields=['spec_name', 'season_id', 'score'], name='idx_spec_score'),
            models.Index(fields=['season_id']),
            models.Index(fields=['class_name', 'spec_name']),
            models.Index(fields=['season_id', 'class_name', '-score', 'rank', 'id'], name='idx_season_class_top'),
            models.Index(fields=['season_id', 'character_name', 'region'], name='idx_player_binding_lookup'),
            models.Index(fields=['season_id', 'class_name', 'spec_name', 'rank'], name='idx_peak_current_rank'),
            models.Index(fields=['season_id', 'rank'], name='idx_season_rank'),
            models.Index(fields=['season_id', 'region', 'rank'], name='idx_character_nav'),
        ]

    def __str__(self):
        return f"{self.character_name}-{self.realm} ({self.spec_name})"


class WclCombatantSnapshot(models.Model):
    """One raw WCL CombatantInfo fact; rankings reference report/fight identity."""
    report_code = models.CharField(max_length=50)
    fight_id = models.PositiveIntegerField()
    actor_id = models.PositiveIntegerField()
    payload_json = models.JSONField(default=dict)
    fetched_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'wow_wcl_combatant_snapshot'
        constraints = [models.UniqueConstraint(
            fields=['report_code', 'fight_id', 'actor_id'],
            name='uniq_wcl_combatant_actor',
        )]


class WclCombatantDocument(models.Model):
    """Content-addressed complete gear/talent lists, shared across observations."""
    kind = models.CharField(max_length=10, choices=[('gear', 'Gear'), ('talents', 'Talents')])
    content_hash = models.CharField(max_length=64, unique=True)
    payload = models.JSONField(default=list)
    created_at = models.DateTimeField(default=timezone.now)
    storage_pack = models.CharField(max_length=64, blank=True, default='', db_default='')
    storage_offset = models.PositiveBigIntegerField(null=True, blank=True)
    storage_length = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        db_table = 'wow_wcl_combatant_document'


class WclCombatantFact(models.Model):
    """Immutable business projection; never stores the raw CombatantInfo event."""
    report_code = models.CharField(max_length=50)
    fight_id = models.PositiveIntegerField()
    actor_id = models.PositiveIntegerField()
    identity_json = models.JSONField(default=dict)
    attributes_json = models.JSONField(default=dict)
    gear_document = models.ForeignKey(
        WclCombatantDocument, on_delete=models.PROTECT, null=True, blank=True,
        related_name='gear_facts')
    talent_document = models.ForeignKey(
        WclCombatantDocument, on_delete=models.PROTECT, null=True, blank=True,
        related_name='talent_facts')
    fetched_at = models.DateTimeField(default=timezone.now)
    source_hash = models.CharField(max_length=64)
    canonical_hash = models.CharField(max_length=64)

    class Meta:
        db_table = 'wow_wcl_combatant_fact'
        constraints = [models.UniqueConstraint(
            fields=['report_code', 'fight_id', 'actor_id'],
            name='uniq_wcl_compact_actor',
        )]


class WclConsumableObservation(models.Model):
    """按战斗、角色保存已完整采集的消耗品观测，独立于原有日志事实。"""
    report_code = models.CharField(max_length=50)
    fight_id = models.PositiveIntegerField()
    actor_id = models.PositiveIntegerField()
    payload = models.JSONField()
    fetched_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'wow_wcl_consumable_observation'
        constraints = [models.UniqueConstraint(
            fields=['report_code', 'fight_id', 'actor_id'], name='uniq_wcl_consumable_actor')]


class WclCombatantFetchState(models.Model):
    """带期限的获取状态；战斗0表示报告权限或临时故障，正数表示完整响应仍缺目标。"""
    report_code = models.CharField(max_length=50)
    fight_id = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=[
        ('permission_denied', 'Permission denied'), ('missing', 'Missing'),
        ('transient_error', '临时故障'),
    ])
    checked_at = models.DateTimeField(default=timezone.now)
    retry_after = models.DateTimeField()

    class Meta:
        db_table = 'wow_wcl_combatant_fetch_state'
        constraints = [models.UniqueConstraint(
            fields=['report_code', 'fight_id'], name='uniq_wcl_combatant_fetch_scope',
        )]


class WclApiBudget(models.Model):
    """Shared measured budget; reservations, not HTTP, serialize on this row."""
    account_key = models.CharField(max_length=64, unique=True)
    limit_per_hour = models.FloatField(default=0)
    spent = models.FloatField(default=0)
    reset_at = models.DateTimeField(null=True, blank=True)
    blocked_until = models.DateTimeField(null=True, blank=True)
    observed_at = models.DateTimeField(null=True, blank=True)
    lease_owner = models.CharField(max_length=32, blank=True, default='')
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    costs = models.JSONField(default=dict)
    collection_workers = models.PositiveIntegerField(default=10)
    window_generation = models.PositiveBigIntegerField(default=0)
    charged = models.FloatField(default=0)
    completed = models.FloatField(default=0)

    class Meta:
        db_table = 'wow_wcl_api_budget'


class WclApiReservation(models.Model):
    """Transport control only. Uncertain charges survive failure until reset."""
    budget = models.ForeignKey(WclApiBudget, on_delete=models.CASCADE, related_name='reservations')
    request_id = models.CharField(max_length=32, unique=True)
    generation = models.PositiveBigIntegerField()
    cost = models.FloatField()
    baseline = models.FloatField(default=0)
    expires_at = models.DateTimeField()
    discovery = models.BooleanField(default=False)

    class Meta:
        db_table = 'wow_wcl_api_reservation'


class WclCollectionCycle(models.Model):
    """Resumable ingestion/publication control state; raw facts stay central."""
    season = models.ForeignKey('SeasonMeta', on_delete=models.CASCADE)
    slot = models.DateTimeField()
    phase = models.CharField(max_length=20, default='rankings')
    completed_scopes = models.JSONField(default=list)
    selected_samples = models.JSONField(default=dict)
    next_retry_at = models.DateTimeField(null=True, blank=True)
    owner = models.CharField(max_length=32, blank=True, default='')
    started_at = models.DateTimeField(default=timezone.now)
    last_attempt_at = models.DateTimeField(default=timezone.now)
    collected_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    counts = models.JSONField(default=dict)
    error = models.TextField(blank=True, default='')

    class Meta:
        db_table = 'wow_wcl_collection_cycle'
        constraints = [models.UniqueConstraint(
            fields=['season', 'slot'], name='uniq_wcl_cycle_season_slot',
        )]


class SpecDungeonRanking(models.Model):
    """M+ 副本排名原始数据，每条=一个玩家在某副本某专精的一次排名记录，来自 WCL API"""
    season_id = models.IntegerField("赛季ID", help_text="赛季 ID")
    dungeon_id = models.IntegerField("副本ID", help_text="WCL encounter ID")
    dungeon_name = models.CharField("副本名称", max_length=100, help_text="副本名称")
    class_name = models.CharField("职业", max_length=30, help_text="职业名")
    spec_name = models.CharField("专精", max_length=30, help_text="专精名")

    # 玩家信息
    character_name = models.CharField("角色名", max_length=50, help_text="角色名")
    realm = models.CharField("服务器", max_length=50, null=True, blank=True, help_text="服务器")
    region = models.CharField("区域", max_length=10, null=True, blank=True, help_text="区域")

    # 实战数据
    # WCL amount 沿用既有 dps 物理列，必须结合 metric 解读。
    metric = models.CharField(max_length=16, default='dps', db_index=True)
    dps = models.FloatField("DPS", help_text="原始 DPS")
    keystone_level = models.IntegerField("钥石等级", null=True, blank=True, help_text="钥石等级")
    clear_time = models.IntegerField("通关时间(ms)", null=True, blank=True, help_text="通关时间(ms)")
    score = models.FloatField("M+分数", null=True, blank=True, help_text="M+ 分数")
    medal = models.CharField("奖牌", max_length=20, null=True, blank=True, help_text="gold/silver/bronze")
    affixes = models.JSONField("词缀", default=list, blank=True, help_text="词缀列表")

    # 天赋（原始数据，来自 WCL）
    talents_json = models.JSONField("天赋", default=list, blank=True, help_text="天赋数据缓存")
    talent_build_code = models.TextField("天赋字符串", blank=True, default="", help_text="原始天赋导入字符串")

    # 装备（原始数据，来自 WCL）
    gear_json = models.JSONField("装备", default=list, blank=True, help_text="装备数据")

    # 其他
    faction = models.IntegerField("阵营", null=True, blank=True, help_text="0=联盟 1=部落")
    guild_name = models.CharField("公会", max_length=100, null=True, blank=True, help_text="公会名")
    report_code = models.CharField("WCL报告码", max_length=50, null=True, blank=True, help_text="WCL report code")
    fight_id = models.IntegerField("FightID", null=True, blank=True, help_text="WCL fight ID")
    fight_started_at = models.DateTimeField("战斗开始时间", null=True, blank=True, help_text="WCL ranking.startTime，真实开打时刻；未知留空")
    last_updated = models.DateTimeField("更新时间", null=True, blank=True, help_text="数据更新时间")

    class Meta:
        db_table = 'wow_spec_dungeon_ranking'
        app_label = 'botend'
        verbose_name = 'M+副本排名'
        verbose_name_plural = 'M+副本排名'
        indexes = [
            models.Index(fields=['season_id', 'dungeon_id', 'class_name', 'spec_name'], name='idx_dungeon_spec'),
            models.Index(fields=['class_name', 'spec_name', 'season_id', 'dps'], name='idx_dungeon_spec_dps'),
            models.Index(fields=['season_id', 'dungeon_id', 'last_updated'], name='idx_dungeon_freshness'),
            models.Index(fields=['season_id', 'region', 'character_name', 'realm', '-fight_started_at'],
                         name='idx_dungeon_character_fights'),
            models.Index(fields=['character_name', 'class_name', 'spec_name'], name='idx_dungeon_player_gear'),
        ]

    def __str__(self):
        return f"{self.character_name} - {self.dungeon_name} ({self.spec_name}) {self.dps}"


class SpecRaidRanking(models.Model):
    """团本排名原始数据，每条=一个玩家在某 Boss、难度、专精的一次排名记录，来自 WCL API。"""
    season_id = models.IntegerField("赛季ID", help_text="赛季 ID（SeasonMeta.id）")
    boss_id = models.IntegerField("BossID", help_text="WCL encounter ID")
    boss_name = models.CharField("Boss名称", max_length=100, help_text="Boss 名称")
    difficulty = models.PositiveSmallIntegerField("难度", default=5, help_text="WCL difficulty：4=Heroic，5=Mythic")
    raid_zone_id = models.IntegerField("团本区域ID", null=True, blank=True)
    raid_zone_name = models.CharField("团本区域名称", max_length=100, default='', blank=True)
    class_name = models.CharField("职业", max_length=30, help_text="职业名")
    spec_name = models.CharField("专精", max_length=30, help_text="专精名")

    # 玩家信息
    character_name = models.CharField("角色名", max_length=50, help_text="角色名")
    realm = models.CharField("服务器", max_length=50, null=True, blank=True, help_text="服务器")
    region = models.CharField("区域", max_length=10, null=True, blank=True, help_text="区域")

    # 实战数据
    # WCL amount 沿用既有 dps 物理列，必须结合 metric 解读。
    metric = models.CharField(max_length=16, default='dps', db_index=True)
    dps = models.FloatField("DPS", help_text="原始 DPS")
    kill_time = models.IntegerField("击杀时间(ms)", null=True, blank=True, help_text="击杀时间(ms)")

    # 天赋
    talents_json = models.JSONField("天赋", default=list, blank=True, help_text="天赋数据缓存")
    talent_build_code = models.TextField("天赋字符串", blank=True, default="", help_text="原始天赋导入字符串")

    # 装备
    gear_json = models.JSONField("装备", default=list, blank=True, help_text="装备数据")

    # 其他
    faction = models.IntegerField("阵营", null=True, blank=True, help_text="0=联盟 1=部落")
    guild_name = models.CharField("公会", max_length=100, null=True, blank=True, help_text="公会名")
    report_code = models.CharField("WCL报告码", max_length=50, null=True, blank=True, help_text="WCL report code")
    fight_id = models.IntegerField("FightID", null=True, blank=True, help_text="WCL fight ID")
    last_updated = models.DateTimeField("更新时间", null=True, blank=True, help_text="数据更新时间")

    class Meta:
        db_table = 'wow_spec_raid_ranking'
        app_label = 'botend'
        verbose_name = '团本排名'
        verbose_name_plural = '团本排名'
        indexes = [
            models.Index(fields=['season_id', 'boss_id', 'difficulty', 'class_name', 'spec_name'], name='idx_boss_diff_spec'),
            models.Index(fields=['class_name', 'spec_name', 'season_id', 'dps'], name='idx_raid_spec_dps'),
            models.Index(fields=['season_id', 'last_updated'], name='idx_raid_freshness'),
            models.Index(fields=['character_name', 'class_name', 'spec_name'], name='idx_raid_player_gear'),
        ]

    def __str__(self):
        return f"{self.character_name} - {self.boss_name} ({self.spec_name}) {self.dps}"


class WowDataUpdateState(models.Model):
    """分支发布指针；检测到版本不代表该版本已经可供页面使用。"""
    branch = models.CharField(max_length=16, unique=True)
    observed_build = models.CharField(max_length=32, blank=True)
    published_build = models.CharField(max_length=32, blank=True)
    revision = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=24, default='pending')
    error = models.TextField(blank=True)
    report = models.JSONField(default=dict, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    projections_pending = models.BooleanField(default=False)

    class Meta:
        db_table = 'wow_data_update_state'


class WowDataUpdateRun(models.Model):
    """保留每次候选批次及失败原因，失败的候选不会成为默认版本。"""
    branch = models.CharField(max_length=16)
    build = models.CharField(max_length=32, blank=True)
    status = models.CharField(max_length=24, default='running')
    report = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'wow_data_update_run'
        ordering = ['-id']


class WowTalentVersion(models.Model):
    """WoW 天赋元数据版本组。"""
    key = models.CharField(max_length=64, unique=True)
    label = models.CharField(max_length=128, default='', blank=True)
    branch = models.CharField(max_length=16, default='retail', blank=True)
    major_version = models.CharField(max_length=32, default='', blank=True)
    current_build = models.CharField(max_length=32, default='', blank=True)
    granted_entries_json = models.JSONField(default=dict, blank=True, help_text='同 build TraitCond 赠送天赋：spec ID → TraitNodeEntry.ID 列表')
    is_active = models.BooleanField(default=False)
    is_default_simulator = models.BooleanField(default=False)
    is_default_player_tree = models.BooleanField(default=False)
    is_default_stats = models.BooleanField(default=False)
    status = models.CharField(max_length=24, default='draft', blank=True)
    source_dir = models.CharField(max_length=255, default='', blank=True)
    notes = models.TextField(default='', blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    activated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'wow_talent_version'
        app_label = 'botend'
        indexes = [
            models.Index(fields=['branch', 'major_version'], name='idx_talent_ver_branch_major'),
            models.Index(fields=['is_active'], name='idx_talent_ver_active'),
        ]

    def __str__(self):
        return self.label or self.key


class WowTalentNodeMetadata(models.Model):
    """WoW 天赋节点元数据缓存，用于树形展示和名称/图标补全。"""
    localization_only = models.BooleanField('仅名称资料', default=False)
    is_current = models.BooleanField(default=True, db_index=True, help_text='是否属于当前分支节点集合；非当前节点可清理')
    name_kind = models.CharField('名称类型', max_length=16, default='talent', choices=[('talent', '天赋'), ('spell', '技能'), ('item', '物品'), ('phrase', '专有名词'), ('macro', '宏名称')])
    reference_id = models.PositiveBigIntegerField('名称引用编号', null=True, blank=True)
    reference_aliases = models.JSONField('来源编号别名', default=list, blank=True)
    localization_evidence = models.CharField('名称核对依据', max_length=1000, default='', blank=True)
    objects = TalentStructureManager()
    all_objects = models.Manager()

    talent_version = models.ForeignKey(
        WowTalentVersion,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='nodes',
    )
    class_name = models.CharField(max_length=30, default="", blank=True)
    spec_name = models.CharField(max_length=30, default="", blank=True)
    tree_type = models.CharField(max_length=16, default="spec", blank=True)
    node_id = models.BigIntegerField(null=True, blank=True)
    spell_id = models.BigIntegerField(null=True, blank=True)
    display_spell_id = models.BigIntegerField(null=True, blank=True)
    talent_id = models.BigIntegerField(null=True, blank=True)
    name = models.CharField(max_length=255, default="", blank=True)
    name_zh = models.CharField(max_length=255, default="", blank=True)
    icon = models.CharField(max_length=255, default="", blank=True)
    row = models.IntegerField(null=True, blank=True)
    column = models.IntegerField(null=True, blank=True)
    max_points = models.IntegerField(default=1)
    parents_json = models.JSONField(default=list, blank=True)
    description = models.TextField(default="", blank=True)
    description_zh = models.TextField(default="", blank=True)
    source = models.CharField(max_length=32, default="derived", blank=True)
    last_updated = models.DateTimeField(default=timezone.now)
    db2_subtree_id = models.IntegerField(default=0, blank=True)
    db2_tree_id = models.IntegerField(null=True, blank=True)
    db2_component_id = models.IntegerField(default=0, blank=True)
    flags = models.IntegerField(default=0, help_text='DB2 TraitNode.Flags；Flags=8 表示赠送天赋（默认授予，无法取消）')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['talent_version', 'name_kind', 'reference_id'], name='wow_name_reference_branch_unique')]
        db_table = 'wow_talent_node_metadata'
        app_label = 'botend'
        verbose_name = 'WoW天赋与名称元数据'
        verbose_name_plural = 'WoW天赋与名称元数据'
        unique_together = (('talent_version', 'class_name', 'spec_name', 'tree_type', 'node_id', 'spell_id'),)
        base_manager_name = 'all_objects'
        indexes = [
            models.Index(fields=['talent_version', 'class_name', 'spec_name', 'tree_type'], name='idx_talent_meta_ver_spec'),
            models.Index(fields=['spell_id'], name='idx_talent_meta_spell'),
            models.Index(fields=['name_kind', 'node_id'], name='talent_kind_node'),
            models.Index(fields=['talent_version', 'talent_id'], name='idx_talent_meta_ver_talent'),
            models.Index(fields=['name_kind', 'reference_id'], name='talent_kind_ref'),
            models.Index(fields=['name_kind', 'display_spell_id'], name='talent_display_spell'),
        ]

    def __str__(self):
        return f"{self.class_name}/{self.spec_name}/{self.tree_type}/{self.node_id or self.spell_id}"



class WowItemSnapshot(models.Model):
    """WoW 装备/宝石/附魔元数据快照，用于中文名称、描述和 tooltip 展示。"""
    id = models.AutoField(primary_key=True)
    item_id = models.BigIntegerField(unique=True, help_text="物品ID（装备/宝石/附魔通用）")
    name = models.CharField(max_length=255, default="", blank=True, help_text="英文名称")
    name_zh = models.CharField(max_length=255, default="", blank=True, help_text="中文名称")
    description = models.TextField(default="", blank=True, help_text="英文描述")
    description_zh = models.TextField(default="", blank=True, help_text="中文描述")
    variant_text_templates = models.JSONField(default=dict, blank=True, help_text="变体共享的无损文本模板")
    icon = models.CharField(max_length=255, default="", blank=True, help_text="图标名称")
    quality = models.IntegerField(default=0, blank=True, help_text="品质等级")
    source = models.CharField(max_length=32, default="wowhead", blank=True, help_text="数据源")
    catalog_type = models.CharField(max_length=32, default="", blank=True, db_index=True, help_text="装备/制造/美化/宝石/附魔")
    inventory_type = models.IntegerField(default=0, blank=True, help_text="DB2 InventoryType")
    slot_key = models.CharField(max_length=32, default="", blank=True, db_index=True, help_text="规范化装备槽位")
    item_class_id = models.IntegerField(default=0, blank=True)
    item_subclass_id = models.IntegerField(default=0, blank=True)
    armor_type = models.CharField(max_length=32, default="", blank=True)
    weapon_type = models.CharField(max_length=64, default="", blank=True)
    allowable_class_mask = models.BigIntegerField(default=0, blank=True)
    eligible_specs = models.JSONField(default=list, blank=True, help_text="允许使用的 class:spec 列表")
    unique_group = models.CharField(max_length=128, default="", blank=True, db_index=True)
    effect_refs = models.JSONField(default=list, blank=True, help_text="Spell/ItemEffect 等稳定引用")
    effects = models.JSONField(default=dict, blank=True, help_text="按分支共用的特效文本、模板和来源；不依赖难度匹配")
    simc_token = models.CharField(max_length=128, default="", blank=True, db_index=True)
    enchantment_id = models.BigIntegerField(default=0, blank=True, db_index=True)
    metadata = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(default=timezone.now, help_text="更新时间")

    class Meta:
        db_table = 'wow_item_snapshot'
        app_label = 'botend'
        verbose_name = 'WoW物品元数据快照'
        verbose_name_plural = 'WoW物品元数据快照'
        indexes = [
            models.Index(fields=['item_id'], name='idx_item_snapshot_id'),
            models.Index(fields=['updated_at'], name='idx_item_snapshot_updated'),
        ]

    def __str__(self):
        return f"{self.item_id}: {self.name_zh or self.name}"


class WowItemVariantSnapshot(models.Model):
    """当前赛季可选择的装备、制造、美化、宝石和附魔变体。"""

    TYPE_DROP_EQUIPMENT = 'drop_equipment'
    TYPE_CRAFTED_EQUIPMENT = 'crafted_equipment'
    TYPE_EMBELLISHMENT = 'embellishment'
    TYPE_GEM = 'gem'
    TYPE_ENCHANT = 'enchant'
    TYPE_CHOICES = (
        (TYPE_DROP_EQUIPMENT, '掉落装备'),
        (TYPE_CRAFTED_EQUIPMENT, '制造装备'),
        (TYPE_EMBELLISHMENT, '美化'),
        (TYPE_GEM, '宝石'),
        (TYPE_ENCHANT, '附魔'),
    )

    id = models.BigAutoField(primary_key=True)
    item = models.ForeignKey(
        WowItemSnapshot,
        on_delete=models.CASCADE,
        related_name='gear_variants',
    )
    season = models.ForeignKey(
        SeasonMeta,
        on_delete=models.CASCADE,
        related_name='gear_variants',
    )
    batch_key = models.CharField(max_length=80)
    data_branch = models.CharField(max_length=16, default='retail', db_index=True,
                                   choices=[('retail', '正式服'), ('ptr', '测试服'), ('beta', '内测服')])
    game_build = models.CharField(max_length=64, default='', blank=True)
    variant_key = models.CharField(max_length=160)
    variant_type = models.CharField(max_length=32, choices=TYPE_CHOICES)
    item_level = models.PositiveIntegerField(default=0)
    upgrade_track = models.CharField(max_length=16, default='', blank=True)
    track_rank = models.PositiveSmallIntegerField(default=0)
    track_max_rank = models.PositiveSmallIntegerField(default=0)
    crafting_quality = models.PositiveSmallIntegerField(default=0)
    bonus_ids = models.JSONField(default=list, blank=True)
    compatible_slots = models.JSONField(default=list, blank=True)
    socket_types = models.JSONField(default=list, blank=True)
    socket_count = models.PositiveSmallIntegerField(default=0)
    stats_json = models.JSONField(default=dict, blank=True)
    effects_json = models.JSONField(default=list, blank=True)
    effect_values = models.JSONField(default=dict, blank=True, help_text="中央特效翻译引用与此变体参数")
    source_json = models.JSONField(default=list, blank=True)
    crafting_options = models.JSONField(default=dict, blank=True)
    unique_group = models.CharField(max_length=128, default='', blank=True)
    max_equipped = models.PositiveSmallIntegerField(default=0)
    is_intrinsic_embellishment = models.BooleanField(default=False)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def effects_data(self):
        """业务读取原始特效；数据库字段可以是旧列表或共享模板引用。"""
        from botend.services.variant_text import stored_effects
        return stored_effects(self)

    class Meta:
        db_table = 'wow_item_variant_snapshot'
        app_label = 'botend'
        verbose_name = 'WoW物品赛季变体'
        verbose_name_plural = 'WoW物品赛季变体'
        ordering = ('item__name_zh', 'item_level', 'variant_key')
        constraints = [
            models.UniqueConstraint(
                fields=('season', 'batch_key', 'item', 'variant_key'),
                name='uniq_item_variant_batch_key',
            ),
        ]
        indexes = [
            models.Index(fields=('season', 'batch_key', 'variant_type'), name='gear_var_batch_type_idx'),
            models.Index(fields=('batch_key', 'variant_type', 'item_level'), name='gear_var_type_level_idx'),
            models.Index(fields=('batch_key', 'item'), name='gear_var_batch_item_idx'),
            models.Index(fields=['season', 'batch_key', 'updated_at'], name='gear_var_batch_updated'),
        ]

    def __str__(self):
        return f'{self.item_id}/{self.variant_type}/{self.variant_key}'


class GearBuilderShareLink(models.Model):
    """登录用户创建的职业配装器短链接与压缩状态对照。"""

    id = models.BigAutoField(primary_key=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='gear_builder_share_links',
    )
    token = models.CharField(max_length=16, unique=True)
    encoded_state = models.TextField()
    state_hash = models.CharField(max_length=64, db_index=True)
    class_name = models.CharField(max_length=32)
    spec_name = models.CharField(max_length=64)
    batch_key = models.CharField(max_length=160)
    access_count = models.PositiveIntegerField(default=0)
    last_accessed_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'gear_builder_share_link'
        ordering = ('-created_at', '-id')
        indexes = [
            models.Index(fields=('user', '-created_at'), name='gear_share_user_created_idx'),
            models.Index(fields=('token', 'is_active'), name='gear_share_token_active_idx'),
        ]


class GearBuilderUserLoadout(models.Model):
    """账号级职业配装字符串；正文继续使用配装器压缩编码。"""

    id = models.BigAutoField(primary_key=True)
    data_branch = models.CharField(max_length=16, default='retail')
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='gear_builder_loadouts',
    )
    name = models.CharField(max_length=80)
    encoded_state = models.TextField()
    state_hash = models.CharField(max_length=64, db_index=True)
    class_name = models.CharField(max_length=32)
    spec_name = models.CharField(max_length=64)
    batch_key = models.CharField(max_length=160)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'gear_builder_user_loadout'
        ordering = ('-updated_at', '-id')
        constraints = [
            models.UniqueConstraint(
                fields=('user', 'data_branch', 'class_name', 'spec_name', 'name'),
                name='uniq_gear_loadout_branch_spec_name',
            ),
        ]
        indexes = [
            models.Index(fields=('user', '-updated_at'), name='gear_loadout_user_updated_idx'),
        ]


class GearBuilderOwnedItem(models.Model):
    """登录用户的已有装备；物品与属性继续复用赛季变体表。"""

    SOURCE_MANUAL = 'manual'
    SOURCE_SIMC_EQUIPPED = 'simc_equipped'
    SOURCE_SIMC_BAG = 'simc_bag'
    SOURCE_CHOICES = (
        (SOURCE_MANUAL, '手动加入'),
        (SOURCE_SIMC_EQUIPPED, 'SimC 已装备'),
        (SOURCE_SIMC_BAG, 'SimC 背包'),
    )

    id = models.BigAutoField(primary_key=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='gear_builder_owned_items',
    )
    variant = models.ForeignKey(
        WowItemVariantSnapshot,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='owned_item_records',
    )
    item_id = models.BigIntegerField(default=0, db_index=True)
    slot_key = models.CharField(max_length=32, default='', blank=True, db_index=True)
    item_level = models.PositiveIntegerField(default=0)
    batch_key = models.CharField(max_length=160, default='', blank=True)
    source = models.CharField(max_length=24, choices=SOURCE_CHOICES, default=SOURCE_MANUAL)
    fingerprint = models.CharField(max_length=64)
    quantity = models.PositiveSmallIntegerField(default=1)
    bonus_ids = models.JSONField(default=list, blank=True)
    selected_stats = models.JSONField(default=list, blank=True)
    enhancements_json = models.JSONField(default=dict, blank=True)
    snapshot_json = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'gear_builder_owned_item'
        ordering = ('slot_key', '-item_level', '-updated_at', '-id')
        constraints = [
            models.UniqueConstraint(
                fields=('user', 'fingerprint'),
                name='uniq_gear_owned_user_fingerprint',
            ),
        ]
        indexes = [
            models.Index(fields=('user', 'slot_key'), name='gear_owned_user_slot_idx'),
            models.Index(fields=('user', '-updated_at'), name='gear_owned_user_updated_idx'),
        ]


class MythicDungeonDataVersion(models.Model):
    """大秘境路线规划器的数据版本。"""

    key = models.CharField(max_length=80, unique=True)
    label = models.CharField(max_length=160)
    game_version = models.CharField(max_length=40, default='', blank=True)
    season = models.CharField(max_length=80, default='', blank=True)
    schema_version = models.PositiveIntegerField(default=1)
    source_name = models.CharField(max_length=160, default='', blank=True)
    source_reference = models.CharField(max_length=500, default='', blank=True)
    source_hash = models.CharField(max_length=64, default='', blank=True)
    is_active = models.BooleanField(default=False)
    notes = models.TextField(default='', blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    imported_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mythic_dungeon_data_version'
        ordering = ['-is_active', '-imported_at', 'key']
        indexes = [
            models.Index(fields=['is_active', 'imported_at'], name='md_data_active_idx'),
        ]

    def __str__(self):
        return self.label or self.key


class MythicDungeonSelectionGroup(models.Model):
    """某个数据版本下可独立维护的地下城赛季或分类标签。"""

    data_version = models.ForeignKey(
        MythicDungeonDataVersion,
        on_delete=models.CASCADE,
        related_name='selection_groups',
    )
    key = models.SlugField(max_length=100)
    name = models.CharField(max_length=160)
    name_zh = models.CharField(max_length=160, default='', blank=True)
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mythic_dungeon_selection_group'
        ordering = ['order', 'name_zh', 'name']
        constraints = [
            models.UniqueConstraint(
                fields=['data_version', 'key'],
                name='uniq_md_select_group_version_key',
            ),
        ]
        indexes = [
            models.Index(
                fields=['data_version', 'is_active', 'order'],
                name='md_sel_group_ver_order_idx',
            ),
        ]

    @property
    def display_name(self):
        return self.name_zh or self.name or self.key

    def clean(self):
        super().clean()
        if (
            self.pk
            and self.memberships.exclude(
                dungeon__data_version_id=self.data_version_id,
            ).exists()
        ):
            raise ValidationError({
                'data_version': '分类已有其他数据版本的地下城成员，不能直接更换数据版本。',
            })

    def __str__(self):
        return self.display_name


class MythicDungeonSpell(models.Model):
    """某个 MDT 数据版本使用的法术公共资料快照。"""

    data_version = models.ForeignKey(
        MythicDungeonDataVersion,
        on_delete=models.CASCADE,
        related_name='spells',
    )
    spell_id = models.BigIntegerField()
    source_branch = models.CharField(max_length=32, default='', blank=True)
    source_locale = models.CharField(max_length=8, default='zhCN', blank=True)
    snapshot_build = models.CharField(max_length=64, default='', blank=True)
    name = models.CharField(max_length=255, default='', blank=True)
    name_zh = models.CharField(max_length=255, default='', blank=True)
    description = models.TextField(default='', blank=True)
    description_zh = models.TextField(default='', blank=True)
    aura_description = models.TextField(default='', blank=True)
    aura_description_zh = models.TextField(default='', blank=True)
    icon_file_data_id = models.BigIntegerField(null=True, blank=True)
    icon_name = models.CharField(max_length=255, default='', blank=True)
    icon_url = models.CharField(max_length=1000, default='', blank=True)
    is_active = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mythic_dungeon_spell'
        ordering = ['spell_id']
        constraints = [
            models.UniqueConstraint(
                fields=['data_version', 'spell_id'],
                name='uniq_md_spell_version_id',
            ),
        ]
        indexes = [
            models.Index(
                fields=['data_version', 'is_active', 'spell_id'],
                name='md_spell_ver_active_idx',
            ),
            models.Index(fields=['spell_id'], name='md_spell_id_idx'),
            models.Index(
                fields=['source_branch', 'snapshot_build'],
                name='md_spell_source_idx',
            ),
        ]

    @property
    def display_name(self):
        return self.name_zh or self.name or f'技能 #{self.spell_id}'

    def __str__(self):
        return self.display_name


class MythicDungeon(models.Model):
    """某个数据版本内的一座地下城。"""

    data_version = models.ForeignKey(
        MythicDungeonDataVersion,
        on_delete=models.CASCADE,
        related_name='dungeons',
    )
    key = models.SlugField(max_length=100)
    external_index = models.IntegerField(null=True, blank=True)
    name = models.CharField(max_length=160)
    name_zh = models.CharField(max_length=160, default='', blank=True)
    short_name = models.CharField(max_length=32, default='', blank=True)
    map_id = models.IntegerField(null=True, blank=True)
    total_enemy_forces = models.PositiveIntegerField(default=0)
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mythic_dungeon'
        ordering = ['order', 'name_zh', 'name']
        constraints = [
            models.UniqueConstraint(
                fields=['data_version', 'key'],
                name='uniq_md_dungeon_version_key',
            ),
        ]
        indexes = [
            models.Index(
                fields=['data_version', 'is_active', 'order'],
                name='md_dungeon_ver_order_idx',
            ),
        ]

    @property
    def display_name(self):
        return self.name_zh or self.name

    def __str__(self):
        return self.display_name


class MythicDungeonSelectionMembership(models.Model):
    """地下城在独立赛季或分类标签中的归属及顺序。"""

    selection_group = models.ForeignKey(
        MythicDungeonSelectionGroup,
        on_delete=models.CASCADE,
        related_name='memberships',
    )
    dungeon = models.ForeignKey(
        MythicDungeon,
        on_delete=models.CASCADE,
        related_name='selection_memberships',
    )
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mythic_dungeon_selection_membership'
        ordering = ['selection_group__order', 'order', 'dungeon__order']
        constraints = [
            models.UniqueConstraint(
                fields=['selection_group', 'dungeon'],
                name='uniq_md_select_group_dungeon',
            ),
        ]
        indexes = [
            models.Index(
                fields=['selection_group', 'is_active', 'order'],
                name='md_sel_member_group_idx',
            ),
            models.Index(
                fields=['dungeon', 'is_active'],
                name='md_sel_member_dungeon_idx',
            ),
        ]

    def clean(self):
        super().clean()
        if (
            self.selection_group_id
            and self.dungeon_id
            and self.selection_group.data_version_id != self.dungeon.data_version_id
        ):
            raise ValidationError({
                'dungeon': '地下城与分类必须属于同一个数据版本。',
            })

    def __str__(self):
        return f'{self.selection_group.display_name} / {self.dungeon.display_name}'


class MythicDungeonFloor(models.Model):
    """地下城楼层和可替换的 Web 地图底图配置。"""

    dungeon = models.ForeignKey(
        MythicDungeon,
        on_delete=models.CASCADE,
        related_name='floors',
    )
    key = models.SlugField(max_length=100)
    floor_index = models.PositiveIntegerField(default=1)
    name = models.CharField(max_length=160)
    name_zh = models.CharField(max_length=160, default='', blank=True)
    background_url = models.CharField(max_length=1000, default='', blank=True)
    background_color = models.CharField(max_length=32, default='#66533f', blank=True)
    map_width = models.PositiveIntegerField(default=1000)
    map_height = models.PositiveIntegerField(default=700)
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mythic_dungeon_floor'
        ordering = ['order', 'floor_index']
        constraints = [
            models.UniqueConstraint(
                fields=['dungeon', 'key'],
                name='uniq_md_floor_dungeon_key',
            ),
            models.UniqueConstraint(
                fields=['dungeon', 'floor_index'],
                name='uniq_md_floor_dungeon_index',
            ),
        ]
        indexes = [
            models.Index(
                fields=['dungeon', 'is_active', 'order'],
                name='md_floor_dungeon_order_idx',
            ),
        ]

    @property
    def display_name(self):
        return self.name_zh or self.name

    def __str__(self):
        return f'{self.dungeon.display_name} / {self.display_name}'


class MythicDungeonEnemy(models.Model):
    """地下城怪物原型；多个地图点共享同一组属性和技能。"""

    dungeon = models.ForeignKey(
        MythicDungeon,
        on_delete=models.CASCADE,
        related_name='enemies',
    )
    key = models.SlugField(max_length=120)
    npc_id = models.BigIntegerField(null=True, blank=True)
    name = models.CharField(max_length=160)
    name_zh = models.CharField(max_length=160, default='', blank=True)
    enemy_forces = models.PositiveIntegerField(default=0)
    base_health = models.PositiveBigIntegerField(default=0)
    level = models.PositiveIntegerField(default=0)
    creature_type = models.CharField(max_length=80, default='', blank=True)
    icon_url = models.CharField(max_length=1000, default='', blank=True)
    marker_color = models.CharField(max_length=32, default='#94a3b8', blank=True)
    is_boss = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    traits = models.JSONField(default=dict, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mythic_dungeon_enemy'
        ordering = ['is_boss', 'name_zh', 'name', 'key']
        constraints = [
            models.UniqueConstraint(
                fields=['dungeon', 'key'],
                name='uniq_md_enemy_dungeon_key',
            ),
        ]
        indexes = [
            models.Index(
                fields=['dungeon', 'is_active', 'name'],
                name='md_enemy_dungeon_name_idx',
            ),
            models.Index(fields=['npc_id'], name='md_enemy_npc_idx'),
        ]

    @property
    def display_name(self):
        return self.name_zh or self.name

    def __str__(self):
        return self.display_name


class MythicDungeonAbility(models.Model):
    """怪物技能和可打断、驱散、危险度等路线决策信息。"""

    enemy = models.ForeignKey(
        MythicDungeonEnemy,
        on_delete=models.CASCADE,
        related_name='abilities',
    )
    spell_record = models.ForeignKey(
        MythicDungeonSpell,
        on_delete=models.SET_NULL,
        related_name='ability_links',
        null=True,
        blank=True,
    )
    spell_id = models.BigIntegerField()
    name = models.CharField(max_length=160)
    name_zh = models.CharField(max_length=160, default='', blank=True)
    description = models.TextField(default='', blank=True)
    description_zh = models.TextField(default='', blank=True)
    icon_url = models.CharField(max_length=1000, default='', blank=True)
    interruptible = models.BooleanField(default=False)
    dispel_type = models.CharField(max_length=40, default='', blank=True)
    danger_level = models.PositiveSmallIntegerField(default=1)
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mythic_dungeon_ability'
        ordering = ['order', '-danger_level', 'name_zh', 'name']
        constraints = [
            models.UniqueConstraint(
                fields=['enemy', 'spell_id'],
                name='uniq_md_ability_enemy_spell',
            ),
        ]
        indexes = [
            models.Index(
                fields=['enemy', 'is_active', 'order'],
                name='md_ability_enemy_order_idx',
            ),
        ]

    @property
    def display_name(self):
        return self.name_zh or self.name

    def __str__(self):
        return f'{self.enemy.display_name} / {self.display_name}'


class MythicDungeonSpawn(models.Model):
    """怪物在某楼层上的刷新点，可携带分组和巡逻路径。"""

    enemy = models.ForeignKey(
        MythicDungeonEnemy,
        on_delete=models.CASCADE,
        related_name='spawns',
    )
    floor = models.ForeignKey(
        MythicDungeonFloor,
        on_delete=models.CASCADE,
        related_name='spawns',
    )
    key = models.SlugField(max_length=120)
    x = models.FloatField(default=50.0)
    y = models.FloatField(default=50.0)
    group_key = models.CharField(max_length=100, default='', blank=True)
    scale = models.FloatField(default=1.0)
    patrol = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mythic_dungeon_spawn'
        ordering = ['floor__order', 'y', 'x', 'key']
        constraints = [
            models.UniqueConstraint(
                fields=['enemy', 'key'],
                name='uniq_md_spawn_enemy_key',
            ),
        ]
        indexes = [
            models.Index(
                fields=['floor', 'is_active'],
                name='md_spawn_floor_idx',
            ),
            models.Index(fields=['group_key'], name='md_spawn_group_idx'),
        ]

    def __str__(self):
        return f'{self.enemy.display_name} / {self.key}'


class MythicDungeonPoi(models.Model):
    """入口、出口、传送点、Boss 门等地图兴趣点。"""

    floor = models.ForeignKey(
        MythicDungeonFloor,
        on_delete=models.CASCADE,
        related_name='pois',
    )
    key = models.SlugField(max_length=120)
    poi_type = models.CharField(max_length=60, default='note')
    x = models.FloatField(default=50.0)
    y = models.FloatField(default=50.0)
    label = models.CharField(max_length=160, default='', blank=True)
    icon_url = models.CharField(max_length=1000, default='', blank=True)
    target_floor_key = models.CharField(max_length=100, default='', blank=True)
    is_active = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mythic_dungeon_poi'
        ordering = ['poi_type', 'label', 'key']
        constraints = [
            models.UniqueConstraint(
                fields=['floor', 'key'],
                name='uniq_md_poi_floor_key',
            ),
        ]
        indexes = [
            models.Index(fields=['floor', 'is_active'], name='md_poi_floor_idx'),
        ]

    def __str__(self):
        return self.label or self.key


class MythicRouteTarget(models.Model):
    """每个当季副本独立评选，层数为零表示最高分。"""

    level = models.PositiveSmallIntegerField('指定层数', default=0)
    spec_id = models.PositiveSmallIntegerField('必含专精', default=0)
    is_active = models.BooleanField('启用', default=True)

    class Meta:
        verbose_name = 'MDT 路线采集目标'
        constraints = [models.UniqueConstraint(fields=('level', 'spec_id'), name='mdt_target_level_spec')]

    def clean(self):
        from botend.constants.wow import SPEC_IDENTITY_MAP
        if self.level == 1:
            raise ValidationError({'level': '大秘境层数至少为 2。'})
        if self.spec_id and self.spec_id not in SPEC_IDENTITY_MAP:
            raise ValidationError({'spec_id': '请选择有效专精。'})

    @property
    def label(self):
        from botend.constants.wow import CLASS_CN, SPEC_CN, SPEC_IDENTITY_MAP
        name = f'{self.level} 层最快' if self.level else '最高分'
        if self.spec_id:
            cls, spec = SPEC_IDENTITY_MAP[self.spec_id]
            name += f' · {CLASS_CN[cls]}{SPEC_CN[spec]}'
        return name


class MythicDungeonDefaultRoute(models.Model):
    """由管理员发布、供所有玩家只读复制的默认路线模板。"""

    collection_target = models.ForeignKey(MythicRouteTarget, null=True, blank=True, on_delete=models.PROTECT)
    source_dungeon_slug = models.SlugField(max_length=100, blank=True, default='')
    source_code = models.TextField(blank=True, default='')
    dungeon = models.ForeignKey(
        MythicDungeon,
        on_delete=models.PROTECT,
        related_name='default_routes',
    )
    name = models.CharField(max_length=160)
    description = models.TextField(default='', blank=True)
    applicable_level = models.CharField(max_length=80, default='', blank=True)
    display_updated_on = models.DateField(default=timezone.localdate)
    dungeon_level = models.PositiveIntegerField(default=10)
    route_data = models.JSONField(default=dict, blank=True)
    order = models.PositiveIntegerField(default=0)
    is_featured = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)
    created_by_user_id = models.IntegerField(null=True, blank=True)
    updated_by_user_id = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mythic_dungeon_default_route'
        constraints = [models.UniqueConstraint(fields=('collection_target', 'source_dungeon_slug'),
                                               name='mdt_target_dungeon')]
        ordering = ['-is_featured', 'order', 'name', 'id']
        indexes = [
            models.Index(
                fields=['dungeon', 'is_active', 'order'],
                name='md_default_dungeon_idx',
            ),
            models.Index(
                fields=['is_featured', 'is_active'],
                name='md_default_featured_idx',
            ),
        ]

    def __str__(self):
        return self.name


class MythicDungeonRoute(models.Model):
    """用户保存或公开分享的一条路线。"""

    share_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    owner_user_id = models.IntegerField(null=True, blank=True)
    dungeon = models.ForeignKey(
        MythicDungeon,
        on_delete=models.PROTECT,
        related_name='routes',
    )
    name = models.CharField(max_length=160)
    dungeon_level = models.PositiveIntegerField(default=10)
    route_data = models.JSONField(default=dict, blank=True)
    revision = models.PositiveIntegerField(default=1)
    is_public = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mythic_dungeon_route'
        ordering = ['-updated_at', '-id']
        indexes = [
            models.Index(
                fields=['owner_user_id', 'is_active', 'updated_at'],
                name='md_route_owner_updated_idx',
            ),
            models.Index(
                fields=['share_id', 'is_public', 'is_active'],
                name='md_route_share_idx',
            ),
        ]

    def __str__(self):
        return self.name


def generate_mythic_route_share_token():
    """生成约 72 bit 熵的 URL-safe 短链接令牌。"""

    return secrets.token_urlsafe(9)


class MythicDungeonRouteShare(models.Model):
    """不依赖账号的只读路线分享快照。"""

    token = models.CharField(
        max_length=16,
        unique=True,
        default=generate_mythic_route_share_token,
        editable=False,
    )
    dungeon = models.ForeignKey(
        MythicDungeon,
        on_delete=models.PROTECT,
        related_name='route_shares',
    )
    name = models.CharField(max_length=160)
    dungeon_level = models.PositiveIntegerField(default=10)
    route_data = models.JSONField(default=dict, blank=True)
    content_hash = models.CharField(max_length=64, unique=True, editable=False)
    is_active = models.BooleanField(default=True)
    view_count = models.PositiveBigIntegerField(default=0)
    last_accessed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mythic_dungeon_route_share'
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(
                fields=['is_active', 'created_at'],
                name='md_share_active_created_idx',
            ),
        ]

    def __str__(self):
        return f'{self.name} / {self.token}'


class MythicDungeonSyncRun(models.Model):
    """MDT 自动更新检查、发布结果与失败原因。"""

    status = models.CharField('状态', max_length=24, default='running')
    source_version = models.CharField('原版本', max_length=120, blank=True)
    target_version = models.CharField('目标版本', max_length=120, blank=True)
    source_commit = models.CharField('上游提交', max_length=40, blank=True)
    summary = models.JSONField('校验结果', default=dict, blank=True)
    error = models.TextField('失败原因', blank=True)
    started_at = models.DateTimeField('开始时间', default=timezone.now)
    finished_at = models.DateTimeField('结束时间', null=True, blank=True)

    class Meta:
        db_table = 'mythic_dungeon_sync_run'
        ordering = ['-started_at', '-id']
        verbose_name = 'MDT 自动更新记录'


class MythicPlannerConfig(models.Model):
    """路线规划器的可维护运行配置。"""

    key = models.CharField(max_length=80, unique=True, default='default')
    default_dungeon_key = models.CharField(max_length=100, default='', blank=True)
    default_dungeon_level = models.PositiveIntegerField(default=10)
    min_dungeon_level = models.PositiveIntegerField(default=2)
    max_dungeon_level = models.PositiveIntegerField(default=35)
    group_selection_default = models.BooleanField(default=True)
    live_sync_enabled = models.BooleanField(default=True)
    allow_public_route_share = models.BooleanField(default=True)
    settings = models.JSONField(default=dict, blank=True)
    updated_by_user_id = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'mythic_planner_config'
        ordering = ['key']

    def __str__(self):
        return self.key


from botend.guide_models import (  # noqa: E402,F401
    ClassGuide, ClassGuideSyncRun,
    ClassGuideTranslation, ClassGuideTag,
)

from botend.journal_models import JournalRelease, JournalState, JournalInstance, JournalEncounter  # noqa: E402,F401
from botend.analytics.models import SiteAnalyticsConfig, SitePageView  # noqa: E402,F401


class AIProviderConfiguration(models.Model):
    """Nullable administrative overrides and bounded last-request evidence, never public CRUD."""

    provider_key = models.CharField(max_length=16, primary_key=True,
                                    choices=(('glm', 'GLM'), ('mimo', 'MiMo'), ('codex', 'Codex')))
    enabled = models.BooleanField(null=True, blank=True, default=None)
    priority = models.PositiveIntegerField(null=True, blank=True, default=None)
    model = models.CharField(max_length=255, null=True, blank=True, default=None)
    base_url = models.URLField(max_length=500, null=True, blank=True, default=None)
    request_timeout_seconds = models.FloatField(null=True, blank=True, default=None)
    # None inherits settings; empty string explicitly clears; other values are AES-GCM envelopes.
    api_key_encrypted = models.TextField(null=True, blank=True, default=None)
    version = models.PositiveIntegerField(default=0)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_state = models.CharField(max_length=40, default='unverified')
    last_http_status = models.PositiveSmallIntegerField(null=True, blank=True)
    last_error_code = models.CharField(max_length=80, default='', blank=True)
    last_finished_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_failure_at = models.DateTimeField(null=True, blank=True)
    last_latency_ms = models.FloatField(null=True, blank=True)
    last_model = models.CharField(max_length=255, default='', blank=True)
    last_config_signature = models.CharField(max_length=64, default='', blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(provider_key__in=['glm', 'mimo', 'codex']),
                                               name='ai_provider_supported_key')]


class GearAssistantJob(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    request_id = models.UUIDField()
    active_slot = models.PositiveSmallIntegerField(null=True, default=1)
    worker_slot = models.PositiveSmallIntegerField(null=True, unique=True)
    state = models.CharField(max_length=12, default='queued')
    class_name = models.CharField(max_length=32)
    spec_name = models.CharField(max_length=32)
    payload = models.JSONField(default=dict)
    result = models.JSONField(default=dict)
    error = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('owner', 'request_id'), name='gear_job_owner_request'),
            models.UniqueConstraint(fields=('owner', 'active_slot'), name='gear_job_owner_slot'),
        ]
        indexes = [models.Index(fields=('state', 'created_at'), name='gear_job_queue_idx'),
                   models.Index(fields=('active_slot', 'updated_at'), name='gear_job_expiry_idx')]


class MythicCompositionJob(models.Model):
    """五人阵容查询。每个账号的活动任务占用一个槽位，结束后释放并保留结果。"""
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True)
    active_slot = models.PositiveSmallIntegerField(null=True, default=1)
    state = models.CharField(max_length=16, default='queued')
    season = models.CharField(max_length=80)
    slots = models.JSONField()
    complete_only = models.BooleanField(default=False)
    checked = models.PositiveIntegerField(default=0)
    found = models.PositiveSmallIntegerField(default=0)
    results = models.JSONField(default=list)
    message = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['owner', 'active_slot'], name='composition_owner_slot'),
            models.CheckConstraint(condition=models.Q(active_slot__isnull=True) |
                                   (models.Q(owner__isnull=False) & models.Q(active_slot=1)),
                                   name='composition_active_owner'),
        ]


def combat_log_expiry():
    return timezone.now() + timedelta(days=7)


class CombatLogPolicy(models.Model):
    scope = models.CharField(max_length=64, primary_key=True)
    max_reports = models.PositiveIntegerField(default=3)
    recycle_oldest = models.BooleanField(default=True)
    retention_days = models.PositiveIntegerField(default=7)


class CombatLogPurge(models.Model):
    report_id = models.UUIDField(primary_key=True)


class CombatLogReport(models.Model):
    """上传会话、私有归档及当前可读的事件索引。"""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    expires_at = models.DateTimeField(default=combat_log_expiry, db_index=True)
    upload_key = models.UUIDField(null=True)
    retire_after = models.ForeignKey("self", null=True, on_delete=models.SET_NULL, related_name="replacements")
    filename = models.CharField(max_length=240)
    source_filename = models.CharField(max_length=255, blank=True, default="")
    size = models.PositiveBigIntegerField()
    part_size = models.PositiveIntegerField()
    published = models.UUIDField(null=True)
    storage_tier = models.CharField(max_length=8, default="hot")
    reserved_bytes = models.PositiveBigIntegerField(null=True)
    recoveries = models.PositiveSmallIntegerField(default=0)
    state = models.CharField(max_length=16, default='uploading')
    attempt = models.UUIDField(null=True)
    message = models.CharField(max_length=240, blank=True)
    digest = models.CharField(max_length=64, blank=True)
    summary = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "upload_key"], name="combat_owner_upload_key"),
        ]


class CombatLogPart(models.Model):
    report = models.ForeignKey(CombatLogReport, related_name='parts', on_delete=models.CASCADE)
    number = models.PositiveIntegerField()
    digest = models.CharField(max_length=64)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['report', 'number'], name='combat_log_part_number')]


class CombatLogCollection(models.Model):
    """团队分析册，成员可贡献自己的报告及阅读共享报告。"""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    title = models.CharField(max_length=100)
    readers = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="combat_log_collections", blank=True)
    reports = models.ManyToManyField(CombatLogReport, related_name="collections", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class CombatLogReview(models.Model):
    report = models.ForeignKey(CombatLogReport, on_delete=models.CASCADE)
    version = models.UUIDField()
    fight = models.PositiveIntegerField()
    topic = models.CharField(max_length=12)
    anchor = models.CharField(max_length=40)
    findings = models.JSONField(default=list)
    token = models.UUIDField(default=uuid.uuid4)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["report", "version", "fight", "topic", "anchor"],
                                               name="combat_review_snapshot")]


class CombatLogMechanic(models.Model):
    collection = models.ForeignKey(CombatLogCollection, related_name="mechanics", on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    cohort = models.CharField(max_length=240)
    kind = models.CharField(max_length=12)
    trigger = models.CharField(max_length=24)
    response = models.CharField(max_length=24)
    window = models.PositiveSmallIntegerField()


class CombatLogBookmark(models.Model):
    collection = models.ForeignKey(CombatLogCollection, related_name="bookmarks", on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    filters = models.JSONField()


class CombatLogMechanicReview(models.Model):
    mechanic = models.ForeignKey(CombatLogMechanic, on_delete=models.CASCADE)
    fingerprint = models.CharField(max_length=64)
    findings = models.JSONField(default=list)
    token = models.UUIDField(default=uuid.uuid4)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["mechanic","fingerprint"],name="combat_mechanic_review_key")]


class CombatLogScheduler(models.Model):
    """序列化解析任务的并发准入。"""
    id = models.PositiveSmallIntegerField(primary_key=True)


class SimcKnownIssue(models.Model):
    KINDS = [('simc', 'SimC Bug'), ('wow', '魔兽世界 Bug')]
    STATES = [('pending', '待复查'), ('confirmed', '已确认'), ('fixed', '后续版本已修复')]

    kind = models.CharField('类型', max_length=8, choices=KINDS)
    title = models.CharField('简题', max_length=80)
    impact = models.TextField('对成绩的影响', max_length=800)
    source = models.CharField('证据出处', max_length=160)
    url = models.URLField('证据链接', max_length=500, blank=True)
    use_ptr = models.BooleanField('PTR', default=False)
    spec = models.CharField('专精', max_length=80)
    hero = models.PositiveSmallIntegerField('英雄树', null=True, blank=True)
    targets = models.PositiveSmallIntegerField('目标数', null=True, blank=True)
    build = models.CharField('受影响游戏构建', max_length=32)
    revision = models.CharField('受影响 SimC 修订', max_length=40, blank=True)
    digest = models.CharField('受影响二进制 SHA256', max_length=64, blank=True)
    state = models.CharField('核验状态', choices=STATES, max_length=12, default='pending')
    mitigation = models.CharField('本地规避情况', max_length=240, blank=True)
    checked = models.DateField('最近核验')
    review = models.DateField('下次复查', null=True, blank=True)
    fixed_in = models.CharField('已修复版本', max_length=80, blank=True)
    fix_url = models.URLField('修复证据链接', max_length=500, blank=True)
    visible = models.BooleanField('公开提示', default=False)
    history = models.JSONField(default=list, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '模拟已知问题'
        indexes = [models.Index(fields=['use_ptr', 'visible'])]

    SIDES = [('unknown', '待核实'), ('affected', '仍存在'), ('fixed', '已修复'), ('correct', '行为正确')]
    CLEAR = ('fixed', 'correct')
    game_state = models.CharField('游戏状态', max_length=10, choices=SIDES, default='unknown')
    game_version = models.CharField('游戏核验版本', max_length=80, blank=True)
    game_url = models.URLField('游戏核验依据', max_length=500, blank=True)
    simc_state = models.CharField('上游 SimC 状态', max_length=10, choices=SIDES, default='unknown')
    simc_version = models.CharField('上游 SimC 核验版本', max_length=80, blank=True)
    simc_url = models.URLField('上游 SimC 核验依据', max_length=500, blank=True)
    direction = models.CharField('未修模型的影响', max_length=12, default='unknown',
        choices=[('unknown', '方向待核实'), ('high', '偏高'), ('low', '偏低'), ('mixed', '随条件变化'), ('partial', '仅单项对照，整体方向待核实')])
    magnitude = models.CharField('量化结果及适用范围', max_length=240, blank=True)
    measurement_basis = models.CharField('量化依据', max_length=500, blank=True)
    summary_only = models.BooleanField('仅列入问题汇总，不标记成绩', default=False)
    import_key = models.SlugField(max_length=120, null=True, unique=True, editable=False)

    @classmethod
    def public_filter(cls):
        return models.Q(visible=True) & (models.Q(game_state='affected') | models.Q(simc_state='affected'))

    @classmethod
    def public(cls):
        return cls.objects.filter(cls.public_filter())

    @property
    def public_kind(self):
        if self.game_state == 'affected':
            return 'wow'
        if self.simc_state == 'affected':
            return 'simc'
        return ''

    @property
    def mitigation_summary(self):
        return self.mitigation.partition('。')[0]

    @property
    def public_type(self):
        return dict(self.KINDS).get(self.public_kind, '暂无已证实问题')

    @property
    def resolved(self):
        return self.game_state in self.CLEAR and self.simc_state in self.CLEAR

    @property
    def status_label(self):
        labels = {'correct': '正常', 'fixed': '已修复', 'unknown': '待核实', 'affected': '仍存在'}
        if self.game_state == 'affected' and self.simc_state == 'correct':
            return '游戏仍存在 · SimC 按现象模拟'
        simc = '未修' if self.simc_state == 'affected' else labels[self.simc_state]
        return f'游戏{labels[self.game_state]} · SimC {simc}'

    @property
    def due(self):
        return not self.resolved and bool(self.review and self.review <= timezone.localdate())
