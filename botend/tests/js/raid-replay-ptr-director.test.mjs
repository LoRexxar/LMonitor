import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { gunzipSync } from 'node:zlib';
import { readFileSync } from 'node:fs';

const directorSrc = readFileSync(
  new URL('../../../static/portal/raid3d/ptr/director.js', import.meta.url),
  'utf8',
);
const demo2903Src = readFileSync(
  new URL('../../../static/portal/raid3d/ptr/demo-2903.js', import.meta.url),
  'utf8',
);
const demoHelpersSrc = readFileSync(
  new URL('../../../static/portal/raid3d/ptr/demo-helpers.js', import.meta.url),
  'utf8',
);
const demoHelpersUrl = 'data:text/javascript;base64,' + Buffer.from(demoHelpersSrc).toString('base64');
async function loadDemoModule(name) {
  const src = readFileSync(new URL(`../../../static/portal/raid3d/ptr/${name}`, import.meta.url), 'utf8')
    .replaceAll('./demo-helpers.js?v=3', demoHelpersUrl)
    .replaceAll('./demo-helpers.js?v=2', demoHelpersUrl);
  return import('data:text/javascript;base64,' + Buffer.from(src).toString('base64'));
}
const { build2903DemoData, compute2903DemoCamera } = await import(
  'data:text/javascript;base64,' + Buffer.from(demo2903Src).toString('base64')
);
const { build2902DemoData, compute2902DemoCamera } = await loadDemoModule('demo-2902.js');
const { build2904DemoData, compute2904DemoCamera } = await loadDemoModule('demo-2904.js');
const { build2905DemoData, compute2905DemoCamera } = await loadDemoModule('demo-2905.js');
const { build2906DemoData, compute2906DemoCamera } = await loadDemoModule('demo-2906.js');
const { build2907DemoData, compute2907DemoCamera } = await loadDemoModule('demo-2907.js');
const { build2908DemoData, compute2908DemoCamera } = await loadDemoModule('demo-2908.js');
const { build2909DemoData, compute2909DemoCamera } = await loadDemoModule('demo-2909.js');
const { build2910DemoData, compute2910DemoCamera } = await loadDemoModule('demo-2910.js');
const { build3379DemoData, compute3379DemoCamera } = await loadDemoModule('demo-3379.js');
const { build3513DemoData, compute3513DemoCamera } = await loadDemoModule('demo-3513.js');
const { build41DemoData, compute41DemoCamera } = await loadDemoModule('demo-41.js');
const { build50DemoData, compute50DemoCamera } = await loadDemoModule('demo-50.js');
const { build59DemoData, compute59DemoCamera } = await loadDemoModule('demo-59.js');
const { build64DemoData, compute64DemoCamera } = await loadDemoModule('demo-64.js');
const { build69DemoData, compute69DemoCamera } = await loadDemoModule('demo-69.js');
const { build71DemoData, compute71DemoCamera } = await loadDemoModule('demo-71.js');
const { build77DemoData, compute77DemoCamera } = await loadDemoModule('demo-77.js');
const { build78DemoData, compute78DemoCamera } = await loadDemoModule('demo-78.js');
const {
  activeNoteAt,
  activeSubtitle,
  buildMechanicCard,
  buildTransitionInfo,
  computeAutoDirectorView,
  computeRaidFrameState,
  isRedundantHudNote,
  resolve2903RealmState,
  resolveBattleTime,
  resolveBossActionState,
  resolveChapterWindow,
  resolveSimChoreography,
  splitNarrationClauses,
  syntheticCastAt,
} = await import('data:text/javascript;base64,' + Buffer.from(directorSrc).toString('base64'));

const catalogPath = new URL('../../../botend/data/raid_replays.json', import.meta.url);
const binDir = new URL('../../../static/portal/raid3d/ptr/', import.meta.url);
const catalog = JSON.parse(readFileSync(catalogPath, 'utf8'));

function loadPtrBosses() {
  const list = [];
  for (const group of catalog) {
    if (!['worldcore', 'gearhold'].includes(group.raid)) continue;
    const diffCode = group.difficulty === 'mythic' ? (group.raid === 'gearhold' ? 233 : 16) : 15;
    for (const boss of group.bosses) {
      const binFile = `${boss.k}-${diffCode}.bin`;
      const pack = JSON.parse(gunzipSync(readFileSync(new URL(binFile, binDir))));
      list.push({ group, boss, binFile, pack });
    }
  }
  return list;
}

const ptrBosses = loadPtrBosses();

test('全部 18 个 12.2 首领（197 章）教学时间轴单遍严格单调、扩展章锁紧核心窗口循环慢放演示、无句中瞬移', () => {
  assert.equal(ptrBosses.length, 18);
  let totalChapters = 0;
  let liveChapters = 0;
  let loopedChapters = 0;
  let maxRate = 0;
  let maxDesyncSec = 0;

  for (const { boss, binFile, pack } of ptrBosses) {
    assert.equal(boss.rows.length, pack.rows.length, `${binFile} 章节数不一致`);
    for (let i = 0; i < boss.rows.length; i++) {
      totalChapters++;
      const row = boss.rows[i];
      const packRow = pack.rows[i];
      const win = resolveChapterWindow(row, packRow, pack, i);
      if ((win.loops || 1) > 1) loopedChapters++;

      // 采样验证：单遍内严格单调递增、仅在循环切换遍次时归零复播、绝不跑出当前机制核心窗口
      let prevMs = -Infinity;
      let prevLoop = 1;
      const spanSec = Math.max(0.01, row.b - row.a - 0.002);
      for (let step = 0; step <= 48; step++) {
        const mediaTime = row.a + (spanSec * step) / 48;
        const resolved = resolveBattleTime(pack, boss, 0, i, mediaTime);
        assert.equal(resolved.idx, i, `${binFile}[${i}] step=${step}`);
        assert.ok(resolved.tMs >= win.winLo - 1 && resolved.tMs <= win.winHi + 1,
          `${binFile}[${i}] 超出机制核心窗口: ${resolved.tMs} not in [${win.winLo}, ${win.winHi}]`);
        if (resolved.loopIndex === prevLoop) {
          assert.ok(resolved.tMs >= prevMs - 1e-6, `${binFile}[${i}] 同遍倒退: ${prevMs} -> ${resolved.tMs}`);
          if (step > 0) {
            const jumpMs = resolved.tMs - prevMs;
            assert.ok(jumpMs < 2500, `${binFile}[${i}] 发生句中瞬移 (${jumpMs.toFixed(0)}ms)`);
          }
        } else {
          assert.equal(resolved.loopIndex, prevLoop + 1, `${binFile}[${i}] 循环遍次跳变异常`);
        }
        prevMs = resolved.tMs;
        prevLoop = resolved.loopIndex;
      }

      if (win.kind === '实战') {
        liveChapters++;
        maxRate = Math.max(maxRate, win.rateBefore, win.rateAfter);
        // 杜绝旧版 2.36x 极速快进
        assert.ok(win.rateAfter <= 1.45, `${binFile}[${i}] 后段速度过高: ${win.rateAfter.toFixed(2)}x`);

        // 单遍短章验证关键出手/锚点落在旁白亮点附近
        const anchor = packRow.出手 ?? packRow.锚点;
        if ((win.loops || 1) === 1 && anchor && anchor >= win.spanLo && anchor <= win.spanHi) {
          const cueMediaTime = row.a + win.cueFrac * (row.b - row.a);
          const atCue = resolveBattleTime(pack, boss, 0, i, cueMediaTime);
          const desyncSec = Math.abs(atCue.tMs - anchor) / 1000;
          maxDesyncSec = Math.max(maxDesyncSec, desyncSec);
          assert.ok(desyncSec <= 0.35, `${binFile}[${i}] 亮点处错位 ${desyncSec.toFixed(2)}s`);
        }
      }
    }
  }

  assert.equal(totalChapters, 197);
  assert.equal(liveChapters, 134);
  assert.ok(loopedChapters >= 14, `2903 扩展因果章应启用多遍循环慢放演示，实际=${loopedChapters}`);
  assert.ok(maxRate <= 1.45, `异常高倍速: ${maxRate.toFixed(2)}x`);
  assert.ok(maxDesyncSec <= 0.35, `亮点最大错位过大: ${maxDesyncSec.toFixed(2)}s`);
});

