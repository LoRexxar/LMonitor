const assert = require('node:assert/strict');
const {skillRenderer} = require('./vm_harness');
const {context, element, elements, target} = skillRenderer();
const payload = {actors: [{class: 'warrior', specialization: 'fury',
    hero_talent_trees: [{id: 60, name_zh: '屠戮者'}], actions: [{
    spell_id: 23881, display_name: '嗜血', variant: {},
        description_zh: '攻击目标并造成伤害。',
        product: {normalized_base_damage: 100, final_normalized_damage: 120,
            final_normalized_damage_by_target: {'2': 180},
            formula_components: [{base_damage: 100, runtime_factors: [1.2], final_damage: 120,
                final_damage_by_target: {'2': 180}}]},
    }]}]};
function render() {
    context.renderSimcSkillDamageSnapshot(payload);
    return element('simc-skill-damage-body').innerHTML;
}
function renderText() {
    return render().replace(/<[^>]+>/g, '');
}
payload.actors[0].global_skill_effects = [{display_name:'激怒', source_spell_ids:[184362],
    description_zh:'提高你造成的伤害。',
    effect_details:[{label:'直接伤害',value_kind:'mastery',normalized_mastery_percent:50},
        {label:'周期伤害',value_kind:'mastery',normalized_mastery_percent:50}],
    runtime_condition:'自身激怒存在时'},
    {display_name:'狂暴姿态',source_spell_ids:[386196],
        effect_details:[{label:'自动攻击伤害',value_kind:'percent',base_value:15}]},
    {display_name:'防御姿态',source_spell_ids:[386208],
        projections:[{kind:'damage_multiplier',value:0.9}],runtime_condition:'防御姿态生效时'}];
// Metadata uses 0 for non-hero talents; these remain visible in either tree.
for (const treeId of ['60', '61']) {
    element('simc-skill-damage-hero-tree').value = treeId;
    for (const unrestricted of [null, 0]) {
        payload.actors[0].actions[0].variant.hero_subtree_id = unrestricted;
        payload.actors[0].global_skill_effects[0].hero_subtree_id = unrestricted;
        assert.match(renderText(), /嗜血/);
        assert.match(element('simc-skill-damage-global-modifiers').innerHTML, /激怒/);
    }
    payload.actors[0].actions[0].variant.hero_subtree_id = Number(treeId);
    assert.match(renderText(), /嗜血/);
    payload.actors[0].actions[0].variant.hero_subtree_id = treeId === '60' ? 61 : 60;
    assert.doesNotMatch(renderText(), /嗜血/);
}
payload.actors[0].actions[0].variant = {};
delete payload.actors[0].global_skill_effects[0].hero_subtree_id;
element('simc-skill-damage-hero-tree').value = '60';
render();
const globalHtml = element('simc-skill-damage-global-modifiers').innerHTML;
// 同倍率的不同来源必须分别显示，来源名称按普通文本转义。
const savedFormula = payload.actors[0].actions[0].product;
payload.actors[0].actions[0].product = {
    normalized_base_damage: 100, final_normalized_damage: 121,
    formula_components: [{base_damage: 100, runtime_factors: [1.1, 1.1], final_damage: 121,
        runtime_factor_sources: [{source_spell_id: 101, source_name: '加成甲'},
            {source_spell_id: 102, source_name: '<加成乙>'}]}],
};
assert.match(renderText(), /100 × 1\.1（加成甲） × 1\.1（&lt;加成乙>）/);
payload.actors[0].actions[0].product = savedFormula;
render();
assert.match(element('simc-skill-damage-body').innerHTML, /data-wow-item-tooltip="攻击目标并造成伤害。"/);
assert.match(globalHtml, /data-wow-item-tooltip="提高你造成的伤害。"/);
assert.match(globalHtml, /全局伤害效果/);
assert.match(globalHtml, /激怒/);
assert.match(globalHtml, /直接伤害 \+50\.00%（精通50%时）/);
assert.match(globalHtml, /周期伤害 \+50\.00%（精通50%时）/);
assert.match(globalHtml, /自动攻击伤害 \+15\.00%/);
assert.match(globalHtml, /-10\.00%/);
assert.doesNotMatch(globalHtml, /共 \d+ 个效果分量|已剔除的全局分量/);
payload.actors[0].global_skill_effects.push({display_name:'配置变化的增伤',source_spell_ids:[999],
    effect_details:[{label:'直接伤害',value_kind:'percent',base_value:10}],
    projections:[{kind:'damage_multiplier_range',minimum:1.1,maximum:1.3}]});
