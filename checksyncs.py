#!/usr/bin/python3
import subprocess, sys, fcntl
import os, atexit
from logqueue import queuethis
from etcdgetpy import etcdget as get
from etcdgetnoportpy import etcdget as getnoport
from etcdputnoport import etcdput as putnoport
from etcdput import etcdput as put 
from Evacuatelocal import setall
from etcddel import etcddel as dels
from usersyncall import usersyncall, usrfninit, oneusersync, pulladminhash, followadminhash
from groupsyncall import groupsyncall, grpfninit, onegroupsync, addmissinggroups
from socket import gethostname as hostname
from etcdsync import synckeys
from time import time as timestamp
from etctocron import etctocron 
from collectconfig import collectConfig

dirtydic = { 'pool': 0, 'volume': 0 } 
syncanitem = [ 'getconfig','priv','dirty','hostdown', 'replipart','evacuatehost','Snapperiod', 'cron','UsrChange', 'GrpChange', 'user','group','nextlead','cluip','ipaddr', 'namespace', 'tz','ntp','gw','dns','cf', 'log', 'bond' ]
special1 = [ 'passwd' ]
forReceivers = [ 'user', 'group', 'GrpChange', 'UsrChange' ] + special1
wholeetcd = [ 'etherports','offlinethis','localrun','known','nmspce','gateway','deens','enteepe', 'teezee','ceecee', 'pool','pools', 'needtoreplace','Partnr', 'apikeys', 'Snappreiod','leader', 'running','volumes','ports', 'offlines','diskref', 'ports', 'cachespares', 'useroffline']
# QSD5.345: 'destroyedpool' = tombstones of deleted pools (DGdestroyPool), so the import loop of every node, also a later
# leader, never takes a stale copy of a deleted pool again (zpooltoimport.py)
etcdonly = [ 'cleanlost','balancedtype','sizevol', 'ActPool', 'alias', 'hostipsubnet', 'allowedPartners','activepool', 'poolnxt','pools', 'logged','ActivePartners','configured','ready', 'pool', 'destroyedpool']
restartetcd = wholeetcd + etcdonly
replisyncs = ['user','group', 'UsrChange', 'GrpChange']
syncs = etcdonly + syncanitem + special1 + wholeetcd

noinit = [ 'getconfig', 'replipart' , 'evacuatehost','hostdown','namespace' , 'ipaddr','cluip']
##### sync request etcdonly template: sync/Operation/ADD/Del_oper1_oper2_../request Operation_stamp###########
##### sync request syncanitem with bash script: sync/Operation/commandline_oper1_oper2_../request Operation_stamp###########
##### sync request syncanitem with python script: sync/Operation/syncfn_commandline_oper1_oper2_../request Operation_stamp###########
##### synced template for request sync[0]/+node stamp #####################
##### initial sync for known nodes : sync/Operation/initial Operation_stamp #######################
##### synced template for initial sync for known nodes : sync/Operation/initial/node Operation_stamp #######################
##### delete request of same sync if ActivePartners qty reached #######################

def signal_reboot_via_etcd(etcd_endpoint, myhost, reason):
    """
    Write the etcd key that the running rebootmepls.sh watcher is polling
    so it will fire /TopStor/docker_setup.sh reboot (which ends in
    /TopStor/reboot.sh — a container-safe power-cycle analog).

    Do NOT call /TopStor/reboot.sh directly from here: that helper is
    invoked exactly once per cycle by rebootmepls.sh. Writing the etcd
    key is the canonical "I need a reboot" signal in this codebase;
    see syncbonds.sh, Evacuate.py, Evacuatelocal.py for the same
    pattern. Inside this privileged container, /sbin/reboot or
    `systemctl reboot` would reboot the HOST kernel, not just us.
    """
    key = 'rebootme/' + myhost
    try:
        put(etcd_endpoint, key, reason)
        print(f"[checksyncs] signaled reboot via etcd {etcd_endpoint} key={key} value={reason}")
    except Exception as exc:
        print(f"[checksyncs] WARNING: failed to write {key}={reason} to {etcd_endpoint}: {exc}")

software = 'na'
def reqorder(item):
 """Order of a pending sync request = the time it was filed, in integer nanoseconds.
 The value of a request is <kind>_<name>_<stamp> (user_usr1_<ns>, group_grp1_<ns>) or <kind>_<stamp> (UsrChange_<ns>,
 GrpChange_<ns>, passwd_<seconds.fraction>) or <kind>_initial_<seconds>.  It used to be sorted by the second field, which is the
 NAME for user_/group_ and the stamp for UsrChange_/GrpChange_: digits sort before letters, so the change of a user's groups was
 always processed before the user was created on the node, found no user ('id' failed) and was dropped (group race, test 22).
 'initial' requests (full copies) go first, then the single changes in the order they were made (UnixAddUser files UsrChange
 10 ns after user)."""
 val = str(item[1])
 if '_initial_' in val:
  return 0
 # QSD5.420: log rows are copied after the pending changes; each one used to take its turn between two user changes
 behind = 10**20 if 'sync/log/' in str(item[0]) else 0
 last = val.split('_')[-1]
 try:
  if '.' in last:
   return behind + int(float(last)*1000000000)
  n = int(last)
 except ValueError:
  return 0
 while 0 < n < 100000000000000000:     # seconds / milliseconds / microseconds -> nanoseconds
  n *= 1000
 return behind + n

