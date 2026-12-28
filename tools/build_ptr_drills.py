"""从本地定版体素课堂生成第三赛季匿名练习资源。仅导出章节区间和施法所需坐标。"""
import gzip
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / '.cache/ptr-s2-1226/三季体素'
OUT = ROOT / 'static/portal/raid3d/ptr'


# 仅允许序号、职业分工、匿名采样和课堂的场景要素，禁止直接打包原日志或整个目录。
FIELDS = frozenset("""
    adds air ammo blast book boost boss casts chapters colors count crystals damage
    dead duration echo fx guns hits key labels map marks name notes npcs objEvents
    objects protect ready roles shots signals sim stops tanks tracks waves
""".split())

# 清理早期方块版遗留在 2902 战术提示里的像素色块称呼，使其与实景 3D 模型一致。
_NOTE_REPLACEMENTS = (
    ('返回金色棱晶', '晶体回旋 · 返回首领'),
    ('分坦接红标', '双坦分开接不羁'),
    ('拉开两只红标，解除强化', '拉开两只不羁，解除强化'),
)


def extract_notes_from_mech(path):
    """2902 的实战战术提示仅写入了机制.js，生成 .bin 时一并回填。"""
    if not path.is_file():
        return []
    match = re.search(r'export const notes=(\[.*?\])(?:\s*;|\r?\n|$)', path.read_text('utf-8-sig'))
    if not match:
        return []
    raw_notes = json.loads(match.group(1))
    cleaned = []
    for row in raw_notes:
        if not isinstance(row, list) or len(row) < 5:
            continue
        a, b, title, detail, color = row[:5]
        for old, new in _NOTE_REPLACEMENTS:
            title = title.replace(old, new)
            detail = detail.replace(old, new)
        cleaned.append([a, b, title, detail, color])
    return cleaned


def read(path):
    return json.loads(path.read_bytes())


def module(path):
    src = path.read_text('utf-8-sig')
    src = re.sub(r'^import .*?;|^export \{D\};', '', src, flags=re.M)
    return src.replace('export ', '')


def directory(name):
    base = SOURCE / '增补' if name.startswith(('2908', '2909')) else SOURCE
    suffix = '分型' if name.startswith('2902') else '破界' if name == '2905-16' else '复核' if name in ('2905-15', '2910-233') else ''
    return base / (name + suffix)


