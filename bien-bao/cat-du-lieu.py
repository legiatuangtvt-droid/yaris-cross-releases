#!/usr/bin/env python3
"""Cắt dữ liệu biển báo và camera của Việt Nam từ OpenStreetMap cho app My Car.

Dùng: python3 bien-bao/cat-du-lieu.py vietnam-latest.osm.pbf bien-bao.json.gz
Cần osmium-tool. Chỉ dùng thư viện chuẩn của Python.

Lấy: camera bắn tốc độ (highway=speed_camera, quan hệ enforcement), camera giám sát
giao thông (man_made=surveillance + surveillance:zone=traffic), biển báo trên nút
(traffic_sign theo QCVN 41:2024, cùng số hiệu bản 2019, vd. VN:P.127[60]), đường có maxspeed hoặc cấm vượt,
đèn giao thông, và luật rẽ ở nút giao (type=restriction: cấm rẽ trái/phải, cấm quay
đầu, cấm đi thẳng, chỉ được đi một hướng) kèm hướng xe đi vào nút và khung giờ nếu
luật chỉ áp theo giờ. Không suy đoán giới hạn theo loại đường.

Mỗi biển là [loại, vĩ độ, kinh độ, hướng, km/h, giờ, nút giao]: "giờ" là danh sách
[phút bắt đầu, phút kết thúc] trong ngày hoặc null (cả ngày); "nút giao" là 1 với
luật rẽ ở nút giao. Bản app cũ chỉ đọc 5 trường đầu và bỏ qua loại lạ.

Dữ liệu © những người đóng góp OpenStreetMap, giấy phép ODbL.
"""

import gzip
import json
import math
import os
import re
import subprocess
import sys
import tempfile

# Mã loại, phải khớp lib/core/navigation/road_features.dart (_kinds).
SPEED_CAM, RED_CAM, TRAFFIC_CAM = 'sc', 'rc', 'tc'
MAX_SIGN, NO_OVERTAKE, NO_UTURN, NO_LEFT, NO_RIGHT, NO_ENTRY = 'ms', 'no', 'nu', 'nl', 'nr', 'ne'
NO_STRAIGHT, ONLY_STRAIGHT, ONLY_LEFT, ONLY_RIGHT, SIGNALS = 'ns', 'os', 'ol', 'or', 'tl'
NO_CARS = 'nc'
TURNS = {
    'no_left_turn': NO_LEFT, 'no_right_turn': NO_RIGHT, 'no_u_turn': NO_UTURN,
    'no_straight_on': NO_STRAIGHT, 'only_straight_on': ONLY_STRAIGHT,
    'only_left_turn': ONLY_LEFT, 'only_right_turn': ONLY_RIGHT,
}

FILTERS = [
    'n/highway=speed_camera',
    'n/man_made=surveillance',
    'n/traffic_sign',
    'r/type=enforcement',
    'w/highway',
    'n/highway=traffic_signals',
    'r/type=restriction',
]
WAY_KEYS = ('maxspeed', 'maxspeed:motorcar', 'maxspeed:forward', 'maxspeed:backward',
            'overtaking', 'overtaking:motorcar')
TILE = 0.5
ROADS = re.compile(r'^(motorway|trunk|primary|secondary|tertiary|unclassified|residential|'
                   r'living_street|service|road)(_link)?$')


def unescape(s):
    """OPL mã hóa ký tự đặc biệt thành %hex%."""
    return re.sub(r'%([0-9a-fA-F]+)%', lambda m: chr(int(m.group(1), 16)), s)


def tags_of(field):
    out = {}
    if not field:
        return out
    for pair in field.split(','):
        if '=' in pair:
            k, v = pair.split('=', 1)
            out[unescape(k)] = unescape(v)
    return out


def kmh(value):
    m = re.fullmatch(r'\s*(\d{2,3})\s*(km/h)?\s*', value or '')
    return int(m.group(1)) if m else None


