#!/usr/bin/python3
# Which "free" disks must NOT be taken by an automatic disk selection (spare replacement, take-over cache).
#
# The free list is every disk that no ready node reports in one of its pools.  So the legs of a pool whose owner is down
# also look free, and 'zpool replace -f' overrides ZFS's own "is part of another pool" refusal (QC test 3048 step 15176,
# QX-534: the leader resilvered its pool over the only reachable leg of the dead follower's pool, which was lost).
# Idea of upstream QSD5.352-r10s sparereserved(), for every flavour; the membership is read from the label on the disk
# itself (zdb -l), so it does not depend on etcd keys, on the pool being importable here or on the device name.
# A disk is reserved when
#   'zpool status' of this node names it (a disk named only as the old path, 'was ...', of a missing leg: only while it
#     still carries a label; a blanked disk may take its old place again);
#   its label belongs to a pool that is not destroyed and not imported here: exported, waiting for a take-over, its owner
#     lost, or imported on another node.  (Free again: a stale leg of a pool imported here, or of a pool imported on a
#     ready node whose current id, ActPool/<pool>, is another one; a deleted pool, destroyedpool/<pool>);
#   a pool operation that was just requested uses it (leader key pendingdisk/<disk>, written by fapi);
#   anything above cannot be determined (fail closed).
import glob, json, os, re, subprocess, sys
from time import sleep, time as stamp
from etcdgetpy import etcdget as get

BYID = '/dev/disk/by-id/'
PENDINGSECS = 300
DESTROYED = '2'          # POOL_STATE_DESTROYED in a label
RESERVELOG = '/root/sparereserve.log'
RESERVENOW = '/root/sparereserve.now'
# QSD5.422 (QC 675 step 1): every pass read the label of every free disk again, several MB/s of reads on an idle cluster.
# The periodic filter of the free list may use a label read within LABELSECS; a check made right before a disk is used
# reads the disk (and refreshes the cache).  A label that could not be read is never cached.
LABELCACHE = '/root/sparereserve.labels'
LABELSECS = 120

