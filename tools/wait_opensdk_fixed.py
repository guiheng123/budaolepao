# -*- coding: utf-8 -*-
"""wait_opensdk 的修复版。

frida 16.7.19 在 MuMu + QQ 8.9.33 上，会把前台的
`com.tencent.mobileqq:openSdk` 进程按应用名报成 "QQ"，按进程名精确匹配永远
匹配不到。这里除了按名字匹配外，再用 get_frontmost_application() 的 pid 兜底。

用法：
  python wait_opensdk_fixed.py
  python wait_opensdk_fixed.py --duration 30
  python wait_opensdk_fixed.py --interval 0.2 --addr 127.0.0.1:27042
"""
import argparse
import os
import sys
import time

import frida

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CERT_CANDIDATES = [
    os.path.join(HERE, 'official_cert.der'),
    os.path.join(ROOT, 'tools', 'official_cert.der'),
    os.path.join(os.getcwd(), 'official_cert.der'),
    os.path.join(os.getcwd(), 'tools', 'official_cert.der'),
]
TARGET_PROC = 'com.tencent.mobileqq:openSdk'
TARGET_PKG = 'com.lptiyu.tanke'
FRIDA_ADDR = '127.0.0.1:27042'
# 这些包名下任意进程在前台时，都用它的 pid 兜底（QQ/TIM/QQ极速版/QQ HD）
QQ_PKGS = ('com.tencent.mobileqq', 'com.tencent.tim',
           'com.tencent.minihd.qq', 'com.tencent.qqlite')

JS = r'''
const HEX = 'CERT_HEX_PLACEHOLDER';
const TARGET = 'TARGET_PKG';
const bytes = [];
for (let i = 0; i + 1 < HEX.length; i += 2) {
  let v = parseInt(HEX.substr(i, 2), 16);
  if (v > 127) v -= 256;
  bytes.push(v);
}

Java.perform(function () {
  const Signature = Java.use('android.content.pm.Signature');
  const official = Signature.$new(bytes);
  const SigArr = Java.array('android.content.pm.Signature', [official]);

  function fix(pi, where) {
    if (!pi) return pi;
    try {
      pi.signatures.value = SigArr;
      send({ t: 'patch', where: where });
    } catch (e) { send({ t: 'err', where: where, e: e.message }); }
    return pi;
  }

  send({ t: 'ready' });

  const PM = Java.use('android.app.ApplicationPackageManager');
  ['getPackageInfo', 'getPackageInfoAsUser'].forEach(function (m) {
    try {
      PM[m].overloads.forEach(function (ov) {
        if (ov.argumentTypes.length !== 2) return;
        if (ov.argumentTypes[0].className !== 'java.lang.String') return;
        if (!/int|PackageInfoFlags/.test(ov.argumentTypes[1].className)) return;
        ov.implementation = function (pkg, flags) {
          const r = ov.call(this, pkg, flags);
          if (pkg === TARGET) fix(r, m + '(' + ov.argumentTypes[1].className + ')');
          return r;
        };
        send({ t: 'hook', what: m + '(' + ov.argumentTypes[1].className + ')' });
      });
    } catch (e) { send({ t: 'err', what: m, e: e.message }); }
  });

  try {
    const SI = Java.use('android.content.pm.SigningInfo');
    SI.getApkContentsSigners.implementation = function () { return SigArr; };
    SI.getSigningCertificateHistory.implementation = function () { return SigArr; };
    send({ t: 'hook', what: 'SigningInfo' });
  } catch (e) { send({ t: 'err', what: 'SigningInfo', e: e.message }); }

  try {
    PM.getInstalledPackages.overload('int').implementation = function (flags) {
      const list = this.getInstalledPackages(flags);
      for (let i = 0; i < list.size(); i++) {
        const pi = list.get(i);
        if (pi.packageName.value === TARGET) fix(pi, 'getInstalledPackages');
      }
      return list;
    };
    send({ t: 'hook', what: 'getInstalledPackages' });
  } catch (e) { send({ t: 'err', what: 'getInstalledPackages', e: e.message }); }
});
'''


def build_script(cert_hex):
    return JS.replace('CERT_HEX_PLACEHOLDER', cert_hex).replace('TARGET_PKG', TARGET_PKG)


def find_cert():
    for path in CERT_CANDIDATES:
        if os.path.isfile(path):
            return path
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description='QQ openSdk 签名伪造（兼容 frida 里进程名为 QQ 的情况）')
    parser.add_argument('--addr', default=FRIDA_ADDR)
    parser.add_argument('--duration', type=float, help='运行指定秒数后退出（测试用）')
    parser.add_argument('--interval', type=float, default=0.5)
    args = parser.parse_args(argv)

    cert_path = find_cert()
    if cert_path is None:
        print('缺少证书文件（试过：%s）' % ', '.join(CERT_CANDIDATES), flush=True)
        return 1
    cert_hex = open(cert_path, 'rb').read().hex()
    print('[+] 证书：%s' % cert_path, flush=True)

    dev = frida.get_device_manager().add_remote_device(args.addr)
    print('连上 frida %s，等待 %s 出现 ...' % (args.addr, TARGET_PROC), flush=True)

    deadline = time.monotonic() + args.duration if args.duration else None
    hooked = {}
    last_report = time.monotonic()
    while deadline is None or time.monotonic() < deadline:
        try:
            procs = {p.pid: p.name for p in dev.enumerate_processes()}
            front = None
            try:
                front = dev.get_frontmost_application()
            except Exception:
                pass

            targets = {pid: name for pid, name in procs.items()
                       if name == TARGET_PROC or (name or '').endswith(':openSdk')}
            if front is not None and getattr(front, 'pid', 0) and front.identifier in QQ_PKGS:
                targets.setdefault(front.pid, front.name or front.identifier)

            for pid, name in targets.items():
                if pid in hooked:
                    continue
                try:
                    session = dev.attach(pid)
                    sc = session.create_script(build_script(cert_hex))
                    sc.on('message', lambda m, d: print('[openSdk]', m.get('payload', m), flush=True))
                    sc.load()
                    hooked[pid] = session
                    print('>>> 已挂 hook: %s (pid %d)' % (name, pid), flush=True)
                except Exception as e:
                    print('attach 失败', pid, e, flush=True)

            for pid in list(hooked):
                if pid not in procs:
                    hooked.pop(pid, None)

            if not hooked and time.monotonic() - last_report > 10:
                last_report = time.monotonic()
                qq = {p: n for p, n in procs.items() if n and 'tencent' in n.lower()}
                print('... 仍在等待：QQ 进程 %s；前台 %s' % (qq or '无', front), flush=True)
        except Exception as e:
            print('轮询异常:', e, flush=True)
        time.sleep(args.interval)
    print('[+] 结束（已挂 %d 个进程）' % len(hooked), flush=True)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('exit')
