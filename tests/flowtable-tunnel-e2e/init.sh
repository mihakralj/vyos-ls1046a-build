#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# Guest init for run.sh. Namespace c is a client, the root namespace the router
# under test, s the far tunnel endpoint. ft_probe logs every rule the flowtable
# offers. Prints one FTT-RESULT line per check, then powers off.
export PATH=/bin
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t devtmpfs dev /dev
mount -t debugfs dbg /sys/kernel/debug
mount -t tmpfs tmp /run
mount -t tmpfs tmp /tmp
mkdir -p /run/netns

result() { echo "FTT-RESULT $1 $2"; }
expect() { # <name> <command...>
	n=$1; shift
	if "$@"; then result "$n" PASS; else result "$n" FAIL; fi
}
clr() { dmesg -c >> /tmp/all; }
nsc() { ip netns exec c "$@"; }

ip link set lo up
for n in c s; do
	ip netns add $n
	ip -n $n link set lo up
	ip link add v$n type veth peer name eth0 netns $n
	ip -n $n link set eth0 up
	ip link set v$n up
done
echo 1 > /proc/sys/net/ipv4/ip_forward
echo 1 > /proc/sys/net/ipv6/conf/all/forwarding
echo 0 > /proc/sys/net/ipv4/conf/all/rp_filter
echo 0 > /proc/sys/net/ipv4/conf/default/rp_filter

# LAN side
ip addr add 10.1.0.1/24 dev vc
ip addr add fd01::1/64 dev vc nodad
ip -n c addr add 10.1.0.2/24 dev eth0
ip -n c addr add fd01::2/64 dev eth0 nodad
ip -n c route add default via 10.1.0.1
ip -n c route add default via fd01::1
# underlay
ip addr add 10.9.0.1/24 dev vs
ip addr add fd09::1/64 dev vs nodad
ip -n s addr add 10.9.0.2/24 dev eth0
ip -n s addr add fd09::2/64 dev eth0 nodad
ip -n s route add 10.1.0.0/24 via 10.9.0.1

# 6in4: fd06::/64 behind sit1; 4in6: 10.6.0.0/24 behind tn1
ip link add sit1 type sit local 10.9.0.1 remote 10.9.0.2 ttl 64 tos 0x20
ip link add tn1 type ip6tnl mode ipip6 local fd09::1 remote fd09::2 \
	hoplimit 63 encaplimit none
ip -n s link add sit1 type sit local 10.9.0.2 remote 10.9.0.1 ttl 64
ip -n s link add tn1 type ip6tnl mode ipip6 local fd09::2 remote fd09::1 \
	hoplimit 64 encaplimit none
ip link set sit1 up
ip link set tn1 up
ip -n s link set sit1 up
ip -n s link set tn1 up
ip -n s addr add fd06::2/64 dev sit1 nodad
ip -n s addr add 10.6.0.2/24 dev tn1
ip -n s route add fd01::/64 dev sit1
ip netns exec s sh -c 'echo 0 > /proc/sys/net/ipv4/conf/all/rp_filter
	echo 0 > /proc/sys/net/ipv4/conf/tn1/rp_filter'
ip route add fd06::/64 dev sit1
ip route add 10.6.0.0/24 dev tn1
# replies to the IPv4-over-tn1 client must use the tunnel
ip -n s route add 10.1.0.2/32 dev tn1

insmod /ft_probe.ko || result probe-load FAIL
load_ft() { # <devices>
	nft -f - <<N
flush ruleset
table inet t {
	flowtable f { hook ingress priority 0; devices = { $1 }; flags offload; }
	chain forwarding { type filter hook forward priority 0; policy accept;
		ct state established flow add @f
	}
}
N
}
expect flowtable-load load_ft "vc, vs, sit1, tn1"
ip netns exec s udpx server 7000 &

mac() { ip $2 link show "$1" | sed -n 's/.*link\/ether \([^ ]*\).*/\1/p'; }
RMAC=$(mac vs)
SMAC=$(mac eth0 "-n s")

run() { # <name> <addr> <port>; leaves the rules offered in /tmp/rules
	clr
	r=$(nsc udpx client "$2" 7000 "${4:-80}" 50)
	[ "$r" = "${4:-80}/${4:-80}" ] && result "$1-traffic" PASS || result "$1-traffic" "FAIL($r)"
	grep 'port=7000' /proc/net/nf_conntrack > /tmp/ct
	dmesg | sed -n 's/.*FTP //p' | sort | uniq -c > /tmp/rules
	echo "== $1"; cat /tmp/rules
}
soft() { grep "$1" /tmp/ct | grep -q OFFLOAD; }
not_soft() { ! soft "$1"; }
has() { grep -q -- "$1" /tmp/rules; }
hasnot() { [ -s /tmp/rules ] && ! has "$1"; }
norules() { [ ! -s /tmp/rules ]; }

run 6in4 fd06::2
expect 6in4-software-flow soft fd06
expect 6in4-encap has "proto=86dd out=vs dmac=$SMAC smac=$RMAC encap=v4,10.9.0.1,10.9.0.2,ttl64,tos32,label0 decap=0"
expect 6in4-reply-plain has "proto=86dd out=vc .* encap=none"

