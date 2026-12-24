# diskserial <device name>: a serial for the LIO backstore that depends on the DISK only, so the same shared disk
# has the same SCSI id (naa.6001405<serial>) after every boot and whichever node exports it.  With LIO's default (a
# random serial per backstore, and the targets are not saved) every boot renamed every shared disk: a mirror leg never
# came back under the name its pool knows (test 3130).  Same rule as caddtargetdisks.sh.
diskserial() {
	ident=`lsblk -dno serial /dev/$1 2>/dev/null | tr -d ' '`
	[ -z "$ident" ] && ident=$1
	echo -n "$ident" | md5sum | sed 's/^\(........\)\(....\)\(....\)\(....\)\(............\).*/\1-\2-\3-\4-\5/'
}
