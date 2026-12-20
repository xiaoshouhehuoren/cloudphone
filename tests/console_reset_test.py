"""Linux tests. No hardware, network, or Docker required."""
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock, mock_open

host = Path(__file__).resolve().parents[1] / 'host'
WECHAT = 'com.tencent.mm'
AGENT = 'com.salespartner.workphone.agent'
PROBE = 'com.salespartner.abc123xyz.wechatprobe'
sys.path.insert(0, str(host))
spec = importlib.util.spec_from_file_location('console_board', host / 'console3.board.py')
console = importlib.util.module_from_spec(spec)
spec.loader.exec_module(console)


class InitTests(unittest.TestCase):
    def test_residual_credentials(self):
        with patch.object(console, 'reset_command', return_value='Success'), \
                patch.object(console, 'agent_state', return_value={'agent_version':'1'}) as agent, \
                patch.object(console, 'wechat_state', return_value={'version':'1'}) as wechat:
            console.verify_clean_phone('wx2')
            for key in ('device_id', 'credential_id', 'enrolled', 'api_base'):
                agent.return_value = {'agent_version':'1', key:'old'}
                with self.assertRaises(RuntimeError):
                    console.verify_clean_phone('wx2')
            agent.return_value = {'agent_version':'1'}
            wechat.return_value = {'version':'1', 'auth_key_present':True}
            with self.assertRaises(RuntimeError):
                console.verify_clean_phone('wx2')

    def test_revoke_only_target(self):
        spec = importlib.util.spec_from_file_location('gateway', host.parent / 'deploy/ota_server.py')
        gateway = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gateway)
        old, other = Mock(), Mock()
        gateway.REMOTE_CONNECTIONS.update(wx1={other}, wx2={old})
        req = Mock(command='POST', rfile=io.BytesIO(b'{"device":"wx2"}'),
                   headers={'X-G98-Token':'test','Content-Length':'16'})
        with tempfile.TemporaryDirectory() as tmp, patch.object(gateway, '_dash_token', return_value='test'):
            gateway.REMOTE_STATE = tmp + '/remote.json'
            gateway._remote_save({k:{n:{'device':n,'exp':9999999999} for n in ('wx1','wx2')}
                                  for k in ('sessions','tokens')})
            gateway.OtaHandler._remote_api(req, '/api/remote/revoke-device')
            for bucket in gateway._remote_load().values():
                self.assertEqual(list(bucket), ['wx1'])
            old.shutdown.assert_called_once()
            other.shutdown.assert_not_called()


    def test_initialization_checks(self):
        with patch.object(console, 'reset_command', return_value='1'), \
                patch('cloudphone_api.restore_net_for', return_value={'ok': False}) as net, \
                patch('cloudphone_api.adopt_camera_for', return_value={'ok': True}), \
                patch.object(console, 'dexec', return_value=(0, 'package:app', '')):
            with self.assertRaisesRegex(RuntimeError, '网络恢复失败'):
                console.initialize_reset_phone('wx2', 'app.apk')
            net.return_value = {'ok': True}
            with patch.object(console, 'installed_apk', side_effect=RuntimeError('应用未就绪 com.tencent.mm')):
                with self.assertRaisesRegex(RuntimeError, '应用未就绪'):
                    console.initialize_reset_phone('wx2', 'app.apk')


