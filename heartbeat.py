#!/usr/bin/python3

import sys, os, subprocess
from etcdget import etcdget as get
from etcdput import etcdput as put 
from etcddel import etcddel as dels 
from time import sleep
from time import time as stamp

leader, leaderip, myhost, myhostip, nextleader, nextleaderip = '','','','','',''
etcd = ''
dev = 'enp0s8'
os.environ['ETCDCTL_API']= '3'
# every nmap is bounded twice: nmap's own --host-timeout and a subprocess timeout (nmap 7.92 can poll for ever after the
# interface it scans on is removed, e.g. the bond0 rebuild of docker_setup.sh or any 'nmcli conn down/up cmynode')
NMAP = 'nmap --max-rtt-timeout 500ms --host-timeout 5s -n -p '
NMAPTIMEOUT = 15
# QSD5.368 (test 3035, step 15136): a node is declared lost only when it does not answer for CONFIRM seconds in a row while
# this node's own network is up.  heartbeat.py took a 3 s outage of this node's own bond0 (a connection re-activation) for
# a dead leader: two probes 1 s apart, then a take over of a live leader (split brain).
CONFIRM = 10


def mynetworkok():
  # this node's own address is on an interface and, for a bond with ports, the bond has carrier.  An unknown answer
  # (no address known, 'ip' failed) counts as ok, so a failure is still detected.
  global myhostip
  if not myhostip:
    return True
  try:
    out = subprocess.check_output(['ip','-o','-4','addr','show'],timeout=10).decode('utf-8')
  except Exception:
    return True
  devs = [ l.split()[1] for l in out.splitlines() if len(l.split()) > 3 and l.split()[3].split('/')[0] == myhostip ]
  if not devs:
    return False
  dev = devs[0].split('@')[0]
  try:
    with open('/sys/class/net/'+dev+'/bonding/slaves') as f:
      if not f.read().strip():
        return True
    with open('/sys/class/net/'+dev+'/carrier') as f:
      return f.read().strip() == '1'
  except Exception:
    return True

def answers(hostip, port='2379'):
  try:
    res=subprocess.check_output((NMAP+port+' '+hostip).split(),stderr=subprocess.STDOUT,timeout=NMAPTIMEOUT).decode('utf-8')
  except Exception:
    res=''
  if 'Host is up' in res:
    return True
  try:
    subprocess.check_output(['ping','-c','1','-w','1',hostip],stderr=subprocess.STDOUT,timeout=5)
    return True
  except Exception:
    return False

def reallylost(host, hostip):
  # True only when hostip stays silent for CONFIRM seconds while this node's own network is up the whole time.
  # False: it answered, or this node is the one that is cut off (checked again in the next loop).
  if not hostip or hostip == '_1':
    return False
  start = stamp()
  while True:
    if not mynetworkok():
      print('my own network is down: not declaring', host, 'lost')
      with open('/root/heartproblem','a') as f:
        f.write('\nown network down at '+str(stamp())+', '+host+' not declared lost\n')
      sleep(1)
      return False
    if answers(hostip):
      return False
    if stamp() - start >= CONFIRM:
      return mynetworkok()
    sleep(1)

def dosync(*args):
  global etcd, leader ,leaderip, myhost, myhostip, nextleader, nextleaderip
  put(leaderip, *args)
  put(leaderip, args[0]+'/'+leader,args[1])
  return 




def splitnext(value):
 # nextlead/er is '<host>/<ip>', written by the leader (see leadernextlead).  Older branches wrote the bare
 # host name; a value without a host in it ('None', '_1', '-1') means there is no next leader.
 value = str(value)
 if 'dhcp' not in value:
  return '', ''
 parts = value.split('/')
 return parts[0], (parts[1] if len(parts) > 1 else '')

def getnextlead():
 # read only: a node never announces itself, the leader names the next leader and syncs it to every node
 global etcd, leader ,leaderip, myhost, myhostip, nextleader, nextleaderip
 nextleader, nextleaderip = splitnext(get(etcd,'nextlead/er')[0])
 if nextleader and not nextleaderip:
  nextleaderip = str(get(etcd,'ready/'+nextleader)[0])
 return nextleader , nextleaderip

readyseen = None
leadernext = ''        # follower: the last nextlead/er '<host>/<ip>' read from the leader's etcd (see followernextlead)
nextcheck = 0