def insync(leaderip, leader):
    print('checking in sync -------------------')
    isinsync = 1 
     
    if isinsync == 1:
        result = get(leaderip,'nodedirty','--prefix')
        if 'dhcp' in str(result):
            isinsync = 0 
    if isinsync == 1:
        allsyncs=get(leaderip,'sync','--prefix')
        allsyncs=[x for x in allsyncs if 'initial' not in x[0] ]
        # QSD5.420 (QC 671 step 3): remove every finished request group in this pass; one per pass (2 s apart) kept the
        # sign red long after a burst of changes had been applied on every node
        removed = []
        for sync in allsyncs:
            # sync/cversion requests are no longer handled here; scripts that still post them must not block insync
            if sync[1] in removed:
                continue
            syncgroup = [ x for x in allsyncs if sync[1] in x[1] and 'cversion' not in x[0] ]
            initrequest = [ x for x in syncgroup if 'request/dhcp' not in x[0] ]
            if len(syncgroup) > 0 and len(initrequest) == 0 :
                print('to delete', sync,'syncgroup',len(syncgroup),'initrequest',len(initrequest))
                dels(leaderip,'sync',sync[1])
                removed.append(sync[1])
                print('some syncs not to initialize or remove')
                isinsync = 0
                continue
            if len(syncgroup) > 0:
                print('syncgroup:',syncgroup)
                print("some nodes didn't sync completely")
                isinsync = 0 
                break
    if isinsync:
        print('the cluster is in sync')
        put(leaderip,'isinsync', 'yes')
    else:
        print('some nodes still syncing')
        put(leaderip,'isinsync', 'no')
        
def initchecks(leader, leaderip, myhost, myhostip):
    if leader == myhost:
        return leaderip
    else:
        return myhostip

def checksync(hostip='request',*args):
 synctypes[hostip](*args)


def syncinit(leader,leaderip, myhost,myhostip):
 global syncs, syncanitem, forReceivers, etcdonly, allsyncs, noinit
 stamp = int(timestamp() + 3600)
 cinitial = str(get(leaderip, 'sync/','initia'))
 for sync in syncs:
  if 'sync/'+sync  not in cinitial:
    print('found new sync')
    put(leaderip,'sync/'+sync+'/'+'initial/request',sync+'_initial_'+str(stamp)) 
    put(leaderip,'sync/'+sync+'/'+'initial/request/'+myhost,sync+'_initial_'+str(stamp)) 
 return

# QSD5.355 (QC 625 step 6, verdict-6090): sync/priv/initial copied 'usersinfo/initial' (the word 'initial' taken as a user
# name), so a node that boots or joins got no privilege change.  Every user record this node already has now takes the
# privilege fields (5th field on) of the leader's record; uid:gid, pool, name and size stay this node's.  A user this node
# does not have yet is left to the user sync (sync/user/initial), which creates it.
def privinitial(leaderip, myhostip):
 import re
 try:
  mine = {}
  for x in get(myhostip, 'usersinfo', '--prefix'):
   if isinstance(x, (list, tuple)) and len(x) == 2:
    mine[str(x[0])] = str(x[1])
  for x in get(leaderip, 'usersinfo', '--prefix'):
   if not isinstance(x, (list, tuple)) or len(x) != 2 or not str(x[0]).startswith('usersinfo/') or str(x[0]) not in mine:
    continue
   lf, of = str(x[1]).split('/'), mine[str(x[0])].split('/')
   if len(lf) < 5 or len(of) < 4 or not re.match(r'^[0-9]+:[0-9]+:$', lf[0]) or not re.match(r'^[0-9]+:[0-9]+:$', of[0]):
    continue
   new = '/'.join(of[0:4] + lf[4:])
   if new != mine[str(x[0])]:
    put(myhostip, str(x[0]), new)
 except Exception as e:
  print('privinitial:', e)
 return

def doinitsync(leader,leaderip,myhost, myhostip, syncinfo,pullsync='pullavail',pport='',myalias=''):
 global syncs, syncanitem, forReceivers, etcdonly, allsyncs, noinit
 syncleft = syncinfo[0]
 stamp = syncinfo[1]
 sync = syncleft.split('/')[1]
 flag = 1
 if sync in syncanitem and sync not in noinit :
    if 'Snapperiod'in sync:
     print('found etctocron')
     synckeys(leaderip,myhostip, sync,sync)
     etctocron(leaderip)
    if sync in 'group':
     print('syncing all groups')
     grpfninit(leader,leaderip, myhost,myhostip,pport)
     groupsyncall(pullsync)
    if sync in 'user':
     print('syncing all users')
     usrfninit(leader,leaderip, myhost,myhostip,pport)
     usersyncall(pullsync)
     groupsyncall(pullsync)
     #synckeys(leaderip, myhostip, pullsync+'user', 'user')
    if sync in ['tz','ntp','gw','dns']: 
     cmdline='/TopStor/HostManualconfig'+sync.upper()+" "+" ".join([leader, leaderip, myhost, myhostip]) 
     print('cmd',cmdline)
     result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
    if sync == 'priv' and syncleft.split('/')[2] == 'initial':
        privinitial(leaderip, myhostip)
    elif sync == 'priv':
        user=syncleft.split('/')[2]
        synckeys(leaderip, myhostip, 'usersinfo/'+user, 'usersinfo/'+user)
        newinfo = get(myhostip,'usersinfo/'+user)[0]
        oldinfo = get(leaderip, 'usersinfo/'+user)[0]
        if oldinfo != newinfo:
            flag = 0
    if 'bond' in sync:
        synckeys(leaderip, myhostip, sync, sync)
        cmdline = f"/TopStor/syncbonds.sh {leaderip}"        
        result = subprocess.run(cmdline.split(), stderr=subprocess.STDOUT)
        if result.returncode == 10:
            print("Bond config changed. Signaling reboot via etcd for after syncs complete.")
            signal_reboot_via_etcd(leaderip, myhost, 'pls_fromsyncs')
 if sync not in syncs:
  print('there is a sync that is not defined:',sync)
  return 
 if sync in syncs:
  if sync == 'Partnr':
   synckeys(leaderip, myhostip, 'Partner','Partner')
  else:
   if 'pullsync' not in pullsync:
    synckeys(leaderip, myhostip, sync,sync)

 if flag:
    if 'pullsync' not in pullsync:
        put(leaderip,syncleft+'/'+myhost, stamp)
    else:
        putnoport(leaderip,pport,syncleft+'/'+myalias, stamp)
        
 if 'pullsync' not in pullsync:
    synckeys(leaderip,myhostip, syncleft, syncleft)

 return


