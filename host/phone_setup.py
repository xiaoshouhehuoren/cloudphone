"""Board-local phone templates. GET inventory never creates or adopts a persona."""
import json
import os
import socket
import re
import tempfile
import threading
from pathlib import Path

import persona

ROOT = Path('/srv/vmdata')
SLOTS = tuple('wx%d' % n for n in range(1, 6))
MODELS = {'rubens': '22041211AC', 'matisse': '22011211C', 'fuxi': '2211133C'}
CITIES = dict(zip('Hangzhou Ningbo Wenzhou Shanghai Beijing Tianjin Guangzhou Shenzhen Dongguan Foshan Chengdu Chongqing Wuhan Nanjing Suzhou Wuxi Xian Changsha Zhengzhou Hefei Fuzhou Xiamen Qingdao Jinan Shenyang Harbin Kunming Nanning Haikou Guiyang Lanzhou Urumqi'.split(),
                  '杭州 宁波 温州 上海 北京 天津 广州 深圳 东莞 佛山 成都 重庆 武汉 南京 苏州 无锡 西安 长沙 郑州 合肥 福州 厦门 青岛 济南 沈阳 哈尔滨 昆明 南宁 海口 贵阳 兰州 乌鲁木齐'.split()))
BUILTIN = 'k50模板-v1'
BASELINE = 'wx1–wx5 共同配置 · Redmi K50 / Android 13 · 微信 8.0.79 · Agent 1.15.13-rt-m5（镜像内置）。Wi-Fi 与身份按实例生成，不复制账号、密码或定位记录。'
STORE = Path('/etc/g98/phone-templates.json')
STORE_LOCK = threading.Lock()
CHOICES = {
    'wifi_band': {'auto': '按实例分配', 'a': '5 GHz', 'g': '2.4 GHz'},
    'wifi_signal': {'auto': '按实例分配', '-38': '强 · −38 dBm', '-48': '中 · −48 dBm', '-58': '弱 · −58 dBm'},
    'location': {'default': '保留系统定位来源', 'city': '档案城市测试位置'},
    'location_access': {'default': '系统默认', 'on': '开启', 'off': '关闭'},
    'permissions': {'grant': '安装时授予运行时权限', 'prompt': '按需询问'},
    'launch': {'home': '停留在桌面', 'wechat': '打开微信登录页'},
    'theme': {'default': '系统默认', 'yes': '深色', 'no': '浅色'},
    'auto_time': {'default': '系统默认', '1': '自动同步', '0': '关闭同步'},
    'lock_notifications': {'default': '系统默认', '1': '显示通知', '0': '隐藏通知'},
    'app_version': {'standard': '板端标准包', 'v879': '强制验收 8.0.79'},
    'image': {'v14': 'Android 13 · V14（板载只读镜像）'},
    'model': {'rubens': 'Redmi K50', 'matisse': 'Redmi K50 Pro（测试）', 'fuxi': '2211133C · fuxi（测试）'},
    'display': {'120hz': '120 Hz', '60hz': '60 Hz（测试）'},
    'network': {'slot': '沿用板端槽位网络并恢复连接'},
    'region': {'cn': '简体中文 · Asia/Shanghai'},
    'apps': {'work': '微信 + 系统 Agent', 'system': '仅镜像内置应用（含 Agent）'},
    'agent': {'unbound': '清空本机凭据，等待注册'},
    'persona': {'local': '沿用原城市（无档案时杭州）', **{k.lower(): v for k, v in CITIES.items()}},
    'carrier': {'local': '沿用原运营商（默认移动）', 'mobile': '中国移动', 'unicom': '中国联通', 'telecom': '中国电信'},
    'resolution': {'native': '原生 1080 × 2400', '900x2000': '900 × 2000', '720x1600': '720 × 1600'},
    'density': {'auto': '按分辨率匹配', '320': '320 dpi', '360': '360 dpi', '400': '400 dpi', '440': '440 dpi', '480': '480 dpi'},
    'font': {'1.0': '标准', '0.85': '小', '1.15': '大', '1.3': '特大'},
    'brightness': {'default': '系统默认', '102': '40% · K50', '64': '25%', '128': '50%', '192': '75%', '255': '100%'},
    'timeout': {'default': '系统默认', '30000': '30 秒', '60000': '1 分钟', '1800000': '30 分钟', '300000': '5 分钟'},
    'rotation': {'default': '系统默认', '0': '锁定竖屏', '1': '锁定横屏', 'auto': '自动旋转'},
    'clock': {'default': '系统默认', '24': '24 小时制', '12': '12 小时制'},
    'animation': {'default': '系统默认', '0': '关闭', '0.5': '缩短一半', '1': '标准'},
    'dns': {'default': '系统默认', 'opportunistic': '自动尝试加密', 'off': '关闭私人 DNS'},
}


