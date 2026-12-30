#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# Guest init for "run.sh ... vti". Namespace c is a client, the root namespace
# the router under test, s the far IPsec gateway. The router reaches 10.6.0.0/24
# and fd06::/64 through the XFRM interface vti1. Prints FTT-RESULT lines.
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

ip addr add 10.1.0.1/24 dev vc
ip addr add fd01::1/64 dev vc nodad
ip -n c addr add 10.1.0.2/24 dev eth0
ip -n c addr add fd01::2/64 dev eth0 nodad
ip -n c route add default via 10.1.0.1
ip -n c route add default via fd01::1
ip addr add 10.9.0.1/24 dev vs
ip -n s addr add 10.9.0.2/24 dev eth0

insmod /ft_probe.ko || result probe-load FAIL
insmod /xfrm_probe.ko dev=vs || result xfrm-probe-load FAIL

KEY=0x000102030405060708090a0b0c0d0e0f10111213
sa() { # <ns|-> <src> <dst> <spi> <extra...>
	ns=$1 a=$2 b=$3 spi=$4; shift 4
	[ "$ns" = - ] && ns= || ns="-n $ns"
	ip $ns xfrm state add src $a dst $b proto esp spi $spi reqid 1 \
		mode tunnel flag af-unspec aead 'rfc4106(gcm(aes))' $KEY 128 if_id 42 "$@"
}
pol() { # <ns|-> <dir> <sel> <src> <dst>
	ns=$1; [ "$ns" = - ] && ns= || ns="-n $ns"
	ip $ns xfrm policy add src $3 dst $3 dir $2 if_id 42 \
		tmpl src $4 dst $5 proto esp reqid 1 mode tunnel
}
# The software SA goes in first: XFRM_STATE_INSERT() puts one that finds only
# packet-offloaded SAs in its hash bucket ahead of them, and xfrm_state_find()
# for an offloaded policy stops at the first software SA.
sa - 10.9.0.2 10.9.0.1 0x200
expect sa-offloaded sa - 10.9.0.1 10.9.0.2 0x100 offload dev vs dir out
sa s 10.9.0.1 10.9.0.2 0x100
sa s 10.9.0.2 10.9.0.1 0x200
expect policy-offloaded xfrmpol 4 10.9.0.1 10.9.0.2 1 42 vs
xfrmpol 6 10.9.0.1 10.9.0.2 1 42 vs
for f in 0.0.0.0/0 ::/0; do
	pol - in $f 10.9.0.2 10.9.0.1
	pol - fwd $f 10.9.0.2 10.9.0.1
	pol s in $f 10.9.0.1 10.9.0.2
	pol s out $f 10.9.0.2 10.9.0.1
done
ip link add vti1 type xfrm dev vs if_id 42
ip link set vti1 mtu 1400 up
ip -n s link add vti1 type xfrm dev eth0 if_id 42
ip -n s link set vti1 mtu 1400 up
ip -n s addr add 10.6.0.2/24 dev vti1
ip -n s addr add fd06::2/64 dev vti1 nodad
ip -n s route add 10.1.0.0/24 dev vti1
ip -n s route add fd01::/64 dev vti1
ip route add 10.6.0.0/24 dev vti1
ip route add fd06::/64 dev vti1

# Anything for port 7000 that reaches the far port outside ESP left in the clear.
ip netns exec s nft -f - <<N
table inet w {
	chain p {
		type filter hook prerouting priority -300;
		iifname "eth0" udp dport 7000 counter comment "clear"
		iifname "vti1" udp dport 7000 counter comment "far"
	}
}
N
count() { # <namespace command> <comment>
	$1 nft list ruleset | sed -n "s/.*counter packets \([0-9]*\) .*\"$2\".*/\1/p"
}
clear_pkts() { count "ip netns exec s" clear; }
far_pkts() { count "ip netns exec s" far; }
vti_tx() { cat /sys/class/net/vti1/statistics/tx_packets; }

rules() { # <nat rule>
	nft -f - <<N
flush ruleset
table inet t {
	flowtable f { hook ingress priority 0; devices = { vc, vs, vti1 }; flags offload; }
	chain forwarding { type filter hook forward priority 0; policy accept;
		ct state established flow add @f
	}
	$1
}
N
}
expect flowtable-load rules ""
ip netns exec s udpx server 7000 &

mac() { ip $2 link show "$1" | sed -n 's/.*link\/ether \([^ ]*\).*/\1/p'; }
RMAC=$(mac vs)
SMAC=$(mac eth0 "-n s")
offers() { dmesg | sed -n 's/.*FTP //p' | sort | uniq -c > /tmp/rules; cat /tmp/rules; }
run() { # <name> <addr> [count]; leaves the rules offered in /tmp/rules
	clr
	r=$(nsc udpx client "$2" 7000 "${3:-40}" 50)
	[ "$r" = "${3:-40}/${3:-40}" ] && result "$1-traffic" PASS || result "$1-traffic" "FAIL($r)"
	grep 'port=7000' /proc/net/nf_conntrack > /tmp/ct
	echo "== $1"; offers
}
soft() { grep "$1" /tmp/ct | grep -q OFFLOAD; }
has() { grep -q -- "$1" /tmp/rules; }
hasnot() { [ -s /tmp/rules ] && ! has "$1"; }