def synclog(line):
 try:
  with open('/root/syncall.log','a') as f:
   f.write(line+'\n')
 except OSError as e:
  print('synclog:', e)

def syncall(leader,leaderip,myhost, myhostip,pullsync='pullavail'):
 global syncs, syncanitem, forReceivers, etcdonly, allsyncs
 # The requests that are pending NOW are covered by the initial syncs below (those copy the leader's
 # current keys), so they are marked done without being applied.  The list must be taken BEFORE the
 # initial syncs: a request posted while they run (this node's own nextlead announcement at the end of
 # docker_setup.sh, for one) is not covered by a copy that was already made, and marking it done lost it --
 # the node then kept nextlead/er = None and never took over when the leader died.  Such a request now
 # stays pending and the syncrequest looper applies it.
 allrequests = get(leaderip,'sync','--prefix')
 otherrequests = [ x for x in allrequests if '/request/dhcp' not in str(x) and 'initial' not in str(x) ] 

 allinitials = get(leaderip,'sync','initial')
 myinitials = [ x for x in allinitials if 'initial' in str(x)  and '/request/dhcp' not in str(x) ] 
 kinds, failed = set(x[0].split('/')[1] for x in myinitials), set()
 synclog('syncall of %s from %s: %d initial kinds' % (myhost, leaderip, len(kinds)))
 # the admin's second hash has no sync kind of its own: a node with a renewed (empty) etcd copy never got it
 synckeys(leaderip, myhostip, 'usershashadm/', 'usershashadm/')
 # users and groups first: a full copy of every kind takes minutes, and logins must not wait for it
 myinitials.sort(key=lambda x: x[0].split('/')[1] not in ('user','group'))
 for syncinfo in myinitials:
   kind = syncinfo[0].split('/')[1]
   try:
    doinitsync(leader,leaderip,myhost,myhostip, syncinfo,pullsync)
   except Exception as e:
    failed.add(kind)
    print('syncall: initial sync failed', kind, repr(e))
 synclog('syncall done, %d kinds copied%s' % (len(kinds-failed), ', failed: '+' '.join(sorted(failed)) if failed else ''))

 for done in otherrequests:
      put(leaderip,done[0]+'/'+myhost,done[1])
      synckeys(leaderip,myhostip, done[0], done[0]) 


 return