test('18 个 .bin 全部携带 duration，2902 回填战术提示且不含旧像素色块词', () => {
  for (const { binFile, pack } of ptrBosses) {
    if (pack.实战) {
      assert.ok(Number.isFinite(pack.实战.duration) && pack.实战.duration > 0, `${binFile} 缺实战 duration`);
      assert.ok(Array.isArray(pack.实战.notes) && pack.实战.notes.length > 0, `${binFile} 缺实战 notes`);
    }
    if (pack.推演) {
      assert.ok(Number.isFinite(pack.推演.duration) && pack.推演.duration > 0, `${binFile} 缺推演 duration`);
      assert.ok(Array.isArray(pack.推演.notes) && pack.推演.notes.length > 0, `${binFile} 缺推演 notes`);
    }
  }

  for (const key of ['2902-15.bin', '2902-16.bin']) {
    const entry = ptrBosses.find(item => item.binFile === key);
    const allText = entry.pack.实战.notes.map(n => `${n[2]} ${n[3]}`).join('\n');
    assert.ok(!allText.includes('金色棱晶'), `${key} notes 残留金色棱晶`);
    assert.ok(!allText.includes('红标'), `${key} notes 残留红标`);
    const sample = activeNoteAt(entry.pack.实战, entry.pack.实战.notes[0][0] + 200);
    assert.ok(sample && sample.title && sample.alpha > 0);
  }
});

test('字幕按 say 分句滚动且绝不复读技能名；推演章节产出模拟读条；跨模式与大跳产出过渡提示', () => {
  let simSwitchCount = 0;
  let bigSkipCount = 0;

  for (const { boss, binFile, pack } of ptrBosses) {
    for (let i = 0; i < boss.rows.length; i++) {
      const row = boss.rows[i];
      const clauses = splitNarrationClauses(row.say);
      assert.ok(clauses.length >= 1, `${binFile}[${i}] 字幕为空`);
      const firstSub = activeSubtitle(row, 0.1);
      const lastSub = activeSubtitle(row, 0.9);
      assert.ok(firstSub?.text && lastSub?.text);
      assert.notEqual(firstSub.text, `${row.skill} · ${row.skill}`);

      const trans = buildTransitionInfo(pack, boss, i);
      if (trans?.type === 'mode-sim') simSwitchCount++;
      if (trans?.type === 'skip') bigSkipCount++;

      const win = resolveChapterWindow(row, pack.rows[i], pack, i);
      if (win.kind === '推演') {
        const castMid = syntheticCastAt('推演', row, 0.4);
        assert.ok(castMid && castMid.name === row.skill && castMid.pct > 0 && castMid.pct < 1);
        assert.equal(syntheticCastAt('推演', row, 0.95), null);
      }
    }
  }

  // 4 个史诗首领（2904/2905/2906/2908-16）均在中途切入推演
  assert.equal(simSwitchCount, 4);
  assert.ok(bigSkipCount >= 50, `预期大量跨段快进提示，实际=${bigSkipCount}`);
});

test('自动导播镜头输出有界坐标并正确聚焦 2905 炮桥与活跃点名', () => {
  const b2905 = ptrBosses.find(item => item.binFile === '2905-15.bin');
  const readyAt = b2905.pack.实战.ready[0][0] + 500;
  const viewBridge = computeAutoDirectorView({
    D: b2905.pack.实战,
    kind: '实战',
    tMs: readyAt,
    poses: [{ x: 0, z: 0 }],
    npcGroups: [],
    radius: b2905.pack.实战.map.radius,
  });
  assert.ok(viewBridge.yaw > 0.5, '2905 炮桥阶段应自动偏转机位以展示炮桥');
  assert.ok(viewBridge.dist >= 68);

  const b2909 = ptrBosses.find(item => item.binFile === '2909-15.bin');
  const viewSim = computeAutoDirectorView({
    D: b2909.pack.推演,
    kind: '推演',
    tMs: 604000,
    poses: [{ x: 0, z: -12 }],
    npcGroups: [],
    radius: b2909.pack.推演.map.radius,
  });
  assert.ok(viewSim.dist >= 42 && viewSim.dist <= 58);
});

test('全部 18 个 12.2 首领具备阶段连讲分组、因果讲稿与提示牌同步，且清除像素词与误导表述', () => {
  const bannedPhrases = [
    '金色棱晶', '金色标记', '红色标记', '约好出口',
    '没有击杀录像', '没有实战录像', '施法记录不全', '这是手册推演', '以下按手册推演',
  ];
  let phaseBannerCount = 0;

  for (const { boss, binFile, pack } of ptrBosses) {
    assert.ok(Array.isArray(boss.cycles) && boss.cycles.length >= 2 && boss.cycles.length <= 5,
      `${binFile} 阶段数应为 2..5，实际=${boss.cycles?.length}`);
    const expectedCycles = [];
    const seenSay = new Set();
    boss.rows.forEach((row, i) => {
      if (i === 0 || boss.rows[i - 1].phase !== row.phase) expectedCycles.push(i);
      assert.equal(row.cycle, expectedCycles.length - 1, `${binFile}[${i}] cycle 不一致`);
      assert.notEqual(row.tip, row.skill, `${binFile}[${i}] tip 不应与 skill 复读`);
      assert.ok(!seenSay.has(row.say), `${binFile}[${i}] 同首领讲稿逐字重复: ${row.say}`);
      seenSay.add(row.say);
      for (const bad of bannedPhrases) {
        assert.ok(!row.say.includes(bad), `${binFile}[${i}] 讲稿残留禁用词「${bad}」`);
        assert.ok(!row.tip.includes(bad), `${binFile}[${i}] tip 残留禁用词「${bad}」`);
      }
      if (i > 0 && boss.rows[i - 1].phase !== row.phase) {
        const trans = buildTransitionInfo(pack, boss, i);
        assert.ok(trans && (trans.type === 'phase' || trans.badge.includes('阶段切换')),
          `${binFile}[${i}] 切阶段未产出阶段切换横幅`);
        phaseBannerCount++;
      }
    });
    assert.deepEqual(boss.cycles, expectedCycles, `${binFile} cycles 索引与 phase 边界不匹配`);
  }
  assert.ok(phaseBannerCount >= 30, `阶段切换横幅数量不足: ${phaseBannerCount}`);

  // 2903 因果与提示牌专项验证：明示 30% 转阶段、虚空淬炼四倍易伤、三段因果链与 .bin 提示牌同步
  for (const binName of ['2903-15.bin', '2903-16.bin']) {
    const b2903 = ptrBosses.find(item => item.binFile === binName);
    const full2903 = b2903.boss.rows.map(r => `${r.phase} ${r.tip} ${r.say}`).join('\n');
    assert.ok(full2903.includes('虚空淬炼') && full2903.includes('四百'), `${binName} 缺少虚空淬炼四百易伤因果`);
    assert.ok(full2903.includes('30%') && full2903.includes('百分之三十'), `${binName} 缺少 30% 血量转阶段条件`);
    for (const row of b2903.boss.rows) {
      assert.ok(Array.isArray(row.logic) && row.logic.length === 3 && row.logic.every(s => s.length >= 15),
        `${binName} 缺少完整三段因果链 logic`);
      assert.equal(activeSubtitle(row, 0.1).stepTag, '机制');
      assert.equal(activeSubtitle(row, 0.5).stepTag, '因果');
      assert.equal(activeSubtitle(row, 0.85).stepTag, '应对');
    }
    const noteCh0 = activeNoteAt(b2903.pack.实战, 13000);
    const noteCh2 = activeNoteAt(b2903.pack.实战, 53000);
    assert.ok(noteCh0?.title.includes('一组进笼'), `${binName} ch[0] 提示牌未同步: ${noteCh0?.title}`);
    assert.ok(noteCh2?.title.includes('二组轮换'), `${binName} ch[2] 提示牌未同步: ${noteCh2?.title}`);
    assert.ok(!noteCh0.detail.includes('确认轮换'), `${binName} ch[0] 仍残留末章被覆盖的提示牌`);
  }
});

