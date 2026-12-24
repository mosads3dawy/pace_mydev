#!/usr/bin/python3
import os,subprocess,sys, datetime, time
from etcdgetpy import etcdget as get

# QSD5.349: the read of the table, the read of the Snapperiod records and the install run under the lock that
# TopStor/DGdestroyPool takes for its filter (flock on /TopStordata/cronfile.lock).  Without it an etctocron that read the
# table (or the records) before a pool delete and installed after the delete's filter wrote the deleted pool's lines back
# (a 'pump.sh RemoteSnapshotnowOnce' line of the pool: etctocron keeps every line without 'nowhost'), and two etctocron
# runs at once shared /TopStordata/crons.  Not taken in 60 s (or the lock file cannot be opened): it runs without it.
LOCKFILE = '/TopStordata/cronfile.lock'
LOCKWAIT = 60
LOGFILE = '/root/etctocron.log'
LOGMAX = 5 * 1024 * 1024

def cronlog(msg):
 print(msg)
 try:
  if os.path.exists(LOGFILE) and os.path.getsize(LOGFILE) > LOGMAX:
   os.replace(LOGFILE, LOGFILE+'.1')
  with open(LOGFILE,'a') as f:
   f.write(datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S ')+msg+'\n')
 except OSError:
  pass

def cronlock(path=LOCKFILE, wait=LOCKWAIT):
 try:
  import fcntl
  f = open(path, 'a')
 except Exception:
  return None
 end = time.time() + wait
 while True:
  try:
   fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
   return f
  except (BlockingIOError, PermissionError):
   if time.time() >= end:
    f.close()
    return None
   time.sleep(0.2)
  except Exception:
   f.close()
   return None

def etctocron(leaderip, period='--prefix'):
 lock = cronlock()
 try:
  _etctocron(leaderip, period)
 finally:
  if lock is not None:
   lock.close()

def _etctocron(leaderip, period='--prefix'):
 cmdline='/bin/crontab -l'
 crons=subprocess.run(cmdline.split(),stdout=subprocess.PIPE).stdout
 # decoded, not str(bytes): an apostrophe in the table (pgrep -f '...') turned the repr into b"..." and crontab refused it
 crons=crons.decode('utf-8','replace').split('\n')
 crons=[x for x in crons if 'nowhost' not in x and len(x) > 5 ]
 cronstr=''
 for x in crons:
  cronstr+=x+'\n'
 etccron=get(leaderip,'Snapperiod',period)
 count = 0
 for x in etccron:
  # one record that is no schedule is skipped: it must not stop the others from being installed
  try:
   cronid = str(x[0].split('/')[4])
   yleft, yright = str(x[1]).split('/TopStor')[:2]
  except (IndexError, ValueError):
   if x != '_1':
    cronlog('not a schedule record, skipped: '+str(tuple(x) if isinstance(x,(list,tuple)) else x))
   continue
  yleft=yleft.replace('%',' ')
  yright=yright.replace('%',' ')
  count += 1
  cronstr += yleft+' /TopStor/putcron.sh /TopStor/etcdput.py '+leaderip+' call/'+cronid+' /TopStor'+yright.replace(' ','::')+'\n'
 print(cronstr)
 with open('/TopStordata/crons','w') as f:
  f.write(cronstr)
 cmdline='/bin/crontab /TopStordata/crons'
 res = subprocess.run(cmdline.split(),stdout=subprocess.PIPE,stderr=subprocess.PIPE)
 if res.returncode == 0:
  cronlog('table installed, '+str(count)+' schedule lines')
 else:
  cronlog('crontab refused (rc '+str(res.returncode)+'): '+' '.join(res.stderr.decode('utf-8','replace').split()))

if __name__=='__main__':
 etctocron(*sys.argv[1:])