def replisyncrequest(replirev, leader,leaderip,myhost, myhostip):
 global syncs, syncanitem, forReceivers, etcdonly,  allsyncs
 print('***************************************************************************')
 print('syncing replication data')
 print(replirev, leader,leaderip,myhost, myhostip)
 print('***************************************************************************')
 flag=1
 pport = replirev[1]
 print('bug',pport)
 grpfninit(leader,leaderip, myhost,myhostip,pport)
 usrfninit(leader,leaderip, myhost,myhostip,pport)
 myalias = replirev[0].split('/')[-2]
 allsyncs = getnoport(leaderip,pport,'sync','request') 
 newallsyncs = []
 for sync in allsyncs:
     for forr in forReceivers:
         if '/'+forr+'/' in sync[0]:
             newallsyncs.append(sync)
 donerequests = [ x for x in newallsyncs if '/request/dhcp' in str(x) ] 
 mysyncs = [ x[1] for x in newallsyncs if '/request/dhcp'+myalias in str(x) or '/request/'+myalias in str(x)] 
 if myhost == leader:
     etcdip = leaderip
     myrequests = [ x for x in newallsyncs if x[1] not in mysyncs  and '/request/dhcp' not in x[0] ] 
 else:
    etcdip = myhostip
    myrequests = [ x for x in newallsyncs if x[1] not in mysyncs  and '/request/'+leader in x[0] ] 
 if len(myrequests) > 1:
     myrequests.sort(key=reqorder, reverse=False)
 
 print('myrequests are', myrequests)
 for syncinfo in myrequests:
  evacuateflag = 0
  flag = 1
  if  len(syncinfo[0]) == 1:
    continue
  if '/initial/' in str(syncinfo):
   print(leader,leaderip,myhost,myhostip, syncinfo)
   doinitsync(leader,leaderip,myhost,myhostip, syncinfo,'pullsync',pport,myalias)
   continue
  else:
   syncleft = syncinfo[0]
   stamp = syncinfo[1]
   sync = syncleft.split('/')[1]
   opers= syncleft.split('/')[2].split('_')
   print('#########################################################################')
   print('the sync',sync)
   # 'passwd' is handled below by pulladminhash + UnixChangePass; synckeysnoport (etcdsyncnoport.py) is unfinished (undefined 'noport',
   # ignores the tunnel port) and was never imported here, so the NameError ended the whole pull for every password change
   if sync in wholeetcd :
    if sync == 'Partnr':
      print('iam here')
      synckeysnoport(leaderip, pport, leaderip, 'Partner', 'Partner')
    else:
      print('or here')
      synckeysnoport(leaderip, pport, leaderip, sync,sync)
   if sync in etcdonly and myhost != leader:
     if opers[0] == 'Add':
      if 'Split' in opers[1]:
       put(myhostip,sync,opers[2].replace(':::','_').replace('::','/'))
      else:
       print('oper', opers, sync)
       put(myhostip,sync+'/'+opers[1].replace(':::','_').replace('::','/'),opers[2].replace(':::','_').replace('::','/'))
     else:
      print(sync,opers)
      if 'ready' not in sync:
        dels(myhostip,opers[1].replace(':::','_').replace('::','/'),opers[2].replace(':::','_').replace('::','/'))
   if sync in syncanitem:
      if 'nextlead' in sync:
        synckeys(leaderip,myhostip, sync,sync)
        if myhost in str(get(myhostip,'nextlead','--prefix')):
            cmdline='/TopStor/promrepli.sh '+leaderip+' '+myhostip
            result=subprocess.run(cmdline.split(),stderr=subprocess.STDOUT)
      elif 'getconfig' in sync:
        collectConfig(leaderip, myhost)
      elif sync in 'Snapperiod' :
       synckeys(leaderip,myhostip, sync,sync)
       etctocron(leaderip)
      elif sync in 'diskref':
        #cmdline='/pace/diskchange.sh '+' checksync'+' '+opers[0]+' '+opers[1]
        print('diskref',cmdline)
        #result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
      elif sync in 'hostdown':
        cmdline='/pace/hostdown.sh '+opers[0]
        result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
      elif sync in 'dirty':
        for dirt in dirtydic:
            put(etcdip, 'dirty/'+dirt, str(dirtydic[dirt]))
      elif 'syncfn' in opers[0]:
        print('opers_syncfn',opers)
        if 'evacuatehost' in str(syncleft):
            isready = get(etcdip, 'ready',opers[2])
            evacuateflag = 1
            if opers[2] not in str(isready):    
                globals()[opers[1]](*opers[2:])
                dels(etcdip, 'ActivePartners',opers[2])
                if myhost == leader:
                    cmdline = '/TopStor/promserver.sh '+leaderip
                    subprocess.run(cmdline.split(),stdout=subprocess.PIPE)
                    dels(leaderip,'reboot', opers[2])
                    dels(leaderip,'bybyleader',opers[2])
                    discip = '10.11.11.253'
                    put(leaderip, 'excepts/'+opers[2],opers[2])
                    put(discip, 'excepts/'+opers[2],opers[2])
                    dels(discip,'possible', opers[2])
                    dels(leaderip,'possible', opers[2])
                evacuateflag = 0 

        else:        
            globals()[opers[1]](*opers[2:])
      elif sync == 'priv':
        user=syncleft.split('/')[2]
        synckeys(leaderip, myhostip, 'usersinfo/'+user, 'usersinfo/'+user)
        newinfo = get(myhostip,'usersinfo/'+user)[0]
        oldinfo = get(leaderip, 'usersinfo/'+user)[0]
        if oldinfo != newinfo:
            flag = 0
 
      else:
       print('opers_else',opers)
       if sync in ['cluip','ipaddr', 'namespace','tz','ntp','gw','dns', 'cf']: 
        cmdline='/TopStor/HostManualconfig'+sync.upper()+" "+" ".join([leader, leaderip, myhost, myhostip]) 
        print('cmdline',cmdline)
        try:
         result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
        except subprocess.CalledProcessError as e:
         print('HostManualconfig'+sync.upper()+' failed (exit '+str(e.returncode)+'): '+e.output.decode('utf-8','replace'))
         result=''
       elif sync in ['UsrChange', 'GrpChange']:
        cmdline = '/TopStor/'+opers[0]+' '+leaderip+' '+" ".join(opers[2:-1])+' '+'pullsync'
        print('cmdline',cmdline)
        result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
       else:
        print(opers,sync)
        if 'Add' in opers[0]:
            if 'user' in sync:
               print('____________________________________________________________________________________________________________')
               oneusersync('Add',opers[2],'pullsync') 
               print('____________________________________________________________________________________________________________')
            else:
               onegroupsync('Add',opers[2],'pullsync') 
        elif 'Del' in opers[0]:
            if 'user' in sync:
               oneusersync('Del',opers[2],'pullsync') 
            else:
               onegroupsync('Del',opers[2],'pullsync') 
        else:    #'UnixChange' in opers[0]:
            cmdline = '/TopStor/'+opers[0]+' '+leaderip+' '+" ".join(opers[2:]) 
            print('cmdline',cmdline)
            try:
             result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
            except (FileNotFoundError, PermissionError) as e:
             # an unknown request (no such script) must not crash the loop: it blocked every later request, so a group or
             # user deleted on the leader stayed on the follower
             print('sync request skipped, no such script:', cmdline, e)
   if sync in special1 :
      try:
       pulladminhash(opers[1])   # the receiver must hold the sender's new hash before UnixChangePass reads it from etcd
       cmdline='/TopStor/'+opers[0]+' '+opers[1]+' '+opers[2]
       print('replipass',cmdline)
       result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
      except:
       print('in case of admin change, the reuslt is not that ok')
      #cmdline='/TopStor/'+opers[0].split(':')[1]+' '+result+' '+opers[2] +' '+ opers[3]
      #result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
   if sync not in syncs:
    # skip it, never stop: a 'return' here dropped every later request on every pass.  A node that came
    # back after a fail over met an old sync/cversion request first (not handled here any more) and so
    # never applied anything again -- stale nextlead/er, cluster never in sync.
    print('there is a sync that is not defined:',sync)
    continue
   if flag == 1 and evacuateflag == 0:
    print(';;;;;;;;;;;;;;;;;;;;updating the remote leader')
    putnoport(leaderip,pport,syncleft+'/dhcp'+myalias, stamp)
 return     