def bundle():
    real = directory('2908-15') / '实战'
    code = """// 由 tools/build_ptr_drills.py 从定版课堂生成。每次进入使用独立的场景状态。
import * as T from '../three.module.min.js';
import {mergeGeometries} from '../BufferGeometryUtils.js';
export function create(D) {
"""
    code += module(real/'sim.js') + module(real/'art.js') + module(real/'方格.js')
    code += 'const {world,zone}=(()=>{\n'
    world = module(directory('2905-16')/'实战/world.js')
    world = re.sub(r'2905:(0x[\da-f]+|\d+)', r'[D.key]:\1', world)
    world = world.replace('[D.key]:109','[D.key]:D.map.radius+32').replace(
        'tint={[D.key]:0x152939', 'tint={2902:0x203447,2903:0x32233e,2904:0x43372b,2905:0x152939,2906:0x39323e,2907:0x152e30,2908:0x262442,2909:0x301e39,2910:0x3c3030')
    code += world.replace('of D.guns)', 'of D.guns||[])') + '\nreturn {world,zone}})();\n'
    for name, mode, cond in [('2902-16','实战','D.key===2902'), ('2909-16','推演','D.sim'), ('2908-15','实战','true')]:
        mech_src = module(directory(name)/mode/'机制.js')
        if name == '2908-15':
            # 2903 深渊冲撞/深渊突袭：
            # ① 落点锚定固定地板 unit(q, a)，提前 2.3s 刷出地板绿圈 + 整侧半场红色扩散喷发扇形预警（告别火球飞弹）；
            # ② 排除与二阶段 1309805 重叠的 fx '冲撞'，杜绝双重叠加绘制；
            # ③ 屏蔽旧版首领本体 1.55s 假射线（改由 ptr-skin.js 4 个真实虚空分身与持续激光演出）。
            old_fx = (
                "  for(const [a,b,q,tag,source] of D.fx){\n"
                "   if(t<a||t>b)continue;\n"
                "   const f=(t-a)/Math.max(1,b-a),src=pos(source)||boss;\n"
                "   const near=(r,angle)=>xy(src,r,angle);\n"
                "   if(tag==='冲撞'){const dest=pos(q);if(dest)ring(dest,4,green,f);continue}"
            )
            new_fx = (
                "  for(const [a,b,q,tag,source] of D.fx){\n"
                "   if(K===2903&&tag==='射线')continue;\n"
                "   if(K===2903&&tag==='环'&&q===1309805)continue;\n"
                "   if(tag==='冲撞'){\n"
                "    if(K===2903&&(D.casts||[]).some(c=>c[2]===1309805&&Math.abs(c[1]-a)<600))continue;\n"
                "    const lead=2300;\n"
                "    if(t<a-lead||t>b)continue;\n"
                "    const spot=q>0&&q<31?unit(q,a):pos(q);\n"
                "    if(!spot||spot.stale)continue;\n"
                "    const dirAng=Math.atan2(spot.x-boss.x,spot.z-boss.z);\n"
                "    if(t<a){\n"
                "     const u=(t-(a-lead))/lead;\n"
                "     if(D.isDemo)mark(boss.x,boss.z,24,1,hot,u,t*.001,.055,dirAng,.38+.24*u,1.12);\n"
                "     ring(spot,4.4,green,.94);\n"
                "     ring(spot,Math.max(.8,4.4*(1-u*.72)),green,.9,2);\n"
                "     line(boss,spot,green,.26,-1,.14);\n"
                "    }else{\n"
                "     const f=(t-a)/Math.max(1,b-a);\n"
                "     if(D.isDemo)mark(boss.x,boss.z,26,1,hot,f,t*.001,.065,dirAng,(1-f)*.88,1.15);\n"
                "     ring(spot,4.4,green,1-f);\n"
                "     wave(spot,D.isDemo?12:8,hot,f);\n"
                "    }\n"
                "    continue\n"
                "   }\n"
                "   if(t<a||t>b)continue;\n"
                "   const f=(t-a)/Math.max(1,b-a),src=pos(source)||boss;\n"
                "   const near=(r,angle)=>xy(src,r,angle);"
            )
            assert old_fx in mech_src, 'stage.js 冲撞片段未匹配，请核对 2908-15/实战/机制.js'
            mech_src = mech_src.replace(old_fx, new_fx, 1)

            old_p2 = "  if(!D.sim){\n   if(K===2904){"
            new_p2 = (
                "  if(!D.sim){\n"
                "   if(K===2903){\n"
                "    const abortSig=(D.signals||[]).find(s=>s[1]===1306631&&s[3]==='起手'&&t>=s[0]&&t<s[0]+5800);\n"
                "    if(abortSig){\n"
                "     const a0=abortSig[0],sh=a0+4300,tp=D.tanks?.[0]>0?pos(D.tanks[0]):boss;\n"
                "     if(tp&&!tp.stale){\n"
                "      if(t<sh){const u=(t-a0)/5000;ring(tp,10,purple,u);ring(tp,10,gold,.85,2);line(boss,tp,purple,.35,-1,.18);}\n"
                "      else{wave(tp,16,gold,(t-sh)/1500);wave(tp,12,purple,(t-sh)/1500);}\n"
                "     }\n"
                "    }\n"
                "    for(const [a,b,q]of D.casts){\n"
                "     if(q===1306631&&t>=a&&t<=b+25000){\n"
                "      const hits=D.damage.filter(([m,i,sp])=>sp===1306631&&Math.abs(m-b)<450&&i>0&&i<31);\n"
                "      const tHit=hits.find(h=>D.tanks.includes(h[1]))||hits[0];\n"
                "      const tid=tHit?tHit[1]:D.tanks[0];\n"
                "      const tp=tid>0?pos(tid):boss;\n"
                "      if(t<b&&tp&&!tp.stale){\n"
                "       const u=(t-a)/Math.max(1,b-a);\n"
                "       ring(tp,10,purple,u);\n"
                "       ring(tp,10,gold,.88,2);\n"
                "       line(boss,tp,purple,.35,-1,.18);\n"
                "      }else if(t>=b&&t<b+1100&&tp&&!tp.stale){\n"
                "       wave(tp,12,purple,(t-b)/1100);\n"
                "      }\n"
                "      const slams=D.fx.filter(([sa,,,tg])=>tg==='冲撞'&&sa>b&&sa<b+25000);\n"
                "      const cageEnd=slams.length?Math.max(...slams.map(s=>s[0]))+1800:b+18000;\n"
                "      if(t>=b&&t<=cageEnd&&hits.length){\n"
                "       const b0=unit(0,b);let cx=b0.x,cz=b0.z,cnt=1;\n"
                "       for(const h of hits){const hp=unit(h[1],b);if(hp&&!hp.stale){cx+=hp.x;cz+=hp.z;cnt++;}}\n"
                "       const center={x:cx/cnt,z:cz/cnt};\n"
                "       ring(center,16.5,purple,.72,5);\n"
                "       ring(center,16.5,purple,.82,2);\n"
                "      }\n"
                "     }\n"
                "     if(q!==1309805||t<a||t>b+1200)continue;\n"
                "     const hit=D.damage.find(([m,i,sp])=>sp===1309805&&Math.abs(m-b)<500&&i>0&&i<31);\n"
                "     const spot=hit?unit(hit[1],hit[0]):null;\n"
                "     if(!spot||spot.stale)continue;\n"
                "     const dirAng=Math.atan2(spot.x-boss.x,spot.z-boss.z);\n"
                "     if(t<b){\n"
                "      const u=(t-a)/Math.max(1,b-a);\n"
                "      if(D.isDemo)mark(boss.x,boss.z,26,1,hot,u,t*.001,.055,dirAng,.36+.24*u,1.14);\n"
                "      ring(spot,4.8,green,.94);\n"
                "      ring(spot,Math.max(.8,4.8*(1-u*.72)),green,.9,2);\n"
                "      line(boss,spot,green,.28,-1,.14);\n"
                "     }else{\n"
                "      const f=(t-b)/1200;\n"
                "      if(D.isDemo)mark(boss.x,boss.z,28,1,hot,f,t*.001,.065,dirAng,(1-f)*.88,1.18);\n"
                "      ring(spot,4.8,green,1-f);\n"
                "      wave(spot,D.isDemo?13:9,hot,f);\n"
                "     }\n"
                "    }\n"
                "   }\n"
                "   if(K===2904){"
            )
            assert old_p2 in mech_src, 'stage.js 2904 片段未匹配，请核对 2908-15/实战/机制.js'
            mech_src = mech_src.replace(old_p2, new_p2, 1)
        code += 'if ('+cond+') {\n'+mech_src
        if name=='2902-16':
            code+='\nconst flights=flight;'
        else:
            code+='\nconst flights=[];'
        code += '\nreturn {flights,world,zone,design,mechanics,knight,actorPose,unit,move,onFloor,origin,eggChart,cur};}\n'
    (OUT/'stage.js').write_text('\n'.join(line.rstrip() for line in code.splitlines())+'\n}\n','utf8')