test('全部 7 个含推演的首领（63 推演章）均触发首领施法编排并匹配 2909/2910/史诗补全 3D 演出道具', () => {
  let simBossCount = 0;
  let simChapterCount = 0;
  let propChapterCount = 0;

  for (const { binFile, pack } of ptrBosses) {
    if (!pack.推演) continue;
    simBossCount++;
    const D = pack.推演;
    for (const [a, b, skill] of D.chapters) {
      simChapterCount++;
      const mid = resolveSimChoreography(D, a + (b - a) * 0.45);
      assert.ok(mid && mid.active && mid.bossCasting, `${binFile} ${skill} 施法中段未触发 bossCasting`);
      const end = resolveSimChoreography(D, a + (b - a) * 0.85);
      assert.ok(end && end.active && !end.bossCasting && end.bossImpact, `${binFile} ${skill} 结算段编排不符`);
      if (mid.props.length > 0) propChapterCount++;
    }
  }

  assert.equal(simBossCount, 7);
  assert.equal(simChapterCount, 63);
  assert.ok(propChapterCount >= 38, `推演 3D 道具覆盖章数不足: ${propChapterCount}`);
});

test('左侧 3D 机制说明卡在三段因果章与其余首领章节均输出完整结构并自动去重章节摘要提示牌', () => {
  const b2903 = ptrBosses.find(item => item.binFile === '2903-15.bin');
  const r0 = b2903.boss.rows[0];
  const card0 = buildMechanicCard(r0, 0.12);
  const card1 = buildMechanicCard(r0, 0.50);
  const card2 = buildMechanicCard(r0, 0.84);
  assert.equal(card0.hasLogic, true);
  assert.equal(card0.steps.length, 3);
  assert.equal(card0.steps[0].label, '① 机制是什么');
  assert.equal(card0.steps[1].label, '② 为什么关键');
  assert.equal(card0.steps[2].label, '③ 如何应对');
  assert.equal(card0.activeStep, 0);
  assert.equal(card1.activeStep, 1);
  assert.equal(card2.activeStep, 2);

  // 章节同步提示牌与 row.tip 一致时判定为冗余（避免与机制卡重复叠加），实时事件提示牌则保留显示
  assert.equal(isRedundantHudNote({ title: r0.tip, detail: 'xxx' }, r0), true);
  assert.equal(isRedundantHudNote({ title: '中心必须有人接', detail: '空接全团昏迷' }, r0), false);

  // 未提供三段 logic 的章节也能安全回退渲染「机制要点 + 机制说明」
  const fallbackCard = buildMechanicCard({ skill: '测试技能', tip: '测试要点', say: '测试说明文本' }, 0.3);
  assert.equal(fallbackCard.hasLogic, false);
  assert.equal(fallbackCard.activeStep, -1);
  assert.equal(fallbackCard.steps.length, 2);
  assert.equal(fallbackCard.steps[0].label, '机制要点');
  assert.equal(fallbackCard.steps[1].label, '机制说明');
});

test('首领动作/面向编排、头顶技能读条、2903 内外场识别与魔兽原生团队框体状态完整输出', () => {
  const b2903 = ptrBosses.find(item => item.binFile === '2903-15.bin');
  const D = b2903.pack.实战;
  const posesAt = (tMs) => D.roles.map((_, i) => {
    const tr = D.tracks[i];
    const r = tr.findLast(x => x[0] <= tMs) || tr[0];
    return { x: -r[2], z: r[1], hp: r[4], stale: false };
  });

  // 1) 深渊领域读条中（14.0s）：Cast 动作 + 头顶「深渊领域」读条 + 面向承伤主坦 #13 + 识别 10 码进笼读条
  const p14 = posesAt(14000);
  const actCast = resolveBossActionState(D, 14000, p14[0], p14);
  assert.equal(actCast.anim, 'Cast');
  assert.equal(actCast.targetId, 13);
  assert.ok(actCast.overheadCast && actCast.overheadCast.name === '深渊领域');
  const realm14 = resolve2903RealmState(D, 14000);
  assert.equal(realm14.castingDomain, true);
  assert.equal(realm14.castingTankId, 13);
  assert.equal(realm14.cageActive, false);

  // 2) 深渊领域刚落地（17.2s）：触发 Attack 砸击动作，避免读完就变原地晃手
  const p17 = posesAt(17200);
  const actHit = resolveBossActionState(D, 17200, p17[0], p17);
  assert.equal(actHit.anim, 'Attack');
  assert.equal(actHit.isImpact, true);

  // 3) 深渊冲撞蓄力期（20.0s）：头顶「深渊冲撞 · 蓄力砸拳」读条 + 面向固定地板绿圈；团队框体自动拆分内场(6)/外场(9)且内场成员带「虚空淬炼」
  const p20 = posesAt(20000);
  const actWindup = resolveBossActionState(D, 20000, p20[0], p20);
  assert.equal(actWindup.isCasting, true);
  assert.ok(actWindup.overheadCast && actWindup.overheadCast.name.includes('深渊冲撞'));
  assert.ok(actWindup.facePoint);

  const raid20 = computeRaidFrameState(D, p20, 20000);
  assert.equal(raid20.total, 15);
  assert.equal(raid20.groups.length, 2);
  assert.ok(raid20.groups[0].label.includes('内场') && raid20.groups[0].members.length === 6);
  assert.ok(raid20.groups[1].label.includes('外场') && raid20.groups[1].members.length === 9);
  const tank13 = raid20.members.find(m => m.id === 13);
  assert.ok(tank13.auras.some(a => a.short === '淬'), '进笼主坦 #13 应显示虚空淬炼增益图标');

  // 4) 二阶段深渊突袭命中后（271.6s）：坦克 #13 触发受击红闪并带有 15 秒 200% 易伤图标「易」
  const p271 = posesAt(271600);
  const raid271 = computeRaidFrameState(D, p271, 271600);
  const tank13P2 = raid271.members.find(m => m.id === 13);
  assert.ok(tank13P2.hitIntensity > 0.5, '命中瞬间团队框体应有受击红闪');
  assert.ok(tank13P2.auras.some(a => a.short === '易'), '吃深渊突袭后应显示 200% 易伤 Debuff 图标');

  // 5) 独立审阅回归断言：H ch[4]=蠕动的疯狂、H ch[6]=转阶段·湮灭终局、无「未核实施法结算」调试文案、252s 30% 中止可识别
  assert.equal(b2903.boss.rows[4].skill, '蠕动的疯狂');
  assert.equal(b2903.boss.rows[6].skill, '转阶段 · 湮灭终局');
  assert.ok(!D.notes.some(n => String(n[3] || '').includes('未核实施法结算')), '不应残留旧调试提示牌');
  const p254 = posesAt(254000);
  const actAbort = resolveBossActionState(D, 254000, p254[0], p254);
  assert.ok(actAbort.isCasting && actAbort.overheadCast?.name.includes('即将中止'));
});