def validated(values):
    if not isinstance(values, dict) or values.keys() - CHOICES.keys() - {'label'}:
        raise ValueError('无效配置字段')
    label = values.get('label', '')
    if not isinstance(label, str) or len(label) > 40 or (label and not label.isprintable()):
        raise ValueError('请输入不超过 40 字的设备名称')
    result = {'label': label.strip()}
    for key, options in CHOICES.items():
        value = values.get(key, next(iter(options)))
        if not isinstance(value, str) or value not in options:
            # 旧版“长亮 · K50”把屏幕超时设为 INT_MAX，会被 riskcheck 识别为
            # 非人类长亮并叠加到锁屏风险。保留旧档案/模板可读，但迁移到 30 分钟；
            # 不允许新写入或重放未休眠的超长值。
            if key == 'timeout' and value == '2147483647':
                result[key] = '1800000'
                continue
            raise ValueError('不支持的模板选项 ' + key)
        result[key] = value
    if result['apps'] == 'system' and result['launch'] == 'wechat':
        raise ValueError('打开微信需要选择预装微信')
    if result['location'] == 'city' and result['location_access'] == 'off':
        raise ValueError('使用城市测试位置时不能关闭定位')
    return result


def template_profile(values):
    profile = validated(values)
    del profile['label']
    return profile


def templates():
    base = template_profile(dict(model='rubens', display='120hz', density='440', resolution='native',
                                 apps='work', app_version='v879', carrier='mobile', persona='hangzhou',
                                 brightness='102', timeout='1800000', rotation='0', auto_time='1',
                                 location_access='on', lock_notifications='1'))
    return {BUILTIN: base, **{k: template_profile(v) for k, v in read_record(STORE).items() if k != BUILTIN}}


def change_template(body):
    title = body.get('title')
    if not isinstance(title, str) or not re.fullmatch(r'[A-Za-z0-9一-鿿][A-Za-z0-9一-鿿 ._()-]{0,39}', title.strip()):
        raise ValueError('模板名称限 1–40 个中英文、数字或常用分隔符')
    title = title.strip()
    if title.casefold() == BUILTIN.casefold():
        raise ValueError('内置模板只读，请另存为新名称')
    with STORE_LOCK:
        items = templates()
        del items[BUILTIN]
        if body.get('action') == 'save':
            if title in items or len(items) >= 100:
                raise ValueError('名称已存在或已达到 100 个模板上限')
            items[title] = template_profile(body.get('profile'))
        elif body.get('action') == 'delete' and title in items:
            del items[title]
        else:
            raise ValueError('模板不存在或操作不支持')
        STORE.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=STORE.parent, prefix='.phone-templates.')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as out:
                json.dump(items, out, ensure_ascii=False, indent=2)
                out.flush()
                os.fsync(out.fileno())
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, STORE)
        finally:
            Path(tmp_name).unlink(missing_ok=True)
        return dict(ok=True, templates=templates())


