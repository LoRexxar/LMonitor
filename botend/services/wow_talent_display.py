"""聚合文件按天赋 ID 补充当前分支文本，保留样本与使用率。"""
from botend.models import WowTalentNodeMetadata
from botend.wow.talents.versioning import TalentVersionResolver
from botend.wow.talents.metadata import TalentMetadataProvider


def project_choice(node, *, popularity, highlighted_keys=None):
    """只更新展示字段。底图 Entry 和父边不随使用率或模板变化。"""
    options = node.get('choice_options') or []
    if not node.get('is_choice_node') or node.get('is_apex_talent') or len(options) < 2:
        return
    if popularity:
        if highlighted_keys is not None:
            node['is_highlighted'] = any(
                f"{node['tree_type']}:{option.get('node_id')}" in highlighted_keys for option in options)
        index = max(range(len(options)), key=lambda i: options[i].get('count') or 0)
        option = options[index]
        if not option.get('count'):
            return
        # 旧快照的内嵌选项只保留了点数分布，未保存 points。
        points = option.get('points') or max(
            (row['points'] for row in option.get('point_distribution') or [] if row.get('count')),
            default=1)
        node.update(selected=True, points=points, selected_choice_index=index)
        for field in ('count', 'usage_pct', 'pct', 'selection_pct', 'point_distribution', 'top_players'):
            if field in option:
                node[field] = option[field]
    else:
        # 模板索引由实际 Entry 在展示列表中的位置生成，与导入码位序独立。
        index = node.get('selected_choice_index')
        if not node.get('selected') or type(index) is not int or not 0 <= index < len(options):
            return
        option = options[index]
    for field in ('talent_id', 'spell_id', 'name', 'icon', 'description', 'description_zh'):
        if field in option:
            node[field] = option[field]
    node['display_spell_id'] = option.get('display_spell_id') or option.get('spell_id')
    if 'name_zh' in node or 'name_zh' in option:
        node['name_zh'] = option.get('name_zh') or option.get('name') or ''


def project_stat_choices(detail):
    """发布补全或旧快照差异回放后，从已冻结的选项恢复主卡片。"""
    def project(model, popularity, ranked=None):
        if not isinstance(model, dict):
            return
        for node in model.get('nodes', []):
            project_choice(node, popularity=popularity, highlighted_keys=ranked)
        for tree in model.get('trees', []):
            for node in tree.get('nodes', []):
                project_choice(node, popularity=popularity, highlighted_keys=ranked)

    # field_sources 也有同名说明字符串。主树和模板可独立存在，只投影展开的统计对象。
    tree_stats = detail.get('talent_popularity_tree')
    if isinstance(tree_stats, dict):
        ranked = {item['node_key'] for item in tree_stats['usage']} if 'usage' in tree_stats else None
        project(tree_stats.get('render_model'), True, ranked)
    builds = detail.get('talent_build_popularity')
    if isinstance(builds, dict):
        for group in builds.get('hero_groups', []):
            project(group.get('template_render_model'), False)


def refresh_aggregate_talents(payload, *, class_name='', spec_name='', branch='retail'):
    rows = []
    details = []

    def visit(value, inside=False, tree_type=None):
        if isinstance(value, dict):
            if (isinstance(value.get('talent_popularity_tree'), dict)
                    or isinstance(value.get('talent_build_popularity'), dict)):
                details.append(value)
            if inside and value.get('node_id'):
                # 已点选项的外层 ID 只标识底图，尤其不能覆盖缺少展示索引的真实日志条目。
                if not (value.get('is_choice_node') and value.get('selected')):
                    rows.append((value, value.get('tree_type') or tree_type or 'spec'))
            for key, child in value.items():
                if isinstance(child, (dict, list)):
                    visit(child, inside or key.startswith('talent'), value.get('tree_type') if key == 'choice_options' else None)
        elif isinstance(value, list):
            for child in value:
                visit(child, inside, tree_type)
    visit(payload)
    if not rows:
        return payload
    try:
        version = TalentVersionResolver.resolve(version_key=branch)
    except ValueError:
        return payload
    ids = {row['node_id'] for row, _ in rows if isinstance(row['node_id'], int) or str(row['node_id']).isdigit()}
    metadata = WowTalentNodeMetadata.objects.filter(talent_version=version, node_id__in=ids)
    if class_name:
        metadata = metadata.filter(class_name=class_name)
    if spec_name:
        metadata = metadata.filter(spec_name=spec_name)
    provider = TalentMetadataProvider(talent_version=version)
    lookup = {(str(row.node_id), row.tree_type): provider._as_dict(row)
              for row in provider._prime_display(metadata)}
    for row, tree_type in rows:
        current = lookup.get((str(row['node_id']), tree_type))
        if current and not (row.get('selected') and row.get('talent_id') and row['talent_id'] != current['talent_id']):
            for field, value in (('name', current['name_zh'] or current['name']), ('name_zh', current['name_zh']),
                                 ('description', current['description_zh'] or current['description']),
                                 ('description_zh', current['description_zh']), ('icon', current['icon'])):
                if value:
                    row[field] = value
    for detail in details:
        project_stat_choices(detail)
    return payload