# Resolves neighbours and the bundle, so that no check waits for them.
nsc udpx client 10.6.0.2 7000 5 50 > /tmp/warm
nsc udpx client fd06::2 7000 5 50 >> /tmp/warm
echo "warm-up $(cat /tmp/warm)"
if ! grep -q '^[1-5]/5' /tmp/warm; then
	for i in - s c; do
		[ $i = - ] && x= || x="ip netns exec $i"
		echo "== $i"
		$x grep -v ' 0$' /proc/net/xfrm_stat
		$x ip -s xfrm state
		$x ip xfrm policy
		$x ip -s link
		$x ip neigh
	done
	result setup FAIL
	echo FTT-DONE
	echo o > /proc/sysrq-trigger
	sleep 10
fi
expect clear-counter-works [ "$(clear_pkts)" = 0 ]

run vti4 10.6.0.2
expect vti4-flow soft 10.6.0.2
expect vti4-names-sa has "proto=0800 out=vs dmac=$SMAC smac=$RMAC encap=none decap=0 spi=100 if_id=42 "
# Decrypted replies come from vti1. A flow keyed on vs would take cleartext.
expect vti4-reply-from-vti has "proto=0800 out=vc .* spi=0 .* in=vti1$"
expect vti4-no-wan-ingress hasnot "in=vs$"
run vti6 fd06::2
expect vti6-flow soft fd06
expect vti6-names-sa has "proto=86dd out=vs dmac=$SMAC smac=$RMAC encap=none decap=0 spi=100 if_id=42 mtu=1400 "
expect vti6-reply-from-vti has "proto=86dd out=vc .* spi=0 .* in=vti1$"
expect vti6-no-wan-ingress hasnot "in=vs$"

# the interface may be as large as the port: ESP still has to fit
ip link set vti1 mtu 1500
run vti4-overhead 10.6.0.2
m4=$(sed -n 's/.*spi=100 .* mtu=\([0-9]*\) .*/\1/p' /tmp/rules)
run vti6-overhead fd06::2
m6=$(sed -n 's/.*spi=100 .* mtu=\([0-9]*\) .*/\1/p' /tmp/rules)
echo "mtu v4 $m4 v6 $m6"
expect overhead-in-mtu [ "${m4:-1500}" -lt 1460 -a "${m6:-1500}" -lt 1460 ]

# the interface MTU limits the flow, not only the SA's
ip link set vti1 mtu 1300
run vti4-mtu 10.6.0.2
expect vti4-mtu-applied has "spi=100 if_id=42 mtu=1300"
ip link set vti1 mtu 1400

# Any forward policy keeps the software flowtable out of the way, and replies
# need one. Without it a one-way flow has to take the fast path.
del_fwd() { for f in 0.0.0.0/0 ::/0; do ip xfrm policy del src $f dst $f dir fwd if_id 42; done; }
add_fwd() { for f in 0.0.0.0/0 ::/0; do pol - fwd $f 10.9.0.2 10.9.0.1; done; }
window() { # sets far and tx to what passes in two seconds
	far=$(far_pkts) tx=$(vti_tx)
	sleep 2
	far=$(($(far_pkts) - far)) tx=$(($(vti_tx) - tx))
	echo "$1: far +$far, vti1 tx +$tx, clear $(clear_pkts)"
}
rules 'chain wan { type filter hook forward priority -10; iifname "vs" oifname "vc" udp sport 7000 counter drop comment "wan"; }' || result wan-rule FAIL
nsc udpx oneway 10.6.0.2 7000 400 50 > /tmp/long &
long=$!
sleep 1
del_fwd
sleep 1
window fast
expect fast-path-taken [ $far -ge 15 -a $tx -le 2 ]
# the far side answers in cleartext on the WAN port: the flow must not take it
ip -n s route replace 10.1.0.2/32 via 10.9.0.1 src 10.6.0.2
w0=$(count "" wan)
window cleartext-reply
w=$(($(count "" wan) - w0))
expect fast-path-refuses-cleartext [ $w -ge 15 ]
ip -n s route del 10.1.0.2/32
# an SA deleted under a fast-path flow ends it
ip xfrm state del src 10.9.0.1 dst 10.9.0.2 proto esp spi 0x100
sleep 1
window no-sa
expect fast-path-stops-without-sa [ $far = 0 ]
sa - 10.9.0.1 10.9.0.2 0x100 offload dev vs dir out
sleep 1
window new-sa
# The flow was set up again while there was no SA, so it may use the interface.
expect traffic-resumes-encrypted [ $far -ge 5 -a "$(clear_pkts)" = 0 ]
wait $long
add_fwd
rules ""

