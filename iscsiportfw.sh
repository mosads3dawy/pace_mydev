#!/bin/sh
# iscsiportfw.sh   the firewall side of an iSCSI volume's portal port (QSD5.375, QC test 3053 / QX-540).
#   open <port>          open <port>/tcp, runtime and permanent (no --reload: it can drop Docker's chains).  Called for
#                        every LUN that is served (addzfsvolumeastarget.sh: create, change, pool import, take-over).
#   prune <leader ip> <volume>   close the ports THIS script opened on this node that no iSCSI volume record uses any more.
#                        <volume> is the record just written: without it in the reply nothing is closed (etcd not read).
# Only when firewalld runs.  A port that was open before (the product's own: installer / docker_setup) is never listed
# in $mine, so it is never closed; 3260 and 3266 are never closed in any case.
mine=/TopStordata/iscsiports.fw
command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1 || exit 0
(
 flock -w 60 9
 case "$1" in
 open)
  port=$2
  echo "$port" | grep -Eqx '[0-9]+' || exit 0
  had=0
  firewall-cmd --query-port=$port/tcp >/dev/null 2>&1 && had=1
  firewall-cmd --permanent --query-port=$port/tcp >/dev/null 2>&1 && had=1
  firewall-cmd --add-port=$port/tcp >/dev/null 2>&1
  firewall-cmd --permanent --add-port=$port/tcp >/dev/null 2>&1
  if [ $had -eq 0 ] && ! grep -qx "$port" $mine 2>/dev/null; then echo "$port" >> $mine; fi
  ;;
 prune)
  [ -s $mine ] || exit 0
  records=`/pace/etcdget.py $2 volumes/ISCSI --prefix 2>/dev/null`
  echo "$records" | grep -q "/$3'" || exit 0
  used=`echo "$records" | awk -F"'" '{print $4}' | awk -F'/' '{print $5}'`
  for port in `cat $mine`
  do
   case "$port" in 3260|3266) continue ;; esac
   echo "$used" | grep -qx "$port" && continue
   firewall-cmd --remove-port=$port/tcp >/dev/null 2>&1
   firewall-cmd --permanent --remove-port=$port/tcp >/dev/null 2>&1
   sed -i "/^$port\$/d" $mine
  done
  ;;
 esac
) 9>>$mine.lock