run 4in6 10.6.0.2
expect 4in6-software-flow soft 10.6.0.2
expect 4in6-encap has "proto=0800 out=vs dmac=$SMAC smac=$RMAC encap=v6,fd09::1,fd09::2,ttl63,tos0,label0 decap=0"
expect 4in6-reply-plain has "proto=0800 out=vc .* encap=none"

# physical ports only in the flowtable (VyOS auto/user flowtable shape):
# sit1/tn1 are omitted, while their underlay port vs IS registered in the FT.
expect flowtable-load-physonly load_ft "vc, vs"
run 6in4-physonly fd06::2
expect 6in4-physonly-software-flow soft fd06
expect 6in4-physonly-encap has "proto=86dd out=vs dmac=$SMAC smac=$RMAC encap=v4,10.9.0.1,10.9.0.2,ttl64,tos32,label0 decap=0"

run 4in6-physonly 10.6.0.2
expect 4in6-physonly-software-flow soft 10.6.0.2
expect 4in6-physonly-encap has "proto=0800 out=vs dmac=$SMAC smac=$RMAC encap=v6,fd09::1,fd09::2,ttl63,tos0,label0 decap=0"

# underlay excluded from the flowtable must still be refused
expect flowtable-load-no-underlay load_ft "vc"
run 6in4-no-underlay fd06::2 7000 40
expect 6in4-no-underlay-refused not_soft fd06
expect 6in4-no-underlay-no-rule norules

expect flowtable-reload load_ft "vc, vs, sit1, tn1"

# a flow that crosses no tunnel is described as before
nsc ip addr add 10.1.0.3/24 dev eth0
nsc ip route add 10.9.0.0/24 via 10.1.0.1 src 10.1.0.3
nsc udpx client 10.9.0.2 7000 5 50 > /tmp/warm # resolves the new address
echo "warm-up $(cat /tmp/warm)"
run plain 10.9.0.2
expect plain-no-encap hasnot "encap=v"
expect plain-redirect has "proto=0800 out=vs dmac=$SMAC"

# the underlay next hop changes MAC while one software flow lives on
clr
nsc udpx client fd06::2 7000 160 50 > /tmp/long &
long=$!
sleep 3
ip -n s link set eth0 address 02:00:00:00:00:77
ip neigh replace 10.9.0.2 lladdr 02:00:00:00:00:77 dev vs nud reachable
ip neigh replace fd09::2 lladdr 02:00:00:00:00:77 dev vs nud reachable
sleep 1
clr
wait $long
dmesg | sed -n 's/.*FTP //p' | sort | uniq -c > /tmp/rules
echo "== mac-change $(cat /tmp/long)"; cat /tmp/rules
expect mac-change-new has "dmac=02:00:00:00:00:77 .* encap=v4"
expect mac-change-no-stale hasnot "dmac=$SMAC .* encap=v4"

# headers that differ per packet have no fixed template
ip link set sit1 type sit ttl 64 tos inherit
run 6in4-inherit-tos fd06::2 7000 40
expect inherit-tos-no-encap hasnot "encap=v4"
expect inherit-tos-software-flow soft fd06
ip link set sit1 type sit ttl 64 tos 0
ip link set tn1 type ip6tnl encaplimit 4
run 4in6-encaplimit 10.6.0.2 7000 40
expect encaplimit-no-encap hasnot "encap=v6"
expect encaplimit-software-flow soft 10.6.0.2
ip link set tn1 type ip6tnl encaplimit none

# an underlay with its own L2 path is not a plain port
ip link add link vs name vs.5 type vlan id 5
ip -n s link add link eth0 name eth0.5 type vlan id 5
ip addr add 10.95.0.1/24 dev vs.5
ip link set vs.5 up
ip -n s addr add 10.95.0.2/24 dev eth0.5
ip -n s link set eth0.5 up
ip link set sit1 type sit local 10.95.0.1 remote 10.95.0.2 ttl 64
ip -n s link set sit1 type sit local 10.95.0.2 remote 10.95.0.1 ttl 64
run 6in4-over-vlan fd06::2 7000 40
expect vlan-underlay-no-encap hasnot "encap=v"
expect vlan-underlay-software-flow soft fd06

# every reference must go: device removal waits for all of them
clr
nft flush ruleset
ip link del sit1
ip link del tn1
ip link del vs
ip link del vc
sleep 2
expect devices-removed sh -c '! ip link show vs 2>/dev/null'
echo scan > /sys/kernel/debug/kmemleak
sleep 6
echo scan > /sys/kernel/debug/kmemleak
cat /sys/kernel/debug/kmemleak > /tmp/leak
if grep -qE 'nf_flow|flow_offload|fill_forward|fill_tunnel' /tmp/leak; then
	result no-leak FAIL; cat /tmp/leak
else
	result no-leak PASS
fi
clr
grep -E 'unregister_netdevice|refcount|WARNING|BUG|Oops|suspicious|INFO: ' /tmp/all > /tmp/bad
if [ -s /tmp/bad ]; then result log-clean FAIL; cat /tmp/bad; else result log-clean PASS; fi
grep -q '^ *debug_locks: *1' /proc/lockdep_stats && result lockdep-on PASS || result lockdep-on FAIL
echo FTT-DONE
echo o > /proc/sysrq-trigger
sleep 10