test('2903 独立机制沙盘（演示）与实战录像印证两段式切换、站位零穿帮与专属运镜全部有效', () => {
  const b2903H = ptrBosses.find(item => item.binFile === '2903-15.bin');
  const demoH = build2903DemoData(false);
  const demoM = build2903DemoData(true);
  assert.equal(demoH.isDemo, true);
  assert.equal(demoH.roles.length, 13);
  assert.equal(Object.keys(demoH.demoMeta.slots).length, 9);
  assert.equal(Object.keys(demoM.demoMeta.slots).length, 9);

  // 第 4 章（幻影回响）：前 68% 播独立机制沙盘，后 32% 无缝切入实战录像印证
  const row3 = b2903H.boss.rows[3];
  const tDemo = row3.a + (row3.b - row3.a) * 0.35;
  const tLive = row3.a + (row3.b - row3.a) * 0.72;
  const resDemo = resolveBattleTime(b2903H.pack, b2903H.boss, 0, 3, tDemo, { data: demoH, mode: 'auto', split: 0.68 });
  const resLive = resolveBattleTime(b2903H.pack, b2903H.boss, 0, 3, tLive, { data: demoH, mode: 'auto', split: 0.68 });
  assert.equal(resDemo.kind, '演示');
  assert.equal(resDemo.stageTag, '独立机制沙盘');
  assert.equal(resDemo.demoSlot, 3);
  assert.equal(resLive.kind, '实战');
  assert.equal(resLive.stageTag, '实战录像印证');
  assert.equal(resLive.liveJustEntered, true);

  // 幻影回响专属运镜：前期聚焦左上分身，中期展示「分身A → 分身C → 站在分身C背后的远05」，后期展示侧步躲避 + 激光清分身
  const camSpawn = compute2903DemoCamera(3, 0.22, false, { 5: { x: 8, z: 9 } });
  const camAim = compute2903DemoCamera(3, 0.55, false, { 5: { x: 10, z: 6.2 } });
  const camFire = compute2903DemoCamera(3, 0.95, false, { 5: { x: 6, z: 14.5 } });
  assert.ok(camSpawn.x < -10 && camSpawn.dist < 42, '前期应特写聚焦分身生成');
  assert.ok(camAim.dist >= 46 && camAim.dist <= 54, '中期应完整构图分身A→分身C→站在分身C背后的远05');
  assert.ok(camFire.dist >= 54 && camFire.dist > camAim.dist, '后期应拉开展示激光贯穿清除分身');

  // 幻影回响（slot 3）几何因果断言：① 瞄准时远05站在分身C背后（三点一线）；② 方向锁定后、发炮前远05已彻底侧步撤出通道（>= 6码）
  const slot3S = 3 * 20000;
  const beamCfg = demoH.demoMeta.slots[3].demoBeams[0];
  const cloneA = beamCfg.clones[0];
  const cloneC = beamCfg.clones[2];
  const uACLen = Math.hypot(cloneC.x - cloneA.x, cloneC.z - cloneA.z);
  const uACx = (cloneC.x - cloneA.x) / uACLen;
  const uACz = (cloneC.z - cloneA.z) / uACLen;
  const sampleAt = (uid, tMs) => {
    const s = demoH.tracks[uid].findLast(r => r[0] <= tMs);
    return { x: -s[2], z: s[1] };
  };
  const p5Aim = sampleAt(5, slot3S + 5600);
  const projAlong = (p5Aim.x - cloneA.x) * uACx + (p5Aim.z - cloneA.z) * uACz;
  const perpAim = Math.abs((p5Aim.x - cloneA.x) * (-uACz) + (p5Aim.z - cloneA.z) * uACx);
  assert.ok(projAlong > uACLen + 4, `瞄准时远05应站在分身C背后拉直射线，实际 proj=${projAlong.toFixed(1)} vs AC=${uACLen.toFixed(1)}`);
  assert.ok(perpAim < 0.8, `瞄准时分身A→分身C→远05应严格三点一线，实际偏离=${perpAim.toFixed(2)}`);
  const p5BeforeFire = sampleAt(5, beamCfg.fireStart - 100);
  const perpBeforeFire = Math.abs((p5BeforeFire.x - cloneA.x) * (-uACz) + (p5BeforeFire.z - cloneA.z) * uACx);
  assert.ok(perpBeforeFire >= 6, `发炮前远05必须已侧步撤出致命激光通道，实际距离=${perpBeforeFire.toFixed(2)}`);

  // 深渊冲撞沙盘（slot 1）站位防穿帮断言：第一拳砸左侧 (x<0) 时，除接拳坦 #1 外全部内场队友均在右侧安全半场 (x>5)
  const impactT = 20000 + 4000;
  for (const uid of [3, 5, 6, 7, 11]) {
    const sample = demoH.tracks[uid].findLast(r => r[0] <= impactT);
    const wx = -sample[2];
    assert.ok(wx > 5, `slot 1 第一拳砸左半场时，队友 #${uid} 应处于右侧安全半场，实际 wx=${wx}`);
  }
});

test('Wave 1（2902/2904/2910）独立机制沙盘几何零穿帮、纯推演章全沙盘承接与专属运镜断言', () => {
  const sampleAt = (D, uid, tMs) => {
    const s = D.tracks[uid].findLast(r => r[0] <= tMs) || D.tracks[uid][0];
    return { x: -s[2], z: s[1] };
  };
  const segDist = (px, pz, x0, z0, x1, z1) => {
    const vx = x1 - x0, vz = z1 - z0;
    const len2 = vx * vx + vz * vz;
    const u = len2 > 1e-6 ? Math.max(0, Math.min(1, ((px - x0) * vx + (pz - z0) * vz) / len2)) : 0;
    return Math.hypot(px - (x0 + vx * u), pz - (z0 + vz * u));
  };

  // 1) 2902 艾泽巨兽（H 12 槽 / M 13 槽）
  const d2902H = build2902DemoData(false);
  const d2902M = build2902DemoData(true);
  assert.equal(Object.keys(d2902H.demoMeta.slots).length, 12);
  assert.equal(Object.keys(d2902M.demoMeta.slots).length, 13);
  // 2902 H[2] 晶体投掷：飞行期间全部 12 人距任意水晶飞行线段 >= 4.5 码
  const s2902Throw = d2902H.demoMeta.slots[2];
  for (const orb of s2902Throw.demoOrbs) {
    for (let uid = 1; uid <= 12; uid++) {
      const p = sampleAt(d2902H, uid, s2902Throw.start + 7000);
      assert.ok(segDist(p.x, p.z, orb.x0, orb.z0, orb.x1, orb.z1) >= 4.5,
        `2902 晶体投掷穿帮：队员 #${uid} 站在飞行路径上`);
    }
  }
  // 2902 H[9] 碎裂坠击：撞击瞬间全团距中心 >= 18 码避 10s 昏迷；外壳碎后 DPS/治疗 100% 踩进增伤池 <= 5.5 码
  const s2902Crash = d2902H.demoMeta.slots[9];
  for (let uid = 1; uid <= 12; uid++) {
    const pHit = sampleAt(d2902H, uid, s2902Crash.start + 6000);
    assert.ok(Math.hypot(pHit.x, pHit.z) >= 18, `2902 碎裂坠击前 #${uid} 未撤出 15 码昏迷圈`);
  }
  for (let uid = 3; uid <= 12; uid++) {
    const pPool = sampleAt(d2902H, uid, s2902Crash.start + 9000);
    const dMin = Math.min(Math.hypot(pPool.x + 18, pPool.z - 4), Math.hypot(pPool.x - 18, pPool.z - 4));
    assert.ok(dMin <= 5.5, `2902 碎裂坠击后 #${uid} 未主动走进碎片增伤池: dist=${dMin.toFixed(1)}`);
  }
  assert.ok(compute2902DemoCamera(7, 0.5, false, {}).dist >= 68);

  // 2) 2904 熔炉守望者（H 9 槽 / M 9 槽）
  const d2904H = build2904DemoData(false);
  const d2904M = build2904DemoData(true);
  assert.equal(Object.keys(d2904H.demoMeta.slots).length, 9);
  assert.equal(Object.keys(d2904M.demoMeta.slots).length, 9);
  // 2904 H[1] 信念之锤：主坦在西侧正面 (-x)，其余 11 人全部在安全东侧 (x > 2)
  const s2904Ham = d2904H.demoMeta.slots[1];
  for (let uid = 2; uid <= 12; uid++) {
    const p = sampleAt(d2904H, uid, s2904Ham.start + 5600);
    assert.ok(p.x > 2, `2904 信念之锤穿帮：非坦 #${uid} 在西侧正面 x=${p.x}`);
  }
  // 2904 H[4] 协议锻造指令：3 条光束全部物理截停在挡线队员处（不到熔炉 z=-28！）
  const s2904Forge = d2904H.demoMeta.slots[4];
  for (const bm of s2904Forge.demoBeams) {
    assert.ok(bm.z1 > -24, `2904 能量光束穿人未截停：终点 z1=${bm.z1}`);
  }
  // 2904 M[8] 史诗眩光：12 人严格 >= 8.5 码两两分散
  const s2904Flare = d2904M.demoMeta.slots[8];
  const ptsFlare = Array.from({ length: 12 }, (_, idx) => sampleAt(d2904M, idx + 1, s2904Flare.start + 6000));
  for (let i = 0; i < ptsFlare.length; i++) {
    for (let j = i + 1; j < ptsFlare.length; j++) {
      const dd = Math.hypot(ptsFlare[i].x - ptsFlare[j].x, ptsFlare[i].z - ptsFlare[j].z);
      assert.ok(dd >= 8.5, `2904 史诗眩光穿帮：#${i + 1} 与 #${j + 1} 间距=${dd.toFixed(2)} < 8.5`);
    }
  }
  assert.ok(compute2904DemoCamera(8, 0.5, true, {}).dist >= 58);

  // 3) 2910 诺克提纳克斯（H 11 槽 / M-233 10 槽）
  const d2910H = build2910DemoData(false);
  const d2910M = build2910DemoData(true);
  assert.equal(Object.keys(d2910H.demoMeta.slots).length, 11);
  assert.equal(Object.keys(d2910M.demoMeta.slots).length, 10);
  // 2910 H[2] 俯冲轰炸：落地瞬间至少 6 人（示范 7 人）在 12 码内
  const s2910Dive = d2910H.demoMeta.slots[2];
  let in12 = 0;
  for (let uid = 1; uid <= 12; uid++) {
    const p = sampleAt(d2910H, uid, s2910Dive.start + 6800);
    if (Math.hypot(p.x - 10, p.z - 4) <= 10.5) in12++;
  }
  assert.ok(in12 >= 6, `2910 俯冲轰炸分摊人数不足：实际=${in12} < 6`);
  // 2910 H[3] 回响突袭：外扩期全部 12 人两两 >= 6.8 码
  const s2910Echo = d2910H.demoMeta.slots[3];
  const ptsEcho = Array.from({ length: 12 }, (_, idx) => sampleAt(d2910H, idx + 1, s2910Echo.start + 3800));
  for (let i = 0; i < ptsEcho.length; i++) {
    for (let j = i + 1; j < ptsEcho.length; j++) {
      const dd = Math.hypot(ptsEcho[i].x - ptsEcho[j].x, ptsEcho[i].z - ptsEcho[j].z);
      assert.ok(dd >= 6.8, `2910 回响突袭穿帮：#${i + 1} 与 #${j + 1} 间距=${dd.toFixed(2)} < 6.8`);
    }
  }
  // 2910-233 纯推演章在 auto 模式下即使 frac=0.90 也 100% 由独立机制沙盘承接（绝不退回旧空壳推演！）
  const b2910M = ptrBosses.find(item => item.binFile === '2910-233.bin');
  const r2910M0 = b2910M.boss.rows[0];
  const resPureSim = resolveBattleTime(
    b2910M.pack, b2910M.boss, 0, 0,
    r2910M0.a + (r2910M0.b - r2910M0.a) * 0.90,
    { data: d2910M, mode: 'auto', split: 0.68 },
  );
  assert.equal(resPureSim.kind, '演示');
  assert.equal(resPureSim.stageTag, '独立机制沙盘');
  assert.ok(compute2910DemoCamera(3, 0.5, true, { 6: { x: 4, z: 16 } }).dist <= 50);
});

