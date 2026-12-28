"""只在既有 5ed15ac 隔离候选上追加术士差分，不参加默认更新。"""
import argparse
import hashlib
from pathlib import Path
import subprocess

REV = '5ed15ac26a4bc46af5a8047d27c13142d4461f63'
PATCH = {
    'native': ('0086-warlock9.patch', '81289646c3e954fb4124909e87a18fc762d54678d90e67eddc97a7f8545114b7'),
    'backend': ('0086-warlock9-backend.patch', '1638d69157ec16722e1d41f98f6ee311035fa72ee2b8be271c2b616143c737a6'),
}
FILES = {'backend': {'engine/class_modules/warlock/sc_warlock.cpp': ['11816bc8a37b6d6211511fc3abb3e4016ffcc4775c5c9d6bbdcc6e42f115e1e2',
                                                             '8990db0b3be0919f3b64f8e320d3a43bba133076143c628d3fca4868cd2f2c22'],
             'engine/class_modules/warlock/sc_warlock.hpp': ['9f3fb81474570401993c2e57aca01e9fc3c255fb24f7257edc607bffb4c1be68',
                                                             '00129da50ed1acfa0165355b536d1c31d550ab177003c5bd0a507e58f06bbf85'],
             'engine/class_modules/warlock/sc_warlock_actions.cpp': ['2d5c51d4156626cbbcf9e3c134bff6db5cb9b8c8fa209e4a36488eb65b662aa5',
                                                                     'd6b6ffa7012bca2fce4dffb2df5f3f9cc0c781728b43d4745811f17ebe8b1e51'],
             'engine/class_modules/warlock/sc_warlock_init.cpp': ['7ddbf292fa19686451ee98b53c21f2f5d9dd8c16a18c949e1f0a3a20277d16ee',
                                                                  '6369ef34bc94f0266211129c9a3863ea1eb0cb825855c11d8d048ebe38d56fad']},
 'native': {'engine/class_modules/warlock/sc_warlock.cpp': ['11816bc8a37b6d6211511fc3abb3e4016ffcc4775c5c9d6bbdcc6e42f115e1e2',
                                                            '8990db0b3be0919f3b64f8e320d3a43bba133076143c628d3fca4868cd2f2c22'],
            'engine/class_modules/warlock/sc_warlock.hpp': ['9f3fb81474570401993c2e57aca01e9fc3c255fb24f7257edc607bffb4c1be68',
                                                            '00129da50ed1acfa0165355b536d1c31d550ab177003c5bd0a507e58f06bbf85'],
            'engine/class_modules/warlock/sc_warlock_actions.cpp': ['c340a74302b33911457253db9ca5f8832e18ea0640d34be56d31e371360c5653',
                                                                    'c4ac6e0af78f5ffd6399607963f0448d2d29083f23bc58fbdab29155bf381738'],
            'engine/class_modules/warlock/sc_warlock_init.cpp': ['2c9f2bc3f685e82b2eab801251d2a570321ba186f3aefcf6f2c05d5918d40c3b',
                                                                 'af916beca1e2e49e144915a3138eb2195b21244e7fed25302182f658d37189b2']}}


def digest(data):
    return hashlib.sha256(data.replace(b'\r\n', b'\n')).hexdigest()


def verify(root, mode, action='check'):
    name, expected = PATCH[mode]
    data = Path(__file__).with_name(name).read_bytes().replace(b'\r\n', b'\n')
    root = Path(root).resolve()
    if digest(data) != expected or b'12.2.0.71601' not in (
            root / 'engine/dbc/generated/client_data_version_ptr.inc').read_bytes():
        raise ValueError('术士差分或 PTR 数据版本不符')

    def state():
        actual = {}
        for rel in FILES[mode]:
            path = (root / rel).resolve()
            if root not in path.parents:
                raise ValueError(rel)
            actual[rel] = digest(path.read_bytes())
        for side in (0, 1):
            if actual == {k: values[side] for k, values in FILES[mode].items()}:
                return side
        raise ValueError('术士源码不完整或并非指定补丁链')

    def apply(*args):
        subprocess.run(['git', 'apply', *args, '-'], cwd=root, input=data, check=True)

    target = 0 if action == 'reverse' else 1
    if state() != target:
        if action == 'check':
            raise ValueError('尚未应用术士差分')
        flags = [] if target else ['--reverse']
        apply('--check', *flags)
        apply(*flags)
    if state() != target:
        raise ValueError('应用后像不符')
    apply('--check', *(['--reverse'] if target else []))
    return expected


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=PATCH)
    parser.add_argument('source', type=Path)
    parser.add_argument('action', choices=('apply', 'check', 'reverse'))
    args = parser.parse_args()
    print(verify(args.source, args.mode, args.action))
