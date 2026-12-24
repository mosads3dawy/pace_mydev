#!/usr/bin/python3
# reonline.py [host]: a mirror / raidz leg that was REMOVED or UNAVAIL and whose disk is back under the same name is
# brought online again (test 3130: the pool stayed DEGRADED after its partner node returned).  zfs-zed does not run here.
# Only DEGRADED pools are looked at (never a SUSPENDED one: a zpool command on it hangs); OFFLINE and FAULTED legs are
# left alone.  A leg that does not come online is tried again after RETRYSECS, and logged only when the result changes.
import json, os, re, subprocess, time
LOGFILE = '/root/reonline.log'
LASTFILE = '/root/reonline.last'
KSTAT = '/proc/spl/kstat/zfs'
RETRYSECS = 60

def run(cmd, secs):
 try:
  res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=secs)
  return res.returncode, res.stdout.decode('utf-8', 'replace')
 except (OSError, subprocess.TimeoutExpired) as e:
  return -1, str(e)

def degradedpools():
 pools = []
 try:
  names = os.listdir(KSTAT)
 except OSError:
  return pools
 for pool in names:
  try:
   with open(KSTAT+'/'+pool+'/state') as f:
    if f.read().strip() == 'DEGRADED':
     pools.append(pool)
  except OSError:
   pass
 return pools

def lostlegs(status):
 # (path, state) of every leg that is REMOVED or UNAVAIL; a leg shown by its guid carries "was <path>"
 legs = []
 for line in status.split('\n'):
  m = re.match(r'\s+(\S+)\s+(REMOVED|UNAVAIL)\b(?:.*?\bwas (\S+))?', line)
  if m:
   path = m.group(3) or m.group(1)
   if path.startswith('/dev/'):
    legs.append((path, m.group(2)))
 return legs

def legstate(status, path):
 for line in status.split('\n'):
  words = line.split()
  if len(words) > 1 and (words[0] == path or path in words):
   return words[1]
 return 'unknown'

def diskhost(path):
 rc, out = run(['/usr/sbin/udevadm', 'info', '--query=property', '--name='+os.path.realpath(path)], 10)
 m = re.search(r'^ID_PATH=.*?(dhcp[0-9]+):', out, re.M)
 return m.group(1) if m else 'local'

def reonline():
 if os.path.exists('/.dockerenv') or os.path.isdir('/sys/class/net/eth10'):
  return    # container flavour: one kernel, closthost.sh handles its disks
 pools = degradedpools()
 if not pools:
  return
 import fcntl
 with open(LASTFILE, 'a+') as f:
  try:
   fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
  except OSError:
   return
  f.seek(0)
  try:
   last = json.loads(f.read() or '{}')
  except ValueError:
   last = {}
  for pool in pools:
   rc, status = run(['/usr/sbin/zpool', 'status', '-P', pool], 30)
   if rc != 0:
    continue
   for path, was in lostlegs(status):
    key = pool+' '+path
    if not os.path.exists(path) or time.time() - last.get(key, [0, ''])[0] < RETRYSECS:
     continue
    # the whole disk, not the partition: with autoexpand=on zpool relabels, and on a -part1 name that fails
    # ('cannot relabel ...: unable to read disk capacity', lab finding)
    rc, out = run(['/usr/sbin/zpool', 'online', pool, re.sub(r'-part[0-9]+$', '', path)], 60)
    time.sleep(3)
    _, after = run(['/usr/sbin/zpool', 'status', '-P', pool], 30)
    now = legstate(after, path) + (' resilvering' if 'resilver in progress' in after else '')
    leg = re.sub(r'-part[0-9]+$', '', os.path.basename(path))
    msg = (pool+' leg '+leg+' was '+was+', its disk is back (host '+diskhost(path)+'): zpool online rc '+str(rc)
           +', now '+now+('' if rc == 0 else ' '+' '.join(out.split())))
    if last.get(key, [0, ''])[1] != msg:
     with open(LOGFILE, 'a') as log:
      log.write(time.strftime('%Y-%m-%d %H:%M:%S ')+msg+'\n')
    last[key] = [time.time(), msg if not now.startswith('ONLINE') else '']
  f.seek(0)
  f.truncate()
  f.write(json.dumps(last))

if __name__ == '__main__':
 reonline()