def direction(tags):
    d = (tags.get('direction') or tags.get('camera:direction') or '').strip()
    try:
        return round(float(d)) % 360
    except ValueError:
        return {'N': 0, 'NE': 45, 'E': 90, 'SE': 135, 'S': 180, 'SW': 225,
                'W': 270, 'NW': 315}.get(d.upper())


# Mã biển cấm theo QCVN 41:2024/BGTVT (Điều 26, đối chiếu 18/12/2026), giữ nguyên
# số hiệu của bản 2019. Chỉ biển áp cho ô tô con; biển chỉ cấm xe tải, xe máy... bỏ qua.
SIGN_CODES = {
    'P.101': [NO_CARS],                  # Đường cấm
    'P.102': [NO_ENTRY],                 # Cấm đi ngược chiều
    'P.103A': [NO_CARS],                 # Cấm xe ô tô
    'P.103B': [NO_LEFT],                 # Cấm xe ô tô rẽ trái
    'P.103C': [NO_RIGHT],                # Cấm xe ô tô rẽ phải
    'P.123A': [NO_LEFT],
    'P.123B': [NO_RIGHT],
    'P.124A': [NO_UTURN],                # Cấm quay đầu xe
    'P.124B': [NO_UTURN],                # Cấm ô tô quay đầu xe
    'P.124C': [NO_LEFT, NO_UTURN],       # Cấm rẽ trái và quay đầu xe
    'P.124D': [NO_RIGHT, NO_UTURN],
    'P.124E': [NO_LEFT, NO_UTURN],       # Cấm ô tô rẽ trái và quay đầu xe
    'P.124F': [NO_RIGHT, NO_UTURN],
    'P.125': [NO_OVERTAKE],
    'P.136': [NO_STRAIGHT],              # Cấm đi thẳng
    'P.137': [NO_LEFT, NO_RIGHT],        # Cấm rẽ trái, rẽ phải
    'P.138': [NO_STRAIGHT, NO_LEFT],
    'P.139': [NO_STRAIGHT, NO_RIGHT],
}


def sign_kinds(value, tags):
    out = []
    for part in re.split('[;,]', value):
        v = part.upper().replace(' ', '')
        # Biển "hết..." (DP.127, DP.133...) không phải biển cấm.
        if re.search(r'(^|[^A-Z])DP\.', v):
            continue
        n = re.search(r'\[(\d{2,3})\]', part)
        speed = int(n.group(1)) if n else kmh(tags.get('maxspeed'))
        m = re.search(r'P\.(\d{3})([A-H]?)', v)
        code = f'P.{m.group(1)}{m.group(2)}' if m else ''
        # P.127a là tốc độ tối đa ban đêm: không lấy làm giới hạn cả ngày.
        if code in ('P.127', 'P.127B', 'P.127C') or (not m and 'MAXSPEED' in v):
            if speed:
                out.append((MAX_SIGN, speed))
        elif code in SIGN_CODES:
            out += [(k, None) for k in SIGN_CODES[code]]
        elif not m and 'OVERTAKING' in v:
            out.append((NO_OVERTAKE, None))
        elif not m and 'U_TURN' in v:
            out.append((NO_UTURN, None))
    return out


def bearing(a, b):
    """Hướng từ a tới b, độ (0 là Bắc)."""
    la1, la2 = math.radians(a[0]), math.radians(b[0])
    dl = math.radians(b[1] - a[1])
    y = math.sin(dl) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(dl)
    return round(math.degrees(math.atan2(y, x))) % 360


def turn_rule(tags):
    """(loại, khung giờ) của một luật rẽ cho ô tô, hoặc None.

    restriction=no_left_turn, restriction:motorcar=..., hoặc chỉ theo giờ:
    restriction:conditional=no_left_turn @ (06:00-08:00,16:00-18:00). Thứ trong tuần
    (Mo-Fr...) không đọc: coi như mọi ngày.
    """
    if 'motorcar' in (tags.get('except') or '') or 'motor_vehicle' in (tags.get('except') or ''):
        return None
    for key in ('restriction:motorcar', 'restriction', 'restriction:motorcar:conditional',
                'restriction:conditional'):
        value = tags.get(key)
        if not value:
            continue
        kind_text, _, cond = value.partition('@')
        kind = TURNS.get(kind_text.strip())
        if not kind:
            continue
        hours = None
        if cond or key.endswith('conditional'):
            hours = [[int(a) * 60 + int(b), int(c) * 60 + int(d)]
                     for a, b, c, d in re.findall(r'(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})', cond)]
            if not hours:
                continue
        return kind, hours
    return None


