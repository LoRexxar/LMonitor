(() => {
  'use strict';
  const publishedImageUrl = window.publishedImageUrl || (() => '');

  const sectionMeta = {
    results: {
      title: '结果、精度与资源',
      description: 'DPS、误差、资源效率、角色摘要与套装激活状态。',
      open: false,
    },
    procs: {
      title: 'Proc 与覆盖率',
      description: '触发次数、触发间隔、持续时间及有效覆盖。',
      open: false,
    },
    effects: {
      title: '玩家效果解析',
      description: 'SimC 实际解析到的被动、附魔、饰品与动态效果参数。',
      open: false,
    },
    cooldown_waste: {
      title: '冷却浪费',
      description: '按执行统计可用冷却未被使用的时间分布。',
      open: false,
    },
    resources: {
      title: '资源获取、变化与消耗',
      description: '资源来源、净变化、溢出及各技能的实际消耗。',
      open: false,
    },
    statistics: {
      title: '模拟统计与结果分布',
      description: 'DPS、战斗时长、等待时间等指标的均值、方差、分位数与分布。',
      open: false,
    },
    action_priority: {
      title: 'APL 执行统计',
      description: '动作优先级列表、调用次数、命中目标与执行间隔。',
      open: false,
    },
    stats: {
      title: '最终角色属性',
      description: 'SimC 计算后的基础值、装备贡献、增益后数值与战斗评分。',
      open: false,
    },
    gear: {
      title: '逐槽装备',
      description: '每个装备槽位的物品、装等、属性、附魔、宝石和 Bonus ID。',
      open: false,
    },
    talents: {
      title: '天赋树',
      description: '完整天赋选择、等级、Spell ID 与被动效果。',
      open: false,
    },
    profile: {
      title: 'Profile / 可复现配置',
      description: '报告内嵌的角色 Profile 与 APL 纯文本投影，可用于审计配置。',
      open: false,
    },
    scale_factors: {
      title: '属性权重',
      description: '报告包含的 Scale Factors、标准化权重与误差。',
      open: false,
    },
  };

  const reportTextTranslations = Object.freeze({
    'Auto Attack': '自动攻击', 'Buffs': '增益', 'Debuffs': '减益',
    'Dynamic Buffs': '动态增益', 'Constant Buffs': '常驻增益',
    'Results, Spec and Gear': '结果、专精与装备',
    'Procs, Uptimes & Benefits': '触发、覆盖率与收益',
    'Parsed Player Effects': '已解析的玩家效果',
    'Cooldown Waste': '冷却浪费',
    'Resource Gains': '资源获取',
    'Resource Changes': '资源变化',
    'Resource Usage': '资源消耗',
    'Statistics & Data Analysis': '模拟统计与数据分析',
    'Action Priority List': '动作优先级列表（APL）',
    'Sample Sequence Table': '技能施放样本序列',
    'Scale Factors': '属性权重（Scale Factors）',
    'DPS': 'DPS',
    'DPS(e)': '期望 DPS（DPS(e)）',
    'DPS Error': 'DPS 误差',
    'DPS Range': 'DPS 波动范围',
    'DPR': '每点资源伤害（DPR）',
    'Resource': '资源',
    'Resources': '资源',
    'Out': '消耗',
    'In': '获取',
    'Waiting': '等待占比',
    'Active': '有效行动占比',
    'Set Bonus': '套装效果',
    'Proc': '触发（Proc）',
    'Procs': '触发（Proc）',
    'Uptime': '覆盖率（Uptime）',
    'Benefit': '有效收益（Benefit）',
    'Count': '次数',
    'Min': '最小值',
    'Max': '最大值',
    'Mean': '平均值',
    'Median': '中位数',
    'Average': '平均值',
    'Interval': '触发间隔',
    'Avg %': '平均占比',
    'Avg Dur': '平均持续时间',
    'Duration': '持续时间',
    'Cooldown': '冷却时间',
    'Overflow': '溢出',
    'Expiry': '到期',
    'Passive Effects': '被动效果',
    'Passive Modified Spell': '受被动效果影响的技能',
    'Dynamic Effects': '动态效果',
    'Spell': '技能',
    'Action': '技能 / 动作',
    'Action List': '动作列表',
    'Ability': '技能',
    'Name': '名称',
    'Type': '类型',
    'ID': 'ID',
    'Value': '数值',
    'Source': '来源',
    'Effect Type': '效果类型',
    'Modified By': '受以下效果修改',
    'Target': '目标',
    'Targets': '目标数',
    'Execute': '执行次数',
    'Execute Time': '执行时间',
    'Cast Time': '施法时间',
    'Crit': '暴击',
    'Critical Strike': '暴击',
    'Hit': '命中',
    'Miss': '未命中',
    'Tick': '周期次数（Tick）',
    'Ticks': '周期次数（Ticks）',
    'Stats': '角色属性',
    'Stat': '属性',
    'Base': '基础值',
    'Gear Amount': '装备数值（Gear Amount）',
    'Unbuffed': '无增益',
    'Raid-Buffed': '团队增益后',
    'Rating': '评分',
    'Strength': '力量',
    'Agility': '敏捷',
    'Stamina': '耐力',
    'Intellect': '智力',
    'Spirit': '精神',
    'Health': '生命值',
    'Mana': '法力值',
    'Rage': '怒气',
    'Energy': '能量',
    'Focus': '集中值',
    'Runic Power': '符文能量',
    'Astral Power': '星界能量',
    'Maelstrom': '漩涡值',
    'Insanity': '狂乱值',
    'Fury': '恶魔之怒',
    'Pain': '痛苦值',
    'Armor': '护甲',
    'Attack Power': '攻击强度',
    'Spell Power': '法术强度',
    'Haste': '急速',
    'Mastery': '精通',
    'Versatility': '全能',
    'Leech': '吸血',
    'Avoidance': '闪避',
    'Speed': '速度',
    'Gear': '装备',
    'Slot': '装备槽位',
    'Item': '物品',
    'Item Level': '物品等级',
    'Enchant': '附魔',
    'Gems': '宝石',
    'Bonus ID': 'Bonus ID',
    'Head': '头部',
    'Neck': '颈部',
    'Shoulders': '肩部',
    'Back': '背部',
    'Chest': '胸部',
    'Wrist': '手腕',
    'Hands': '手部',
    'Waist': '腰部',
    'Legs': '腿部',
    'Feet': '脚部',
    'Finger 1': '手指 1',
    'Finger 2': '手指 2',
    'Trinket 1': '饰品 1',
    'Trinket 2': '饰品 2',
    'Main Hand': '主手',
    'Off Hand': '副手',
    'Talents': '天赋',
    'Talent': '天赋',
    'Class Spell': '职业技能',
    'Profile': 'Profile / 可复现配置',
    'Simulation Length': '模拟战斗时长',
    'Fight Length': '战斗时长',
    'Waiting Time': '等待时间',
    'Iterations': '迭代次数',
    'Standard Deviation': '标准差',
    'Std Dev': '标准差',
    'Percentile': '分位数',
    'Cooldown waste details': '冷却浪费明细',
    'Seconds per Execute': '每次执行间隔',
    'Seconds per Iteration': '每次迭代耗时',
    'Gains': '资源获取',
    'Usage': '资源使用',
    'Change': '资源变化',
    'Local': '局部值（Local）',
    'action,conditions': '动作与条件',
    'Mean Distribution': '平均值分布',
    'Approx. Iterations needed for ( always use n>=50 )': '达到目标误差所需迭代次数（至少 50 次）',
    'Minimum': '最小值',
    'Maximum': '最大值',
    'Total': '总计',
    'Tot%': '总占比',
    'Avg': '平均值',
    'APM': '每分钟动作数（APM）',
    'Notes': '备注',
    'Ovr%': '溢出占比',
    'Start': '初始值',
    'Gain/s': '获取速率',
    'Loss/s': '消耗速率',
    'End (Avg)': '结束时平均值',
    'Time': '时间',
    'Name [List]': '名称 [动作列表]',
    'Pre': '战前（Pre）',
    '5th Percentile': '5% 分位数',
    '95th Percentile': '95% 分位数',
    '( 95th Percentile - 5th Percentile )': '90% 分位区间',
    '95.00% Confidence Interval': '95% 置信区间',
    'Normalized 95.00% Confidence Interval': '标准化 95% 置信区间',
    'Spread ( max - min )': '极差（最大值 - 最小值）',
    'Range [ ( max - min ) / 2 * 100% ]': '波动范围 [（最大值 - 最小值）/ 2 × 100% ]',
    'All Haste': '全部急速',
    'All Crit': '全部暴击',
    'Mountain Thane': '山丘领主',
  });
  const actorMetricTranslations = Object.freeze({
    'Priority Target Damage Per Second': '优先目标每秒伤害',
    'Damage Per Second (Effective)': '有效每秒伤害',
    'Damage Per Second': '每秒伤害',
    'Damage Taken Per Second': '每秒承受伤害',
    'Healing Per Second (Effective)': '有效每秒治疗',
    'Healing Per Second': '每秒治疗',
    'Healing Taken Per Second': '每秒受到治疗',
    'Fight Length': '战斗时长',
    'Damage': '总伤害',
    'Heal': '总治疗',
  });
  const reportLabels = {
    'Skyfury (Main Hand)':'天怒（主手）','Skyfury (Off Hand)':'天怒（副手）','Rage Cap':'怒气上限',
    melee_main_hand:'主手近战攻击',melee_off_hand:'副手近战攻击',Slayer:'屠戮者',
    Finger1:'戒指1',Finger2:'戒指2',Trinket1:'饰品1',Trinket2:'饰品2',Wrists:'护腕',
    direct_results:'直接结果',tick_results:'周期结果',crit_rating:'暴击等级',haste_rating:'急速等级',mastery_rating:'精通等级',versatility_rating:'全能等级',
    base_cooldown:'基础冷却',default_chance:'默认概率',refresh_behavior:'刷新规则',stack_behavior:'叠层规则',
    trigger_pct:'触发占比',interval_min_max:'间隔范围',duration_min_max:'持续范围',trigger_min_max:'触发范围',
    uptime_min_max:'覆盖范围',actual_amount:'实际总量',amount_per_total_execute_time:'单位执行时间数值',
    amount_per_total_time:'单位时间数值',execute_time_per_execution:'单次执行耗时',tick_time_per_tick:'每跳用时',
    mitigated:'已减免',disabled:'禁用',duration:'刷新持续时间',pandemic:'延长持续时间',asynchronous:'独立计时',
    default:'默认',damage:'伤害','Auto Attack Speed':'自动攻击速度','Auto Attack Multiplier':'自动攻击倍率',
    'All':'全部','Armor Multiplier':'护甲倍率','Armor Type Multiplier':'护甲类型倍率','Attribute Multiplier':'属性倍率',
    'Block':'格挡','Crit Damage Multiplier':'暴击伤害倍率','Crit Heal Multiplier':'暴击治疗倍率','Current Value':'当前值',
    'Damage Taken Multiplier':'承伤倍率','Damage Versatility':'全能伤害','Direct Heal%':'直接治疗%','Dummy':'辅助效果',
    'Energize Power':'资源回复','Guardian Damage Multiplier':'守护者伤害倍率','Heal Versatility':'全能治疗',
    'Healing Received Multiplier':'受到治疗倍率','Magic':'魔法','Manual':'手动','Melee Crit':'近战暴击','Melee Haste':'近战急速',
    'Mitigation Versatility':'全能减伤','Modify Damage Taken%':'承伤变化%','Move Speed Modifier - Exclusive':'移动速度（互斥）',
    'Move Speed Modifier - Stacking':'移动速度（叠加）','Pet Damage Multiplier':'宠物伤害倍率','Player Multiplier':'玩家倍率',
    'Racial':'种族特长','Ranged Crit':'远程暴击','Ranged Haste':'远程急速','Rating Multiplier':'等级倍率',
    'Resource Max':'资源上限','Spec Spell':'专精技能','Spell Crit':'法术暴击','Spell Data':'法术数据',
    'Spell Haste':'法术急速','Target Multiplier':'目标倍率','Bonus Armor':'额外护甲','Run Speed':'奔跑速度'
  };
  const reportTextTranslationsFolded = new Map(
    Object.entries({...reportTextTranslations,...reportLabels}).map(([source, translated]) => [source.toLocaleLowerCase(), translated]),
  );

  const esc = value => String(value == null ? '' : value).replace(
    /[&<>"']/g,
    char => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]),
  );

  function boundedInteger(value, fallback, maximum) {
    const parsed = Number.parseInt(value, 10);
    return Number.isFinite(parsed) ? Math.max(1, Math.min(maximum, parsed)) : fallback;
  }

  function localizedNameMap(report) {
    const names = new Map();
    names.catalog = report?.spell_catalog || {};
    names.sequence = list(report?.sample_sequence);
    const add = (source, translated) => {
      const original = String(source || '').trim();
      const localized = String(translated || '').trim();
      if (!original || !localized || original === localized) return;
      names.set(original, localized);
      const base = original.replace(/^.+?\s+-\s+[^:]+:\s*/, '').replace(/\s+\([^()]+\)$/, '');
      if (base !== original && !names.has(base)) names.set(base, localized.replace(/（[^（）]+）$/u, ''));
    };
    const collect = (rows, sourceKey = 'name_en', translatedKey = 'name') => {
      (Array.isArray(rows) ? rows : []).forEach(row => add(row?.[sourceKey], row?.[translatedKey]));
    };
    collect(report?.abilities);
    collect(report?.top_abilities);
    collect(report?.buffs?.dynamic);
    collect(report?.buffs?.constant);
    collect(report?.sample_sequence, 'action_en', 'action');
    add(report?.character?.class_en, report?.character?.class);
    add(report?.character?.spec_en, report?.character?.spec);
    add(report?.character?.race_en, report?.character?.race);
    return names;
  }

  function localizeReportText(value, localizedNames) {
    const text = String(value == null ? '' : value).trim();
    if (!text) return '';
    if (/^Average Item Level: /.test(text)) return text.replace('Average Item Level','平均装等');
    const localizedName = localizedNames?.get(text);
    if (localizedName) return localizedName;
    const exact = reportTextTranslationsFolded.get(text.toLocaleLowerCase());
    if (exact) return exact;
    for (const [source, translated] of Object.entries(actorMetricTranslations)) {
      if (text.endsWith(` ${source}`)) {
        return `${text.slice(0, -(source.length + 1))} · ${translated}`;
      }
    }
    if (text === 'actions.precombat Executed before combat begins. Accepts non-harmful actions only.') {
      return '动作列表：actions.precombat · 战斗开始前执行，仅允许非伤害性动作';
    }
    if (text === 'Default action list Executed every time the actor is available.') {
      return '默认动作列表 · 角色每次可行动时执行';
    }
    if (/^actions\.[a-z0-9_.-]+$/i.test(text)) return `动作列表：${text}`;
    const talents = text.match(/^(.+?) Talents (\[\d+\])$/i);
    if (talents) {
      const tree = localizedNames?.get(talents[1])
        || reportTextTranslationsFolded.get(talents[1].toLocaleLowerCase())
        || talents[1];
      return `${tree}天赋 ${talents[2]}`;
    }
    const percentile = text.match(/^(\d+)(?:st|nd|rd|th) Percentile$/i);
    if (percentile) return `${percentile[1]}% 分位数`;
    const scaleError = text.match(/^([\d.]+) Scale Factor Error with Delta=(\d+)$/i);
    if (scaleError) return `属性权重误差 ${scaleError[1]}（Delta=${scaleError[2]}）`;
    const error = text.match(/^([\d.]+)% Error$/i);
    if (error) return `${error[1]}% 误差`;
    return text;
  }

  function spellList(ids, catalog) {
    return ids.map(id => {
      const spell = catalog?.['id:'+id];
      return spell ? identity({...spell,spell_id:id,name:spell.name || '#'+id}) : '';
    }).join('');
  }

  function renderCell(cell, localizedNames) {
    const tag = cell?.header === true ? 'th' : 'td';
    const colspan = boundedInteger(cell?.colspan, 1, 24);
    const rowspan = boundedInteger(cell?.rowspan, 1, 500);
    const sourceText = String(cell?.text == null ? '' : cell.text);
    const text = cell?.display_text || cell?.item?.display_name || localizeReportText(sourceText, localizedNames);
    const numeric = /^[-+−]?[\d,.]+(?:\s*\/\s*[-+−]?[\d,.]+)?(?:%|ms|s|m|h)?$/i.test(text.trim());
    const longToken = text.length > 60 && !/\s/.test(text);
    const classes = [numeric ? 'simc-report-cell-number' : '', longToken ? 'simc-report-cell-token' : ''].filter(Boolean).join(' ');
    const sourceTitle = text !== sourceText.trim() || cell?.display_parts || cell?.set_labels
      ? ' data-search="' + esc(sourceText) + '"' : '';
    const ids = cell?.spell_ids || (cell?.spell_id ? [cell.spell_id] : []);
    const compound = ids.length > 1 || /ilevel:|\(\d+pc\)|[{}]/i.test(sourceText);
    const spell = !compound && ids.length && localizedNames.catalog['id:'+ids[0]];
    const rank = sourceText.match(/\s*\[\d+\]$/)?.[0] || '';
    const inline = (label, id) => {
      const entry = id && localizedNames.catalog['id:'+id];
      return entry ? identity({...entry,spell_id:id,name:label}) : esc(label);
    };
    const baseContent = cell?.display_parts ? cell.display_parts.map(part=>inline(part.text,part.spell_id)).join('') :
      cell?.set_labels?.length ? cell.set_labels.map((label,i)=>inline(label,cell.set_links?.[i])).join(' · ') :
      compound ? esc(sourceText) + spellList(ids,localizedNames.catalog) :
      spell ? identity({...spell, name:cell.display_text || (spell.name ? spell.name + rank : text), name_en:sourceText}) : longToken
      ? `<code title="${esc(text)}">${esc(text)}</code><button type="button" data-simc-report-copy="${esc(sourceText)}">复制</button>`
      : esc(text);
    const description = String(cell?.item?.display_description || '').trim();
    const itemName = String(cell?.item?.display_name || text || '装备');
    const iconUrl = iconSrc(publishedImageUrl(cell?.item?.icon_url || '') || cell?.item?.icon_url);
    const itemIcon = iconUrl
      ? `<img class="wow-item-icon" src="${esc(iconUrl)}" alt="" loading="lazy">`
      : '';
    const itemContent = itemIcon ? `${itemIcon}${baseContent}` : baseContent;
    const content = description
      ? `<span class="simc-report-item-tooltip-trigger" tabindex="0" data-wow-item-tooltip="${esc(description)}" data-wow-item-tooltip-name="${esc(itemName)}">${itemContent}</span>`
      : itemContent;
    return `<${tag}${classes ? ` class="${classes}"` : ''}${sourceTitle} colspan="${colspan}" rowspan="${rowspan}">${content}</${tag}>`;
  }

  function renderTable(table, index, localizedNames) {
    const rows = Array.isArray(table?.rows) ? table.rows : [];
    if (!rows.length) return '';
    const sourceLabel = String(table?.label || '').trim();
    const label = localizeReportText(sourceLabel, localizedNames);
    const sequenceTable = rows[0]?.[2]?.text === 'Name [List]' && rows[0]?.[5]?.text === 'Buffs';
    const sourceTable = rows[1]?.[2]?.text === 'action,conditions';
    function renderRow(row, index) {
      if (sourceTable && index > 1 && row[2]) {
        return row.map((cell,i)=>renderCell(i===2 ? {...cell,display_text:cell.text} : cell,localizedNames)).join('');
      }
      const step = sequenceTable && localizedNames.sequence[index - 1];
      // 对齐原始时间、序号和动作；条件源码及不匹配的行保持原样。
      if (step && row[0]?.text === step.time && row[1]?.text === step.marker &&
          row[2]?.text?.replace(/ \[[^\]]*\]$/, '') === (step.action_en || step.action)) {
        const values = {2:step.action + (step.action_list ? ' ['+step.action_list+']' : ''),
          3:step.target,4:step.resources,5:step.buffs};
        return row.map((cell,i)=>renderCell({...cell,display_text:values[i]},localizedNames)).join('');
      }
      return row.map(cell=>renderCell(cell,localizedNames)).join('');
    }
    const hasDataRow = rows.some(row => (Array.isArray(row) ? row : []).some(cell => cell?.header !== true));
    return `<section class="simc-report-table-block">
      <div class="simc-report-table-heading"><h4>${esc(label || `数据表 ${index + 1}`)}</h4><span>${rows.length} 行</span></div>
      <div class="simc-report-table-scroll"><table><tbody>${rows.map((row,i) => `<tr>${renderRow(Array.isArray(row) ? row : [],i)}</tr>`).join('')}</tbody></table></div>
      ${hasDataRow ? '' : '<p class="simc-report-table-empty">本报告未包含该表的可解析数据行。</p>'}
    </section>`;
  }

  function renderTextBlock(text, index) {
    return `<section class="simc-report-text-block"><div class="simc-report-table-heading"><h4>${index === 0 ? '完整 Profile 文本' : `文本块 ${index + 1}`}</h4><span>${String(text || '').length.toLocaleString()} 字符</span><button type="button" data-simc-report-copy="${esc(text)}">复制 Profile</button></div><pre><code>${esc(text)}</code></pre></section>`;
  }

  function sectionFacts(section) {
    const tables = Array.isArray(section?.tables) ? section.tables : [];
    const textBlocks = Array.isArray(section?.text_blocks) ? section.text_blocks : [];
    const rows = tables.reduce((total, table) => total + (Array.isArray(table?.rows) ? table.rows.length : 0), 0);
    return {tables, textBlocks, rows};
  }

  function tableValueMap(report, sectionKey, tableLabel) {
    const section = (Array.isArray(report?.sections) ? report.sections : []).find(item => item?.key === sectionKey);
    const table = (Array.isArray(section?.tables) ? section.tables : []).find(item => (
      String(item?.label || '').trim().toLocaleLowerCase() === tableLabel.toLocaleLowerCase()
    ));
    const rows = Array.isArray(table?.rows) ? table.rows : [];
    const headerIndex = rows.findIndex(row => (Array.isArray(row) ? row : []).some(cell => cell?.header === true));
    if (headerIndex < 0) return new Map();
    const headers = Array.isArray(rows[headerIndex]) ? rows[headerIndex] : [];
    const valueRow = rows.slice(headerIndex + 1).find(row => (Array.isArray(row) ? row : []).some(cell => cell?.header !== true));
    if (!valueRow) return new Map();
    return new Map(headers.map((cell, index) => [
      String(cell?.text || '').trim(),
      String(valueRow[index]?.text || '').trim(),
    ]));
  }

  function extractPrimaryStats(report) {
    const preferred = ['Crit', 'Haste', 'Mastery', 'Versatility'];
    const section = (Array.isArray(report?.sections) ? report.sections : []).find(item => item?.key === 'stats');
    for (const table of (Array.isArray(section?.tables) ? section.tables : [])) {
      const rows = Array.isArray(table?.rows) ? table.rows : [];
      const headerIndex = rows.findIndex(row => (Array.isArray(row) ? row : []).some(cell => (
        String(cell?.text || '').trim() === 'Raid-Buffed'
      )));
      if (headerIndex < 0) continue;
      const headers = rows[headerIndex] || [];
      const valueIndex = headers.findIndex(cell => String(cell?.text || '').trim() === 'Raid-Buffed');
      if (valueIndex < 0) continue;
      const values = new Map(rows.slice(headerIndex + 1).map(row => [
        String(row?.[0]?.text || '').trim(),
        String(row?.[valueIndex]?.text || '').trim(),
      ]));
      const stats = preferred.map(name => ({name, value: values.get(name) || ''})).filter(item => item.value);
      if (stats.length) return stats;
    }
    const fallback = report?.gear_ratings || {};
    return [
      {name: 'Crit', value: fallback.crit},
      {name: 'Haste', value: fallback.haste},
      {name: 'Mastery', value: fallback.mastery},
      {name: 'Versatility', value: fallback.versatility},
    ].filter(item => item.value !== undefined && item.value !== null && item.value !== '');
  }

  function displayValue(value, fallback = '—') {
    if (value === undefined || value === null || value === '') return fallback;
    return String(value);
  }

  function fallbackDps(value) {
    if (value === undefined || value === null || value === '') return '—';
    const parsed = Number(value);
    return Number.isFinite(parsed)
      ? parsed.toLocaleString(undefined, {maximumFractionDigits: 1})
      : displayValue(value);
  }

  const list = rows => Array.isArray(rows) ? rows : [];
  const show = value => esc(displayValue(value));
  const numeric = value => parseFloat(String(value ?? '').replaceAll(',', '')) || 0;
  const percent = value => Math.min(100, Math.max(0, numeric(value)));
  const meter = value => `<span class="sr-track" aria-hidden="true"><i style="width:${percent(value)}%"></i></span>`;
  const chip = text => `<span class="sr-chip">${esc(text)}</span>`;
  const safeUrl = value => /^(https:\/\/|\/(?![\\/]))/i.test(value || '') ? value : '';
  const iconSrc = url => safeUrl(url) || (/^data:image\/webp;base64,[A-Za-z0-9+/]+=*$/.test(url) ? url : '');
  const searchText = r => esc([r.name,r.name_en,r.action,r.action_en,r.spell_id,r.target,r.target_en,r.buffs,r.buffs_en].join(' '));
  const share = value => `<td class="sr-col-share"><div>${meter(value)}<b>${show(value)}</b></div></td>`;
  const types = {Direct:'直伤',Periodic:'持续','Direct+Periodic':'直+持',Action:'动作'};
  const labels = {raw_amount:'原始总量',total_amount:'总量',mitigation:'减免',execute_time:'执行耗时',
    max_stacks:'最大层数',base_duration:'基础持续',chance:'触发概率',stat:'属性',amount:'数值',
    ticks:'跳数',refreshes:'刷新',executes:'施放',proc_chance:'触发概率',cooldown:'冷却'};
  function tooltip(title, row) {
    const stacks = list(row.stack_uptimes).map(s => String(s.stack).replace(/\D/g,'') + '层 ' + s.uptime);
    const lines = [row.description, row.spell_id && '#' + row.spell_id,
      row.target && '目标 '+row.target, stacks.join(' · '),
      ...Object.entries({...row.details, 溢出:row.overflow, 到期:row.expiry, 触发间隔:row.interval_trigger})
        .filter(([,v])=>v!=null && v!=='' && typeof v!=='object')
        .map(([k,v])=>(labels[k] || localizeReportText(k))+' '+localizeReportText(String(v)))];
    return `data-wow-item-tooltip-name="${esc(title)}" data-wow-item-tooltip="${esc(lines.filter(Boolean).join('\n') || '模拟记录 · '+title)}" tabindex="0"`;
  }
  function identity(row, field = 'name', badge = '') {
    const title = row[field] || '—', url = iconSrc(row.icon_url);
    return `<span class="sr-spell" ${tooltip(title,row)}>${url ? `<img loading="lazy" src="${esc(url)}" alt="">` : `<span class="sr-initial">${esc(title[0])}</span>`}
      <b>${esc(title)}</b>${badge ? `<span class="sr-type-badge">${esc(badge)}</span>` : ''}</span>`;
  }
  function buffIcon(item, catalog) {
    const row = catalog[item.key] || {}, url = iconSrc(row.icon_url);
    const title = item.name + (item.stacks ? ' ×'+item.stacks : '');
    const attrs = tooltip(title,row);
    return url ? `<span class="sr-buff-icon" ${attrs}><img loading="lazy" alt="${esc(item.name)}" src="${esc(url)}">${item.stacks ? `<i>${esc(item.stacks)}</i>` : ''}</span>`
      : `<span class="sr-chip" ${attrs}>${esc(title)}</span>`;
  }

  function damageSection(rows) {
    return `<section class="sr-panel" id="simc-report-section-damage">
      <h2>伤害占比 <small>${rows.length} 项</small></h2>
      <div class="sr-tools"><h3>技能伤害与触发明细</h3><input type="search" data-sr-search placeholder="技能名 / 法术 ID" aria-label="搜索技能">
      <select data-sr-type aria-label="伤害类型"><option value="">全部类型</option><option value="Direct">直接伤害</option><option value="Periodic">持续伤害</option></select></div>
      <div class="sr-scroll"><table><thead><tr><th>技能</th><th>DPS</th><th>伤害占比</th><th>施放</th><th>间隔</th><th>单次</th><th>暴击</th><th>覆盖</th><th>跳/刷</th></tr></thead>
      <tbody>${rows.map(r => `<tr data-sr-row data-search="${searchText(r)}" data-type="${esc(r.type)}"><td>${identity(r,'name',types[r.type] || r.type_zh)}</td>
        <td>${show(r.dps)}</td>${share(r.dps_percent)}<td>${show(r.execute ?? r.details?.executes)}</td>
        <td>${show(r.interval)}</td><td>${show(r.dpe)}</td><td>${show(r.crit_percent)}</td><td>${show(r.uptime_percent)}</td>
        <td>${show(r.details?.ticks)} / ${show(r.details?.refreshes)}</td></tr>`).join('')}</tbody></table></div>
      <p data-sr-empty ${rows.length ? 'hidden' : ''}>暂无匹配的技能</p></section>`;
  }

  function buffSection(dynamic, constant) {
    const effect = d => d?.stat ? show(localizeReportText(d.stat)) + ' ' + esc(d.amount) : '—';
    const active = dynamic.length || !constant.length;
    return `<section class="sr-panel sr-buffs" id="simc-report-section-buffs">
      <h2>Buff 占比</h2><div class="sr-tools">
      <button data-sr-tab="dynamic" aria-pressed="${!!active}">动态 Buff / Proc (${dynamic.length})</button>
      <button data-sr-tab="constant" aria-pressed="${!active}">常驻 Buff (${constant.length})</button>
      <input type="search" data-sr-search placeholder="增益名称 / 法术 ID" aria-label="搜索增益">
      <select data-sr-sort aria-label="增益排序" ${active ? '' : 'hidden'}><option value="uptime">按覆盖率</option><option value="total">按总触发次数</option><option value="benefit">按收益覆盖</option></select></div>
      <div class="sr-scroll" data-sr-pane="dynamic" ${active ? '' : 'hidden'}><table><thead><tr><th>动态增益</th><th>覆盖率</th><th>收益</th><th>启/刷/总</th><th>间隔</th><th>均续</th><th>属性效果</th></tr></thead>
      <tbody>${[...dynamic].sort((a,b) => numeric(b.uptime)-numeric(a.uptime)).map(r => `<tr data-sr-row data-search="${searchText(r)}" data-uptime="${numeric(r.uptime)}" data-total="${numeric(r.trigger_count_total)}" data-benefit="${numeric(r.benefit)}">
        <td>${identity(r,'name',numeric(r.details?.max_stacks)>1 ? '×'+r.details.max_stacks+'层' : '')}</td>
        ${share(r.uptime)}<td>${chip(r.benefit || '—')}</td>
        <td>${[r.trigger_count_start,r.trigger_count_refresh,r.trigger_count_total].map(show).join(' / ')}</td>
        <td>${show(r.interval_trigger)}</td><td>${show(r.duration)}</td><td>${effect(r.details)}</td></tr>`).join('')}</tbody></table></div>
      <div class="sr-constants" data-sr-pane="constant" ${active ? 'hidden' : ''}>${constant.map(r => `<article data-sr-row data-search="${searchText(r)}">${identity(r)}</article>`).join('')}</div>
      <p data-sr-empty ${dynamic.length + constant.length ? 'hidden' : ''}>暂无匹配的增益</p></section>`;
  }

  function seconds(time) {
    if (/^pre|^-/i.test(time)) return -1;
    return String(time).replace(/s$/, '').split(':').reduce((n, v) => n * 60 + Number(v), 0);
  }
  function sequenceSection(rows, catalog) {
    const actions = [...new Set(rows.map(r => r.action_list).filter(Boolean))];
    return `<section class="sr-panel" id="simc-report-section-sequence"><h2>施法序列 <small>代表性战斗 · ${rows.length} 步</small></h2>
      <div class="sr-tools">${['全部','战前 Pre','起手 0–30s','前 60s'].map((label,i) => `<button data-sr-phase="${['all','pre','30','60'][i]}" aria-pressed="${!i}">${label}</button>`).join('')}
      <select data-sr-action aria-label="动作列表"><option value="">全部动作列表</option>${actions.map(a => `<option>${esc(a)}</option>`).join('')}</select>
      <input type="search" data-sr-search aria-label="搜索施法序列" placeholder="技能 / 目标 / 激活增益"></div>
      <ol class="sr-timeline">${rows.map((r,i) => {
        const t = seconds(r.time);
        const resources = String(r.resources || '').split(/,\s*/).filter(Boolean);
        const buffs = String(r.buffs || '').split(/,\s*/).filter(Boolean);
        return `<li data-sr-row data-search="${searchText(r)}" data-time="${t}" data-action="${esc(r.action_list)}" ${i>=40?'hidden':''}>
          <div><time>${show(r.time)}</time><small>#${i+1}</small></div>
          <div>${identity(r,'action',r.action_list)}</div>
          <div>${resources.map(v => `<small>${esc(v)}</small>${meter(v.match(/([\d.]+)%/)?.[1])}`).join('')}</div>
          <div class="sr-tags">${r.buff_items ? r.buff_items.map(item=>buffIcon(item,catalog)).join('') : buffs.map(b => chip(b.replace(/\s*\((\d+)\)$/, ' ×$1'))).join('')}</div></li>`;
      }).join('')}</ol><p data-sr-empty ${rows.length ? 'hidden' : ''}>暂无匹配的施法记录</p>
      <button data-sr-more ${rows.length>40?'':'hidden'}>展开全部 ${rows.length} 条施法序列</button></section>`;
  }

  function renderCoreAnalysis(report, options = {}) {
    // 工作台在同步渲染结束后独立挂载缩略图。
    const detail = document.getElementById?.('simc-detail-root');
    if (detail) queueMicrotask(() => {
      const thumb = detail.querySelector('[data-simc-detail-talent-thumbnail]');
      if (!thumb) return;
      const observer = new MutationObserver(() => {
        if (thumb.querySelector('svg')) {
          bindTalentTips(thumb, report.spell_catalog);
          observer.disconnect();
        }
      });
      if (thumb.querySelector('svg')) bindTalentTips(thumb, report.spell_catalog);
      else observer.observe(thumb, {childList:true});
    });
    const rows = report.abilities?.length ? report.abilities : list(report.top_abilities);
    const dynamic = list(report.buffs?.dynamic), constant = list(report.buffs?.constant);
    const sequence = list(report.sample_sequence);
    const nav = [['overview','总览与构筑'],['damage','伤害占比',rows.length],['buffs','Buff 占比',dynamic.length+constant.length],
      ['sequence','施法序列',sequence.length],['evidence','完整 SimC 数据',list(report.sections).length]];
    return `<nav class="simc-report-quicknav" aria-label="报告章节">${nav.map(([key,label,n]) =>
      `<a href="#simc-report-section-${key}" data-simc-report-target="simc-report-section-${key}">${label}${n==null?'':' ('+n+')'}</a>`).join('')}</nav>`
      + damageSection(rows) + buffSection(dynamic,constant) + sequenceSection(sequence, report.spell_catalog || {});
  }

  function renderFullReport(report, options = {}) {
    const code = options.talent_build_code || report.talents?.string;
    const tabs = options.build_panels || {};
    const sets = list(report.sections).find(s=>s.key==='results')?.tables?.flatMap(t=>t.rows.flat())
      .filter(c=>c.item_set_id) || [];
    const labels = sets.flatMap(cell => list(cell.set_labels).map((text,i) => [text,cell.set_links?.[i]]));
    const bonuses = (labels.length ? labels : list(report.talents?.set_bonuses).map(text=>[text])).map(([text,id]) => {
      const entry = report.spell_catalog?.['id:'+id];
      if (!entry) return chip(text);
      const pieces = text.match(/\((\d+)pc\)$/i)?.[1];
      let name = /（\d+件）$/.test(text) ? text : entry.name || text;
      if (pieces && !/件/.test(name)) {
        name = name.replace(/Warrior Fury ([\d.]+) Class Set/i,'狂怒战士 $1 套装')
          .replace(/(?:\s*\(?\d+pc\)?)+$/i,'') + '（' + pieces + '件）';
      }
      return identity({...entry,spell_id:id,name,name_en:text});
    }).join('');
    const build = `<div class="sr-loadout">
      <div class="sr-tools" role="tablist" aria-label="本次模拟构筑">
        <button id="sr-tree-tab" role="tab" aria-controls="sr-tree" aria-selected="true">天赋树</button>
        <button id="sr-gear-tab" role="tab" aria-controls="sr-gear" aria-selected="false" tabindex="-1">装备详情</button>
      </div>
      <div role="tabpanel" id="sr-tree" aria-labelledby="sr-tree-tab">
      ${code ? `<div class="sr-tools">
      <button data-simc-report-copy="${esc(code)}">复制天赋字符串</button>
      <a href="/portal/talents/?version=${options.use_ptr?'ptr':'retail'}&amp;code=${esc(encodeURIComponent(code))}" target="_blank" rel="noopener">打开天赋模拟器 ↗</a>
      ${tabs.trees ? '<button data-sr-zoom aria-pressed="false">放大天赋树</button>' : ''}</div>
      ${tabs.trees ? '<div class="sr-tree-window" tabindex="0" aria-label="天赋树，放大后可横向滚动"><div data-sr-tree></div></div>' : '<p class="sr-muted" role="status">当前分支的天赋资料无法完整还原这份代码。可复制代码或查看下方完整数据中的天赋明细。</p>'}` : '暂无天赋字符串'}</div>
      <div role="tabpanel" id="sr-gear" class="simc-reference" aria-labelledby="sr-gear-tab" hidden>
      ${tabs.equipment ? '' : '未找到可还原的装备配置，请查看下方完整数据。'}</div>
      <div><h3>套装与战斗条件</h3><div class="sr-tags">${bonuses || '未记录套装效果'}</div>
      <p>${show(options.meta?.conditions)}</p><small>${show(options.meta?.targets)} 目标 · ${show(options.meta?.iterations)} 次迭代</small></div></div>`;
    return renderSummary(report,{upperContent:build}) + renderCoreAnalysis(report,options) + renderDetails(report);
  }

  function filterSection(panel, control) {
    if (!panel) return;
    for (const key of ['tab','phase']) {
      if (control.hasAttribute('data-sr-'+key)) panel.querySelectorAll('[data-sr-'+key+']').forEach(b => b.setAttribute('aria-pressed', String(b===control)));
    }
    const tab = panel.querySelector('[data-sr-tab][aria-pressed=true]')?.dataset.srTab;
    panel.querySelectorAll('[data-sr-pane]').forEach(p => { p.hidden = p.dataset.srPane !== tab; });
    const sort = panel.querySelector('[data-sr-sort]');
    if (sort) sort.hidden = tab === 'constant';
    if (sort && sort===control) {
      const body = panel.querySelector('tbody');
      [...body.rows].sort((a,b)=>b.dataset[sort.value]-a.dataset[sort.value]).forEach(r=>body.appendChild(r));
    }
    const phase = panel.querySelector('[data-sr-phase][aria-pressed=true]')?.dataset.srPhase;
    const search = panel.querySelector('[data-sr-search]').value.trim().toLowerCase();
    const type = panel.querySelector('[data-sr-type]')?.value;
    const action = panel.querySelector('[data-sr-action]')?.value;
    const more = panel.querySelector('[data-sr-more]');
    if (more) more.dataset.open = String(more===control && more.dataset.open !== 'true');
    let count=0;
    panel.querySelectorAll('[data-sr-row]').forEach(row => {
      const t = Number(row.dataset.time);
      const match = !row.closest('[data-sr-pane][hidden]') && (!type || row.dataset.type.includes(type)) &&
        (!action || row.dataset.action===action) && (!phase || phase==='all' || (phase==='pre' ? t<0 : t>=0 && t<=Number(phase))) &&
        (!search || (row.textContent+' '+(row.dataset.search || '')).toLowerCase().includes(search));
      if (match) count++;
      row.hidden = !match || (more && more.dataset.open!=='true' && count>40);
    });
    panel.querySelector('[data-sr-empty]').hidden = count>0;
    if (more) {
      more.hidden = count<=40;
      more.textContent = more.dataset.open==='true' ? '收起施法序列' : `展开全部 ${count} 条施法序列`;
    }
  }

  function bindTalentTips(thumb, catalog = {}) {
    const byName = new Map(Object.values(catalog).filter(r=>r.name).map(r=>[r.name,r]));
    thumb.querySelectorAll('.talent-tree-thumbnail-node').forEach(node => {
      const {spellId,nodeName,points} = node.dataset;
      const row = catalog['id:'+spellId] || byName.get(nodeName);
      node.dataset.wowItemTooltipName = (row?.name || nodeName || '天赋')+'（'+points+'点）';
      node.dataset.wowItemTooltip = row?.description || (Number(points)>0 ? '已选择该天赋' : '未选择该天赋');
      node.setAttribute('tabindex','0');
      node.querySelector('title')?.remove();
    });
  }

  function initBuild(root, panels) {
    const tree = root.querySelector('[data-sr-tree]');
    // 仅接收本站数据接口由 Django 模板自动转义的片段，不插入 SimC 原始 HTML。
    if (panels?.equipment) {
      const gear = root.querySelector('#sr-gear');
      gear.innerHTML = '<div class="sr-tools"><input type="search" data-sr-gear-search aria-label="搜索装备" placeholder="装备中文名 / 原名 / ID"></div>' + panels.equipment;
    }
    if (tree && panels?.trees) {
      tree.innerHTML = panels.trees;
      const width = Number(tree.querySelector('[data-stage-width]')?.dataset.stageWidth);
      if (width) tree.style.setProperty('--sr-tree-width',width+'px');
      tree.querySelectorAll('.talent-node-card--tree').forEach(node => {
        const tip = node.querySelector('.talent-node-tooltip');
        const details = Array.from(node.querySelectorAll('[data-option-name]'),
          opt => [opt.dataset.optionName,opt.dataset.optionDesc].filter(Boolean).join(' · '));
        node.dataset.wowItemTooltipName = node.getAttribute('aria-label') || tip?.dataset.tooltipName;
        node.dataset.wowItemTooltip = details.join('\n') || tip?.dataset.tooltipDesc || node.dataset.wowItemTooltipName;
      });
      tree.addEventListener('click', e => {
        if (e.target.closest('.talent-node-card--tree')) e.preventDefault();
      });
      document.dispatchEvent(new Event('simc:reference-updated'));
    }
    const group = root.querySelector('.sr-loadout');
    const tabs = Array.from(group.querySelectorAll('[role="tab"]'));
    function choose(active) {
      tabs.forEach(tab => {
        tab.setAttribute('aria-selected', String(tab === active));
        tab.tabIndex = tab === active ? 0 : -1;
        group.querySelector('#' + tab.getAttribute('aria-controls')).hidden = tab !== active;
      });
      active.focus({preventScroll:true});
      if (active === tabs[0]) document.dispatchEvent(new Event('simc:reference-updated'));
    }
    tabs.forEach(tab => {
      tab.addEventListener('click', () => choose(tab));
      tab.addEventListener('keydown', event => {
        if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
        event.preventDefault();
        choose(event.key === 'Home' ? tabs[0] : event.key === 'End' ? tabs[1] : tabs.find(t => t !== tab));
      });
    });
    group.querySelector('[data-sr-zoom]')?.addEventListener('click', ({currentTarget:button}) => {
      const large = tree.classList.toggle('sr-enlarged');
      button.setAttribute('aria-pressed',String(large));
      button.textContent = large ? '适应宽度' : '放大天赋树';
      document.dispatchEvent(new Event('simc:reference-updated'));
    });
  }

  async function mountRemoteReport(root) {
    root.innerHTML = '<div class="sr-loading" role="status">正在解析模拟报告…</div>';
    try {
      const response = await fetch(root.dataset.reportDataUrl,{credentials:'same-origin'});
      const body = await response.json();
      if (!response.ok || !body.success) throw new Error('报告不可用');
      const data = body.data;
      root.innerHTML = renderFullReport(data.report_summary,data);
      initBuild(root, data.build_panels);
      const score = root.closest('main')?.querySelector('[data-sr-error]');
      if (score) score.textContent = precision(data.report_summary);
    } catch (error) {
      root.innerHTML = `<div class="sr-panel sr-tools" role="alert">暂时无法加载模拟报告。<button data-sr-retry>重试</button><a href="${esc(safeUrl(root.dataset.rawUrl))}">查看原生 SimC 报告 ↗</a></div>`;
    }
  }

  function precision(report) {
    const metrics = tableValueMap(report,'results','DPS');
    return [['误差','DPS Error'],['波动','DPS Range']].filter(([,k])=>metrics.get(k)).map(([name,k])=>name+' '+metrics.get(k)).join(' · ');
  }
  function renderSummary(report, options = {}) {
    const upperContent = typeof options.upperContent === 'string' ? options.upperContent : '';
    const character = report?.character || {};
    const simulation = report?.simulation || {};
    const results = tableValueMap(report, 'results', 'DPS');
    const dps = results.get('DPS') || fallbackDps(report?.dps);
    const metrics = [
      {label: '最终 DPS', value: dps, primary: true},
      {label: 'DPS 误差', value: results.get('DPS Error')},
      {label: 'DPS 波动范围', value: results.get('DPS Range')},
      {label: '每点资源伤害（DPR）', value: results.get('DPR')},
    ];
    const role = [character.class, character.spec].filter(Boolean).join(' / ');
    const raceLevel = [character.race, character.level ? `等级 ${character.level}` : ''].filter(Boolean).join(' / ');
    const facts = [
      ['角色', character.name],
      ['职业 / 专精', role],
      ['种族 / 等级', raceLevel],
      ['战斗时长', simulation.fight_length],
      ['战斗模型', simulation.fight_style],
      ['报告时间', simulation.timestamp],
      ['模拟器版本', report?.simc_version], ['游戏构建', report?.game_build],
    ].filter(([, value]) => value !== undefined && value !== null && value !== '');
    const stats = extractPrimaryStats(report);
    return `<section class="simc-report-result-summary" id="simc-report-section-overview" aria-labelledby="simc-report-result-title">
      <div class="simc-report-result-heading"><span>模拟结论</span><div><h2 id="simc-report-result-title">${esc(character.name ? `${character.name} · 模拟结果` : '模拟结果')}</h2><p>结论来自当前 Run；技能、属性和战斗条件均直接引用 SimC 报告，未解析字段不推算。</p></div></div>
      <div class="simc-report-result-metrics">${metrics.map(metric => `<article class="simc-report-result-metric ${metric.primary ? 'is-primary' : ''}"><span>${esc(metric.label)}</span><strong>${esc(displayValue(metric.value))}</strong></article>`).join('')}</div>
      ${upperContent}
      ${stats.length ? `<div class="simc-report-result-stats"><b>角色属性</b><div>${stats.map(stat => `<span class="sr-stat" data-stat="${esc(stat.name)}"><small>${esc(localizeReportText(stat.name))}</small><strong>${esc(displayValue(stat.value))}</strong>${meter(stat.value)}<small>装备绿字 ${show(report.gear_ratings?.[stat.name.toLowerCase()])}</small></span>`).join('')}</div></div>` : ''}
      ${facts.length ? `<dl class="simc-report-result-facts">${facts.map(([label, value]) => `<div><dt>${esc(label)}</dt><dd>${esc(displayValue(value))}</dd></div>`).join('')}</dl>` : ''}
    </section>`;
  }

  function renderSection(section, index, localizedNames) {
    const key = String(section?.key || `section-${index}`);
    const meta = sectionMeta[key] || {
      title: String(section?.title || key),
      description: '从 SimC 报告安全提取的纯文本数据。',
      open: false,
    };
    const {tables, textBlocks, rows} = sectionFacts(section);
    const sectionId = `simc-report-${key.replace(/[^a-z0-9_-]+/gi, '-')}`;
    const sourceTitle = String(section?.title || '').trim();
    const localizedSourceTitle = localizeReportText(sourceTitle, localizedNames);
    const sourceTitleDisplay = localizedSourceTitle || key;
    return `<details id="${esc(sectionId)}" class="simc-report-section" data-simc-report-key="${esc(key)}" ${meta.open ? 'open' : ''}>
      <summary>
        <span class="simc-report-section-copy"><b>${esc(meta.title)}</b><small>${esc(sourceTitleDisplay)} · ${esc(meta.description)}</small></span>
        <span class="simc-report-section-count">${tables.length ? `${tables.length} 表 · ${rows} 行` : `${textBlocks.length} 个文本块`}</span>
      </summary>
      <div class="simc-report-section-body">
        ${tables.map((table, tableIndex) => renderTable(table, tableIndex, localizedNames)).join('')}
        ${textBlocks.map(renderTextBlock).join('')}
      </div>
    </details>`;
  }

  function renderDetails(report) {
    const sections = Array.isArray(report?.sections) ? report.sections.filter(section => {
      const facts = sectionFacts(section);
      return facts.tables.length || facts.textBlocks.length;
    }) : [];
    const localizedNames = localizedNameMap(report);
    const nav = sections.map((section, index) => {
      const key = String(section?.key || `section-${index}`);
      const meta = sectionMeta[key] || {title: localizeReportText(section?.title || key, localizedNames)};
      const sectionId = `simc-report-${key.replace(/[^a-z0-9_-]+/gi, '-')}`;
      return `<a href="#${esc(sectionId)}" data-simc-report-target="${esc(sectionId)}">${esc(meta.title)}</a>`;
    }).join('');
    return `<details class="simc-report-evidence" id="simc-report-section-evidence">
      <summary><span><b>完整 SimC 数据</b><small>原始数据表、统计分布、APL 执行明细与可复现 Profile；仅在审计时展开。</small></span><strong>${sections.length} 个版块</strong></summary>
      <section class="simc-report-shell">
        <header class="simc-report-header"><div><span class="simc-report-kicker">详细证据</span><h2>原始数据表与 Profile</h2><p>技能与装备优先显示中文，原始配置和动作条件保留原文。</p></div><div class="simc-report-header-actions"><button type="button" data-simc-report-toggle="expand">全部展开</button><button type="button" data-simc-report-toggle="collapse">全部折叠</button></div></header>
        ${nav ? `<nav class="simc-report-nav" aria-label="完整模拟报告版块">${nav}</nav>` : ''}
        <div class="simc-report-sections">${sections.length ? sections.map((section, index) => renderSection(section, index, localizedNames)).join('') : '<section class="simc-report-empty">此 Artifact 尚未生成完整报告投影。</section>'}</div>
      </section>
    </details>`;
  }

  function render(report) {
    return `${renderSummary(report)}${renderDetails(report)}`;
  }

  document.addEventListener('click', event => {
    const control = event.target.closest('[data-sr-tab],[data-sr-phase],[data-sr-more]');
    if (control) {
      event.preventDefault();
      filterSection(control.closest('.sr-panel'),control);
      return;
    }
    const retry = event.target.closest('[data-sr-retry]');
    if (retry) return mountRemoteReport(retry.closest('[data-report-data-url]'));
    const toggle = event.target.closest('[data-simc-report-toggle]');
    if (toggle) {
      const shell = toggle.closest('.simc-report-shell');
      const shouldOpen = toggle.dataset.simcReportToggle === 'expand';
      shell?.querySelectorAll('.simc-report-section').forEach(section => { section.open = shouldOpen; });
      return;
    }

    const copy = event.target.closest('[data-simc-report-copy]');
    if (copy) {
      navigator.clipboard?.writeText(copy.dataset.simcReportCopy || '').then(() => {
        const previous = copy.textContent;
        copy.textContent = '已复制';
        window.setTimeout(() => { copy.textContent = previous; }, 1200);
      });
      return;
    }

    const link = event.target.closest('[data-simc-report-target]');
    if (!link) return;
    const target = document.getElementById(link.dataset.simcReportTarget || '');
    if (!target) return;
    event.preventDefault();
    if (target.tagName === 'DETAILS') target.open = true;
    target.scrollIntoView({behavior: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start'});
  });

  document.addEventListener('input', event => {
    if (event.target.matches('[data-sr-gear-search]')) {
      const key = event.target.value.trim().toLowerCase();
      event.target.closest('#sr-gear').querySelectorAll('.reference-item').forEach(button => {
        const row = button.closest('tr');
        row.hidden = !(row.textContent + ' ' + (button.dataset.search || '')).toLowerCase().includes(key);
      });
    }
    if (event.target.matches('[data-sr-search],[data-sr-type],[data-sr-sort],[data-sr-action]')) {
      filterSection(event.target.closest('.sr-panel'),event.target);
    }
  });
  window.SimcResultReport = Object.freeze({render, renderSummary, renderDetails, renderCoreAnalysis, renderFullReport, mountRemoteReport, precision});
  const header = document.querySelector?.('.portal-header');
  if (header && window.ResizeObserver) {
    new ResizeObserver(() => {
      document.documentElement.style.setProperty('--sr-offset', header.offsetHeight + 'px');
    }).observe(header);
  }
  document.querySelectorAll?.('[data-report-data-url]').forEach(mountRemoteReport);
})();