class ProbeResetTests(unittest.TestCase):
    """探针必须随重置重装并重铺副本，缺一项都不能算交付就绪。"""
    PATH = {WECHAT: '/data/app/~~a/mm/base.apk',
            AGENT: '/data/app/~~b/agent/base.apk',
            PROBE: '/data/app/~~c/probe/base.apk'}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for patcher in (patch.object(console, 'DATA_ROOT', self.root),
                        patch('cloudphone_api.restore_net_for', return_value={'ok': True}),
                        patch('cloudphone_api.adopt_camera_for', return_value={'ok': True})):
            patcher.start()
            self.addCleanup(patcher.stop)
        apk = self.root / 'apk'
        apk.mkdir()
        self.agent_apk = apk / 'g98-agent.apk'
        self.agent_apk.write_bytes(b'agent-bytes')
        self.probe_apk = apk / 'g98-probe.apk'
        self.probe_apk.write_bytes(b'probe-bytes')
        self.wechat_apk = self.root / 'wechat879.apk'
        self.wechat_apk.write_bytes(b'wechat-bytes')
        self.default_ime = 'com.sohu.inputmethod.sogou/.SogouIME'
        self.installed = set()
        self.calls = []

    def base(self, pkg):
        return console.data_path('wx2', self.PATH[pkg])

    def dexec(self, name, args, timeout=20):
        self.calls.append(args)
        if args[:2] == ['pm', 'list']:
            return 0, ''.join('package:%s\n' % p for p in sorted(self.installed)), ''
        if args[:2] == ['pm', 'path']:
            pkg = args[2]
            if pkg in self.installed:
                return 0, 'package:%s\n' % self.PATH[pkg], ''
            return 1, '', ''
        return 0, '', ''

    def command(self, args, timeout=30):
        self.calls.append(args)
        if args[:2] == ['systemctl', 'restart']:
            return ''
        if args[:2] == ['systemctl', 'is-active']:
            return 'active'
        if args == ['docker', 'exec', 'wx2', 'settings', 'get', 'secure', 'default_input_method']:
            return self.default_ime
        if args[:4] == ['docker', 'exec', 'wx2', 'sh'] and args[4] == '-c':
            # 模拟容器内 cp：容器路径换成宿主路径
            console.data_path('wx2', '/data/local/g98/probe.apk').parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(console.data_path('wx2', args[-1]), console.data_path('wx2', '/data/local/g98/probe.apk'))
        if args[:5] == ['docker', 'exec', 'wx2', 'pm', 'install']:
            src = Path(args[-1]).name
            self.installed.add({self.wechat_apk.name: WECHAT, self.probe_apk.name: self.probe_apk.name,
                                'g98-reset.apk': 'pending'}[src])
        return '1'

    def run_init(self, values=None, install=None):
        values = dict({'apps': 'work'}, **(values or {}))
        with patch.object(console, 'reset_command', side_effect=self.command), \
                patch.object(console, 'dexec', side_effect=self.dexec), \
                patch.object(console, 'install_reset_apk', side_effect=install or self.install):
            console.initialize_reset_phone('wx2', self.wechat_apk, values, self.probe_apk)

    def install(self, name, apk, grant=True):
        pkg = {str(self.wechat_apk): WECHAT, str(self.probe_apk): PROBE,
               str(self.agent_apk): AGENT}[str(apk)]
        target = self.base(pkg)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(Path(apk).read_bytes())
        self.installed.add(pkg)
        self.calls.append(['install', pkg])

    def seed_wechat(self):
        self.base(WECHAT).parent.mkdir(parents=True)
        self.base(WECHAT).write_bytes(b'wechat-bytes')
        self.installed.add(WECHAT)

    def test_installs_probe_and_stages_copy(self):
        self.seed_wechat()
        self.run_init()
        self.assertIn(AGENT, self.installed)
        self.assertIn(PROBE, self.installed)
        staged = self.root / 'wx2/local/g98/probe.apk'
        self.assertEqual(staged.read_bytes(), b'probe-bytes')

    def test_rejects_mismatched_installed_probe(self):
        self.seed_wechat()
        def wrong(name, apk, grant=True):
            self.install(name, apk, grant)
            self.base(PROBE).parent.mkdir(parents=True, exist_ok=True)
            self.base(PROBE).write_bytes(b'other')
        with self.assertRaisesRegex(RuntimeError, '已安装应用与安装包不一致'):
            self.run_init(install=wrong)
        self.assertFalse((self.root / 'wx2/local/g98/probe.apk').exists())

    def test_system_apps_skip_probe(self):
        self.run_init({'apps': 'system'})
        self.assertNotIn(PROBE, self.installed)
        self.assertFalse((self.root / 'wx2/local/g98/probe.apk').exists())

    def test_uinput_reset_reprovisions_touch_and_sogou_default(self):
        self.seed_wechat()
        with patch.object(console, 'touch_backend_for', return_value='uinput'):
            self.run_init()
        self.assertIn(['systemctl', 'restart', 'g98-wx-touchd@2.service'], self.calls)
        self.assertIn(['systemctl', 'is-active', 'g98-wx-touchd@2.service'], self.calls)
        self.assertIn(['docker', 'exec', 'wx2', 'settings', 'get', 'secure',
                       'default_input_method'], self.calls)
        self.assertLess(self.calls.index(['docker', 'exec', 'wx2', 'input', 'keyevent', '224']),
                        self.calls.index(['systemctl', 'restart', 'g98-wx-touchd@2.service']))

    def test_uinput_reset_rejects_latinime_default(self):
        self.seed_wechat()
        self.default_ime = 'com.android.inputmethod.latin/.LatinIME'
        with patch.object(console, 'touch_backend_for', return_value='uinput'):
            with self.assertRaisesRegex(RuntimeError, '默认输入法未恢复'):
                self.run_init()

    def test_uinput_reset_rejects_helper_as_default(self):
        self.seed_wechat()
        self.default_ime = 'com.g98.texthelper/.G98InputMethodService'
        with patch.object(console, 'touch_backend_for', return_value='uinput'):
            with self.assertRaisesRegex(RuntimeError, '默认输入法未恢复搜狗'):
                self.run_init()


class ResetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data = self.root / 'wx2'
        self.other = self.root / 'wx1'
        self.other.mkdir()
        (self.other / 'keep').write_text('untouched')
        images = self.data / 'local/apeximg'
        images.mkdir(parents=True)
        for n in range(13):
            (images / ('com.android.%s.img' % n)).write_bytes(b'img')
        (images / 'images.list').write_text('list')
        (self.data / 'pivot-init').write_text('boot')
        (self.data / 'pivot-init').chmod(0o755)
        (self.data / 'private').write_text('old')
        (self.root / 'wx2.image_locked').touch()
        self.conf = self.root / 'wx-identities.conf'
        self.conf.write_text('wx1 OTHER mac1 p1 a1\nwx2 OLD mac2 p2 a2\n')
        self.radio = self.data / 'vendor/radio/modem.prop'
        self.radio.parent.mkdir(parents=True)
        self.radio.write_text('imei=000000000000000\n')
        (self.root / '.persona-secret').write_text('a' * 44)
        self.data.rename(self.root / 'seed')
        self.data.mkdir()
        stage = self.root / 'init'
        stage.mkdir()
        (stage / 'wx2').mkdir()
        console.phone_setup.prepare(self.root, 'wx2', stage, True, console.phone_setup.validated({}))
        shutil.copytree(stage / 'wx2', self.data, dirs_exist_ok=True)
        shutil.copytree(self.root / 'seed', self.data, dirs_exist_ok=True, ignore=shutil.ignore_patterns('vendor'))
        (stage / 'persona-registry.json').rename(self.root / 'persona-registry.json')
        self.running = True
        self.direct_starts = 0
        self.commands = []
        self.info = dict(Id='abc', Name='/wx2', Config={'Image': 'redroid'},
                         Mounts=[dict(Destination='/data', Type='bind', Source=str(self.data)),
                                 dict(Destination='/root.img', Source='/srv/rootfs/wx2/rootfs.ext4')])
        for name, fn in [('reset_command', self.command), ('revoke_reset_access', Mock()), ('verify_clean_phone', Mock()),
                         ('android_id', Mock(side_effect=['1', '2'])),
                         ('initialize_reset_phone', self.initialize)]:
            p = patch.object(console, name, fn)
            p.start()
            self.addCleanup(p.stop)

    def command(self, args, **kwargs):
        if args[:4] == ['docker', 'exec', 'wx2', 'settings']:
            self.settings = getattr(self, 'settings', {})
            if args[4] == 'put':
                self.settings[args[6]] = args[7]
            return self.settings[args[6]]
        if args == ['docker', 'exec', 'wx2', 'getprop', 'ro.serialno']:
            return self.conf.read_text().splitlines()[1].split()[1]
        if args[:4] == ['docker', 'exec', 'wx2', 'getprop']:
            return {'ro.product.model': '22041211AC', 'persist.sys.timezone': 'Asia/Shanghai', 'persist.sys.locale': 'zh-CN'}[args[4]]
        if args == ['docker', 'container', 'inspect', 'wx2']:
            self.info['State'] = dict(Running=self.running,
                                      Status='running' if self.running else 'exited')
            return json.dumps([self.info])
        self.commands.append(list(args))
        if args == ['/bin/bash', '/root/g98-wifi-detach.sh', 'wx2']:
            return ''
        if args == ['docker', 'stop', '-t', '30', 'abc']:
            self.running = False
        elif args == ['docker', 'rm', 'abc']:
            self.info['Id'] = 'def'
        elif args == ['docker', 'start', 'abc']:
            self.direct_starts += 1
            self.running = True
        elif args == ['bash', '/srv/redroid/wx-start.sh', '2']:
            self.running = True
        else:
            self.fail(args)

    def initialize(self, name, apk, values, probe_apk=None):
        self.assertEqual(name, 'wx2')
        self.assertFalse((self.data / 'private').exists())
        self.assertTrue(os.access(self.data / 'pivot-init', os.X_OK))
        self.running = True

    def reset(self, mode='simple'):
        cid, running = console.reset_target('wx2', self.root)
        return console.reset_transaction('wx2', lambda s: None, self.root, cid, running, None, mode)

    def tearDown(self):
        self.assertEqual((self.other / 'keep').read_text(), 'untouched')

    def test_success(self):
        before = self.conf.read_bytes(), self.radio.read_bytes()
        self.reset()
        self.assertEqual(before, (self.conf.read_bytes(), self.radio.read_bytes()))
        self.assertTrue(self.running)
        self.assertFalse((self.data / 'private').exists())
        self.assertFalse((self.root / '.reset-wx2').exists())

    def test_simple_reset_starts_only_through_wx_start(self):
        # initialize_reset_phone is the single entry point that launches
        # wx-start; a raw docker start would bypass the offline MIUI props.
        self.reset()
        self.assertEqual(self.direct_starts, 0)
        self.assertTrue(self.running)
        detach = ['/bin/bash', '/root/g98-wifi-detach.sh', 'wx2']
        stop = ['docker', 'stop', '-t', '30', 'abc']
        self.assertIn(detach, self.commands)
        self.assertLess(self.commands.index(detach), self.commands.index(stop))

    def test_deep_reset_detaches_wifi_before_stop_and_rm(self):
        self.assertEqual(self.reset('deep'), 'def')
        detach = ['/bin/bash', '/root/g98-wifi-detach.sh', 'wx2']
        stop = ['docker', 'stop', '-t', '30', 'abc']
        rm = ['docker', 'rm', 'abc']
        self.assertIn(detach, self.commands)
        self.assertLess(self.commands.index(detach), self.commands.index(stop))
        self.assertLess(self.commands.index(stop), self.commands.index(rm))

    def test_never_restore_employee_after_failure(self):
        with patch.object(console, 'initialize_reset_phone', side_effect=RuntimeError('boot')):
            with self.assertRaisesRegex(RuntimeError, 'boot'):
                self.reset()
        self.assertFalse((self.data / 'private').exists())
        self.assertFalse((self.root / '.reset-wx2').exists())

    def test_deep(self):
        for path in ('media/0/DCIM/old.jpg', 'data/com.tencent.mm/chat',
                     'user/0/com.salespartner.workphone.agent/shared_prefs/enrollment.xml'):
            p = self.data / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('old')
        self.assertEqual(self.reset('deep'), 'def')
        self.assertEqual(set(p.name for p in self.data.iterdir()), {'local', 'pivot-init', 'vendor', 'persona.json'})
        self.assertNotEqual(console.virtual_imei(self.radio), '0'*15)
        self.assertRegex(self.conf.read_text(), r'^wx1 OTHER mac1 p1 a1\nwx2 CP[0-9A-F]{14} mac2 p2 a2$')
        console.verify_clean_phone.assert_called_once_with('wx2', True, True)
        self.assertEqual(json.loads((self.data / 'persona.json').read_text())['generation'], 2)

    def test_volume_deep_swaps_inside_mounted_data(self):
        """dm-crypt 每实例卷必须在挂载根内换入，不能 exchange_data(data,...)。"""
        (self.data / 'pivot-init').chmod(0o750)
        inode = self.data.stat().st_ino
        swap = console.exchange_data

        def no_volume_root_swap(first, second):
            if first == self.data:
                raise AssertionError('不得对挂载根 renameat2')
            return swap(first, second)

        with patch.object(console, 'mounted_data_volume', return_value=True), \
                patch.object(console, 'exchange_data', side_effect=no_volume_root_swap):
            self.assertEqual(self.reset('deep'), 'def')
        self.assertEqual(self.data.stat().st_ino, inode)
        self.assertEqual(set(p.name for p in self.data.iterdir()),
                         {'local', 'pivot-init', 'vendor', 'persona.json'})
        self.assertEqual((self.data / 'pivot-init').stat().st_mode & 0o777, 0o750)
        self.assertFalse((self.data / 'private').exists())
        self.assertFalse((self.root / '.reset-wx2').exists())
        self.assertTrue((self.root / 'wx2.image_locked').exists())

    def test_mounted_volume_requires_instance_dm_ext4(self):
        line = ('149 32 254:1 / %s rw,noatime shared:224 - ext4 '
                '/dev/mapper/wx2data rw,noatime\n' % self.data)
        with patch.object(console.Path, 'is_mount', return_value=True), \
                patch('builtins.open', mock_open(read_data=line)):
            self.assertTrue(console.mounted_data_volume('wx2', self.root))
        bad = line.replace('/dev/mapper/wx2data', '/dev/sda2')
        with patch.object(console.Path, 'is_mount', return_value=True), \
                patch('builtins.open', mock_open(read_data=bad)):
            self.assertFalse(console.mounted_data_volume('wx2', self.root))
        with patch.object(console.Path, 'is_mount', return_value=False):
            self.assertFalse(console.mounted_data_volume('wx2', self.root))

    def test_volume_swap_rolls_back_partial_failure(self):
        incoming = self.data / '.g98-reset-incoming'
        outgoing = self.data / '.g98-reset-outgoing'
        incoming.mkdir()
        (incoming / 'new-a').write_text('new-a')
        (incoming / 'new-b').write_text('new-b')
        before = {p.name for p in self.data.iterdir()}
        rename = console.os.rename
        failed = [False]

        def flaky(src, dst):
            if Path(src) == incoming / 'new-a' and not failed[0]:
                failed[0] = True
                raise OSError('disk full')
            return rename(src, dst)

        with patch.object(console.os, 'rename', side_effect=flaky):
            with self.assertRaises(OSError):
                console.swap_mounted_data(self.data, incoming, outgoing)
        self.assertTrue(failed[0])
        self.assertFalse(outgoing.exists())
        self.assertTrue((self.data / 'private').exists())
        self.assertEqual({p.name for p in self.data.iterdir()}, before)
        self.assertTrue((incoming / 'new-a').exists())
        self.assertTrue((incoming / 'new-b').exists())

    def test_identity_rollback(self):
        original = self.conf.read_bytes(), self.radio.read_bytes()
        swap = console.exchange_data
        def fail_data(a, b):
            if a == self.data:
                raise OSError('exchange failed')
            swap(a, b)
        with patch.object(console, 'exchange_data', side_effect=fail_data):
            with self.assertRaises(OSError):
                self.reset('deep')
        self.assertEqual(original, (self.conf.read_bytes(), self.radio.read_bytes()))
        self.assertTrue((self.data / 'private').exists())

    def test_no_generator(self):
        (self.root / '.persona-secret').unlink()
        with self.assertRaises(FileNotFoundError):
            self.reset('deep')
        self.assertTrue(self.running)
        self.assertTrue((self.data / 'private').exists())

    def test_same_android_id(self):
        with patch.object(console, 'android_id', return_value='abc'):
            with self.assertRaisesRegex(RuntimeError, 'Android ID'):
                self.reset('deep')

    def test_gateway_failure_preserves_original(self):
        with patch.object(console, 'revoke_reset_access', side_effect=RuntimeError('gateway')):
            with self.assertRaisesRegex(RuntimeError, 'gateway'):
                self.reset()
        self.assertTrue(self.running)
        self.assertTrue((self.data / 'private').exists())

    def test_wrong_mount(self):
        self.info['Mounts'][0]['Source'] = str(self.other)
        with self.assertRaises(ValueError):
            self.reset()
        self.assertTrue(self.running)

    def test_missing_assets(self):
        (self.data / 'pivot-init').unlink()
        with self.assertRaisesRegex(ValueError, '启动程序'):
            self.reset()
        self.assertTrue((self.data / 'private').exists())

    def test_bad_confirmation_or_busy(self):
        for name, answer in [('wx1', 'wx2'), ('wx6', 'wx6'), ('../wx1', '../wx1')]:
            self.assertEqual(console.start_reset(name, answer, 'deep', 'a'*12)[1], 400)
        with console.LIFECYCLE_LOCKS['wx2']:
            self.assertEqual(console.start_reset('wx2', 'wx2', 'simple', 'a'*12)[1], 409)

    def test_stale_reset_preserves_data(self):
        stage = self.root / '.reset-wx2'
        stage.mkdir()
        (stage / 'keep').touch()
        with self.assertRaisesRegex(ValueError, '上次重置'):
            self.reset()
        self.assertTrue((stage / 'keep').exists())
        self.assertTrue((self.data / 'private').exists())

    def test_web_guard(self):
        req = Mock(path='/api/reset', headers={})
        req._body.return_value = dict(name='wx2', confirm='wx2')
        req._authed.return_value = False
        console.Handler._post(req)
        self.assertEqual(req._json.call_args.args[1], 401)
        req._authed.return_value = True
        console.Handler._post(req)
        self.assertEqual(req._json.call_args.args[1], 403)

    def test_rendered_page(self):
        js = next(s for s in re.findall(r'<script[^>]*>(.*?)</script>', console.PAGE, re.S) if 'showReset' in s)
        node = shutil.which('node') or shutil.which('node.exe')
        subprocess.run([node, '--check'], input=js.encode(), check=True)
        self.assertIn('id="reset-status"', console.PAGE)
        for marker in ('id="ps-dialog"', 'id="phone-templates"', 'id="ps-advanced"', 'id="ps-record"'):
            self.assertIn(marker, console.PAGE)
        subprocess.run([node, str(host.parent / 'tests/phone_setup_test.js') if not node.endswith('.exe') else 'cloudphone/tests/phone_setup_test.js'], check=True)

    def test_profile_overrides(self):
        setup = console.phone_setup
        values = setup.validated(dict(persona='shenzhen', carrier='unicom', resolution='720x1600',
                                      rotation='1', dns='off', brightness='128', timeout='60000'))
        stage = self.root / 'new'
        (stage / 'wx2').mkdir(parents=True)
        p = setup.prepare(self.root, 'wx2', stage, True, values)
        self.assertEqual(p['geo']['city'], 'Shenzhen')
        self.assertIn('UNICOM', p['sim']['oplong'].upper())
        wm = {}
        def run(args):
            if args[3] != 'wm':
                return self.command(args)
            if len(args) == 6:
                wm[args[4]] = args[5]
            return wm[args[4]]
        setup.apply_settings('wx2', values, run)
        self.assertEqual(wm, {'size':'720x1600', 'density':'293'})
        self.assertEqual(self.settings['private_dns_mode'], 'off')
        self.assertEqual(self.settings['user_rotation'], '1')
        with self.assertRaises(RuntimeError):
            setup.apply_settings('wx2', values, lambda args: 'wrong')

    def test_templates_and_advanced_settings(self):
        setup = console.phone_setup
        with patch.object(setup, 'STORE', self.root / 'phone-templates.json'):
            base = setup.templates()
            self.assertEqual(list(base), [setup.BUILTIN])
            self.assertEqual(base[setup.BUILTIN]['model'], 'rubens')
            self.assertEqual(base[setup.BUILTIN]['app_version'], 'v879')
            self.assertNotIn('label', base[setup.BUILTIN])
            with self.assertRaisesRegex(ValueError, '内置模板只读'):
                setup.change_template({'action': 'save', 'title': setup.BUILTIN, 'profile': {}})
            with self.assertRaisesRegex(ValueError, '内置模板只读'):
                setup.change_template({'action': 'delete', 'title': setup.BUILTIN})
            res = setup.change_template({'action': 'save', 'title': '运营-上海', 'profile': {'persona': 'shanghai', 'wifi_band': 'g', 'wifi_signal': '-48', 'theme': 'yes'}})
            self.assertTrue(res['ok'])
            self.assertIn('运营-上海', res['templates'])
            self.assertEqual(res['templates']['运营-上海']['wifi_band'], 'g')
            with self.assertRaisesRegex(ValueError, '名称已存在'):
                setup.change_template({'action': 'save', 'title': '运营-上海', 'profile': {}})
            res2 = setup.change_template({'action': 'delete', 'title': '运营-上海'})
            self.assertEqual(list(res2['templates']), [setup.BUILTIN])
        with self.assertRaisesRegex(ValueError, '预装微信'):
            setup.validated({'apps': 'system', 'launch': 'wechat'})
        with self.assertRaisesRegex(ValueError, '关闭定位'):
            setup.validated({'location': 'city', 'location_access': 'off'})
        values = setup.validated({'wifi_band': 'g', 'wifi_signal': '-58', 'theme': 'yes', 'location_access': 'on', 'auto_time': '1', 'lock_notifications': '0'})
        stage = self.root / 'adv'
        (stage / 'wx2').mkdir(parents=True)
        p = setup.prepare(self.root, 'wx2', stage, True, values)
        self.assertEqual(p['wifi']['band'], 'g')
        self.assertEqual(p['wifi']['rssi'], -58)
        cmd_state = {'night': 'no', 'loc': 'false'}
        def run(args):
            if args[3:6] == ['cmd', 'uimode', 'night']:
                if len(args) == 7:
                    cmd_state['night'] = args[6]
                return 'Night mode: ' + cmd_state['night']
            if args[3:5] == ['cmd', 'location']:
                if args[5] == 'set-location-enabled':
                    cmd_state['loc'] = args[6]
                    return ''
                return cmd_state['loc']
            return self.command(args)
        setup.apply_settings('wx2', values, run)
        self.assertEqual(cmd_state, {'night': 'yes', 'loc': 'true'})
        self.assertEqual(self.settings['auto_time'], '1')
        self.assertEqual(self.settings['lock_screen_show_notifications'], '0')
        req = Mock(path='/api/phone-templates', headers={})
        req._body.return_value = {'action': 'save', 'title': 't1', 'profile': {}}
        req._authed.return_value = False
        console.Handler._post(req)
        self.assertEqual(req._json.call_args.args[1], 401)
        req._authed.return_value = True
        console.Handler._post(req)
        self.assertEqual(req._json.call_args.args[1], 403)

    def test_invalid_profile(self):
        for value in [{'model':'bad'}, {'label':'a' * 41}, {'other':'x'}, {'network':[]}]:
            self.assertEqual(console.start_reset('wx2', 'wx2', 'deep', 'a'*12, value)[1], 400)

    def test_occupied(self):
        self.assertFalse(console.phone_setup.vacant(self.root, 'wx2', []))
        self.assertFalse(console.phone_setup.vacant(self.root, 'wx4', ['wx4']))
        self.assertTrue(console.phone_setup.vacant(self.root, 'wx4', []))

    def test_create(self):
        shutil.rmtree(self.data)
        (self.root / 'seed').rename(self.root / '.phone-seed')
        with patch.object(console, 'require_empty') as guard:
            result = console.reset_transaction('wx2', lambda s: None, self.root, '', False, None, 'create')
        self.assertEqual(result, 'abc')
        self.assertEqual(guard.call_count, 2)
        self.assertFalse((self.data / 'private').exists())