def run(args, secs):
 # (rc, stdout, stderr); rc None when the command is missing or did not end in time
 try:
  r = subprocess.run(['timeout', str(secs)]+args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
 except OSError:
  return None, '', ''
 if r.returncode == 124:
  return None, '', ''
 return r.returncode, r.stdout.decode('utf-8', 'replace'), r.stderr.decode('utf-8', 'replace')

def partitions(base):
 return sorted(p for p in glob.glob(base+'-part*') if not p.endswith('-part9'))

def hasgpt(base):
 try:
  with open(base, 'rb') as f:
   head = f.read(8192)
 except OSError:
  return False
 return b'EFI PART' in (head[512:520], head[4096:4104])

def cacheread():
 try:
  with open(LABELCACHE) as f:
   return json.load(f)
 except (OSError, ValueError):
  return {}

def labels(name, maxage=0):
 base = BYID+name
 cache = cacheread()
 if maxage and os.path.exists(base):
  row = cache.get(name)
  if row and 0 <= stamp()-row[0] < maxage and row[1] == partitions(base):
   return [tuple(c) for c in row[2]]
 claims = readlabels(name)
 if claims is None:
  cache.pop(name, None)
 else:
  cache[name] = [stamp(), partitions(base), claims]
 try:
  with open(LABELCACHE+'.tmp', 'w') as f:
   json.dump(cache, f)
  os.replace(LABELCACHE+'.tmp', LABELCACHE)
 except OSError:
  pass
 return claims

def readlabels(name):
 # [(pool, guid, state)] of the ZFS labels on disk <name>; None when they cannot be read
 base = BYID+name
 if not os.path.exists(base):
  return None
 run(['/sbin/blockdev', '--flushbufs', base], 30)   # another node writes these disks
 parts = partitions(base)
 if not parts and hasgpt(base):
  # partitioned by another node, this kernel has not read the table yet
  rc, _, _ = run(['/sbin/blockdev', '--rereadpt', base], 30)
  run(['/usr/bin/udevadm', 'settle'], 30)
  sleep(1)
  parts = partitions(base)
  if not parts and rc != 0:
   return None           # (a table that was read and is empty: the whole disk is checked below)
 claims = []
 for dev in parts or [base]:
  run(['/sbin/blockdev', '--flushbufs', dev], 30)
  rc, out, err = run(['/sbin/zdb', '-l', dev], 30)
  text = out+err
  if rc == 2 and 'failed to unpack label' in text and 'failed to read' not in text:
   continue              # no ZFS label there
  if rc != 0:
   return None
  claim = {}
  for line in out.split('\n') + ['LABEL']:
   if line.startswith('LABEL') or line.startswith('---'):
    # a spare or cache device has no pool name: nothing of a pool to lose.  A label of txg 0 (a leg that was detached
    # or never committed) is none for ZFS either (zpool import skips it)
    if 'name' in claim and claim.get('txg') != '0':
     claims.append((claim['name'], claim.get('pool_guid', ''), claim.get('state', '')))
    claim = {}
    continue
   m = re.match(r"^    (name|pool_guid|state|txg):\s*'?([^']*)'?\s*$", line)
   if m:
    claim[m.group(1)] = m.group(2)
 return claims

def rows(leaderip, prefix):
 # {name: value} under a leader prefix; None when etcd cannot be read
 res = get(leaderip, prefix, '--prefix')
 if 'not reachable' in str(res):
  return None
 out = {}
 for row in res:
  if isinstance(row, (list, tuple)) and len(row) > 1 and str(row[0]).startswith(prefix):
   out[str(row[0])[len(prefix):]] = str(row[1])
 return out

def reserved(leaderip, allinfo, names, log=False, maxage=0):
 # {disk name: reason} for those of <names> that must not be used now
 names = list(names)
 why = {}
 if names:
  rc, imported, _ = run(['/sbin/zpool', 'list', '-H', '-o', 'name'], 30)
  src, status, _ = run(['/sbin/zpool', 'status', '-P'], 60)
  destroyed = rows(leaderip, 'destroyedpool/')
  actpool = rows(leaderip, 'ActPool/')
  pending = rows(leaderip, 'pendingdisk/')
  ready = rows(leaderip, 'ready/')
  if rc != 0 or src != 0 or None in (destroyed, actpool, pending, ready):
   why = dict((n, 'unknown: zpool or the leader etcd gave no answer') for n in names)
  else:
   imported = set(imported.split())
   destroyed = set(p for p, v in destroyed.items() if v not in ('_1', '-1', '', 'None'))
   elsewhere = set(p for p, v in allinfo.get('pools', {}).items()
                   if p != 'pree' and str(v.get('host')) in ready and p not in imported)
   instatus, wasnamed, last = set(), set(), ''
   for word in status.split():
    names_ = wasnamed if last == 'was' else instatus
    if word.startswith('/dev/'):
     names_.add(os.path.realpath(word))
    names_.add(re.sub(r'-part[0-9]+$', '', word.rsplit('/', 1)[-1]))
    last = word
   for n in names:
    devs = set(os.path.realpath(d) for d in [BYID+n]+partitions(BYID+n))
    if n in instatus or devs & instatus:
     why[n] = 'in an imported pool (zpool status)'
     continue
    try:
     since = float(pending.get(n, 0))
    except ValueError:
     since = stamp()
    if stamp() - since < PENDINGSECS:
     why[n] = 'used by a pending pool operation'
     continue
    claims = labels(n, maxage)
    if claims is None:
     why[n] = 'unknown: its label cannot be read on this node'
     continue
    if (n in wasnamed or devs & wasnamed) and any(c[2] != DESTROYED for c in claims):
     why[n] = 'the disk of a missing leg of an imported pool, still labelled'
     continue
    for pool, guid, state in claims:
     if state == DESTROYED or pool in destroyed or pool in imported:
      continue
     if pool in elsewhere and actpool.get(pool) and actpool[pool] != guid:
      continue
     why[n] = 'member of pool '+pool+(' imported on another node' if pool in elsewhere else ' that is not imported')
     break
 if log:
  reservelog(why)
 return why

def reservelog(why):
 now = '\n'.join(sorted(k+' '+v for k, v in why.items())) or 'none'
 try:
  with open(RESERVENOW) as f:
   old = f.read()
 except OSError:
  old = ''
 if old == now:
  return
 try:
  with open(RESERVENOW, 'w') as f:
   f.write(now)
  with open(RESERVELOG, 'a') as f:
   f.write(str(stamp())+' reserved now: '+now.replace('\n', '; ')+'\n')
 except OSError:
  pass

def labelledhere(pool):
 # a disk visible on this node carries a label of <pool> (and the label does not say destroyed)
 for base in glob.glob(BYID+'scsi-*'):
  if re.search(r'-part[0-9]+$', base):
   continue
  if any(c[0] == pool and c[2] != DESTROYED for c in (labels(os.path.basename(base)) or [])):
   return True
 return False

if __name__=='__main__':
 # sparereserve.py <leaderip> <host>: prints the reserved ones of the free disks of <host> (TopStor/fixcachelocality.py)
 from allphysicalinfo import getall
 import contextlib
 leaderip, host = sys.argv[1], sys.argv[2]
 with contextlib.redirect_stdout(sys.stderr):      # getall() prints
  allinfo = getall(leaderip)
  why = reserved(leaderip, allinfo, [n for n, d in allinfo['disks'].items()
                                     if d.get('host') == host and d.get('pool') == 'pree'])
 print('\n'.join(why))