test('Waves 2 & 3（2905/2906/2907/2908/2909）独立机制沙盘几何零穿帮、对象池配额与纯推演全沙盘承接断言', () => {
  const sampleAt = (D, uid, tMs) => {
    const s = D.tracks[uid].findLast(r => r[0] <= tMs) || D.tracks[uid][0];
    return { x: -s[2], z: s[1] };
  };

  // 1) 2905 维希拉斯（H 10 / M 9）：必须自带实景双炮桥坐标；护盾穹顶全团进罩、Boss 严禁进罩
  const d2905H = build2905DemoData(false);
  const d2905M = build2905DemoData(true);
  assert.equal(Object.keys(d2905H.demoMeta.slots).length, 10);
  assert.equal(Object.keys(d2905M.demoMeta.slots).length, 9);
  assert.equal(d2905H.guns.length, 2, '2905 沙盘必须复现实景东西两座泰坦火炮模型');
  const s2905Dome = d2905M.demoMeta.slots[8];
  const domeProp = s2905Dome.demoProps.find(p => p.kind === 'dome');
  assert.ok(domeProp, '2905 史诗护盾穹顶槽必须渲染 dome');
  const bossAtDome = sampleAt(d2905M, 0, s2905Dome.start + 6000);
  assert.ok(Math.hypot(bossAtDome.x - domeProp.x, bossAtDome.z - domeProp.z) > domeProp.r + 1.5,
    '2905 护盾穹顶穿帮：Boss 站在 60% 减伤穹顶内');
  assert.ok(compute2905DemoCamera(3, 0.5, false, {}).dist >= 44);

  // 2) 2906 神谕者（H 9 / M 8）：全部单位与特效在 hypot(x,z) <= 36（兼容 M map_r=40）；H[1] 黑暗释能主坦离大团 >12 码
  const d2906H = build2906DemoData(false);
  const d2906M = build2906DemoData(true);
  assert.equal(Object.keys(d2906H.demoMeta.slots).length, 9);
  assert.equal(Object.keys(d2906M.demoMeta.slots).length, 8);
  const s2906Rel = d2906H.demoMeta.slots[1];
  const t1Rel = sampleAt(d2906H, 1, s2906Rel.start + 5000);
  for (let uid = 2; uid <= 12; uid++) {
    const p = sampleAt(d2906H, uid, s2906Rel.start + 5000);
    assert.ok(Math.hypot(p.x - t1Rel.x, p.z - t1Rel.z) >= 13.0,
      `2906 黑暗释能穿帮：队员 #${uid} 距主坦不足 13 码`);
  }
  for (const slot of Object.values(d2906M.demoMeta.slots)) {
    for (let uid = 0; uid <= 12; uid++) {
      const p = sampleAt(d2906M, uid, slot.start + 6000);
      assert.ok(Math.hypot(p.x, p.z) <= 36, `2906 史诗出界：slot ${slot.slot} #${uid} r=${Math.hypot(p.x, p.z).toFixed(1)}`);
    }
  }
  assert.ok(compute2906DemoCamera(7, 0.5, false, {}).dist >= 40);

  // 3) 2907 至尊吉美尔鲁斯（H 9 / M 10）：心灵灼烧 3 名点名离群 >5 码；星河轰击非坦全部在北侧 (-z)
  const d2907H = build2907DemoData(false);
  const d2907M = build2907DemoData(true);
  assert.equal(Object.keys(d2907H.demoMeta.slots).length, 9);
  assert.equal(Object.keys(d2907M.demoMeta.slots).length, 10);
  const s2907Mind = d2907H.demoMeta.slots[0];
  for (const mUid of [3, 5, 6]) {
    const pm = sampleAt(d2907H, mUid, s2907Mind.start + 5000);
    for (let uid = 1; uid <= 12; uid++) {
      if (uid === mUid) continue;
      const po = sampleAt(d2907H, uid, s2907Mind.start + 5000);
      assert.ok(Math.hypot(pm.x - po.x, pm.z - po.z) >= 6.0,
        `2907 心灵灼烧穿帮：点名 #${mUid} 与 #${uid} 间距不足 6 码`);
    }
  }
  const s2907Bomb = d2907H.demoMeta.slots[2];
  for (let uid = 3; uid <= 12; uid++) {
    const p = sampleAt(d2907H, uid, s2907Bomb.start + 3600);
    assert.ok(p.z < -6, `2907 星河轰击穿帮：非坦 #${uid} 未在北侧安全区 z=${p.z}`);
  }
  assert.ok(compute2907DemoCamera(5, 0.5, false, {}).dist >= 44);

  // 4) 2908 阿扎达斯的回响（H 10 / M 11）：严守 beam+line <= 12 对象池配额；M[10] 恒星坍缩每轮严格 4 人轮换零连吃
  const d2908H = build2908DemoData(false);
  const d2908M = build2908DemoData(true);
  assert.equal(Object.keys(d2908H.demoMeta.slots).length, 10);
  assert.equal(Object.keys(d2908M.demoMeta.slots).length, 11);
  for (const D of [d2908H, d2908M]) {
    for (const slot of Object.values(D.demoMeta.slots)) {
      const totalBeams = (slot.demoBeams?.length || 0) + (slot.demoLines?.length || 0);
      assert.ok(totalBeams <= 12, `2908 对象池超限：slot ${slot.slot} beam+line=${totalBeams} > 12`);
    }
  }
  const s2908Col = d2908M.demoMeta.slots[10];
  let g1InA = 0, g2InB = 0, g1InB = 0;
  for (const uid of [3, 5, 7, 11]) {
    const pA = sampleAt(d2908M, uid, s2908Col.start + 4500);
    const pB = sampleAt(d2908M, uid, s2908Col.start + 9500);
    if (Math.hypot(pA.x + 10, pA.z - 8) <= 6.0) g1InA++;
    if (Math.hypot(pB.x - 10, pB.z - 8) <= 6.0) g1InB++;
  }
  for (const uid of [4, 6, 8, 12]) {
    const pB = sampleAt(d2908M, uid, s2908Col.start + 9500);
    if (Math.hypot(pB.x - 10, pB.z - 8) <= 6.0) g2InB++;
  }
  assert.equal(g1InA, 4, '2908 M[10] 第一轮应由 1 组 4 人分摊');
  assert.equal(g2InB, 4, '2908 M[10] 第二轮应由 2 组 4 人轮换分摊');
  assert.equal(g1InB, 0, '2908 M[10] 1 组带 15s 3倍易伤绝不能连吃第二轮');
  assert.ok(compute2908DemoCamera(10, 0.5, true, {}).dist >= 40);

  // 5) 2909 萨拉塔斯（H 18 / M 21）：纯推演 100% 独立沙盘承接；坠落双 8 码 6+6；星河披风同色碰撞且史诗不擦人
  const d2909H = build2909DemoData(false);
  const d2909M = build2909DemoData(true);
  assert.equal(Object.keys(d2909H.demoMeta.slots).length, 18);
  assert.equal(Object.keys(d2909M.demoMeta.slots).length, 21);
  const s2909Plum = d2909H.demoMeta.slots[3];
  let lCnt = 0, rCnt = 0;
  for (let uid = 1; uid <= 12; uid++) {
    const p = sampleAt(d2909H, uid, s2909Plum.start + 7400);
    if (Math.hypot(p.x + 14, p.z - 6) <= 8.0) lCnt++;
    if (Math.hypot(p.x - 14, p.z - 6) <= 8.0) rCnt++;
  }
  assert.equal(lCnt, 6, '2909 坠落左圈应为 6 人均匀分摊');
  assert.equal(rCnt, 6, '2909 坠落右圈应为 6 人均匀分摊');
  const s2909Cloak = d2909M.demoMeta.slots[19];
  for (const orb of s2909Cloak.demoOrbs) {
    for (let uid = 1; uid <= 12; uid++) {
      const p = sampleAt(d2909M, uid, s2909Cloak.start + 8500);
      assert.ok(Math.hypot(p.x - orb.x1, p.z - orb.z1) >= 3.0,
        `2909 史诗宇宙主义穿帮：撞星点距玩家 #${uid} 不足 3 码`);
    }
  }
  const b2909M = ptrBosses.find(item => item.binFile === '2909-16.bin');
  const r2909M19 = b2909M.boss.rows[19];
  const res2909Sim = resolveBattleTime(
    b2909M.pack, b2909M.boss, 0, 19,
    r2909M19.a + (r2909M19.b - r2909M19.a) * 0.92,
    { data: d2909M, mode: 'auto', split: 0.68 },
  );
  assert.equal(res2909Sim.kind, '演示');
  assert.equal(res2909Sim.stageTag, '独立机制沙盘');
  assert.ok(compute2909DemoCamera(19, 0.5, true, {}).dist >= 44);

  // 全量 18 场 / 197 章三段因果链 logic 覆盖率与零脏词断言
  const badPtrMistranslations = ['克尔苏加德', '艾露恩', '0.3秒内每6秒'];
  let totalLogicChapters = 0;
  for (const { boss, binFile } of ptrBosses) {
    for (let i = 0; i < boss.rows.length; i++) {
      const r = boss.rows[i];
      assert.ok(Array.isArray(r.logic) && r.logic.length === 3 && r.logic.every(s => typeof s === 'string' && s.length >= 12),
        `${binFile}[${i}] 缺少完整三段因果链 logic`);
      totalLogicChapters++;
      const joined = `${r.tip} ${r.say} ${r.logic.join(' ')}`;
      for (const bad of badPtrMistranslations) {
        assert.ok(!joined.includes(bad), `${binFile}[${i}] 残留 PTR 误译词「${bad}」`);
      }
    }
  }
  assert.equal(totalLogicChapters, 197);
});