def apply_settings(name, values, run):
    """Only called after initialization and credential checks. Read back each override."""
    def shell(*args):
        return run(['docker', 'exec', name, *args])

    size = values['resolution']
    dpi = values['density']
    if dpi == 'auto':
        dpi = {'native': '440', '900x2000': '367', '720x1600': '293'}[size]
    for key, value in [('size', size), ('density', dpi)]:
        if value == 'native' or (key == 'density' and size == 'native' and values['density'] == 'auto'):
            continue
        shell('wm', key, value)
        if shell('wm', key).splitlines()[-1].split()[-1] != value:
            raise RuntimeError('显示配置未生效 ' + key)

    def put(group, key, value):
        if value == 'default':
            return
        shell('settings', 'put', group, key, value)
        if shell('settings', 'get', group, key) != value:
            raise RuntimeError('系统设置验收失败 ' + key)

    if values['brightness'] != 'default':
        # 自动亮度仍以所选亮度档位为基准；保持正常环境光调节，避免旧版 v126
        # 把固定手动亮度误判成无人值守。实际锁屏策略仍由 lockscreen.disabled=0 保证。
        put('system', 'screen_brightness_mode', '1')
        put('system', 'screen_brightness', values['brightness'])
    rotation = values['rotation']
    if rotation != 'default':
        put('system', 'accelerometer_rotation', '1' if rotation == 'auto' else '0')
        if rotation != 'auto':
            put('system', 'user_rotation', rotation)
    put('secure', 'lock_screen_show_notifications', values['lock_notifications'])
    put('global', 'auto_time', values['auto_time'])
    if values['theme'] != 'default':
        shell('cmd', 'uimode', 'night', values['theme'])
        if values['theme'] not in shell('cmd', 'uimode', 'night').lower().split():
            raise RuntimeError('深色模式验收失败')
    if values['location_access'] != 'default':
        on = 'true' if values['location_access'] == 'on' else 'false'
        shell('cmd', 'location', 'set-location-enabled', on)
        if shell('cmd', 'location', 'is-location-enabled') != on:
            raise RuntimeError('定位开关验收失败')
    put('system', 'font_scale', values['font'])
    put('system', 'screen_off_timeout', values['timeout'])
    # 云端设备仍可无人值守操作，但不再用永久熄灭豁免和关闭锁屏来伪装“人在用”。
    # 30 分钟无操作熄屏、5 分钟后自动锁屏；Console 在输入前负责唤醒并解锁。
    put('global', 'stay_on_while_plugged_in', '0')
    put('secure', 'lockscreen.disabled', '0')
    put('secure', 'lock_screen_lock_after_timeout', '300000')
    put('system', 'time_12_24', values['clock'])
    put('global', 'private_dns_mode', values['dns'])
    for key in ('window_animation_scale', 'transition_animation_scale', 'animator_duration_scale'):
        put('global', key, values['animation'])


def read_record(path):
    if not os.path.lexists(path):
        return {}
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 262144:
        raise ValueError('档案路径异常')
    record = json.loads(path.read_text())
    if not isinstance(record, dict):
        raise ValueError('档案格式异常')
    return record


def vacant(root, name, names):
    return name in SLOTS and name not in names and not os.path.lexists(root / name) and not os.path.lexists(root / ('.reset-' + name))


def inventory(names, root=ROOT):
    slots = []
    registry = read_record(root / 'persona-registry.json').get('personas', {})
    for name in SLOTS:
        status = 'occupied' if name in names else 'blocked'
        reason = ''
        if status == 'blocked':
            reason = '存在原数据或未完成任务，禁止覆盖'
            if vacant(root, name, names):
                if ((root / '.phone-seed/pivot-init').is_file() and (root / (name + '.image_locked')).is_file()
                        and Path('/srv/rootfs', name, 'rootfs.ext4').is_file()):
                    status, reason = 'empty', ''
                else:
                    reason = '槽位缺少只读镜像或干净启动模板'
        try:
            p = read_record(root / name / 'persona.json')
            profile = validated(p.get('setup', {}))
            summary = dict(generation=p.get('generation'), city=p.get('geo', {}).get('city'),
                           operator=p.get('sim', {}).get('oplong'), model=p.get('device', {}).get('model'))
            if p:
                wifi = p['wifi']
                summary.update(created=p.get('created_at', ''),
                               wifi='%s · 信道 %s · %s dBm' % ('5 GHz' if wifi['band'] == 'a' else '2.4 GHz', wifi['channel'], wifi['rssi']),
                               radio='%s · %s' % (p['sim']['oplong'], p['cellular']['rat']))
            if p and registry.get(name) != persona.registry_upsert({'personas': {}}, name, p)['personas'][name]:
                reason = '档案与登记表有差异，请在清理前核实'
            if status == 'occupied' and not p:
                reason = '缺少人格档案，只能深度重置'
        except (ValueError, KeyError, OSError, TypeError, AttributeError):
            status, reason, summary, profile = 'blocked', '无法安全读取人格档案', {}, {}
        slots.append(dict(name=name, status=status, reason=reason, persona=summary, profile=profile))
    return dict(board=socket.gethostname(), slots=slots, choices=CHOICES, builtin=BUILTIN,
                baseline=BASELINE, templates=templates())


