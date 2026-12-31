#!/usr/bin/python3
# The export log /root/iscsitarget.log (QSD5.390, test 3110, QX-619): one line per volume and initiator each time the pool is
# imported (or the LUN number changes), for mappings made now AND for those the saved target configuration brought back.
import json, os, re, socket, subprocess, sys
from time import strftime

LOG = '/root/iscsitarget.log'
STATE = '/root/iscsitarget.last'
MAXSIZE = 5 * 1024 * 1024

def mapping(acls, name):
    # {initiator: mapped LUN number} of the volume <name> in the 'targetcli ls .../acls' text
    found, iqn = {}, None
    for line in acls.split('\n'):
        m = re.search(r'o- (\S+) \.*\s*\[[^\]]*Mapped LUNs:', line)
        if m:
            iqn = m.group(1).lower()
            continue
        m = re.search(r'o- mapped_lun(\d+) ', line)
        if m and iqn and '-'+name+' (' in line:
            found[iqn] = m.group(1)
    return found

def epoch(pool, name):
    # changes on every import of the pool (the zvol link is made again) and on every boot
    try:
        with open('/proc/sys/kernel/random/boot_id') as f:
            boot = f.read().strip()
        return boot + ' ' + str(os.lstat('/dev/zvol/'+pool+'/'+name).st_mtime)
    except OSError:
        return ''

def record(vols):
    # vols: the 'pool/name/ip/...' lines of getvols.sh iscsi
    try:
        with open(STATE) as f:
            last = json.load(f)
    except (OSError, ValueError):
        last = {}
    now, lines, acls = {}, [], {}
    for res in vols:
        f = res.split('/')
        if len(f) < 6:
            continue
        pool, name, ip = f[0], f[1], f[2]
        stamp = epoch(pool, name)
        if not stamp:
            continue
        if ip not in acls:
            acls[ip] = subprocess.run(['targetcli','ls','/iscsi/iqn.2016-03.com.'+ip.replace('.','')+':data/tpg1/acls'],
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60).stdout.decode('utf-8')
        for iqn, lun in mapping(acls[ip], name).items():
            key = name+' '+iqn
            now[key] = [stamp, lun]
            if last.get(key) != now[key]:
                lines.append('%s %s pool %s volume %s address %s initiator %s: exported as mapped_lun%s\n'
                             % (strftime('%F %T'), socket.gethostname().split('.')[0], pool, name, ip, iqn, lun))
    if lines:
        if os.path.exists(LOG) and os.path.getsize(LOG) > MAXSIZE:
            os.replace(LOG, LOG+'.1')
        with open(LOG, 'a') as f:
            f.write(''.join(lines))
    if now != last:
        with open(STATE, 'w') as f:
            json.dump(now, f)