test('全部 9 大首领独立机制沙盘人物/首领朝向与动作严格对齐（无取反侧飘、无静止背对首领、无首领倒走）', () => {
  const wrapDiff = (a, b) => Math.abs(Math.atan2(Math.sin(a - b), Math.cos(a - b)));
  const allDemos = [
    ['2902', build2902DemoData(false)],
    ['2903', build2903DemoData(false)],
    ['2904', build2904DemoData(false)],
    ['2905', build2905DemoData(false)],
    ['2906', build2906DemoData(false)],
    ['2907', build2907DemoData(false)],
    ['2908', build2908DemoData(false)],
    ['2909', build2909DemoData(false)],
    ['2910', build2910DemoData(false)],
    ['3379H', build3379DemoData(false)],
    ['3379M', build3379DemoData(true)],
    ['3513H', build3513DemoData(false)],
    ['3513M', build3513DemoData(true)],
    ['41H', build41DemoData(false)],
    ['41M', build41DemoData(true)],
    ['50H', build50DemoData(false)],
    ['50M', build50DemoData(true)],
    ['59H', build59DemoData(false)],
    ['59M', build59DemoData(true)],
    ['64H', build64DemoData(false)],
    ['64M', build64DemoData(true)],
    ['69H', build69DemoData(false)],
    ['69M', build69DemoData(true)],
    ['71H', build71DemoData(false)],
    ['71M', build71DemoData(true)],
    ['77H', build77DemoData(false)],
    ['77M', build77DemoData(true)],
    ['78H', build78DemoData(false)],
    ['78M', build78DemoData(true)],
  ];

  // 1) 移动期朝向符号校验：stage.js 读取 yaw = -p[3]，移动中 -p[3] 必须与世界行进方向 atan2(dx, dz) 严格一致（误差 < 0.25 rad）
  let checkedMovingSamples = 0;
  for (const [name, D] of allDemos) {
    for (let uid = 0; uid < 13; uid++) {
      const tr = D.tracks[uid];
      for (let i = 1; i < tr.length - 1; i++) {
        const prev = tr[i - 1], cur = tr[i], next = tr[i + 1];
        if (cur[0] - prev[0] > 400 || next[0] - cur[0] > 400) continue; // 跳过槽位边界
        const dx = (-next[2]) - (-prev[2]);
        const dz = next[1] - prev[1];
        const dist = Math.hypot(dx, dz);
        if (dist > 1.2 && dist < 10) {
          const expectedYaw = Math.atan2(dx, dz);
          const stageYaw = -cur[3];
          const err = wrapDiff(stageYaw, expectedYaw);
          assert.ok(err < 0.25, `${name} uid=${uid} t=${cur[0]} 移动朝向错位：stageYaw=${stageYaw.toFixed(2)} vs move=${expectedYaw.toFixed(2)}`);
          checkedMovingSamples++;
        }
      }
    }
  }
  assert.ok(checkedMovingSamples >= 400, `移动朝向样本数不足：${checkedMovingSamples}`);

  // 2) 静止期人物不再硬编码面朝正南（背对首领）：以 2903 slot 0 站在南侧 (0, 27) 的 B 组为例，静止时必须面朝北侧首领 (0, -4)
  const d2903 = allDemos.find(([n]) => n === '2903')[1];
  const p9AtMid = d2903.tracks[9].find(r => r[0] >= 5000 && r[0] <= 6000);
  const bAtMid = d2903.tracks[0].find(r => r[0] === p9AtMid[0]);
  const expectedBossYaw = Math.atan2((-bAtMid[2]) - (-p9AtMid[2]), bAtMid[1] - p9AtMid[1]);
  assert.ok(wrapDiff(-p9AtMid[3], expectedBossYaw) < 0.15,
    `2903 南侧静止队员 #9 应面向北侧首领，实际 stageYaw=${(-p9AtMid[3]).toFixed(2)} vs expected=${expectedBossYaw.toFixed(2)}`);

  // 3) 首领定向施法与移动期动作校验：
  // 2904 slot 1 信念之锤朝西锥形施法时，resolveBossActionState 必须播 Cast 且朝向西侧 (x < 0)
  const d2904 = allDemos.find(([n]) => n === '2904')[1];
  const posesAt = (D, tMs) => D.roles.map((_, i) => {
    const r = D.tracks[i].findLast(x => x[0] <= tMs) || D.tracks[i][0];
    return { x: -r[2], z: r[1], hp: r[4], stale: false };
  });
  const tHamCast = 20000 + 3600;
  const pHam = posesAt(d2904, tHamCast);
  const actHam = resolveBossActionState(d2904, tHamCast, pHam[0], pHam);
  assert.equal(actHam.anim, 'Cast');
  assert.ok(actHam.facePoint && actHam.facePoint.x < pHam[0].x - 5, '2904 信念之锤施法应朝向西侧锥形方向');

  // 2904 slot 4 协议锻造指令首领向北移动前往熔炉期间，resolveBossActionState 不应强锁坦克导致首领倒走
  const tWalkForge = 4 * 20000 + 1200;
  const pWalk = posesAt(d2904, tWalkForge);
  const actWalk = resolveBossActionState(d2904, tWalkForge, pWalk[0], pWalk);
  assert.equal(actWalk.facePoint, null, '2904 首领移动回炉期间不应强锁坦克导致倒走');

  // 2905 slot 3 欧米伽光束朝西南护盾穹顶喷射期间，首领必须播 Cast 且面向光束终点
  const d2905 = allDemos.find(([n]) => n === '2905')[1];
  const tOmega = 3 * 20000 + 5000;
  const pOmega = posesAt(d2905, tOmega);
  const actOmega = resolveBossActionState(d2905, tOmega, pOmega[0], pOmega);
  assert.equal(actOmega.anim, 'Cast');
  assert.ok(actOmega.facePoint && actOmega.facePoint.x < pOmega[0].x - 3, '2905 欧米伽光束喷射应面向光束方向');

  // 4) 2902 升空/光耀洪流/碎裂坠击必须包含真实 air 腾空区间；2909 心灵折磨队员在 2..5.5s 必须转身面向身后梦魇
  const d2902 = allDemos.find(([n]) => n === '2902')[1];
  assert.ok(Array.isArray(d2902.air) && d2902.air.length >= 3, '2902 沙盘升空阶段应包含真实 air 腾空区间');
  const d2909 = allDemos.find(([n]) => n === '2909')[1];
  // 2909 slot 0: 队员 #3 站 (-6, 2)，其身后梦魇在 (-6, -2)（北偏），队员 #5 站 (-12, 8)，梦魇在 (-12, 4)（北）；
  // 队员 #3 距 Boss (0,-10) 13.4 码 < 16 码，但 faceNearestProp 开启后 3s 必须转向 (-6,-2)（纯北 yaw≈π）！
  const p3Torm = d2909.tracks[3].find(r => r[0] >= 3000 && r[0] <= 3400);
  assert.ok(wrapDiff(-p3Torm[3], Math.PI) < 0.2, `2909 心灵折磨队员 #3 应直面身后梦魇，实际 stageYaw=${(-p3Torm[3]).toFixed(2)}`);
});