def syncrequest(leader,leaderip,myhost, myhostip,pullsync='pullavail'):
 global syncs, syncanitem, forReceivers, etcdonly,  allsyncs
 #if 'pullsync' in pullsync:
 #   print('***************************************************************************')
 #   print('syncing replication data')
 #   print('***************************************************************************')
 flag=1
 clusterhost = myhost
 if leader == myhost:
    etcdip = leaderip
    if 'pullsync' in pullsync:
        clusterhost = leaderip
 else:
    etcdip = myhostip
    if 'pullsync' not in pullsync:
        followadminhash(leaderip, myhostip)
 allsyncs = get(leaderip,'sync','request') 
 if 'pullsync' in pullsync:
    print('allsyncs',pullsync,allsyncs)
 donerequests = [ x for x in allsyncs if '/request/dhcp' in str(x) ] 
 #mysyncs = [ x[1] for x in allsyncs if '/request/'+myhost in str(x) or ('request/' and '/'+clusterhost) in str(x) ] 
 mysyncs = [ x[1] for x in allsyncs if '/request/'+myhost in str(x) ] 
 print('mysyncs',mysyncs)
 if myhost == leader:
    if 'pullsync' in pullsync:
        myrequests = [ x for x in allsyncs if x[1] not in mysyncs  and '/request/dhcp' not in x[0] ] 
    else:
        myrequests = [ x for x in allsyncs if x[1] not in mysyncs  and '/request/dhcp' not in x[0] and '/initial' not in x[0] ] 
 else:
    myrequests = [ x for x in allsyncs if x[1] not in mysyncs  and '/request/dhcp' not in x[0] ] 
    print('myrequests:',myrequests)
    print('iiiiiiiiiiiiiiiiiiiiiiiiiihere')
 if len(myrequests) > 1:
    print('multiple requests',myrequests)
    myrequests.sort(key=reqorder, reverse=False)
 print('myrequests are', myrequests)
 def acknowledge(syncleft, stamp):
  if 'sync' in pullsync:
   put(leaderip,pullsync+syncleft+'/'+myhost, stamp)
  else:
   put(leaderip,syncleft+'/'+myhost, stamp)
  if myhost != leader:
   put(myhostip, syncleft+'/'+myhost, stamp)
   put(myhostip, syncleft, stamp)
  else:
   put(myhostip, syncleft+'/'+myhost, stamp)
 def logdone(copy, syncleft, stamp):
  copy.wait()
  acknowledge(syncleft, stamp)
 added = []
 logcopies = []
 for syncinfo in myrequests:
  evacuateflag = 0
  flag = 1
  if  len(syncinfo[0]) == 1:
    continue
  if '/initial/' in str(syncinfo):
   if myhost != leader or 'pullsync' in pullsync:
    print(leader,leaderip,myhost,myhostip, syncinfo)
    doinitsync(leader,leaderip,myhost,myhostip, syncinfo,pullsync)
   elif myhost == leader:
    syncinit(leader,leaderip, myhost,myhostip)
  else:
   syncleft = syncinfo[0]
   stamp = syncinfo[1]
   print('syncleft',syncleft)
   if 'pullsync' in pullsync:
    syncleft = syncleft.replace(pullsync,'')
   sync = syncleft.split('/')[1]
   opers= syncleft.split('/')[2].split('_')
   print('#########################################################################')
   print('the sync',sync)
   if sync in wholeetcd :
    if sync == 'Partnr':
      synckeys(leaderip, myhostip, 'Partner', 'Partner')
    else:
        synckeys(leaderip,myhostip, sync,sync)
   if sync in etcdonly and myhost != leader:
     if opers[0] == 'Add':
      if 'Split' in opers[1]:
       put(myhostip,sync,opers[2].replace(':::','_').replace('::','/'))
      else:
       print('oper', opers, sync)
       put(myhostip,sync+'/'+opers[1].replace(':::','_').replace('::','/'),opers[2].replace(':::','_').replace('::','/'))
     else:
      print(sync,opers)
      if 'ready' not in sync:
        dels(myhostip,opers[1].replace(':::','_').replace('::','/'),opers[2].replace(':::','_').replace('::','/'))
   if sync in syncanitem:
      if 'nextlead' in sync:
        synckeys(leaderip,myhostip, sync,sync)
        if myhost in str(get(myhostip,'nextlead','--prefix')):
            cmdline='/TopStor/promrepli.sh '+leaderip+' '+myhostip
            result=subprocess.run(cmdline.split(),stderr=subprocess.STDOUT)
      elif 'log' in sync:
        logid=opers[0]+"_"+opers[1]
        cmdline="/TopStor/synclogs.sh  "+leaderip+" "+etcdip+" "+logid+" "+opers[1]
        # QSD5.420: log rows come last (reqorder) and do not depend on each other: copy up to 8 at a time
        logcopies.append((subprocess.Popen(cmdline.split(), stderr=subprocess.STDOUT), syncleft, stamp))
        flag = 0        # acknowledged once the copy has ended: synclogs.sh deletes this node's mark as its last action
        if len(logcopies) >= 8:
          logdone(*logcopies.pop(0))
      elif 'bond' in sync:
        synckeys(leaderip, myhostip, sync, sync)
        cmdline ="/TopStor/syncbonds.sh "+etcdip
        result = subprocess.run(cmdline.split(), stderr=subprocess.STDOUT)
        if result.returncode == 10:
            print("Bond config changed. Signaling reboot via etcd for after syncs complete.")
            signal_reboot_via_etcd(etcdip, myhost, 'pls_fromsyncs')
      elif 'getconfig' in sync:
        collectConfig(leaderip, myhost)
      elif sync in 'Snapperiod' :
       synckeys(leaderip,myhostip, sync,sync)
       etctocron(leaderip)
      elif sync in 'diskref':
        #cmdline='/pace/diskchange.sh '+' checksync'+' '+opers[0]+' '+opers[1]
        print('diskref',cmdline)
        #result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
      elif sync in 'hostdown':
        cmdline='/pace/hostdown.sh '+opers[0]
        result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
      elif sync in 'dirty':
        for dirt in dirtydic:
            put(etcdip, 'dirty/'+dirt, str(dirtydic[dirt]))
      elif 'syncfn' in opers[0]:
        print('opers',opers)
        if 'evacuatehost' in str(syncleft):
            isready = get(etcdip, 'ready',opers[2])
            evacuateflag = 1
            if opers[2] not in str(isready):    
                globals()[opers[1]](*opers[2:])
                dels(etcdip, 'ActivePartners',opers[2])
                if myhost == leader:
                    cmdline = '/TopStor/promserver.sh '+leaderip
                    subprocess.run(cmdline.split(),stdout=subprocess.PIPE)
                    dels(leaderip,'reboot', opers[2])
                    dels(leaderip,'bybyleader',opers[2])
                    discip = '10.11.11.253'
                    put(leaderip, 'excepts/'+opers[2],opers[2])
                    put(discip, 'excepts/'+opers[2],opers[2])
                    dels(discip,'possible', opers[2])
                    dels(leaderip,'possible', opers[2])
                evacuateflag = 0 

        else:        
            globals()[opers[1]](*opers[2:])
      elif sync == 'priv':
        user=syncleft.split('/')[2]
        synckeys(leaderip, myhostip, 'usersinfo/'+user, 'usersinfo/'+user)
        newinfo = get(myhostip,'usersinfo/'+user)[0]
        oldinfo = get(leaderip, 'usersinfo/'+user)[0]
        if oldinfo != newinfo:
            flag = 0
 
      else:
       print('opers',opers)
       if sync in ['cluip','ipaddr', 'namespace','tz','ntp','gw','dns', 'cf']: 
        cmdline='/TopStor/HostManualconfig'+sync.upper()+" "+" ".join([leader, leaderip, myhost, myhostip]) 
        print('cmdline',cmdline)
        try:
         result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
        except subprocess.CalledProcessError as e:
         print('HostManualconfig'+sync.upper()+' failed (exit '+str(e.returncode)+'): '+e.output.decode('utf-8','replace'))
         result=''
       elif sync == 'UsrChange' and '_'.join(str(stamp).split('_')[1:-1]) in added:
        # QSD5.420: the user was added in this pass with the groups the leader holds now, which is newer than this
        # request; applying it again cost several seconds per user
        print('user change already applied by the add:', stamp)
       elif sync in ['UsrChange', 'GrpChange']:
        cmdline = '/TopStor/'+opers[0]+' '+leaderip+' '+" ".join(opers[2:-1])+' '+'pullsync'
        print('cmdline',cmdline)
        result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
       else:
        print(opers,sync)
        if 'Add' in opers[0]:
            if 'user' in sync:
               oneusersync('Add',opers[2],'pullavail') 
               added.append(opers[2])
            else:
               onegroupsync('Add',opers[2],'pullavail') 
        elif 'Del' in opers[0]:
            if 'user' in sync:
               oneusersync('Del',opers[2],'pullavail') 
            else:
               onegroupsync('Del',opers[2],'pullavail') 
        else:    
            cmdline = '/TopStor/'+opers[0]+' '+leaderip+' '+" ".join(opers[2:]) 
            print('cmdline',cmdline)
            try:
             result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
            except (FileNotFoundError, PermissionError) as e:
             # an unknown request (no such script) must not crash the loop: it blocked every later request, so a group or
             # user deleted on the leader stayed on the follower
             print('sync request skipped, no such script:', cmdline, e)

   #if sync in special1 and myhost != leader :

   if sync in special1 :
      try:
       if myhost != leader:
        # UnixChangePass reads the hash from THIS node's etcd; nothing copied the leader's new hash here, so a
        # follower kept (and after a fail over the cluster went back to) the old password
        newhash = str(get(leaderip,'usershash/'+opers[1])[0]).replace('\n','')
        if newhash not in ('_1','-1','','None') and len(newhash) > 3:
         put(myhostip,'usershash/'+opers[1],newhash)
       cmdline='/TopStor/'+opers[0]+' '+opers[1]+' '+opers[2]
       result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
      except:
       print('in case of admin change, the reuslt is not that ok')
      #cmdline='/TopStor/'+opers[0].split(':')[1]+' '+result+' '+opers[2] +' '+ opers[3]
      #result=subprocess.check_output(cmdline.split(),stderr=subprocess.STDOUT).decode('utf-8')
   if sync not in syncs:
    # skip it, never stop: a 'return' here dropped every later request on every pass.  A node that came
    # back after a fail over met an old sync/cversion request first (not handled here any more) and so
    # never applied anything again -- stale nextlead/er, cluster never in sync.
    print('there is a sync that is not defined:',sync)
    continue
   if flag == 1 and evacuateflag == 0:
    acknowledge(syncleft, stamp)
     
 for copy in logcopies:
  logdone(*copy)
 if myhost != leader and 'pullsync' not in pullsync:
  # QSD5.352 fix17 (QC 628): re-add the groups this member missed (a lost or wrongly finished add request)
  try:
   addmissinggroups()
  except Exception as e:
   print('addmissinggroups:', e)
 if myhost != leader:
  dones = get(leaderip,'sync','/request/dhcp')
  otherdones = [ x for x in dones if '/request/dhcp' in str(x) ] 
  localdones = get(myhostip, 'sync', '--prefix')
  for done in otherdones:
   if str(done) not in str(localdones):
    put(myhostip, done[0],done[1])
    put(myhostip, '/'.join(done[0].split('/')[:-1]), done[1])
  deleted = set()
  for done in localdones:
   if done[1] not in str(otherdones) and done[1] not in deleted :
    dels(myhostip, 'sync', done[1])
    deleted.add(done[1])
  print('hihihihi-----------------------------------------')
  print(set(get(myhostip,'sync','UsrChange')+['hi'])-set(get(leaderip,'sync','UsrChange')))
  print('hihihihi-----------------------------------------')
 else:
  actives = len(get(leaderip,'ActivePartners','--prefix')) 
  receivers = get(leaderip,'Partner','Receiver') 
  if '_1' == receivers[0]:
    receivers = 0
  else:
    receivers = len(receivers)
  readis = len(get(leaderip,'ready','--prefix')) 
  readisonly = ('leader','next','ActivePartners', 'alias','nextlead', 'hostdown','pool','volume', '/dirty', 'running','/ready/', 'diskref', '/add')
  print('pruuuuuuuuuuuuuuuuuuuuuning')
  print('receiver',get(leaderip,'Partner','Receiver'))
  toprune = [ x for x in allsyncs if 'initial' not in x[0] ]
  dhcps = [x[1] for x in allsyncs if 'request/dhcp' in x[0] ]
  requests = [ x[1] for x in allsyncs if 'request/dhcp' not in x[0] ]
  notrights = [ x for x in dhcps if x not in requests ]
  toprunedic = dict()
  for prune in toprune:
   if prune[1] not in toprunedic and 'request' in prune[0]:
    toprunedic[prune[1]] = [1,prune[0]]
   else:
    if 'request' in prune[0]:
        toprunedic[prune[1]][0] += 1
        toprunedic[prune[1]].append(prune[0])
  for prune in toprunedic:
   isinreadis = [ x for x in readisonly if x in str(toprunedic[prune][1:]) ]
   if prune.split('_')[0] in forReceivers:
    totalactives = actives + receivers
    totalreadis = readis + receivers
   else:
    totalactives = actives
    totalreadis = readis
   if toprunedic[prune][0] > totalactives or ( len(isinreadis) > 0 and toprunedic[prune][0] > totalreadis):
    if 'initial' not in prune:
        dels(leaderip,'sync',prune) 
  replirevs = get(leaderip,'replirev','--prefix')
  print(replirevs)
  for replirev in replirevs:
     replisyncrequest(replirev,leader, leaderip, myhost, myhostip) 
  insync(leaderip, leader) 
    
 return     

     