def load_ptr_catalog():
    """读取 12.2 教学目录中各首领章节的权威 tip 与四职业分工，用于对齐 .bin 战术提示牌。"""
    path = ROOT / 'botend/data/raid_replays.json'
    if not path.is_file():
        return {}
    by_key = {}
    for group in json.loads(path.read_text('utf-8')):
        if not group.get('ptr'):
            continue
        jdiff = group.get('journalDifficulty')
        for boss in group.get('bosses', []):
            by_key[f"{boss['k']}-{jdiff}"] = boss.get('rows', [])
    return by_key


def _format_role_detail(acts):
    if not isinstance(acts, list) or len(acts) < 3:
        return ''
    return f"坦 · {acts[0]}   /   远 · {acts[2]}"


def _sync_chapter_notes(mode, d, sheet_rows, catalog_rows):
    """按章节时间区间同步通用技能提示牌，修复旧底稿按 spellId 覆盖后续章节 acts 的错位；保留实测子事件提示。"""
    notes = d.get('notes')
    if not notes or not catalog_rows or len(sheet_rows) != len(catalog_rows):
        return

    if mode == '推演':
        sim_indices = [i for i, r in enumerate(sheet_rows) if not r.get('实战')]
        sim_chapters = d.get('chapters') or []
        if len(sim_indices) != len(sim_chapters):
            return
        for row in notes:
            if not isinstance(row, list) or len(row) < 5:
                continue
            a, b, title, detail, _col = row[:5]
            mid = (a + b) * 0.5
            for idx, ch in zip(sim_indices, sim_chapters):
                ca, cb, skill = ch[:3]
                if ca <= mid <= cb and title == skill:
                    cat = catalog_rows[idx]
                    row[2] = cat.get('tip') or title
                    row[3] = _format_role_detail(cat.get('acts')) or detail
                    break
        return

    # 实战模式：只更新通用技能提示（title 等于某章 skill 且 detail 为职业分工格式），保留所有真实事件提示牌。
    skill_set = {r.get('skill') for r in catalog_rows if r.get('skill')}
    real_spans = []
    for idx, (sr, cat) in enumerate(zip(sheet_rows, catalog_rows)):
        spans = sr.get('实战') or []
        if not spans:
            continue
        lo = min(s[0] for s in spans)
        hi = max(s[1] for s in spans)
        real_spans.append((idx, lo, hi, sr.get('出手') or sr.get('锚点') or (lo + hi) * 0.5, cat))

    for row in notes:
        if not isinstance(row, list) or len(row) < 5:
            continue
        a, b, title, detail, _col = row[:5]
        # 2903 专属提示牌清理：
        # ① 深渊冲撞事件提示牌提前 2.0s 与地板绿圈同步，修正旧文案；
        # ② 清理 252s 30% 转阶段被中止深渊领域的旧调试文案「仅起手 / 未核实施法结算」。
        if d.get('key') == 2903 and isinstance(detail, str):
            if '绿圈标记承伤队员' in detail:
                row[0] = max(0, a - 2000)
                row[1] = a + 700
                row[3] = '地板绿圈必有人接 · 躲开同侧喷发'
                continue
            if '未核实施法结算' in detail or '仅起手' in str(title):
                row[0] = a
                row[1] = a + 5200
                row[2] = '30% 血量转阶段 · 深渊领域中止'
                row[3] = '不再关笼，全团散开准备迎接二阶段深渊突袭'
                continue
        if title not in skill_set:
            continue
        if not isinstance(detail, str) or ('坦 · ' not in detail and '  /  ' not in detail):
            continue
        best_cat = None
        best_score = None
        for _idx, lo, hi, anchor, cat in real_spans:
            if cat.get('skill') != title:
                continue
            # 优先按起手时刻 a 精确落入章节窗口并距锚点最近，避免史诗 ch[1]/ch[2] 与 ch[3]/ch[5] 串台
            in_span = (lo - 1000 <= a <= hi + 500)
            dist = abs(a - anchor)
            score = (0 if in_span else 1, dist)
            if best_score is None or score < best_score:
                best_score = score
                best_cat = cat
        if best_cat:
            row[2] = best_cat.get('tip') or title
            row[3] = _format_role_detail(best_cat.get('acts')) or detail