# the interface in a VRF: the outer route is still the one of the default table
ip link add red type vrf table 100
ip link set red up
ip link set vti1 master red
ip link set vc master red
ip route add 10.6.0.0/24 dev vti1 table 100
ip route add 10.9.0.0/24 via 10.1.0.2 dev vc table 100
run vrf 10.6.0.2
expect vrf-outer-route has "out=vs .* spi=100 if_id=42 "
expect vrf-not-inner-route hasnot "out=vc .* spi=100 "
ip link set vti1 nomaster
ip link set vc nomaster
ip link del red
ip addr replace fd01::1/64 dev vc nodad
ip route replace 10.6.0.0/24 dev vti1
ip route replace fd06::/64 dev vti1
nsc udpx client 10.6.0.2 7000 5 50 > /tmp/warm # resolves the client again

# rekey: the old SA goes while a flow lives on, the flow must move to the new one
sa s 10.9.0.1 10.9.0.2 0x101
clr
nsc udpx client 10.6.0.2 7000 120 50 > /tmp/long &
long=$!
sleep 2
sa - 10.9.0.1 10.9.0.2 0x101 offload dev vs dir out
ip xfrm state del src 10.9.0.1 dst 10.9.0.2 proto esp spi 0x100
sleep 1
clr
wait $long
echo "== rekey $(cat /tmp/long)"
run vti4-rekeyed 10.6.0.2
expect rekey-new-sa has "spi=101 if_id=42 "
expect rekey-no-old-sa hasnot "spi=100 "

# the route leaves the tunnel for a live flow: no rule may still name the SA
ip -n s addr add 10.6.1.2/32 dev lo
ip -n s route add 10.1.0.2/32 dev vti1 src 10.6.1.2
ip route add 10.6.1.0/24 dev vti1
expect never-clear-so-far [ "$(clear_pkts)" = 0 ]
clr
nsc udpx client 10.6.1.2 7000 100 50 > /tmp/long &
long=$!
sleep 2
offers > /tmp/before
expect route-was-tunnelled has "spi=101 "
c0=$(clear_pkts)
ip -n s route replace 10.1.0.2/32 via 10.9.0.1 src 10.6.1.2
ip route replace 10.6.1.0/24 via 10.9.0.2
sleep 2
clr
wait $long
echo "== route-change $(cat /tmp/long), clear $c0 -> $(clear_pkts)"
expect route-change-followed sh -c "[ $(clear_pkts) -gt $c0 ]"
run plain 10.6.1.2
expect plain-no-sa hasnot "spi=101 "
ip route del 10.6.1.0/24
ip -n s route del 10.1.0.2/32

# source NAT happens before the policy lookup: such a flow keeps its old form
expect nat-load rules 'chain post { type nat hook postrouting priority 100; oifname "vti1" masquerade; }'
ip addr add 10.6.0.1/24 dev vti1
c0=$(clear_pkts)
run vti4-snat 10.6.0.2
expect snat-no-sa hasnot "spi=101 "
expect flowtable-reload rules ""

# a driver that does not ask for these flows gets the interface, as before
echo 0 > /sys/module/xfrm_probe/parameters/vti
sa s 10.9.0.1 10.9.0.2 0x102
ip xfrm state flush
sa - 10.9.0.2 10.9.0.1 0x200
sa - 10.9.0.1 10.9.0.2 0x102 offload dev vs dir out
run vti4-not-asked 10.6.0.2
expect not-asked-old-form hasnot "if_id=42 "
expect not-asked-uses-vti has "out=vti1 "

# an SA that runs in software is not offered as a hardware one
ip xfrm state flush
ip xfrm policy flush
sa - 10.9.0.1 10.9.0.2 0x101
sa - 10.9.0.2 10.9.0.1 0x200
for f in 0.0.0.0/0 ::/0; do
	pol - out $f 10.9.0.1 10.9.0.2
	pol - in $f 10.9.0.2 10.9.0.1
	pol - fwd $f 10.9.0.2 10.9.0.1
done
run vti4-soft-sa 10.6.0.2
expect soft-sa-old-form hasnot "if_id=42 "

# no SA at all: the flow must stop, never leave in the clear
ip xfrm state flush
nsc udpx client 10.6.0.2 7000 5 50 > /tmp/none
expect no-sa-no-traffic grep -q '^0/5' /tmp/none
echo "clear $c0 -> $(clear_pkts)"
expect tunnel-never-clear [ "$(clear_pkts)" = "$c0" ]

# every reference must go: device removal waits for all of them
clr
nft flush ruleset
ip xfrm policy flush
ip link del vti1
ip link del vs
ip link del vc
sleep 2
expect devices-removed sh -c '! ip link show vs 2>/dev/null'
echo scan > /sys/kernel/debug/kmemleak
sleep 6
echo scan > /sys/kernel/debug/kmemleak
cat /sys/kernel/debug/kmemleak > /tmp/leak
if grep -qE 'nf_flow|flow_offload|xfrm|nft_flow' /tmp/leak; then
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
