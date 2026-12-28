#!/bin/sh
######################
#exit
##########################
cd /pace
# QSD5.344: no CHAP secret in the debug copy of the arguments (argument 7)
echo $@ | awk '{ if (NF >= 7) $7 = "****"; print }' > /root/addzfsvol
#/pace/addzfsvolumeastarget.sh $pool'/'${vol} $ipaddr $portalport $targetiqn $chapuser $chappas
pool=`echo $@ | awk '{print $1}'`
vol=`echo $@ | awk '{print $2}'`
ipaddr=`echo $@ | awk '{print $3}'`
portalport=`echo $@ | awk '{print $4}'`
target=`echo $@ | awk '{print $5}'`
chapuser=`echo $@ | awk '{print $6}'`
chappas=`echo $@ | awk '{print $7}'`
# QSD5.344 (QC test 653): CHAP of the LUN.  NoCHAP (or nothing) = no CHAP; the pair MoatazNegm/MezoAdmin is the value every
# volume got before QSD5.344 (it was never asked for: authentication=0), so it means no CHAP too.  The API stores the
# secret encrypted ('enc~...'), it is decrypted only here, for targetcli.
nochap=0
case "$chapuser" in ''|NoCHAP|nochap|-) nochap=1 ;; esac
[ "$chapuser" = 'MoatazNegm' ] && [ "$chappas" = 'MezoAdmin' ] && nochap=1
if [ $nochap -eq 0 ]; then
 chappas=`/TopStor/secretmask.py phrasedec chap "$chappas"`
 [ -n "$chappas" ] || nochap=1
fi
lunid=`echo $@ | awk '{print $8}'`
# container flavour: no udev, the zvol node and its /dev/zvol link are made here (see czvoldev.sh)
[ -f /TopStor/flavor.sh ] && . /TopStor/flavor.sh
is_container 2>/dev/null && /pace/czvoldev.sh
#chapuser='iqn.1991-05.com.microsoft:desktop-jckvhk3'
#chapuser='MoatazNegm'
#chappass='MezoPass1234'
myhost=`hostname -s`;
change=0
#declare -a iscsitargets=(`cat /pacedata/iscsitargets | awk '{print $2}' `;
#target='iqn.1991-05.com.microsoft:desktop-jckvhk3'
#target='iqn.1994-05.com.redhat:dhcp13038'
#disk='zd0'
ipdom=`echo $ipaddr | sed 's/\.//g'`
iqn='.2016-03.com.'$ipdom':data'
targetcli ls iscsi/ | grep ".$ipdom:data" &>/dev/null
if [ $? -ne 0 ]; then
 # QSD5.382 (test 3073): no default portal 0.0.0.0:3260 on a target that has no LUN and no ACL yet (a login on the
 # address was refused 'not authorized'); the portal is made by iscsiportal.py when the LUNs are mapped
 targetcli set global auto_add_default_portal=false >/dev/null 2>&1
 targetcli iscsi/ create iqn.2016-03.com.${ipdom}:data &>/dev/null