test('正式服 Wave R1（3379 潮缚石窟 / 3513 基希克斯破封）独立沙盘槽位、几何零穿帮与三段因果全覆盖', () => {
  const sampleAt = (D, uid, tMs) => {
    const s = D.tracks[uid].findLast(r => r[0] <= tMs) || D.tracks[uid][0];
    return { x: -s[2], z: s[1] };
  };

  // 1) 3379 尼姆瑞莎·唤波者（H 10 / M 10）
  const d3379H = build3379DemoData(false);
  const d3379M = build3379DemoData(true);
  assert.equal(Object.keys(d3379H.demoMeta.slots).length, 10);
  assert.equal(Object.keys(d3379M.demoMeta.slots).length, 10);
  // H ch[2] 冰刃乱舞：非坦全部位于首领侧后方 (z < -6)
  const s3379Blade = d3379H.demoMeta.slots[2];
  for (let uid = 3; uid <= 12; uid++) {
    const p = sampleAt(d3379H, uid, s3379Blade.start + 4600);
    assert.ok(p.z < -6, `3379 H 冰刃乱舞穿帮：队友 #${uid} 位于正面 z=${p.z}`);
  }
  // M ch[2] 水流喷射：主坦引水柱向右 (x>0)，其余 DPS/治疗全部在左侧安全区 (x<0)
  const s3379Jet = d3379M.demoMeta.slots[2];
  assert.equal(s3379Jet.demoBeams.length, 1);
  for (let uid = 3; uid <= 12; uid++) {
    const p = sampleAt(d3379M, uid, s3379Jet.start + 5000);
    assert.ok(p.x < 0, `3379 M 水流喷射穿帮：队友 #${uid} 未避开右侧水柱 x=${p.x}`);
  }
  // ch[6] 激荡漩涡：漩涡沿 x=0 通道推进时，全部近战/远程/治疗横向撤出 >= 11 码
  const s3379Vortex = d3379H.demoMeta.slots[6];
  for (let uid = 3; uid <= 12; uid++) {
    const p = sampleAt(d3379H, uid, s3379Vortex.start + 6000);
    assert.ok(Math.abs(p.x) >= 11, `3379 激荡漩涡穿帮：队员 #${uid} 未横向撤出通道 x=${p.x}`);
  }
  assert.ok(compute3379DemoCamera(6, 0.5, false, {}).dist >= 54);

  // 2) 3513 基希克斯（H 12 / M 13）
  const d3513H = build3513DemoData(false);
  const d3513M = build3513DemoData(true);
  assert.equal(Object.keys(d3513H.demoMeta.slots).length, 12);
  assert.equal(Object.keys(d3513M.demoMeta.slots).length, 13);
  // ch[2] 熄灭 · 圣光之拥：爆发前全团 12 人 100% 进入中央金色圣光圈 (0, 9, r=9.5)
  const s3513Ext = d3513M.demoMeta.slots[2];
  for (let uid = 1; uid <= 12; uid++) {
    const p = sampleAt(d3513M, uid, s3513Ext.start + 6500);
    assert.ok(Math.hypot(p.x, p.z - 9) <= 9.5, `3513 熄灭穿帮：队员 #${uid} 未进圣光圈`);
  }
  // M ch[8] 黑暗中的熄灭：壁垒内恐惧点名 5/6 号贴内缘散开但不越出壁垒 (r=14)
  const s3513DarkExt = d3513M.demoMeta.slots[8];
  for (const uid of [5, 6]) {
    const p = sampleAt(d3513M, uid, s3513DarkExt.start + 8000);
    assert.ok(Math.hypot(p.x, p.z - 6) < 13.5, `3513 M 黑暗中的熄灭穿帮：队员 #${uid} 踩出壁垒外黑暗`);
  }
  assert.ok(compute3513DemoCamera(11, 0.5, true, {}).dist >= 50);

  // 3) 校验 raid_replays.json 中 3379 / 3513 全部 45 章均具备三段式因果 logic
  const retailGroups = catalog.filter(g => g.raid === 'the-tidebound-grotto' || g.raid === 'the-unbinding-of-kithix');
  let logicCount = 0;
  for (const g of retailGroups) {
    for (const b of g.bosses) {
      const demo = b.k === 3379 ? build3379DemoData(g.difficulty === 'mythic') : build3513DemoData(g.difficulty === 'mythic');
      assert.equal(Object.keys(demo.demoMeta.slots).length, b.rows.length, `${g.raid}/${g.difficulty} 槽位数须严格匹配章节数`);
      for (const r of b.rows) {
        assert.ok(Array.isArray(r.logic) && r.logic.length === 3 && r.logic.every(s => typeof s === 'string' && s.length >= 12),
          `${g.raid}/${g.difficulty} ${r.skill} 缺少有效三段因果 logic`);
        logicCount++;
      }
    }
  }
  assert.equal(logicCount, 45);
});