def _alive(val):
    return str(val) not in ('_1', '-1', '', 'None')

def nextleadonreturn(leaderip, myhostip):
    # QSD5.370 (from upstream b3eb130): a returning known node runs restetcd + syncrequest only, never the initial copy of
    # nextlead/er, and the leader posts no new nextlead request when its value did not change (the returned node was the next
    # leader before it stopped).  The node kept '_1' and, when the leader was stopped next, its heartbeat never took over.  So
    # the leader's value is copied here on return (only a real '<host>/<ip>' value; 'None' / '_1' are left alone).
    try:
        value = str(get(leaderip, 'nextlead/er')[0])
    except Exception as e:
        print('nextleadonreturn: no read', e)
        return
    if 'dhcp' not in value or '/' not in value:
        return
    if str(get(myhostip, 'nextlead/er')[0]) != value:
        put(myhostip, 'nextlead/er', value)
        print('nextlead/er copied from the leader', value)

def tombstonesonreturn(leaderip, myhostip):
    # QSD5.346: a tombstone destroyedpool/<pool> written while this node was stopped never reached it: the sync request
    # is pruned as soon as every ACTIVE node acknowledged it (the stopped node is not counted), and a returning known node
    # runs restetcd (whole-etcd kinds only) + syncrequest, never the full copy of the etcdonly kinds (QSD5.345 proof: missing
    # 15 min after the return, isinsync yes).  When such a node took the leadership later, its import loop had no tombstone
    # and could take a stale copy of the deleted pool again.  So on return: (1) every tombstone of the leader is copied here;
    # (2) a tombstone only this node has is dropped when the pool is alive on the leader again (pools/<pool> or
    # ActPool/<pool>: imported on purpose with 'DGsetPool import', which deleted it on the leader while this node was away);
    # (3) otherwise it is kept (this node's import loop keeps skipping that name).  Runs before the whole-etcd copies,
    # because synckeys() ends the process (exit()) on a failed read.
    try:
        leaderstones = [x for x in get(leaderip, 'destroyedpool/', '--prefix')
                        if isinstance(x, tuple) and str(x[0]).startswith('destroyedpool/')]
        localstones = [x for x in get(myhostip, 'destroyedpool/', '--prefix')
                       if isinstance(x, tuple) and str(x[0]).startswith('destroyedpool/')]
    except Exception as e:
        print('tombstonesonreturn: no read', e)
        return
    local = dict(localstones)
    for key, val in leaderstones:
        if local.get(key) != val:
            put(myhostip, key, val)
            print('tombstone copied', key)
    leaderkeys = set(k for k, v in leaderstones)
    for key in local:
        if key in leaderkeys:
            continue
        pool = key.split('/', 1)[1]
        if pool and any(_alive(get(leaderip, pfx + pool)[0]) for pfx in ('pools/', 'ActPool/')):
            # exact key: etcddel.py with one argument also deletes keys named like the VALUE
            subprocess.run(['etcdctl', '--endpoints=http://' + myhostip + ':2379', 'del', key],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=dict(os.environ, ETCDCTL_API='3'))
            print('tombstone dropped, pool alive on the leader', key)
        else:
            print('tombstone kept (only here)', key)