def read_record_entry(name, profile):
    return persona.registry_upsert({'personas': {}}, name, profile)['personas'][name]


def prepare(root, name, stage, deep, values):
    old = read_record(root / name / 'persona.json')
    registry_path = root / 'persona-registry.json'
    registry = read_record(registry_path)
    if not registry and not os.path.lexists(registry_path):
        if any((root / slot / 'persona.json').exists() for slot in SLOTS):
            raise ValueError('缺少原人格登记表')
        registry = {'version': 1, 'personas': {}}
    entry = registry['personas'].get(name, {})
    if old and old.get('container') != name:
        raise ValueError('档案与槽位不匹配')
    if deep:
        gen = max(old.get('generation', 0), entry.get('generation', 0)) + 1
        city = next((k for k in CITIES if k.lower() == values['persona']), None)
        carrier = values['carrier']
        if carrier == 'local':
            carrier = old.get('sim', {}).get('oplong') or 'mobile'
        geo = {'cc': 'CN', 'city': city or old.get('geo', {}).get('city') or 'Hangzhou', 'isp': carrier}
        secret = (root / '.persona-secret').read_bytes().strip()
        if len(secret) < 32:
            raise ValueError('未初始化板端人格密钥')
        p = persona.derive(name, geo, gen, secret, index=int(name[2:]))
        band = values['wifi_band']
        if band != 'auto' and band != p['wifi']['band']:
            _, channel, width = next(b for b in persona.WIFI_BANDS if b[0] == band)
            p['wifi'].update(band=band, channel=channel, width=width)
        if values['wifi_signal'] != 'auto':
            p['wifi']['rssi'] = int(values['wifi_signal'])
        now = persona.now_iso()
        model = values['model']
        p.update(version=1, container=name, generation=gen, created_at=now, updated_at=now,
                 egress_fp=persona.egress_fp(geo), egress=geo, provenance={'method': 'console'},
                 setup=values, device={'device': model, 'model': MODELS[model], 'brand': 'Xiaomi' if model == 'fuxi' else 'Redmi'})
        if persona.registry_conflicts(registry, name, p) or persona.consistency_checks(p)[0]:
            raise ValueError('新人格冲突或不一致，未清理数据')
    else:
        if not old or entry != persona.registry_upsert({'personas': {}}, name, old)['personas'][name]:
            raise ValueError('无法确认原人格和登记表一致，已停止简单清理')
        p = old
    clean = stage / name
    radio = clean / 'vendor/radio/modem.prop'
    wifi = clean / 'local/tmp/g98-wifi.prop'
    if deep:
        radio.parent.mkdir(parents=True, exist_ok=True)
        wifi.parent.mkdir(parents=True, exist_ok=True)
        radio.write_text(persona.modem_prop_text(p))
        wifi.write_text(persona.wifi_prop_text(p))
        if os.geteuid() == 0:
            os.chown(radio.parent, 1001, 1001)
            os.chown(radio, 1001, 1001)
    for file in (radio, wifi):
        expected = p['sim'] if file == radio else p['wifi']
        fields = dict(line.split('=', 1) for line in file.read_text().splitlines() if '=' in line and not line.startswith('#'))
        keys = ('imei', 'iccid', 'imsi') if file == radio else ('ssid', 'bssid')
        if any(fields.get(k) != expected[k] for k in keys):
            raise ValueError('通信配置与档案不一致，已停止')
    (wifi.parent / 'modem.prop').write_bytes(radio.read_bytes())
    for path, record in [(clean / 'persona.json', p), (stage / registry_path.name, persona.registry_upsert(registry, name, p))]:
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2))
        path.chmod(0o600)
    return p