fi
# QSD5.377: one LUN is served at a time.  volumes/create and VolumeCheck.py can run this script for the same LUN at the
# same moment: both saw it not mapped and it was mapped twice (two mapped LUN numbers on one backstore).
exec 8>/root/addzfsvol.lock
flock -w 120 8 || echo addzfsvolumeastarget: no lock after 120 s, going on
# QSD5.378 (test 3062 step 2, QX-551): the backstore of a NEW zvol can fail to be created for a few seconds ('Could not open
# /dev/zdN': a first open of a zvol fails while a 'zpool import' scan holds the ZFS namespace lock; the udev link can be late
# too).  It was tried once and the script went on: no LUN, no mapping.  It is now retried until the backstore is listed, for at
# most 60 s (the other caller waits 120 s for the lock); the device name is read again in every round.
# QSD5.390 (test 3110, QX-619): a failed export is written to /root/iscsitarget.log (successes: lunlog.py).  Never argument 7.
exportlog() {
 [ -f /root/iscsitarget.log ] && [ `stat -c %s /root/iscsitarget.log` -gt 5242880 ] && mv -f /root/iscsitarget.log /root/iscsitarget.log.1
 echo "`date '+%F %T'` $myhost pool $pool volume $vol address $ipaddr initiator $target: $1" >> /root/iscsitarget.log
}
# a failed export is retried by VolumeCheck.py on every pass: it is logged only when the reason changes
notexported() {
 mark=/root/iscsitarget.failed.$vol.$target
 [ "`cat $mark 2>/dev/null`" = "$1" ] && return
 echo "$1" > $mark
 exportlog "NOT EXPORTED: $1"
}
deadline=$((`date +%s`+60))
while :
do
 disk=
 [ -e /dev/zvol/${pool}/$vol ] && disk=`ls -l /dev/zvol/${pool}/$vol | awk -F'/' '{print $NF}'`
 echo disk $disk
 diskids=$disk'-'$myhost'-'$vol
 if [ -n "$disk" ]
 then
  # QSD5.377: the backstore of exactly this volume (a search for $disk alone read zd16 as zd1)
  targetcli ls backstores/block | grep -F "o- $diskids " && break
  # QSD5.379 (test 3065): a LUN keeps its SCSI serial over a take-over (stored on the zvol, lunmap.py)
  serial=`/pace/lunmap.py serial $pool $vol`
  [ -n "$serial" ] && serial="wwn=$serial"
  echo targetcli backstores/block create $diskids /dev/$disk $serial
  targetcli backstores/block create $diskids /dev/$disk $serial
  # the product name the initiator sees must not be the backstore name (it holds the node and device names)
  targetcli backstores/block/$diskids set attribute emulate_model_alias=0 >/dev/null 2>&1
  targetcli ls backstores/block | grep -F "o- $diskids " && break
 fi
 if [ `date +%s` -ge $deadline ]
 then
  # exit 1: the caller reports the LUN as not mapped; VolumeCheck.py tries again later
  echo "$vol: backstore not created in 60 s" | tee -a /root/addzfsvol.err
  notexported "backstore not created in 60 s"
  exit 1
 fi
 sleep 2
 is_container 2>/dev/null && /pace/czvoldev.sh
done
#tpg='tpg'$portalport
tpg='tpg1'

#targetcli iscsi/iqn${iqn} create $portalport  
targetcli iscsi/iqn${iqn} set global auto_add_mapped_luns=false
targetcli iscsi/iqn.2016-03.com.$ipdom:data/${tpg}/portals delete 0.0.0.0 3260
targetcli iscsi/iqn${iqn}/${tpg}/luns/ create /backstores/block/$diskids  
targetcli iscsi/iqn${iqn}/${tpg}/acls/ create $target
echo targetcli iscsi/iqn${iqn}/${tpg}/acls/ create $target
# QSD5.377 (QX-550): a new mapping takes the LOWEST FREE mapped LUN number of this initiator (the number of mapped LUNs
# is a used number after an earlier LUN was deleted: the create failed and the new LUN was never mapped).  Existing
# mappings keep their numbers.
acl=iscsi/iqn${iqn}/${tpg}/acls/$target
mapped() { targetcli $acl ls | grep -qF "block/$diskids "; }
# This_lun_is_not_mapped (an empty initiator list): no initiator, nothing to map and no failure
nomap=0
[ "$target" = This_lun_is_not_mapped ] && nomap=1
for try in 1 2 3
do
 [ $nomap -eq 1 ] && break
 mapped && break
 used=`targetcli $acl ls | sed -n 's/.*o- mapped_lun\([0-9]*\) .*/\1/p'`
 # QSD5.379 (test 3065, QX-554): the number stored on the zvol first; numbers stored for other volumes are left to them
 usedcsv=`echo $used | tr ' ' ','`
 nextlun=`/pace/lunmap.py pick $pool $vol $ipaddr $target $usedcsv`
 case "$nextlun" in
  ''|*[!0-9]*) nextlun=0
   while echo "$used" | grep -qx $nextlun; do nextlun=$((nextlun+1)); done ;;
 esac
 echo targetcli $acl create mapped_lun=$nextlun tpg_lun_or_backstore=/backstores/block/$diskids write_protect=0
 targetcli $acl create mapped_lun=$nextlun tpg_lun_or_backstore=/backstores/block/$diskids write_protect=0
