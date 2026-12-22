#!/usr/bin/python3
# lunmap.py -- QSD5.379 (test 3065, QX-554): what an initiator knows an iSCSI volume by is kept ON the zvol, so it goes with
# the pool to the new owner.  Before, both existed only in the LIO configuration of the serving node: after a take-over the
# volumes were mapped in name order (an initiator's LUN 0 became another volume) and every LUN got a new SCSI serial.
#   zfs property iscsi:lunmap = <initiator>=<mapped LUN number>,...      iscsi:serial = unit serial of the backstore
# usage: lunmap.py serial <pool> <vol>                      the stored serial (nothing when there is none)
#        lunmap.py pick <pool> <vol> <ip> <initiator> [used,numbers]   the mapped LUN number for a new mapping
#        lunmap.py record <pool> <vol>                      store what LIO serves now (the caller holds the lock)
import fcntl, glob, os, re, socket, subprocess, sys, time

CFS = '/sys/kernel/config/target'
LOCK = '/root/addzfsvol.lock'   # the lock of addzfsvolumeastarget.sh

def run(*cmd):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, timeout=30)
    except subprocess.TimeoutExpired:
        print('lunmap: no answer:', ' '.join(cmd), file=sys.stderr)
        return None
    return p.stdout.decode('utf-8') if p.returncode == 0 else None

def props(pool, vol):
    # (map, serial) of the zvol; None when zfs does not answer (nothing may be written then)
    out = run('zfs', 'get', '-H', '-o', 'property,value', 'iscsi:lunmap,iscsi:serial', pool + '/' + vol)
    if out is None:
        return None
    vals = dict(l.split('\t', 1) for l in out.splitlines() if '\t' in l)
    nums = {}
    for item in vals.get('iscsi:lunmap', '-').split(','):
        iqn, _, num = item.rpartition('=')
        if iqn and num.isdigit():
            nums[iqn] = int(num)
    serial = vals.get('iscsi:serial', '-')
    return nums, '' if serial == '-' else serial

def initiators(res):
    fields = res.split('/')
    return [x.lower() for x in fields[5].split(',') if x and x != 'This_lun_is_not_mapped'] if len(fields) > 5 else []

def volrecord(pool, vol):
    # the SUMMARY record of /<pool>/iscsi.<vol>: pool/name/ip/subnet/port/initiators/...
    try:
        with open('/' + pool + '/iscsi.' + vol) as f:
            for line in f.readlines()[:2]:
                if 'SUMMARY' in line and 'ISCSI ' in line:
                    return line.split('ISCSI ', 1)[1].strip()
    except OSError:
        pass
    return ''

def pick(pool, vol, ip, iqn, used):
    # the stored number when it is free; else the lowest number that is neither used nor stored for another volume of this
    # initiator on the same address (the volume served first after a take-over must not take a later one's number)
    iqn = iqn.lower()
    mine = props(pool, vol)
    old = mine[0].get(iqn) if mine else None
    if old is not None and old not in used:
        return old
    reserved = set()
    for res in (run('/TopStor/getvols.sh', 'iscsi') or '').split('\n'):
        f = res.split('/')
        if len(f) > 5 and f[1] != vol and f[2] == ip and iqn in initiators(res):
            other = props(f[0], f[1])
            if other and iqn in other[0]:
                reserved.add(other[0][iqn])
    num = 0
    while num in used or num in reserved:
        num += 1
    if old is not None:
        print('lunmap: %s had LUN %d for %s, it is used: LUN %d' % (vol, old, iqn, num), file=sys.stderr)
    return num

def backstore(vol):
    # configfs directory of the backstore of this volume made by THIS node (zdN-<host>-<volume>), or ''
    tail = '-' + socket.gethostname().split('.')[0] + '-' + vol
    for path in glob.glob(CFS + '/core/iblock_*/zd*'):
        name = os.path.basename(path)
        if re.match(r'zd\d+' + re.escape(tail) + '$', name):
            return path
    return ''

def mapped(bs, ip):
    # {initiator: mapped LUN number} of the backstore in the target of this address, from configfs
    tpg = CFS + '/iscsi/iqn.2016-03.com.' + ip.replace('.', '') + ':data/tpgt_1'
    target = os.path.realpath(bs)
    nums = {}
    for link in glob.glob(tpg + '/acls/*/lun_*/*'):
        if not os.path.islink(link):
            continue
        tpglun = os.path.realpath(link)   # tpgt_1/lun/lun_<k>
        if any(os.path.islink(x) and os.path.realpath(x) == target for x in glob.glob(tpglun + '/*')):
            parts = link.split('/')
            nums[parts[-3].lower()] = int(parts[-2].split('_')[1])
    return nums

def record(pool, vol, res=''):
    res = res or volrecord(pool, vol)
    bs = backstore(vol)
    if not res or not bs:
        return
    old = props(pool, vol)
    if old is None:
        return
    ds = pool + '/' + vol
    # an initiator taken off the list loses its number; one that is listed but not mapped at this moment keeps it
    wanted = initiators(res)
    nums = {i: n for i, n in old[0].items() if i in wanted}
    nums.update({i: n for i, n in mapped(bs, res.split('/')[2]).items() if i in wanted})
    if nums != old[0]:
        if nums:
            run('zfs', 'set', 'iscsi:lunmap=' + ','.join('%s=%d' % x for x in sorted(nums.items())), ds)
        else:
            run('zfs', 'inherit', 'iscsi:lunmap', ds)
    try:
        with open(bs + '/wwn/vpd_unit_serial') as f:
            serial = f.read().split(':', 1)[1].strip()
    except (OSError, IndexError):
        return
    if serial and serial != old[1]:
        run('zfs', 'set', 'iscsi:serial=' + serial, ds)

def record_all(records):
    # VolumeCheck.py: LUNs served since before this version (upgrade) get their numbers and serials stored
    with open(LOCK, 'a') as lock:
        for attempt in range(30):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                time.sleep(1)
        else:
            return
        for res in records:
            f = res.split('/')
            if len(f) > 5:
                try:
                    record(f[0], f[1])   # the file is read again: a change may have come in between
                except Exception as e:
                    print('lunmap: record failed', f[1], e)

if __name__ == '__main__':
    cmd, pool, vol = sys.argv[1:4]
    if cmd == 'serial':
        got = props(pool, vol)
        if got and re.match(r'[0-9A-Fa-f-]{8,64}$', got[1]):
            print(got[1])
    elif cmd == 'pick':
        used = {int(x) for x in (sys.argv[6] if len(sys.argv) > 6 else '').split(',') if x.isdigit()}
        print(pick(pool, vol, sys.argv[4], sys.argv[5], used))
    elif cmd == 'record':
        record(pool, vol)