render();
assert.match(element('simc-skill-damage-global-modifiers').innerHTML,/已验证条件下的加成：\+10\.00% 至 \+30\.00%/);
assert.match(element('simc-skill-damage-global-modifiers').innerHTML,/直接伤害 \+10\.00%/);
assert.match(element('simc-skill-damage-global-modifiers').innerHTML,/自身激怒存在时/);
assert.match(element('simc-skill-damage-global-modifiers').innerHTML,/防御姿态生效时/);
payload.actors[0].global_skill_effects.push({display_name:'另一配置的增伤',source_spell_ids:[999],
    projections:[{kind:'damage_multiplier_range',minimum:1.2,maximum:1.4}]});
render();
assert.match(element('simc-skill-damage-global-modifiers').innerHTML,/已验证条件下的加成：\+20\.00% 至 \+40\.00%/);
assert.match(render(), /≈/);
target.dataset.targetCount = '2';
assert.match(render(), /（多目标）/);
const formula = payload.actors[0].actions[0].product.formula_components[0];
formula.final_damage = 0;
assert.match(render(), /公式未完整解析/);
formula.final_damage = 120;
target.dataset.targetCount = '1';
formula.base_damage = 90;
assert.match(render(), /公式未完整解析/);
formula.base_damage = 100;
formula.status = 'incomplete';
assert.match(render(), /公式未完整解析/);
delete formula.status;
const row = payload.actors[0].actions[0];
row.variant = {scenario_tokens: ['buff.whirlwind'], runtime_conditions: [{
    token: 'buff.whirlwind', scope: 'self', spell_id: 85739, name_zh: '旋风斩',
    stacks: 1, stack_values: [1, 2, 3, 4], description_zh: '使后续伤害提高。',
}], talent_name_zh: '测试天赋', talent_description_zh: '强化技能的伤害。'};
assert.match(renderText(), /自身存在 旋风斩 效果时/);
assert.match(render(), /data-wow-item-tooltip="使后续伤害提高。"/);
assert.match(render(), /data-wow-item-tooltip="强化技能的伤害。"/);
assert.doesNotMatch(render(), /自身存在 whirlwind 效果时/);
row.variant.runtime_condition = '点出测试天赋，血量低于35%';
assert.match(renderText(), /点出测试天赋，血量低于35%，自身存在 旋风斩 效果时/);
row.variant.runtime_condition = '点出测试天赋，且自身存在旋风斩效果时';
assert.doesNotMatch(render(), /自身存在旋风斩效果时，自身存在/);
row.variant.runtime_conditions[0].stacks = 3;
assert.match(renderText(), /自身存在旋风斩（3层）效果时/);
assert.doesNotMatch(render(), /自身存在旋风斩（3层）效果时，自身存在/);
row.variant.runtime_condition = '';
assert.match(renderText(), /自身存在 旋风斩（3层） 效果时/);
row.variant.runtime_conditions[0].stacks = 1;
delete row.variant.scenario_tokens;
row.variant.runtime_condition = '点出测试天赋';
assert.match(renderText(), /点出测试天赋，自身存在 旋风斩 效果时/);
row.variant.scenario_tokens = ['buff.whirlwind'];
row.variant.runtime_condition = '';
const singleStack = structuredClone(row);
delete singleStack.variant.runtime_conditions[0].stack_values;
payload.actors[0].actions.push(singleStack);
render();
const filters = element('simc-skill-damage-filter-buffs').innerHTML;
assert.match(filters, /1\/2\/3\/4层等伤害/);
const keys = [...filters.matchAll(/data-condition-key="([^"]+)"/g)].map(match => match[1]);
assert.equal(keys.length, 2);
assert.equal(new Set(keys).size, 2);
assert.match(render(), /旧快照为非暴击值，需重新生成/);