# 独立审阅核定的 2903 精确章节窗口（确保每章画面 100% 覆盖对应机制完整生命周期、零错位零抢跑）
_CURATED_2903_SPANS = {
    '2903-15': {
        0: {'实战': [[10349, 19000]], '锚点': 12049, '出手': 17030},
        1: {'实战': [[19100, 28028]], '锚点': 21428, '出手': None},
        2: {'实战': [[50310, 58950]], '锚点': 52010, '出手': 57024},
        3: {'实战': [[80334, 97500]], '锚点': 82034, '出手': 85024},
        4: {'技能': '蠕动的疯狂', '实战': [[123000, 136500]], '锚点': 125343, '出手': None},
        5: {'实战': [[180328, 197500]], '锚点': 182028, '出手': 185041},
        6: {'技能': '转阶段 · 湮灭终局', '实战': [[250500, 263500]], '锚点': 252024, '出手': None},
        7: {'实战': [[263737, 279600]], '锚点': 265437, '出手': 271440},
        8: {'实战': [[347500, 363165]], '锚点': 349453, '出手': 355453},
    },
    '2903-16': {
        0: {'实战': [[10321, 19000]], '锚点': 12021, '出手': 17045},
        1: {'实战': [[19100, 22450]], '锚点': 21480, '出手': None},
        2: {'实战': [[22100, 32600]], '锚点': 24495, '出手': None},
        3: {'实战': [[50344, 59900]], '锚点': 52044, '出手': 57044},
        4: {'实战': [[80331, 97500]], '锚点': 82031, '出手': 85029},
        5: {'实战': [[124500, 138500]], '锚点': 125212, '出手': None},
        6: {'实战': [[180343, 197500]], '锚点': 182043, '出手': 185027},
        7: {'实战': [[199228, 215200]], '锚点': 200928, '出手': 206905},
        8: {'实战': [[255500, 273069]], '锚点': 256913, '出手': 262910},
    },
}


