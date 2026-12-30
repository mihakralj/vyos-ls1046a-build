#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# Guest init for "run.sh ... sa-order". A packet-offloaded SA must be found
# whatever software SAs share its hash bucket. The root namespace is the router,
# s the far IPsec gateway. Prints FTT-RESULT lines.
export PATH=/bin
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t devtmpfs dev /dev
mount -t tmpfs tmp /run
mount -t tmpfs tmp /tmp
mkdir -p /run/netns

result() { echo "FTT-RESULT $1 $2"; }
expect() { # <name> <command...>
	n=$1; shift
	if "$@"; then result "$n" PASS; else result "$n" FAIL; fi
}

ip link set lo up
ip netns add s
ip -n s link set lo up
ip link add vs type veth peer name eth0 netns s
ip -n s link set eth0 up
ip link set vs up
ip addr add 10.9.0.1/24 dev vs
ip -n s addr add 10.9.0.2/24 dev eth0
insmod /xfrm_probe.ko dev=vs || result xfrm-probe-load FAIL

KEY=0x000102030405060708090a0b0c0d0e0f10111213
sa() { # <ns|-> <src> <dst> <spi> <extra...>
	ns=$1 a=$2 b=$3 spi=$4; shift 4
	[ "$ns" = - ] && ns= || ns="-n $ns"
	ip $ns xfrm state add src $a dst $b proto esp spi $spi reqid 1 \
		mode tunnel flag af-unspec aead 'rfc4106(gcm(aes))' $KEY 128 if_id 42 "$@"
}
pol() { # <ns|-> <dir> <src> <dst>
	ns=$1; [ "$ns" = - ] && ns= || ns="-n $ns"
	ip $ns xfrm policy add src 0.0.0.0/0 dst 0.0.0.0/0 dir $2 if_id 42 \
		tmpl src $3 dst $4 proto esp reqid 1 mode tunnel
}
sa s 10.9.0.1 10.9.0.2 0x100
sa s 10.9.0.2 10.9.0.1 0x200
pol s in 10.9.0.1 10.9.0.2
pol s out 10.9.0.2 10.9.0.1
ip link add vti1 type xfrm dev vs if_id 42
ip link set vti1 up
ip addr add 10.6.0.1/24 dev vti1
ip -n s link add vti1 type xfrm dev eth0 if_id 42
ip -n s link set vti1 up
ip -n s addr add 10.6.0.2/24 dev vti1
ip netns exec s udpx server 7000 &

hw_out() { sa - 10.9.0.1 10.9.0.2 0x100 offload dev vs dir out; }
hw_in() { sa - 10.9.0.2 10.9.0.1 0x200 offload dev vs dir in; }
sw_in() { sa - 10.9.0.2 10.9.0.1 0x200; }
fresh() { # no SA and no policy that has cached one
	ip xfrm state flush
	ip xfrm policy flush
	xfrmpol 4 10.9.0.1 10.9.0.2 1 42 vs || result policy FAIL
	pol - in 10.9.0.2 10.9.0.1
}
# SAs of other tunnels, in software: enough to reach every one of the 8 buckets
others() {
	for i in 10 11 12 13 14 15 16 17; do
		ip xfrm state add src 10.9.0.1 dst 10.9.0.$i proto esp spi 0x3$i \
			reqid 1 mode tunnel aead 'rfc4106(gcm(aes))' $KEY 128
	done
}
traffic() { r=$(udpx client 10.6.0.2 7000 5 20); echo "  $r"; [ "$r" = 5/5 ]; }

fresh; sw_in; hw_out
traffic # resolves the neighbour
fresh; sw_in; hw_out
expect software-first traffic
fresh; hw_out; sw_in
expect offloaded-first traffic
# both directions offloaded, as fdo.ko does: only other tunnels are in software
fresh; hw_in; hw_out; others
expect other-tunnels-while-idle traffic
fresh; hw_in; hw_out
expect in-use-before traffic
others
expect other-tunnels-while-in-use traffic
sleep 1 # the hash table has grown and was refilled
xfrmpol 6 10.9.0.1 10.9.0.2 1 42 vs
expect after-resize traffic
grep NoStates /proc/net/xfrm_stat
dmesg | grep -E 'refcount|WARNING|BUG|Oops|suspicious|INFO: ' > /tmp/bad
if [ -s /tmp/bad ]; then result log-clean FAIL; cat /tmp/bad; else result log-clean PASS; fi
grep -q '^ *debug_locks: *1' /proc/lockdep_stats && result lockdep-on PASS || result lockdep-on FAIL
echo FTT-DONE
echo o > /proc/sysrq-trigger
sleep 10