payload.actors[0].actions = [{
    spell_id: 23881, display_name: '普通暴击测试', variant: {},
    product: {damage_metric: 'critical_expectation', normalized_base_damage: 100,
        final_normalized_damage: 120, final_normalized_damage_by_target: {'1': 120, '2': 250},
        formula_components: [{base_damage: 100, runtime_factors: [],
            noncrit_damage: 100, crit_damage: 200, crit_chance: 0.2,
            noncrit_contribution: 80, crit_contribution: 40, final_damage: 120,
            noncrit_damage_by_target: {'2': 150}, final_damage_by_target: {'2': 250},
            noncrit_contribution_by_target: {'2': 90}, crit_contribution_by_target: {'2': 160}}]},
}];
const expectedHtml = render();
assert.match(expectedHtml, /基础期望（含暴击） 120 ≈ 120/);
assert.doesNotMatch(expectedHtml, /80\.00%|20\.00%（暴击）/);
assert.doesNotMatch(expectedHtml, /旧快照|公式未完整解析|证据不完整/);
const criticalRow = structuredClone(payload.actors[0].actions[0]);
criticalRow.display_name = '高暴击伤害测试';
criticalRow.spell_id = 23882;
criticalRow.product.final_normalized_damage = 130;
criticalRow.product.final_normalized_damage_by_target['1'] = 130;
Object.assign(criticalRow.product.formula_components[0], {crit_damage: 250, crit_contribution: 50, final_damage: 130});
payload.actors[0].actions.push(criticalRow);
const sortedHtml = render();
assert.match(sortedHtml, /基础期望（含暴击） 130 ≈ 130/);
assert.ok(sortedHtml.indexOf('高暴击伤害测试') < sortedHtml.indexOf('普通暴击测试'));

target.dataset.targetCount = '2';
const multiHtml = render();
assert.match(multiHtml, /基础期望（含暴击） 166\.666667 × 1\.5（多目标） ≈ 250/);
assert.doesNotMatch(multiHtml, /公式未完整解析|证据不完整/);
criticalRow.product.formula_components[0].crit_contribution_by_target['2'] = 150;
assert.match(render(), /暴击期望证据不完整/);

target.dataset.targetCount = '1';
criticalRow.product.formula_components[0].crit_chance = 0.3;
assert.match(render(), /暴击期望证据不完整/);
console.log('真实渲染函数的基础公式、旧快照提示、暴击期望、排序、多目标与证据一致性断言通过。');
payload.unresolved = [{class: 'monk', specialization: 'windwalker', target_health_percentage: 34,
    action: {name: '触发伤害'}, reason: 'runtime_damage_context_unavailable'}];
render();
assert.match(element('simc-skill-damage-unresolved').innerHTML, /触发伤害/);
assert.match(element('simc-skill-damage-unresolved').innerHTML, /列表不代表完整覆盖/);

// 目标数校验发生在生成筛选项之前，不能只隐藏伤害数值。
payload.actors[0].actions = [{display_name:'横扫验证技能', affected_target_counts:[2,5,10,20],
    variant:{scenario_tokens:['buff.sweeping_strikes'],runtime_conditions:[{
        token:'buff.sweeping_strikes',scope:'self',spell_id:260708,name_zh:'横扫验证状态',stacks:1,
    }]},product:{final_normalized_damage:120,final_normalized_damage_by_target:{'2':180}}}];
target.dataset.targetCount = '1';
assert.doesNotMatch(render(), /横扫验证技能/);
assert.doesNotMatch(element('simc-skill-damage-filter-buffs').innerHTML, /横扫验证状态/);
target.dataset.targetCount = '2';
assert.match(render(), /横扫验证技能/);
assert.match(element('simc-skill-damage-filter-buffs').innerHTML, /横扫验证状态/);
target.dataset.targetCount = '1';
assert.doesNotMatch(render(), /横扫验证技能/);
console.log('仅多目标有效的状态不会出现在单目标伤害行或条件筛选项中。');

