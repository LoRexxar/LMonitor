"""只读列出当前公开 PTR 方案的展示折叠，原始串和归属信息不出库。"""
import csv

from django.core.management.base import BaseCommand

from botend.services import simc_ptr_plans as plans
from botend.services.simc_reference import reference_catalog


class Command(BaseCommand):
    help = '输出 PTR 公开天赋清查表，不更改绑定、历史或默认值'

    def handle(self, **options):
        version = plans.current_version()
        _, specs = reference_catalog(use_ptr=True)
        table = csv.writer(self.stdout, lineterminator='\n')
        table.writerow(['数据版本', '专精', '原编号', '默认代表编号', '依据', '原名称', '展示名称', '原码摘要'])
        total = count = 0
        for spec, data in sorted(specs.items()):
            rows = data['talents']
            by_id = {r['id']: r for r in rows}
            visible = plans.choices(rows, version=version, public=True)
            total += len(rows)
            count += len(visible)
            for item in visible:
                for pk in [item['id'], *item.get('alias_ids', [])]:
                    row = by_id[pk]
                    if pk == item['id']:
                        reason = '保留'
                    elif row['talent'] == item['talent']:
                        reason = '同码'
                    elif plans.digest(row['talent']) in plans.VERIFIED.get(spec, ()):
                        reason = '双场景功能点复核'
                    else:
                        reason = '同树有效点一致'
                    table.writerow([getattr(version, 'current_build', ''), spec, pk, item['id'], reason,
                                    row['name'], item['display_name'], plans.digest(row['talent'])])
        self.stderr.write(f'当前公开可选 {total} 项，折叠后 {count} 项，显式选择仍保留原编号')