class DeliveryStateTests(unittest.TestCase):
    """The handoff badge must survive a service restart and clear on use."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / 'reset-state.json'
        for patcher in (patch.object(console, 'RESET_STATE_FILE', str(self.state)),
                        patch.object(console, 'RESET_STATUS', {})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def job(self, name='wx4', state='done', code='7a1e6750b81a', message='深度清理 · 初始化完成'):
        console.RESET_STATUS[name] = {'state': state, 'message': message,
                                      'code': code, 'ts': 1797170717.68}

    def row(self, **over):
        row = {'name': 'wx4', 'state': 'running', 'container_id': '7a1e6750b81a9c33',
               'wechat': {'package': WECHAT, 'logged_in': False},
               'agent': {'package': AGENT, 'enrolled': False}}
        row.update(over)
        return row

    def test_roundtrip_keeps_done(self):
        self.job()
        console.save_reset_status()
        console.RESET_STATUS.clear()
        console.RESET_STATUS.update(console.load_reset_status())
        self.assertEqual(console.RESET_STATUS['wx4']['state'], 'done')
        self.assertEqual(console.delivery_state('wx4', self.row()), 'ready')

    def test_interrupted_job_is_not_ready(self):
        self.job(state='running', code=None)
        console.save_reset_status()
        loaded = console.load_reset_status()
        self.assertEqual(loaded['wx4']['state'], 'failed')
        console.RESET_STATUS.clear()
        console.RESET_STATUS.update(loaded)
        self.assertEqual(console.delivery_state('wx4', self.row(code=None)), '')
        self.assertIn('重新检查', console.RESET_STATUS['wx4']['message'])

    def test_wechat_login_clears_ready(self):
        self.job()
        self.assertEqual(console.delivery_state('wx4', self.row()), 'ready')
        self.assertEqual(console.delivery_state(
            'wx4', self.row(wechat={'package': WECHAT, 'logged_in': True})), '')

    def test_agent_enrolment_clears_ready(self):
        self.job()
        self.assertEqual(console.delivery_state(
            'wx4', self.row(agent={'package': AGENT, 'enrolled': True})), '')

    def test_replaced_container_clears_ready(self):
        self.job()
        self.assertEqual(console.delivery_state(
            'wx4', self.row(container_id='ffffffffffff0000')), '')

    def test_stopped_container_is_not_ready(self):
        self.job()
        self.assertEqual(console.delivery_state('wx4', self.row(state='exited')), '')

    def test_missing_packages_are_not_ready(self):
        self.job()
        self.assertEqual(console.delivery_state('wx4', self.row(wechat={})), '')
        self.assertEqual(console.delivery_state('wx4', self.row(agent={'package': ''})), '')

    def test_no_job_is_not_ready(self):
        self.assertEqual(console.delivery_state('wx4', self.row()), '')

    def test_corrupt_state_file(self):
        self.state.write_text('{not json')
        self.assertEqual(console.load_reset_status(), {})

if __name__ == '__main__':
    unittest.main()