def generate():
    OUT.mkdir(parents=True, exist_ok=True)
    bundle()
    catalog_by_key = load_ptr_catalog()
    sheet = read(SOURCE/'定版/章节取景.json')
    rows = [r for group in sheet.values() for r in group]
    assert len(sheet)==18 and len(rows)==197 and sum(bool(r['实战']) for r in rows)==134
    for name, rows in sheet.items():
        if name in _CURATED_2903_SPANS:
            for ch_idx, patch in _CURATED_2903_SPANS[name].items():
                rows[ch_idx].update(patch)
        catalog_rows = catalog_by_key.get(name, [])
        if catalog_rows and len(catalog_rows) == len(rows):
            for sr, cat in zip(rows, catalog_rows):
                if cat.get('a') is not None and cat.get('b') is not None:
                    sr['帧'] = [round(cat['a'] * 30), round(cat['b'] * 30)]
                    if cat.get('logic'):
                        sr['字幕亮点'] = round((cat['b'] - cat['a']) * 1000 * 0.45)
        data = {'rows': rows}
        for actual, mode in [(True,'实战'),(False,'推演')]:
            chapters = [r for r in rows if bool(r['实战']) == actual]
            if not chapters:
                continue
            path = directory(name)/mode/'battle.json'
            d = read(path if path.exists() else SOURCE/name/mode/'battle.json')
            if actual and not d.get('notes'):
                mech_path = (path.parent if path.exists() else SOURCE/name/mode) / '机制.js'
                extracted = extract_notes_from_mech(mech_path)
                if extracted:
                    d['notes'] = extracted
            _sync_chapter_notes(mode, d, rows, catalog_rows)
            if actual:
                for row in chapters:
                    for key in ('锚点', '出手'):
                        if row.get(key):
                            assert any(a<=row[key]<=b for a,b in row['实战']), (name,row)
                for track in d['tracks']+d['adds']:
                    last = -1000
                    samples = []
                    for t,x,y,f,h in track:
                        if t-last < 100 and h and samples and samples[-1][4] and abs(x-samples[-1][1])+abs(y-samples[-1][2])<2:
                            continue
                        last=t
                        samples.append([t,x,y,round(f,3),round(h,2)])
                    track[:] = samples
            data[mode] = {k: v for k, v in d.items() if k in FIELDS}
        raw=json.dumps(data,ensure_ascii=False,separators=(',',':')).encode()
        (OUT/(name+'.bin')).write_bytes(gzip.compress(raw,mtime=0))


if __name__ == '__main__':
    generate()