def parse_line(line):
    fields = {}
    parts = line.rstrip('\n').split(' ')
    for p in parts[1:]:
        if p:
            fields[p[0]] = p[1:]
    return parts[0][0], int(parts[0][1:]), fields


def r5(x):
    return round(float(x), 5)


def main(pbf, out_path):
    with tempfile.TemporaryDirectory() as tmp:
        filtered = os.path.join(tmp, 'f.osm.pbf')
        located = os.path.join(tmp, 'l.osm.pbf')
        subprocess.run(['osmium', 'tags-filter', pbf, *FILTERS, '-o', filtered, '-O'], check=True)
        subprocess.run(['osmium', 'add-locations-to-ways', filtered, '-o', located, '-O',
                        '--keep-untagged-nodes'], check=True)
        opl = subprocess.Popen(['osmium', 'cat', located, '-f', 'opl,locations_on_ways=true'], stdout=subprocess.PIPE,
                               text=True, encoding='utf-8')

        nodes = {}       # id -> (lat, lng), chỉ cho nút được quan hệ dùng tới
        ends = {}        # đường -> (nút đầu, điểm đầu, điểm thứ hai, điểm kề cuối, điểm cuối, nút cuối)
        features = []
        ways = []
        relations = []
        for line in opl.stdout:
            kind, oid, f = parse_line(line)
            tags = tags_of(f.get('T'))
            if kind == 'n':
                if 'x' not in f or not f['x']:
                    continue
                lat, lng = r5(f['y']), r5(f['x'])
                nodes[oid] = (lat, lng)
                head = direction(tags)
                if tags.get('highway') == 'speed_camera':
                    features.append([SPEED_CAM, lat, lng, head, kmh(tags.get('maxspeed'))])
                elif tags.get('man_made') == 'surveillance' and tags.get('surveillance:zone') == 'traffic':
                    features.append([TRAFFIC_CAM, lat, lng, head, None])
                if 'traffic_sign' in tags:
                    for k, speed in sign_kinds(tags['traffic_sign'], tags):
                        features.append([k, lat, lng, head, speed])
                if tags.get('highway') == 'traffic_signals':
                    features.append([SIGNALS, lat, lng, None, None])
            elif kind == 'w':
                if not ROADS.match(tags.get('highway', '')):
                    continue
                refs = []
                for ref in f.get('N', '').split(','):
                    m = re.fullmatch(r'n(-?\d+)x(-?[\d.]+)y(-?[\d.]+)', ref)
                    if m:
                        refs.append((int(m.group(1)), (float(m.group(3)), float(m.group(2)))))
                if len(refs) >= 2:
                    ends[oid] = (refs[0][0], refs[0][1], refs[1][1], refs[-2][1], refs[-1][1], refs[-1][0])
                if not any(k in tags for k in WAY_KEYS):
                    continue
                limit = kmh(tags.get('maxspeed:motorcar')) or kmh(tags.get('maxspeed'))
                fwd, bwd = kmh(tags.get('maxspeed:forward')), kmh(tags.get('maxspeed:backward'))
                no_over = 1 if 'no' in (tags.get('overtaking'), tags.get('overtaking:motorcar')) else 0
                if not (limit or fwd or bwd or no_over):
                    continue
                pts = []
                for ref in f.get('N', '').split(','):
                    m = re.fullmatch(r'n-?\d+x(-?[\d.]+)y(-?[\d.]+)', ref)
                    if m:
                        pts += [r5(m.group(2)), r5(m.group(1))]
                if len(pts) >= 4:
                    ways.append([limit, fwd, bwd, no_over, pts])
            elif kind == 'r':
                members = []
                for m in (f.get('M') or '').split(','):
                    mm = re.fullmatch(r'([nwr])(-?\d+)@(.*)', m)
                    if mm:
                        members.append((mm.group(1), int(mm.group(2)), unescape(mm.group(3))))
                relations.append((tags, members))
        if opl.wait() != 0:
            sys.exit('osmium cat lỗi')

        for tags, members in relations:
            def node(role):
                for t, ref, r in members:
                    if t == 'n' and r == role and ref in nodes:
                        return nodes[ref]
                return None
            if tags.get('type') == 'enforcement':
                at = node('device')
                if not at:
                    continue
                k = {'traffic_signals': RED_CAM, 'maxspeed': SPEED_CAM}.get(tags.get('enforcement'), TRAFFIC_CAM)
                features.append([k, at[0], at[1], None, kmh(tags.get('maxspeed'))])
            elif tags.get('type') == 'restriction':
                rule = turn_rule(tags)
                via = next((ref for t, ref, r in members if t == 'n' and r == 'via'), None)
                frm = next((ref for t, ref, r in members if t == 'w' and r == 'from'), None)
                if not rule or via not in nodes or frm not in ends:
                    continue
                first_id, first, second, before_last, last, last_id = ends[frm]
                # Hướng xe đi vào nút: dọc đường "from" về phía nút.
                if via == last_id:
                    head = bearing(before_last, last)
                elif via == first_id:
                    head = bearing(second, first)
                else:
                    continue
                at = nodes[via]
                features.append([rule[0], at[0], at[1], head, None, rule[1], 1])

    # Camera ghi cả bằng nút lẫn quan hệ ở cùng chỗ: giữ một.
    seen = set()
    unique = []
    for f in sorted(features, key=lambda f: (f[0], f[1], f[2], f[3] if f[3] is not None else -1)):
        key = (f[0], round(f[1], 4), round(f[2], 4), f[3] if len(f) > 6 else None)
        if key in seen:
            continue
        seen.add(key)
        unique.append(f)

    date = subprocess.run(['osmium', 'fileinfo', '-g', 'header.option.osmosis_replication_timestamp', pbf],
                          capture_output=True, text=True).stdout.strip()

    # Chia ô TILE độ: app chỉ giải mã các ô quanh xe, đỡ tốn bộ nhớ trên máy yếu.
    tiles = {}

    def tile(lat, lng):
        key = f'{math.floor(lat / TILE)}_{math.floor(lng / TILE)}'
        return tiles.setdefault(key, {'f': [], 'w': []})

    for f in unique:
        tile(f[1], f[2])['f'].append(f)
    for w in sorted(ways, key=lambda w: (w[4][0], w[4][1])):
        pts = w[4]
        for key in {f'{math.floor(pts[i] / TILE)}_{math.floor(pts[i + 1] / TILE)}' for i in range(0, len(pts), 2)}:
            tiles.setdefault(key, {'f': [], 'w': []})['w'].append(w)
    data = {
        'v': 3,
        'date': date,
        'source': '© OpenStreetMap contributors, ODbL',
        'tile': TILE,
        'tiles': {k: json.dumps(v, separators=(',', ':')) for k, v in sorted(tiles.items())},
    }
    raw = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    # mtime=0: cùng dữ liệu thì cùng tệp, để biết tuần này có gì đổi không.
    with open(out_path, 'wb') as out:
        out.write(gzip.compress(raw, compresslevel=9, mtime=0))
    counts = {}
    for f in unique:
        counts[f[0]] = counts.get(f[0], 0) + 1
    print(f'{date}: {len(unique)} biển/camera {counts}, {len(ways)} đoạn đường, {len(tiles)} ô, '
          f'{len(raw) // 1024} KB, nén {os.path.getsize(out_path) // 1024} KB')


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
