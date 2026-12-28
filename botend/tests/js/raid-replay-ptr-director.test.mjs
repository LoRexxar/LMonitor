import test from 'node:test';
import assert from 'node:assert/strict';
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
const { build2903DemoData, compute2903DemoCamera } = await import(
  'data:text/javascript;base64,' + Buffer.from(demo2903Src).toString('base64')
);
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

  // 尚未升级三段 logic 的其余首领也能回退渲染「机制要点 + 机制说明」
  const b2902 = ptrBosses.find(item => item.binFile === '2902-15.bin');
  const fallbackCard = buildMechanicCard(b2902.boss.rows[0], 0.3);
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