test('正式服 Wave R2 & R3（烈毒之渊全 8 王 41/50/59/64/69/71/77/78）独立沙盘槽位、几何零穿帮与三段因果全覆盖', () => {
  const cycles = JSON.parse(readFileSync(new URL('../../data/raid_replay_cycles.json', import.meta.url), 'utf8'));
  const sampleAt = (D, uid, tMs) => {
    const s = D.tracks[uid].findLast(r => r[0] <= tMs) || D.tracks[uid][0];
    return { x: -s[2], z: s[1] };
  };
  const builders = {
    41: [build41DemoData, compute41DemoCamera],
    50: [build50DemoData, compute50DemoCamera],
    59: [build59DemoData, compute59DemoCamera],
    64: [build64DemoData, compute64DemoCamera],
    69: [build69DemoData, compute69DemoCamera],
    71: [build71DemoData, compute71DemoCamera],
    77: [build77DemoData, compute77DemoCamera],
    78: [build78DemoData, compute78DemoCamera],
  };

  let totalCycleRows = 0;
  for (const [kStr, [build, cam]] of Object.entries(builders)) {
    const k = Number(kStr);
    for (const diff of ['heroic', 'mythic']) {
      const course = cycles[`venomous-abyss/${diff}/${k}`];
      assert.ok(course, `缺少课程 ${diff}/${k}`);
      const demo = build(diff === 'mythic');
      assert.equal(Object.keys(demo.demoMeta.slots).length, course.rows.length,
        `烈毒之渊 ${diff}/${k} 沙盘槽位数须严格匹配章节数 ${course.rows.length}`);
      assert.ok(cam(0, 0.5, diff === 'mythic', {}).dist >= 44);
      for (const r of course.rows) {
        assert.ok(Array.isArray(r.logic) && r.logic.length === 3 && r.logic.every(s => typeof s === 'string' && s.length >= 10),
          `烈毒之渊 ${diff}/${k} ${r.skill || r.phase} 缺少有效三段因果 logic`);
        totalCycleRows++;
      }
    }
  }
  assert.equal(totalCycleRows, 238);

  // 关键几何防穿帮断言：
  // 1) 41 开场正面朝外 (dirZ=-1)：除主副坦外全部输出与治疗在首领背后 (z > -12)
  const d41M = build41DemoData(true);
  for (let uid = 3; uid <= 12; uid++) {
    const p = sampleAt(d41M, uid, 5600);
    assert.ok(p.z > -12, `41 开场盘魂点燃穿帮：非坦 #${uid} 站在首领正面 z=${p.z}`);
  }
  // 2) 69 劫掠单坦独接 (M slot 1)：除主坦 #1 外全部输出/治疗远离首领正面扇形 (z <= -6)
  const d69M = build69DemoData(true);
  for (let uid = 3; uid <= 12; uid++) {
    const p = sampleAt(d69M, uid, 20000 + 4600);
    assert.ok(p.z <= -6, `69 劫掠穿帮：非坦 #${uid} 误入单坦正面 z=${p.z}`);
  }
  // 3) 77 撕裂清球 (M slot 2)：除主坦 #1 外其余队友均撤出正面扇形 (|x| >= 8)
  const d77M = build77DemoData(true);
  for (let uid = 2; uid <= 12; uid++) {
    const p = sampleAt(d77M, uid, 40000 + 5600);
    assert.ok(Math.abs(p.x) >= 8, `77 撕裂穿帮：队友 #${uid} 未撤出正面扇形 x=${p.x}`);
  }
  // 4) 78 腐蚀浪潮 (M slot 5)：左翼绿浪推进 (x<=0) 时，全团 12 人均提前移至右侧安全区 (x >= 5)
  const d78M = build78DemoData(true);
  for (let uid = 1; uid <= 12; uid++) {
    const p = sampleAt(d78M, uid, 5 * 20000 + 4500);
    assert.ok(p.x >= 5, `78 腐蚀浪潮穿帮：队员 #${uid} 未躲至右侧安全半场 x=${p.x}`);
  }
});

test('正式服与 PTR 全部核心 3D ES 模块均可通过严格语法解析（杜绝非 async 函数内 await 等运行前语法炸裂）', () => {
  const modules = [
    '../../../static/portal/raid3d/player.js',
    '../../../static/portal/raid3d/log-lesson.js',
    '../../../static/portal/raid3d/models.js',
    '../../../static/portal/raid3d/ptr/sandbox-host.js',
    '../../../static/portal/raid3d/ptr/viewer.js',
    '../../../static/portal/raid3d/ptr/stage.js',
    '../../../static/portal/raid3d/ptr/ptr-skin.js',
    '../../../static/portal/raid3d/ptr/demo-registry.js',
    '../../../static/portal/raid3d/ptr/demo-helpers.js',
    '../../../static/portal/raid3d/ptr/director.js',
    '../../../static/portal/raid3d/hud-text.js',
    '../../../static/portal/raid3d/lesson-hud.js',
    '../../../static/portal/raid3d/export.js',
  ];
  for (const rel of modules) {
    const src = readFileSync(new URL(rel, import.meta.url), 'utf8');
    execFileSync(process.execPath, ['--input-type=module', '--check'], { input: src, stdio: 'pipe' });
  }
});

test('hud-text 严禁调用 4 参数 fillText 压扁字形，长文本严格按宽换行或省略截断', async () => {
  const src = readFileSync(new URL('../../../static/portal/raid3d/hud-text.js', import.meta.url), 'utf8');
  const { fitText, wrapText, fillFitText } = await import(
    'data:text/javascript;base64,' + Buffer.from(src).toString('base64')
  );
  const calls = [];
  const fakeCtx = {
    measureText(s) {
      let w = 0;
      for (const ch of String(s)) w += /[\u4e00-\u9fff「」：！，。]/.test(ch) ? 14 : 8;
      return { width: w };
    },
    fillText(...args) {
      calls.push(args);
    },
  };
  const longNote = '史诗全员必点名：蓝金「封锁(6码击退)」+ 其余全员「暗影之握」！';
  const wrapped = wrapText(fakeCtx, longNote, 260, 3);
  assert.ok(wrapped.length >= 2 && wrapped.length <= 3, `应自动换行: ${JSON.stringify(wrapped)}`);
  for (const ln of wrapped) {
    assert.ok(fakeCtx.measureText(ln).width <= 260, `行宽超限: ${ln} (${fakeCtx.measureText(ln).width})`);
    assert.ok(!/^[，。、；：！？）》】」]/.test(ln), `禁止行首孤立标点: ${ln}`);
  }
  const fitted = fitText(fakeCtx, longNote, 180);
  assert.ok(fitted.endsWith('…'));
  assert.ok(fakeCtx.measureText(fitted).width <= 180);
  fillFitText(fakeCtx, longNote, 10, 20, 180);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].length, 3, 'fillText 禁止传入第 4 个 maxWidth 参数压扁字形');
  assert.equal(calls[0][0], fitted);
});