// 单目标为零的真实分量，不能从零单目标伤害反推多目标倍率。
payload.actors[0].actions=[{display_name:'副目标分量测试',variant:{},product:{
    damage_metric:'critical_expectation',normalized_base_damage:100,final_normalized_damage:0,
    final_normalized_damage_by_target:{'1':0,'2':120},formula_components:[{
        base_damage:100,runtime_factors:[0],noncrit_damage:0,crit_damage:0,crit_chance:0.2,
        noncrit_contribution:0,crit_contribution:0,final_damage:0,
        noncrit_damage_by_target:{'2':100},noncrit_contribution_by_target:{'2':80},
        crit_contribution_by_target:{'2':40},final_damage_by_target:{'2':120},
    }],
}}];
target.dataset.targetCount='2';
assert.match(render(),/多目标期望分量 120/);
assert.doesNotMatch(render(),/公式未完整解析|暴击期望证据不完整/);
target.dataset.targetCount='1';
assert.doesNotMatch(render(),/多目标分量|公式未完整解析|暴击期望证据不完整/);
payload.actors[0].actions[0].product.formula_components[0].status='incomplete';
target.dataset.targetCount='2';
assert.match(render(),/公式未完整解析/);
console.log('零单目标分量的多目标公式按实算值列示，并保留真正的证据缺失提示。');

// 无额外增伤场景时，替换技能的施法前提仍须显示并参与筛选。
payload.actors[0].actions = [{display_name:'浴血奋战验证', variant:{
    talent_id:119139, talent_name_zh:'替换天赋', scenario_tokens:[],
    runtime_conditions:[{token:'buff.recklessness',scope:'self',spell_id:1719,name_zh:'鲁莽',stacks:1}],
}, product:{final_normalized_damage:120, final_normalized_damage_by_target:{'1':120,'2':120}}}];
target.dataset.targetCount='1';
assert.match(render(), /浴血奋战验证/);
assert.match(renderText(), /自身存在 鲁莽 效果时/);
assert.match(element('simc-skill-damage-filter-buffs').innerHTML, /自身：鲁莽/);
console.log('替换技能的施法前提在无额外增伤场景时仍正确显示。');

payload.actors[0].actions = [{spell_id: 49998, display_name: '灵界打击', variant: {
    talent_id: 273947, talent_name: 'Hemostasis', talent_name_zh: '鲜血禁闭',
    runtime_condition: '点出Hemostasis天赋，且血量低于35%',
    runtime_condition_display: '点出鲜血禁闭天赋，且血量低于35%',
    runtime_conditions: [{token: 'buff.hemostasis', spell_id: 273947, scope: 'self', name_zh: '鲜血禁闭', stacks: 2}],
}, product: {final_normalized_damage: 122, formula_components: [{base_damage: 100, runtime_factors: [1.22],
    runtime_factor_sources: [{source_spell_id: 273947, source_name: 'Hemostasis', display_name: '鲜血禁闭'}],
    final_damage: 122, armor_multiplier: 1}]}}];
assert.match(renderText(), /点出鲜血禁闭天赋，且血量低于35%/);
assert.match(renderText(), /自身存在 鲜血禁闭（2层） 效果时/);
assert.match(renderText(), /100 × 1\.22（鲜血禁闭） ≈ 122/);
assert.doesNotMatch(renderText(), /Hemostasis|buff\.hemostasis/);

// 索引首屏没有 actor payload 时，英雄天赋仍必须可选。
const loadedActors = payload.actors;
payload.actors = [];
payload.actor_index = [{class_name: 'warrior', specialization: 'fury', hero_talent_trees: [
    {id: 60, name_zh: '屠戮者'}, {id: 61, name_zh: '山丘领主'},
]}];
element('simc-skill-damage-hero-tree').value = '';
render();
assert.match(element('simc-skill-damage-spec').innerHTML, /value="warrior:fury"/);
assert.match(element('simc-skill-damage-hero-tree').innerHTML, /屠戮者/);
assert.match(element('simc-skill-damage-hero-tree').innerHTML, /山丘领主/);
payload.actors = loadedActors;
console.log('索引首屏也能加载英雄天赋选择项。');

