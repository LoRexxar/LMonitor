"""大报告按副本压缩正文，导航和筛选字段仍可直接查询。"""

import base64
import json
import zlib


PACK_AT = 1024 * 1024


def pack_document(document):
    if 'units_z' in document:
        return document
    instances = document['instances']
    bodies = [json.dumps(i['units'], ensure_ascii=False, separators=(',', ':')).encode() for i in instances]
    if sum(map(len, bodies)) < PACK_AT:
        return document
    navigation = [{k: v for k, v in item.items() if k != 'units'} for item in instances]
    packed = [base64.b64encode(zlib.compress(body)).decode('ascii') for body in bodies]
    return {**document, 'instances': navigation, 'units_z': packed}


def unpack_units(body):
    return json.loads(zlib.decompress(base64.b64decode(body, validate=True)))


def unpack_document(document):
    if 'units_z' not in document:
        return document
    result = document.copy()
    bodies = result.pop('units_z')
    result['instances'] = [
        {**item, 'units': unpack_units(body)}
        for item, body in zip(document['instances'], bodies, strict=True)
    ]
    return result