def followernextlead():
 # FOLLOWER ONLY, every 30 s.  QSD5.370 (test 3041, QX-521; from upstream b3eb130): the follower's own copy of nextlead/er
 # could be wrong ('_1') or missing while the leader held the right value, and nothing repaired it, so a later leader loss
 # found no next leader.  The follower keeps the leader's value in memory and repairs its OWN copy with it; the leader's
 # etcd is only read.
 global etcd, leaderip, leadernext, nextcheck
 if stamp() < nextcheck:
  return
 nextcheck = stamp() + 30
 if etcd == leaderip:
  return
 value = str(get(leaderip,'nextlead/er')[0])
 host, ip = splitnext(value)
 if not host or not ip:
  return
 leadernext = value
 local = str(get(etcd,'nextlead/er')[0])
 if local != value:
  # etcdget answers '_1' for a failed read as well as for a missing key: read once more before writing
  sleep(1)
  local = str(get(etcd,'nextlead/er')[0])
 if local != value:
  put(etcd, 'nextlead/er', value)
  with open('/root/heartproblem','a') as f:
   f.write('\nnextlead/er repaired from the leader: '+local+' -> '+value+'\n')

aliascheck = 0

def followeralias():
 # FOLLOWER ONLY, every 30 s.  QSD5.388 (test 3107, QX-610): the follower's own copy of alias/<host> was only written on a
 # sync request, so a copy that went stale stayed stale and a later leader showed the wrong node name.  Each alias the leader
 # holds repairs this node's OWN copy; the leader's etcd is only read and no local key is removed.
 global etcd, leaderip, aliascheck
 if stamp() < aliascheck:
  return
 aliascheck = stamp() + 30
 if etcd == leaderip:
  return
 for item in get(leaderip,'alias/','--prefix'):
  # a failed read answers '_1', which is not a (key, value) pair
  if not isinstance(item, (list, tuple)) or len(item) != 2 or not str(item[0]).startswith('alias/'):
   continue
  key, value = str(item[0]), str(item[1])
  if value in ('', '_1'):
   continue
  local = str(get(etcd,key)[0])
  if local != value:
   sleep(1)
   local = str(get(etcd,key)[0])
  if local != value:
   put(etcd, key, value)
   with open('/root/heartproblem','a') as f:
    f.write('\n'+key+' repaired from the leader: '+local+' -> '+value+'\n')

def fallbacknext(losthost):
 # The leader is lost and this node's nextlead/er names nobody.  Use the leader's last value kept in memory; else the ready
 # nodes this node knows (itself included), the lost leader left out, first by name, so every surviving node picks the same
 # one.  Returns ('', '', why) when nobody is left.
 host, ip = splitnext(leadernext)
 if host and ip and host != losthost:
  return host, ip, 'leader value kept in memory'
 cands = { myhost: myhostip }
 for k in get(etcd,'ready','--prefix'):
  if isinstance(k, (list, tuple)) and len(k) == 2 and str(k[0]).startswith('ready/'):
   h = str(k[0]).split('/')[1]
   if 'dhcp' in h and h != losthost and h not in cands:
    cands[h] = str(k[1])
 cands.pop(losthost, None)
 if not cands:
  return '', '', 'no ready node'
 host = sorted(cands)[0]
 return host, cands[host], 'first ready node by name'

