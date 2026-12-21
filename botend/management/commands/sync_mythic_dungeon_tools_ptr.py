"""独立同步 MDT PTR 分支（ptr-12.2）第三赛季数据，不触碰正式服版本。"""

import json

from django.core.management.base import BaseCommand, CommandError

from botend.mythic_planner.ptr_sync import (
    PTR_DEFAULT_BRANCH,
    PTR_DEFAULT_GROUP_KEY,
    PTR_VERSION_KEY,
    sync_ptr_mdt,
)


class Command(BaseCommand):
    help = '从上游 MythicDungeonTools ptr-12.2 分支同步第三赛季叠加数据（不覆盖正式服版本）。'

    def add_arguments(self, parser):
        parser.add_argument('--branch', default=PTR_DEFAULT_BRANCH, help='上游 PTR 分支名，默认 ptr-12.2。')
        parser.add_argument('--commit', default='', help='固定上游提交 SHA（可选）。')
        parser.add_argument('--build', default='', help='Wago WorldMap 切片构建号，默认自动读取 PTR 最新构建。')
        parser.add_argument('--source-dir', default='', help='使用本地已解压的 MDT 源码目录（离线调试用）。')
        parser.add_argument('--group-key', default=PTR_DEFAULT_GROUP_KEY, help='要同步的赛季分组 key。')
        parser.add_argument('--version-key', default=PTR_VERSION_KEY, help='入库的数据版本 key。')
        parser.add_argument('--check-only', action='store_true', help='只检查上游 ptr 分支提交，不下载或写库。')
        parser.add_argument('--force', action='store_true', help='即使提交 SHA 未变也强制重导。')
        parser.add_argument('--skip-remote-tooltips', action='store_true', help='不请求 Wowhead 远程技能说明。')

    def handle(self, *args, **options):
        try:
            result = sync_ptr_mdt(
                branch=options['branch'],
                commit=options['commit'] or None,
                wago_build=options['build'] or None,
                source_dir=options['source_dir'] or None,
                group_key=options['group_key'],
                version_key=options['version_key'],
                check_only=options['check_only'],
                force=options['force'],
                fetch_remote_tooltips=not options['skip_remote_tooltips'],
            )
        except Exception as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result, ensure_ascii=False, indent=2))
