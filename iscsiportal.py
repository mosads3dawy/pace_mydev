#!/usr/bin/python3
# iscsiportal.py -- QSD5.382 (test 3073, QX-566): an iSCSI address answers only when its LUNs can be logged into.
# Before, iscsi.sh put the address up first and the target was created with targetcli's default portal 0.0.0.0:3260, so for
# the seconds between that and the initiator ACLs (up to 60 s with a backstore retry) a login was refused 'not authorized'
# (0x0202), which an initiator need not retry.  Now the target has no portal until every volume of the address is mapped;
# then the address is added and the portal(s) created.  Until then an initiator gets no connection and retries.
# usage: iscsiportal.py publish <ip>                      the caller (addzfsvolumeastarget.sh) holds the lock
#        iscsiportal.py publish <ip> --tried <vol,vol>    VolumeCheck.py after its pass: a volume it tried and could not map
#                                                         no longer holds the others back
# A target that already has a portal serves: a missing port is created at once and its portals are never removed here.
import fcntl, glob, os, subprocess, sys, time
import lunmap

def records(ip):
    out = lunmap.run('/TopStor/getvols.sh', 'iscsi') or ''
    return [f for f in (x.strip().split('/') for x in out.split('\n')) if len(f) > 5 and f[2] == ip]

def ready(f):
    # the backstore of the volume is a LUN of the target and each initiator of its list has it mapped
    bs = lunmap.backstore(f[1])
    if not bs:
        return False
    tpg = lunmap.CFS + '/iscsi/iqn.2016-03.com.' + f[2].replace('.', '') + ':data/tpgt_1'
    target = os.path.realpath(bs)
    if not any(os.path.islink(x) and os.path.realpath(x) == target for x in glob.glob(tpg + '/lun/lun_*/*')):
        return False
    have = lunmap.mapped(bs, f[2])
    return all(i in have for i in lunmap.initiators('/'.join(f)))

def missing(ip, recs):
    np = lunmap.CFS + '/iscsi/iqn.2016-03.com.' + ip.replace('.', '') + ':data/tpgt_1/np'
    have = os.listdir(np) if os.path.isdir(np) else []
    ports = sorted({f[4] for f in recs if f[4].isdigit()})
    return any(x.startswith(ip + ':') for x in have), [p for p in ports if ip + ':' + p not in have], ports

def address(ip, subnet):
    # cmynodeaddr.sh only when the address is not on the interface and the connection (it re-adds it)
    want = ip + '/' + (subnet if subnet.isdigit() else '24')
    conn = (lunmap.run('nmcli', '-g', 'ipv4.addresses', 'conn', 'show', 'cmynode') or '').replace(' ', '')
    dev = [l.split()[3] for l in (lunmap.run('ip', '-o', '-4', 'addr', 'show') or '').splitlines() if len(l.split()) > 3]
    if want not in conn.strip().split(',') or want not in dev:
        subprocess.run(['/TopStor/cmynodeaddr.sh', 'add', ip, want.split('/')[1]])

def publish(ip, tried=None):
    if not os.path.isdir(lunmap.CFS + '/iscsi/iqn.2016-03.com.' + ip.replace('.', '') + ':data/tpgt_1'):
        return
    recs = records(ip)
    if not recs:
        return
    serving, absent, ports = missing(ip, recs)
    if not serving:
        done = [f for f in recs if ready(f)]
        wait = [f[1] for f in recs if f not in done and (tried is None or f[1] not in tried)]
        if not done or wait:
            print('iscsiportal: %s not announced yet, not mapped: %s' % (ip, ','.join(f[1] for f in recs if f not in done)))
            return
    elif tried is not None and not absent:
        return
    address(ip, recs[0][3])
    for port in absent:
        subprocess.run(['targetcli', 'iscsi/iqn.2016-03.com.' + ip.replace('.', '') + ':data/tpg1/portals', 'create', ip, port])
    for port in ports:
        subprocess.run(['/pace/iscsiportfw.sh', 'open', port])
    if tried is not None:      # addzfsvolumeastarget.sh saves the configuration itself
        subprocess.run(['targetcli', 'saveconfig'], stdout=subprocess.DEVNULL)

if __name__ == '__main__':
    if len(sys.argv) < 3 or sys.argv[1] != 'publish':
        sys.exit('usage: iscsiportal.py publish <ip> [--tried vol,vol]')
    sys.stdout.reconfigure(line_buffering=True)
    if len(sys.argv) > 4 and sys.argv[3] == '--tried':
        with open(lunmap.LOCK, 'a') as lock:
            for attempt in range(120):
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    time.sleep(1)
            else:
                sys.exit(1)     # VolumeCheck.py tries again in the next pass
            publish(sys.argv[2], set(sys.argv[4].split(',')))
    else:
        publish(sys.argv[2])