def nodeevent(code, severity, *params):
 # QSD5.352 (QC 707, 605, 681): the leader announces a node that is ready again (a return or a join: Partsu01 'Node <host>
 # completed joining cluster with ip <ip>') and a lost node that was not the leader (Partst02 'Node <host> is down';
 # leaderlost.sh only sent it when the LEADER was lost).  Only the leader sends them, so every event is logged once.
 try:
  subprocess.run(['docker','exec','etcdclient','/TopStor/logmsg.py',code,severity,'system']+[str(p) for p in params],
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
 except Exception as e:
  print('node event', code, params, e)

def leadernextlead(knowns):
 # LEADER ONLY.  The leader names the next leader: a node that has just become ready, or -- when the
 # current one is not a ready node any more (lost, evacuated, this node itself after a take over, None) --
 # another ready node.  It writes nextlead/er = '<host>/<ip>' and posts the sync request (the request and
 # the leader's own done mark), so the checksyncs looper of every node copies it into its local etcd.
 global etcd, leader ,leaderip, myhost, myhostip, readyseen
 others = [ (k[0].split('/')[1], str(k[1])) for k in knowns if 'ready/' in str(k[0]) and k[0].split('/')[1] != myhost ]
 names = [ o[0] for o in others ]
 new = [] if readyseen is None else [ o for o in others if o[0] not in readyseen ]
 readyseen = set(names)
 for host, ip in new:
  nodeevent('Partsu01', 'info', host, ip)
  # QSD5.423 (QC 677): give the returned node the log rows written while it was away
  try:
   subprocess.run(['/TopStor/logmerge.py',ip,myhost],          # on the host: the log is not mounted in etcdclient
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
  except Exception as e:
   print('log send to', host, e)
 if len(others) == 0:
  return
 current = str(get(leaderip,'nextlead/er')[0])
 curhost, curip = splitnext(current)
 if len(new) > 0:
  choice = new[-1]
 elif curhost not in names:
  choice = others[-1]
 else:
  choice = [ o for o in others if o[0] == curhost ][0]
 value = choice[0]+'/'+choice[1]
 # a node that is ready AGAIN (a return) may be the next leader already: the value did not change, but it still needs the
 # sync request, else its own copy is never written
 if current == value and len(new) == 0:
  return
 print('next leader is now', value, 'it was', current, 'new ready nodes', [ n[0] for n in new ])
 put(leaderip, 'nextlead/er', value)
 dels(leaderip,'sync/nextlead/Add_er','--prefix')
 dosync('sync/nextlead/Add_er_'+choice[0]+'::'+choice[1]+'/request','nextlead_'+str(stamp()))

def silence(host, hostip, answered):
 # QSD5.413 (QC 654 / 6257): a by-scan import waits until a lost owner has been silent to ping for a full period; the
 # period used to start at the first import attempt, after the loss was declared and worked off.  It starts at the first
 # failed probe of the heartbeat, and any answer ends it.
 try:
  from zpooltoimport import peersilent, forgetsilence
  if answered:
   forgetsilence(host)
  else:
   peersilent('', host, hostip)
 except Exception as e:
  print('silent period of', host, 'not updated:', e)

def hostlost(host, hostip):
                global etcd, leader ,leaderip, myhost, myhostip, nextleader, nextleaderip
                with open('/root/heartproblem','a') as f:
                        f.write('nmap:\n'+host+' '+hostip)

                stampit = str(stamp())
                port = myport = '2379'
                # from this node's own etcd: asking the lost leader's etcd only waited 2 s for the timeout and returned nothing
                clusterip = get(etcd,'namespace/mgmtip')[0]
                if host == leader:
                    dels(myhostip, 'pools',host)
                    dels(myhostip, 'vol',host)
                    print('leader lost. nextleader is ',nextleader, 'while my host',myhost)
                    nextleader, nextleaderip =  splitnext(get(etcd,'nextlead/er')[0])
                    if not nextleader:
                        nextleader, nextleaderip, why = fallbacknext(host)
                        with open('/root/heartproblem','a') as f:
                            f.write('\nnextlead/er names nobody; next leader by fallback ('+why+'): '+str(nextleader)+' '+str(nextleaderip)+'\n')
                    if nextleader:
                        if not nextleaderip:
                            nextleaderip = myhostip if nextleader == myhost else str(get(etcd,'ready/'+nextleader)[0])
                        leader = nextleader 
                        put(myhostip,'leader',leader)
                    if myhost == nextleader:
                        cmdline='/pace/leaderlost.sh '+leader+' '+leaderip+' '+myhost+' '+myhostip+' '+nextleader+' '+nextleaderip+' '+clusterip+' '+host
                        # no timeout on purpose: the take over (docker_primary.sh: pool import, cluster ip, containers)
                        # must not be killed halfway; a half-done take over is worse than a late one
                        result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
                        etcd = leaderip
                        dels(leaderip, 'sync/hostdown/'+host,'--prefix')
                        put(leaderip,'sync/hostdown/'+host+'_/request','hostdown_'+stampit)
                        put(leaderip,'sync/hostdown/'+host+'_/request/'+myhost,'hostdown_'+stampit)
                    put(etcd,'refreshdisown/'+myhost,'yes')
                    result='failed'
                    # wait for the cluster ip to answer again, but never for ever: after 5 minutes give up
                    # and go back to the main loop (it used to spin here, without a pause, until a restart)
                    waituntil = stamp() + 300
                    while 'ok' not in str(result):
                        if stamp() > waituntil:
                            print('no leader answers on', leaderip, 'after 5 minutes .... back to the main loop')
                            with open('/root/heartproblem','a') as f:
                                f.write('\nno new leader on '+leaderip+' after 300s\n')
                            break
                        sleep(1)
                        print('chceking new leader')
                        cmdline=NMAP+port+' '+leaderip
                        try:
                            result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT,timeout=NMAPTIMEOUT).decode('utf-8')
                        except Exception:
                            result=''
                        if ('Host is up' or 'open' ) in result:
                            result = (host,'ok')
                        else:
                            result = (host,'lost')
                
                else:
                    dels(leaderip, 'pools',host)
                    if myhost == leader:
                        nodeevent('Partst02', 'warning', host)
                dels(etcd, 'cpuperf/'+host)
                cmdline='/pace/hostlost.sh '+leader+' '+leaderip+' '+myhost+' '+myhostip+' '+host
                try:
                        result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT,timeout=300).decode('utf-8')
                except subprocess.TimeoutExpired:
                        # a hung hostlost.sh must not freeze failure detection; the membership clean-up below still runs
                        with open('/root/heartproblem','a') as f:
                                f.write('\nhostlost.sh timed out after 300s for '+host+'\n')
                dels(etcd,'ready/',host)
                dels(etcd, 'running/', host)
                dels(etcd, 'host', host)
                dels(etcd, 'known/',host)
                dels(etcd, 'vol',host)
                dels(etcd, 'sync/hostdown',host)