// 来源链直接消费后端标签：不同 proc 的同 SpellID / 数值不能合并。
const procProduct = {final_normalized_damage:120, final_normalized_damage_by_target:{'1':120,'2':240}};
payload.actors[0].actions = ['碎甲猛击', '斩杀', '雷霆轰击'].map((name, index) => ({
    token:`native_proc_${index}`, spell_id:435791, display_name:'闪电打击', variant:{},
    source_context:{relation:'reporting_parent', status:'resolved', display_label:`报告来源：${name} → 闪电打击`},
    product:structuredClone(procProduct),
}));
element('simc-skill-damage-hero-tree').value='60';
target.dataset.targetCount='1';
const sourcesHtml = render();
assert.equal((sourcesHtml.match(/技能 ID：435791/g) || []).length, 3);
for (const name of ['碎甲猛击', '斩杀', '雷霆轰击']) assert.match(sourcesHtml, new RegExp(`报告来源：${name} → 闪电打击`));
payload.actors[0].actions[0].source_context.display_label = '报告来源：<img src=x onerror="bad()">';
assert.match(render(), /报告来源：&lt;img/);
assert.doesNotMatch(render(), /<img src=x/);
const legacy = {display_name:'旧技能', spell_id:1, parent_token:'unknown_execute'};
assert.doesNotMatch(context.renderSimcSkillIdentity(legacy), /斩杀|触发/);
assert.doesNotMatch(context.renderSimcSkillIdentity(legacy), /unknown_execute/);
legacy.source_context = {display_label:'报告来源：unknown_execute（来源未解析）'};
assert.match(context.renderSimcSkillIdentity(legacy), /来源未解析/);
console.log('不同来源 proc 保留全部行并渲染转义后的后端来源链。');
payload.actors[0].actions[0].variant.activation_context = {
    display_label:'技能解锁：肆意放纵（前置天赋固定）', description:'固定天赋前提：<已核对>',
};
assert.doesNotMatch(render(), /技能解锁：肆意放纵|固定天赋前提/);
payload.actors[0].actions[0].variant.related_talents = [{trait_entry_id:119139,name_zh:'肆意放纵',
    evidence:[{kind:'native_action_unlock',skill_spell_id:payload.actors[0].actions[0].spell_id}]}];
assert.match(render(), /技能解锁：肆意放纵/);
assert.doesNotMatch(render(), /前置天赋固定/);
payload.actors[0].global_skill_effects = [{display_name:'测试全局效果',
    runtime_condition:'全局增伤分量在职业初始化前排除；生效条件不改变作用域分类；倍率随天赋等级变化；仅战斗中',
    effect_details:[{label:'直接伤害',value_kind:'percent',base_value:15}]}];
render();
const conciseGlobalHtml = element('simc-skill-damage-global-modifiers').innerHTML;
assert.doesNotMatch(conciseGlobalHtml, /职业初始化前排除|作用域分类|倍率随天赋等级变化|列出影响全技能|不重复叠乘/);
assert.match(conciseGlobalHtml, /仅战斗中/);
assert.match(conciseGlobalHtml, /直接伤害 \+15\.00%/);
assert.doesNotMatch(render(), /固定天赋前提：/);

// 唯一 effects 由服务端负责；类别效果保留单位和条件，不另画同值 projection。
payload.actors[0].global_skill_effects = [{display_name:'类别效果',
    effect_details:[{label:'自动攻击伤害', value_kind:'percent', base_value:15},
        {label:'暴击率',value_kind:'percentage_points',base_value:3},
        {label:'未解析类别',value_kind:'unknown'}],
    projections:[{kind:'damage_multiplier',value:1.15}],
    runtime_condition:'仅战斗中', runtime_conditions:[{token:'buff.test',name_zh:'测试状态',stacks:2}],
}, {display_name:'未解析效果', value_status:'unresolved',
    value_status_label:'数值未解析：等待同构建证据 <missing>'}];
render();
const categoryHtml = element('simc-skill-damage-global-modifiers').innerHTML;
assert.match(categoryHtml, /自动攻击伤害 \+15\.00%/);
assert.match(categoryHtml, /暴击率 \+3（百分点）/);
assert.match(categoryHtml, /未解析类别 数值未解析/);
assert.doesNotMatch(categoryHtml, /1\.15×|基础加成：|>全局伤害</);
assert.match(categoryHtml, /仅战斗中/);
assert.match(categoryHtml, /测试状态（2层）/);
assert.match(categoryHtml, /数值未解析：等待同构建证据 &lt;missing>/);
payload.actors[0].global_skill_effects[0].runtime_condition = '启用 buff.test';
render();
const localizedGlobalHtml = element('simc-skill-damage-global-modifiers').innerHTML;
assert.doesNotMatch(localizedGlobalHtml, /buff\.test/);
assert.match(localizedGlobalHtml, /自身存在/);
assert.match(localizedGlobalHtml, /测试状态（2层）/);
// 即使收到重复事实也不由 UI 静默删除；后端负责唯一化。
payload.actors[0].global_skill_effects.push(structuredClone(payload.actors[0].global_skill_effects[0]));
render();
assert.equal((element('simc-skill-damage-global-modifiers').innerHTML.match(/>类别效果（2层）</g) || []).length, 2);
console.log('全局卡优先类别明细、保留条件/单位，缺值诚实降级且无前端去重。');

