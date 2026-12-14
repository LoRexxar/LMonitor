"""通过任务队列对比 PTR 循环，收齐同版双树四格后按需发布。"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from botend.services.simc_ptr_apl_selection import collect, submit
from botend.services.simc_ptr_inputs import ALL_SPECS
from botend.services.simc_task_service import TaskCreationError


class Command(BaseCommand):
    help = '登记 PTR 三路对比或汇总 Agent 结果，汇总时默认只读，可合并两份目标数清单'

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument('--submit', action='store_true')
        mode.add_argument('--collect', nargs='+', type=Path, metavar='清单')
        parser.add_argument('--snapshot-id', type=int)
        parser.add_argument('--user-id', type=int, help='投递任务的管理用户 ID')
        parser.add_argument('--template-id', type=int)
        parser.add_argument('--backend', default='production')
        parser.add_argument('--spec', choices=ALL_SPECS, action='append')
        parser.add_argument('--batch-targets', type=int, choices=(1, 5))
        parser.add_argument('--output', type=Path, help='新建 JSON 清单文件，省略时写到标准输出')
        parser.add_argument('--apply', action='store_true')

    @transaction.atomic
    def handle(self, *args, **opts):
        try:
            if opts['submit']:
                if opts['apply'] or not opts['snapshot_id'] or not opts['user_id'] or opts['user_id'] < 1:
                    raise CommandError('提交需要 --snapshot-id 和 --user-id，不接受 --apply')
                count = opts['batch_targets']
                result = submit(opts['snapshot_id'], opts['user_id'], specs=opts['spec'],
                                targets=(count,) if count else (1, 5), backend_name=opts['backend'],
                                template_id=opts['template_id'])
            else:
                if opts['spec'] or opts['batch_targets'] or opts['snapshot_id'] or opts['template_id']:
                    raise CommandError('收集范围由清单确定，请勿另传坐标或版本')
                result = collect([json.loads(path.read_text(encoding='utf-8-sig')) for path in opts['collect']],
                                 apply=opts['apply'])
            content = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
            if opts['output']:
                with opts['output'].open('x', encoding='utf-8') as handle:
                    handle.write(content + '\n')
                self.stdout.write(f"已输出 {opts['output']}")
            else:
                self.stdout.write(content)
        except (ValueError, TypeError, KeyError, OSError, TaskCreationError) as exc:
            raise CommandError(str(exc)) from exc