done
mapfail=0
[ $nomap -eq 1 ] || mapped || { mapfail=1; echo "$diskids could not be mapped to $target"; }
if [ $mapfail -eq 1 ]; then
 notexported "could not be mapped to the initiator"
else
 # the export itself is logged by lunlog.py from VolumeCheck.py
 rm -f /root/iscsitarget.failed.$vol.$target
fi
/pace/lunmap.py record $pool $vol
targetcli iscsi/iqn${iqn}/${tpg} set attribute demo_mode_write_protect=0 
targetcli iscsi/iqn${iqn}/${tpg} set attribute cache_dynamic_acls=1
# only the initiators listed on the LUN (the acls created above) may log in: generate_node_acls=1 gave every other IQN a dynamic ACL with all LUNs mapped
targetcli iscsi/iqn${iqn}/${tpg} set attribute generate_node_acls=0
# QSD5.344: CHAP is set on the initiator's ACL (generate_node_acls=0: the ACLs are what is checked; the old tpg-level
# userid/password were never used).  One target per address: authentication of the target is on while any ACL of it
# has a CHAP user, so a LUN without CHAP never switches it off for a LUN with CHAP on the same address.
# QSD5.346: a CHAP value is cleared with an EMPTY value ('set auth userid='): rtslib_fb (2.1.76) refuses the word 'NULL'
# ("'NULL' is not a permitted value") and writes 'NULL' to configfs itself for an empty value.  One field per call and
# the empty field last on the line: the configshell parser takes the next word as the value ('userid= password='
# sets userid to the text 'password=').
chapclear() {
 targetcli "$1" set auth password= >/dev/null 2>&1
 targetcli "$1" set auth userid= >/dev/null 2>&1
}
chapclear iscsi/iqn${iqn}/${tpg}   # the old hard-coded tpg pair
if [ $nochap -eq 0 ]; then
 # QSD5.412 (QC 653 / 6250): the secret is written to configfs by the shell itself.  Given to targetcli it was recorded in
 # clear text by targetcli's debug log (/root/.targetcli/log.txt).
 aclauth=/sys/kernel/config/target/iscsi/iqn${iqn}/tpgt_${tpg#tpg}/acls/$target/auth
 # LIO may keep an initiator name in lower case
 [ -d $aclauth ] || aclauth=/sys/kernel/config/target/iscsi/iqn${iqn}/tpgt_${tpg#tpg}/acls/`echo "$target" | tr 'A-Z' 'a-z'`/auth
 printf '%s' "$chapuser" > $aclauth/userid
 printf '%s' "$chappas" > $aclauth/password
 targetcli iscsi/iqn${iqn}/${tpg} set attribute authentication=1
 echo chap on for $target
else
 chapclear iscsi/iqn${iqn}/${tpg}/acls/$target
 cfsacls=/sys/kernel/config/target/iscsi/iqn${iqn}/tpgt_1/acls
 if [ -d $cfsacls ]; then
  chapacls=`cat $cfsacls/*/auth/userid 2>/dev/null | grep -v '^NULL$' | grep -c .`
  if [ "$chapacls" -eq 0 ]; then
   targetcli iscsi/iqn${iqn}/${tpg} set attribute authentication=0
  else
   targetcli iscsi/iqn${iqn}/${tpg} set attribute authentication=1
  fi
 else
  targetcli iscsi/iqn${iqn}/${tpg} set attribute authentication=0      # no configfs view: the behaviour before QSD5.344
 fi
 echo chap off for $target
fi
# QSD5.382: the address and its portal(s) only once every volume of the address is mapped (a serving target: at once);
# iscsiportal.py also opens the portal port in firewalld (QSD5.375, QC test 3053)
/pace/iscsiportal.py publish $ipaddr
targetcli saveconfig
 #targetcli saveconfig /pacedata/targetconfig
# QSD5.377: the caller reports a LUN that is not mapped to its initiator
exit $mapfail
