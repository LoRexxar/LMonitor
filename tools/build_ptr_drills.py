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
    dead echo fx guns hits key labels map marks name notes npcs objEvents objects
    protect ready roles shots signals sim stops tanks tracks waves
""".split())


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
        code += 'if ('+cond+') {\n'+module(directory(name)/mode/'机制.js')
        if name=='2902-16':
            code+='\nconst flights=flight;'
        else:
            code+='\nconst flights=[];'
        code += '\nreturn {flights,world,zone,design,mechanics,knight,actorPose,unit,move,onFloor,origin,eggChart,cur};}\n'
    (OUT/'stage.js').write_text('\n'.join(line.rstrip() for line in code.splitlines())+'\n}\n','utf8')


def generate():
    OUT.mkdir(parents=True, exist_ok=True)
    bundle()
    sheet = read(SOURCE/'定版/章节取景.json')
    rows = [r for group in sheet.values() for r in group]
    assert len(sheet)==18 and len(rows)==197 and sum(bool(r['实战']) for r in rows)==134
    for name, rows in sheet.items():
        data = {'rows': rows}
        for actual, mode in [(True,'实战'),(False,'推演')]:
            chapters = [r for r in rows if bool(r['实战']) == actual]
            if not chapters:
                continue
            path = directory(name)/mode/'battle.json'
            d = read(path if path.exists() else SOURCE/name/mode/'battle.json')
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