// 物理护甲独立显示，不能藏入基础值或暴击期望，也不能给旧数据补造 30%。
payload.actors[0].actions = [{spell_id:1, display_name:'护甲测试', variant:{}, product:{
    damage_metric:'critical_expectation', normalized_base_damage:100,
    final_normalized_damage:84, final_normalized_damage_by_target:{'1':84,'2':168},
    formula_components:[{base_damage:100, runtime_factors:[], armor_multiplier:0.7,
        noncrit_damage:70, crit_damage:140, crit_chance:0.2,
        noncrit_contribution:56, crit_contribution:28, final_damage:84,
        noncrit_damage_by_target:{'1':70,'2':140}, crit_damage_by_target:{'1':140,'2':280},
        noncrit_contribution_by_target:{'1':56,'2':112}, crit_contribution_by_target:{'1':28,'2':56},
        final_damage_by_target:{'1':84,'2':168}}],
}}];
target.dataset.targetCount='1';
assert.match(renderText(), /基础期望（含暴击） 120 × 0\.7（护甲） ≈ 84/);
assert.doesNotMatch(renderText(), /公式未完整解析|未计护甲/);
target.dataset.targetCount='2';
assert.match(renderText(), /× 0\.7（护甲） × 2（多目标） ≈ 168/);
assert.doesNotMatch(renderText(), /公式未完整解析/);
delete payload.actors[0].actions[0].product.formula_components[0].armor_multiplier;
assert.match(renderText(), /旧版数据，未计护甲/);
console.log('护甲因子、单目标与多目标公式以及旧版数据提示通过。');

// 多段先折入各自暴击期望，再按相同来源的倍率分组相加。
function expectationComponent(base, chance, critMultiplier, factors = [], sources = []) {
    const hit = factors.reduce((value, factor) => value * factor, base);
    const critical = hit * critMultiplier;
    return {base_damage: base, runtime_factors: factors, runtime_factor_sources: sources,
        armor_multiplier: 1, noncrit_damage: hit, crit_damage: critical, crit_chance: chance,
        noncrit_contribution: hit * (1 - chance), crit_contribution: critical * chance,
        final_damage: hit * (1 - chance) + critical * chance};
}
function setExpectationComponents(components) {
    payload.actors[0].actions = [{spell_id: 1, display_name: '多段期望', variant: {}, product: {
        damage_metric: 'critical_expectation',
        normalized_base_damage: components.reduce((sum, component) => sum + component.base_damage, 0),
        final_normalized_damage: components.reduce((sum, component) => sum + component.final_damage, 0),
        formula_components: components,
    }}];
    target.dataset.targetCount = '1';
}
setExpectationComponents([
    expectationComponent(1988.3682, 0.2, 2.04),
    expectationComponent(994.1841, 0.2, 2.04),
]);
assert.match(renderText(), /基础期望（含暴击） 3602\.923178 ≈ 3602\.923178/);
assert.match(renderText(), /基础归一化伤害：2982\.5523含暴击、暴伤的基础期望：3602\.923178/);
assert.doesNotMatch(renderText(), /80\.00%|20\.00%（暴击）|证据不完整|公式未完整解析/);
const sources = [{source_spell_id: 101, source_name: '加成甲'},
    {source_spell_id: 102, source_name: '<加成乙>'}];