def actpoolonreturn(leaderip, myhostip):
    # QSD5.390 (lab finding with test 3110): a take over gives the pool a new id (zpool reguid) and publishes ActPool/<pool>.
    # A node that was away never got it (an etcdonly kind, not copied on return) and at its next take over imported the pool by
    # the retired id: an old, replaced disk, the newer data lost.  So on return every ActPool/ of the leader is copied here.
    # Nothing is deleted and nothing is written to the leader.
    try:
        values = get(leaderip, 'ActPool/', '--prefix')
    except Exception as e:
        print('actpoolonreturn: no read', e)
        return
    for item in values:
        if not isinstance(item, tuple) or len(item) != 2 or not str(item[0]).startswith('ActPool/') or not _alive(item[1]):
            continue
        key, value = str(item[0]), str(item[1])
        if str(get(myhostip, key)[0]) != value:
            put(myhostip, key, value)
            print('actpool copied from the leader', key, value)

def restetcd(leader,leaderip, myhost,myhostip):
    print('restetcd is',leader,leaderip,myhost,myhostip)
    if myhost == leader:
        return
    tombstonesonreturn(leaderip, myhostip)
    nextleadonreturn(leaderip, myhostip)
    actpoolonreturn(leaderip, myhostip)
    for sync in wholeetcd :
        if sync == 'Partnr':
            synckeys(leaderip, myhostip, 'Partner', 'Partner')
        else:
            synckeys(leaderip,myhostip, sync,sync)
    # QSD5.424 (QC 678): nothing else copies cversion/ to a returning node (sync/cversion requests are not handled any more)
    synckeys(leaderip, myhostip, 'cversion/', 'cversion/')
    # QSD5.365: users and groups created or changed on the leader while this node was down were never copied to it: the
    # request is pruned once the ActivePartners acked (this node was not one) and only syncall (initial requests) ran the
    # full user/group copy. A returning node ('syncrequests only') now runs it too, like a joining one.
    try:
        usrfninit(leader,leaderip, myhost,myhostip)
        usersyncall('pullavail')
        grpfninit(leader,leaderip, myhost,myhostip)
        groupsyncall('pullavail')
    except Exception as e:
        print('restetcd: user/group sync on return failed', repr(e))
 
runcmd={'Snapperiod':'etctocron'} 
synctypes={'syncinit':syncinit, 'syncrequest':syncrequest, 'syncall':syncall , 'restetcd': restetcd}


if __name__=='__main__':
    leaderip=sys.argv[2]
    myhost=sys.argv[3]
    leader = get(leaderip,'leader')[0]
    myhostip = get(leaderip,'ActivePartners/'+myhost)[0]
    if myhost == leader:
        myhostip = leaderip
 
    grpfninit(leader,leaderip, myhost,myhostip)
    usrfninit(leader,leaderip, myhost,myhostip)
    if sys.argv[1] == 'syncrequest':
        # QSD5.420: hosts/syncnow starts a pass while the looper's pass may be running; both then applied the same
        # requests (a user removed and added again)
        lock = open('/tmp/checksyncs.syncrequest.lock','w')
        fcntl.flock(lock, fcntl.LOCK_EX)
    synctypes[sys.argv[1]](leader,leaderip, myhost,myhostip)