def heartbeat(*args):
    global etcd, leader ,leaderip, myhost, myhostip
    # start-up reads: a hung docker exec raises TimeoutExpired, heartbeat.py exits and heartbeatlooper.sh starts it again
    cmdline='docker exec etcdclient /TopStor/etcdgetlocal.py leader'
    leader=subprocess.run(cmdline.split(),stdout=subprocess.PIPE,timeout=30).stdout.decode('utf-8').replace('\n','').replace(' ','')
    cmdline='docker exec etcdclient /TopStor/etcdgetlocal.py leaderip'
    leaderip=subprocess.run(cmdline.split(),stdout=subprocess.PIPE,timeout=30).stdout.decode('utf-8').replace('\n','').replace(' ','')
    cmdline='docker exec etcdclient /TopStor/etcdgetlocal.py clusternode'
    myhost=subprocess.run(cmdline.split(),stdout=subprocess.PIPE,timeout=30).stdout.decode('utf-8').replace('\n','').replace(' ','')
    cmdline='docker exec etcdclient /TopStor/etcdgetlocal.py clusternodeip'
    myhostip=subprocess.run(cmdline.split(),stdout=subprocess.PIPE,timeout=30).stdout.decode('utf-8').replace('\n','').replace(' ','')
    nochange = 1
    knownsn =  0
    port = myport = '2379'
    if myhost == leader:
        etcd = leaderip
    else:
        etcd = myhostip
    nextleader, nextleaderip = getnextlead()
    while True:
        print('looping')
        sleep(1)
        tries = 0
        while tries < 8:
            knowns = get(etcd, 'ready','--prefix')
            if 'dhcp' in str(knowns):
                tries = 10
                break
            tries +=1
        if len(knowns) == knownsn and knownsn == 1:
            print('only one host is running..,,will do nothing')
            continue
        knownsn = len(knowns)
        if tries < 10: 
           # no 'ready' answer from etcd: this is also what a node without its own network sees
           if mynetworkok() and (myhost == leader or reallylost(leader, leaderip)):
              hostlost(leader, leaderip)
           else:
              print('no ready list: own network down, or the leader is not confirmed lost')
        elif myhost == leader:
           leadernextlead(knowns)
        else:
           followernextlead()
           followeralias()
        for known in knowns:
            host = known[0].split('/')[1]
            if host == myhost:
                continue
            if host == leader:
                hostip = leaderip
            else:
                hostip = known[1]
            print('nmapping')
            result = 'failed'
            tries = 0
            while tries < 2:
                tries +=1
                try:
                    cmdline=NMAP+port+' '+hostip
                    res=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT,timeout=NMAPTIMEOUT).decode('utf-8')
                except Exception:
                    # failed or timed out nmap (the child is killed): no answer, go to the ping check below
                    res=''
                if ('Host is up' or 'open' ) in res:
                    result = (host,'ok')
                else:
                    result = (host,'doubt')
                if 'doubt' in str(result):
                    print('ddddddddddddddddddddddddd')
                    cmdline='ping -w 1 '+hostip 
                    print(cmdline)
                    try:
                        subprocess.check_output(cmdline.split(),timeout=5)
                    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                        result=(host,'lost')
                        silence(host, hostip, False)
                if 'ok' in str(result):
                    silence(host, hostip, True)
                    break
                sleep(1)
            print(result)
            if result[1] == 'doubt':
                # nmap gave no answer but ping did (in the last try): the host is alive, do not declare it lost
                # (a local nmap problem must never start a take over of a live leader); it is checked again next loop
                print('nmap doubt but ping answers', host, hostip)
                silence(host, hostip, True)
                continue
            if 'ok' not in str(result):
                if not reallylost(host, hostip):
                    print('not confirmed lost', host, hostip)
                    continue
                with open('/root/heartproblem','a') as f:
                        f.write('OK:\n'+host+' '+res)
                hostlost(host, hostip)
                break
    print(leader ,leaderip, myhost, myhostip)
    return leader ,leaderip, myhost, myhostip

 


if __name__=='__main__':

 print(leader ,leaderip, myhost, myhostip)
 heartbeat(*sys.argv)
