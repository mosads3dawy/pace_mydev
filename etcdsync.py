#!/usr/bin/python3
import sys
from etcdgetpy import etcdget as get
from etcdput import etcdput as put 
from etcddel import etcddel as dels 

def synckeys(fromhost, tohost, fromkey, tokey):
 # QSD5.385 (QX-577): on the leader both are the cluster etcd; delete + re-put of the same keys left a moment with no
 # records, and a follower reading then installed an empty snapshot crontab
 if fromhost == tohost and fromkey == tokey:
  return
 fromlist=get(fromhost,fromkey,'--prefix')
 dels(tohost,tokey,'--prefix')
 if '_1' in fromlist:
  # nothing to copy for this key: go on (exit() here silently ended the whole syncall at the first empty kind)
  return
 for item in fromlist:
  lefti = item[0].replace(fromkey,tokey)
  righti = item[1]
  put(tohost, lefti, righti)

if __name__=='__main__':
 synckeys(*sys.argv[1:])