setExpectationComponents([
    expectationComponent(100, 0.2, 2, [1.1, 1.1], sources),
    expectationComponent(50, 0.4, 2.5, [1.1, 1.1], sources),
]);
assert.match(renderText(), /基础归一化伤害：150含暴击、暴伤的基础期望：200/);
assert.match(renderText(), /基础期望（含暴击） 200 × 1\.1（加成甲） × 1\.1（&lt;加成乙>） ≈ 242/);
assert.doesNotMatch(render(), /伤害期望：|text-indigo-900/);
assert.doesNotMatch(renderText(), /× 1\.21|公式未完整解析|证据不完整/);
// 数值相同而来源不同的天赋，以及不同倍率，均不能提取成共同乘数。
setExpectationComponents([
    expectationComponent(100, 0.2, 2, [1.1], [sources[0]]),
    expectationComponent(50, 0.2, 2, [1.1], [sources[1]]),
    expectationComponent(50, 0.2, 2, [1.2]),
]);
assert.match(renderText(), /\(基础期望（含暴击） 120 × 1\.1（加成甲）\) \+ \(基础期望（含暴击） 60 × 1\.1（&lt;加成乙>）\) \+ \(基础期望（含暴击） 60 × 1\.2\) ≈ 270/);
setExpectationComponents([expectationComponent(100, 0, 2), expectationComponent(50, 1, 2.5)]);
assert.match(renderText(), /基础期望（含暴击） 225 ≈ 225/);
payload.actors[0].actions[0].product.final_normalized_damage = 226;
assert.match(renderText(), /暴击期望证据不完整/);
assert.match(renderText(), /含暴击、暴伤的基础期望：未解析/);
assert.doesNotMatch(renderText(), /伤害期望：/);
setExpectationComponents([expectationComponent(100, 0.2, 2, [0])]);
assert.match(renderText(), /基础期望（含暴击） 100 × 0 ≈ 0/);
assert.match(renderText(), /含暴击、暴伤的基础期望：未解析/);
assert.doesNotMatch(renderText(), /NaN|Infinity|公式未完整解析|证据不完整/);
console.log('多段暴击基础期望、独立天赋倍率、不同来源分组及零伤害边界通过。');

// PTR 71269 的名称可用时，缺失或损坏的说明不影响行、条件及伤害数值。
payload.actors[0].actions = [{
    token: 'lava_lash', spell_id: 60103, display_name: '熔岩猛击',
    variant: {runtime_conditions: [
        {token: 'buff.drunk', scope: 'self', spell_id: 103164, name_zh: '醉鬼', description_zh: '醉饮抢来的蜜风果酒。'},
        {token: 'buff.wind_shear', scope: 'self', spell_id: 115356, name_zh: '风切'},
    ]},
    product: {final_normalized_damage: 61},
}, {
    token: 'unholy_aura', spell_id: 1268917, display_name: '邪恶光环',
    description_zh: '2pelldesc377440',
    product: {final_normalized_damage: 126},
}];
payload.actors[0].global_skill_effects = [{display_name: '升腾', source_spell_ids: [114051],
    projections: [{kind: 'damage_multiplier', value: 1.2}]}];
const originalActions = structuredClone(payload.actors[0].actions);
const ptrTooltips = render();
assert.match(ptrTooltips, /<span>熔岩猛击<\/span>.*技能 ID：60103/);
assert.match(ptrTooltips, /<span>邪恶光环<\/span>.*技能 ID：1268917/);
assert.match(ptrTooltips, /data-wow-item-tooltip="醉饮抢来的蜜风果酒。"[^>]*>醉鬼/);
assert.match(ptrTooltips, /自身存在 风切 效果时/);
assert.doesNotMatch(ptrTooltips, /2pelldesc377440|data-wow-item-tooltip-name="风切"/);
assert.match(element('simc-skill-damage-filter-buffs').innerHTML, /data-wow-item-tooltip="醉饮抢来的蜜风果酒。"/);
assert.doesNotMatch(element('simc-skill-damage-filter-buffs').innerHTML, /data-wow-item-tooltip-name="自身：风切"/);
const ascendance = element('simc-skill-damage-global-modifiers').innerHTML;
assert.match(ascendance, /升腾/);
assert.match(ascendance, /1\.2×/);
assert.doesNotMatch(ascendance, /data-wow-item-tooltip/);
assert.match(renderText(), /126/);
assert.deepEqual(payload.actors[0].actions, originalActions);
assert.equal(context.renderSimcTooltipAttrs('邪恶光环', '$spelldesc377440'), '');
assert.match(context.renderSimcTooltipAttrs('邪恶光环', '2pelldesc377440', '有效说明'), /data-wow-item-tooltip="有效说明"/);
payload.actors[0].actions[0].variant.runtime_conditions = [];
render();
assert.match(element('simc-skill-damage-filter-buffs').innerHTML, /当前列表没有状态效果条件/);
