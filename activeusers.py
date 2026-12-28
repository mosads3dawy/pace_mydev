#!/usr/bin/python3
# The client connections of THIS node, for GET volumes/connections (keys connections/user|dev/<host>_<kind>/<volume> in the
# leader's etcd, values joined by '/' in the same order).  QSD5.415 (QC 658 step 3): nothing ran this file, and it looked for
# containers named 'cifs' (they are CIFS-<ip> / HOMEE-<ip>) and knew SMB only.  Now SMB, NFS and iSCSI; run by zfsping.py.
import sys, re, glob, os
import subprocess
from etcddel import etcddel as dels
from etcdgetpy import etcdget as get
from etcdput import etcdput as put
from socket import gethostname as hostname

def run(cmd):
 try:
  return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15).stdout.decode('utf-8', 'replace')
 except (OSError, subprocess.TimeoutExpired):
  return ''

def smbclients(cont):
 # smbstatus -b: pid user group machine ..., smbstatus -S: share pid machine ...
 users = dict(re.findall(r'^(\d+)\s+(\S+)', run(['docker','exec',cont,'smbstatus','-b']), re.M))
 out = []
 for share, pid, ip in re.findall(r'^(\S+)\s+(\d+)\s+(\d+\.\d+\.\d+\.\d+)', run(['docker','exec',cont,'smbstatus','-S']), re.M):
  if share != 'IPC$':
   out.append(('smb', share, users.get(pid, '-'), ip))
 return out

def nfsclients(cont, ip):
 peers = set()
 for line in run(['docker','exec',cont,'netstat','-tn']).split('\n'):
  f = line.split()
  if len(f) >= 6 and f[3].endswith(':2049') and f[5] == 'ESTABLISHED':
   peers.add(f[4].rsplit(':', 1)[0].replace('::ffff:', ''))
 if not peers:
  return []
 # the volumes served on this address
 vols = [l.split('\t')[0].split('/')[-1] for l in run(['/sbin/zfs','get','-H','-t','filesystem','-o','name,value','ip:addr']).split('\n')
         if l.split('\t')[1:] == [ip]]
 return [('nfs', v, '-', p) for v in vols for p in sorted(peers)]

def iscsiclients():
 out = []
 for acl in glob.glob('/sys/kernel/config/target/iscsi/iqn.*/tpgt_*/acls/*'):
  try:
   with open(acl+'/info') as f:
    addresses = re.findall(r'Address\s+\[?([0-9a-fA-F.:]+?)\]?\s+TCP', f.read())
  except OSError:
   continue
  if not addresses:
   continue
  for store in glob.glob(acl+'/lun_*/*/*'):
   # the backstore of a LUN is zd<n>-<host>-<volume>
   name = os.path.basename(os.path.realpath(store)).split('-', 2)
   if len(name) == 3 and name[0].startswith('zd'):
    for ip in addresses:
     out.append(('iscsi', name[2], os.path.basename(acl), ip))
 return out

def clients():
 found = []
 for cont in run(['docker','ps','--format','{{.Names}}']).split():
  if cont.startswith(('CIFS-', 'HOMEE-', 'HOME-')):
   found += smbclients(cont)
  elif cont.startswith('NFS-'):
   found += nfsclients(cont, cont.split('-', 1)[1])
 return found + iscsiclients()

def activeusers(leaderip, myhost):
 new = {}
 for kind, volume, user, ip in sorted(set(clients())):
  users, devs = new.setdefault(myhost+'_'+kind+'/'+volume, ([], []))
  users.append(user.replace('/', '\\'))
  devs.append(ip)
 new = {key: ('/'.join(u), '/'.join(d)) for key, (u, d) in new.items()}
 have = {}
 for x in get(leaderip, 'connections/', '--prefix'):
  if isinstance(x, tuple) and str(x[0]).startswith('connections/'):
   have[str(x[0])] = str(x[1])
 want = {}
 for key, (users, devs) in new.items():
  want['connections/user/'+key] = users
  want['connections/dev/'+key] = devs
 ready = [str(x[0]).split('/')[1] for x in get(leaderip, 'ready', '--prefix') if isinstance(x, tuple) and str(x[0]).count('/')]
 for key in have:
  host = key.split('/')[2].rsplit('_', 1)[0]
  # mine that ended, and those of a node that is gone
  if (host == myhost and key not in want) or (ready and host != myhost and host not in ready):
   dels(leaderip, key)
 for key, val in want.items():
  if have.get(key) != val:
   put(leaderip, key, val)

if __name__=='__main__':
 if len(sys.argv) > 2:
  activeusers(sys.argv[1], sys.argv[2])
 else:
  activeusers(get('etcd','leaderip')[0], hostname())
