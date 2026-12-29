#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# Guest init for run.sh.  headscale runs in the root netns on br0; nodes a
# and c use the kernel engine (--tun=wgkernel:tailscale0), node b uses the
# stock wireguard-go engine on a TUN.  Prints one TSK-RESULT line per check,
# then powers off.
export PATH=/bin
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t tmpfs tmp /run
mount -t tmpfs tmp /tmp
mkdir -p /run/netns /dev/net /var/run/headscale
[ -e /dev/net/tun ] || mknod /dev/net/tun c 10 200
: > /etc/resolv.conf
ip link set lo up
ip link add br0 type bridge
ip addr add 10.0.0.1/24 dev br0
ip link set br0 up

result() { echo "TSK-RESULT $1 $2"; }
hsc() { headscale -c /etc/headscale.yaml "$@"; }
ts() { n=$1; shift; ip netns exec "$n" tailscale --socket="/tmp/$n/sock" "$@"; }

n=2
for node in a b c; do
	ip netns add $node
	ip -n $node link set lo up
	ip link add v$node type veth peer name eth0 netns $node
	ip link set v$node master br0 up
	ip -n $node addr add 10.0.0.$n/24 dev eth0
	ip -n $node link set eth0 up
	n=$((n + 1))
done

headscale -c /etc/headscale.yaml serve > /tmp/headscale.log 2>&1 &
i=0
while ! hsc users list >/dev/null 2>&1 && [ $i -lt 60 ]; do sleep 1; i=$((i + 1)); done
if ! hsc users create t >/dev/null; then
	result headscale FAIL
	tail -n 30 /tmp/headscale.log
	echo TSK-DONE
	echo o > /proc/sysrq-trigger
	sleep 10
fi
key=$(hsc preauthkeys create --user 1 --reusable --expiration 1h 2>/dev/null | tail -n 1)

up() { # <node> <tun>
	mkdir -p /tmp/$1
	ip netns exec $1 env TS_DEBUG_USE_DERP_HTTP=1 tailscaled --statedir=/tmp/$1 --socket=/tmp/$1/sock \
		--port=41641 --tun="$2" > /tmp/$1/log 2>&1 &
	i=0
	while ! ts $1 status >/dev/null 2>&1 && [ $i -lt 30 ]; do
		ts $1 status 2>&1 | grep -q 'Logged out\|NeedsLogin' && break
		sleep 1; i=$((i + 1))
	done
	if ts $1 up --login-server=http://10.0.0.1:8080 --authkey="$key" \
		--hostname=$1 --netfilter-mode=off --accept-dns=false \
		--timeout=90s >/tmp/$1/up.log 2>&1; then
		result up-$1 PASS
	else
		result up-$1 "FAIL($(tail -n 1 /tmp/$1/up.log))"
		tail -n 40 /tmp/$1/log
	fi
}

up a wgkernel:tailscale0
up b tailscale0
up c wgkernel:tailscale0
A=$(ts a ip -4); B=$(ts b ip -4); C=$(ts c ip -4)
echo "a=$A b=$B c=$C"

ping_ok() { # <from> <to-ip>
	ip netns exec $1 ping -q -c 3 -w 60 "$2" >/dev/null 2>&1
}
check_ping() { # <name> <from> <to-ip>
	if ping_ok $2 $3; then result $1 PASS; else result $1 FAIL; fi
}

if ip -n a link show tailscale0 | grep -q 'link/none'; then k=ok; else k=bad; fi
if ip -n a -d link show tailscale0 | grep -q wireguard; then k=$k-ok; else k=$k-bad; fi
if [ "$k" = ok-ok ]; then
	result kernel-link PASS
else
	result kernel-link "FAIL($k)"
fi

check_ping ping-a-to-b a "$B"
check_ping ping-b-to-a b "$A"
check_ping ping-a-to-c a "$C"
check_ping ping-c-to-a c "$A"
check_ping ping-b-to-c b "$C"

peers=$(ip netns exec a wghtest kget tailscale0)
echo "kernel peers on a:"; echo "$peers"
np=$(echo "$peers" | grep -c 'hybrid=1$')
nh=$(echo "$peers" | grep -c 'handshake_sec=[1-9]')
if [ "$np" = 2 ] && [ "$nh" = 2 ]; then
	result kernel-peers-hybrid PASS
else
	result kernel-peers-hybrid "FAIL(hybrid=$np handshakes=$nh)"
fi

ts b status --json > /tmp/b/status.json 2>&1
grep -c '"Protocol": "wg-v1-ts-pqh-v1"' /tmp/b/status.json > /tmp/b/np
if [ "$(cat /tmp/b/np)" -ge 2 ]; then
	result stock-sees-hybrid PASS
else
	result stock-sees-hybrid "FAIL($(cat /tmp/b/np))"
fi

ts a status > /tmp/a/status.txt 2>&1
cat /tmp/a/status.txt
ts a status --json > /tmp/a/status.json 2>&1
na=$(grep -c '"Protocol": "wg-v1-ts-pqh-v1"' /tmp/a/status.json)
if [ "$na" -ge 2 ]; then
	result kernel-status-hybrid PASS
else
	result kernel-status-hybrid "FAIL($na)"
fi

# DERP: with direct UDP between a and b dropped, traffic must fall back to
# the embedded DERP and flow through a's loopback relay to the kernel.
ip netns exec b nft -f - <<'NFT'
table inet derponly {
	chain in { type filter hook input priority 0; ip saddr 10.0.0.2 udp dport 41641 drop; }
	chain out { type filter hook output priority 0; ip daddr 10.0.0.2 udp dport 41641 drop; }
}
NFT
if ping_ok b "$A" && ping_ok a "$B"; then
	ts b status > /tmp/b/derp.txt 2>&1
	if grep -q ' a .*relay "hs"' /tmp/b/derp.txt; then
		result derp-relay PASS
	else
		result derp-relay "FAIL($(grep ' a ' /tmp/b/derp.txt))"
	fi
else
	result derp-relay "FAIL(no ping)"
fi
ip netns exec b nft delete table inet derponly

# Engine-driven reset: traffic must stop while a is down, and after up the
# stock node must re-handshake with a's re-keyed kernel device.
ts a down >/dev/null 2>&1
sleep 2
if ip netns exec b ping -q -c 2 -w 4 "$A" >/dev/null 2>&1; then d=leak; else d=ok; fi
ts a up --login-server=http://10.0.0.1:8080 --hostname=a --netfilter-mode=off \
	--accept-dns=false --timeout=60s >/dev/null 2>&1
if [ "$d" = ok ] && ping_ok b "$A" && ping_ok a "$C"; then
	result reestablish-after-down-up PASS
else
	result reestablish-after-down-up "FAIL(while-down=$d)"
fi

if grep -qw 'tsk_acl_test=1' /proc/cmdline; then
	A6=$(ts a ip -6); B6=$(ts b ip -6); C6=$(ts c ip -6)
	for node in a b c; do ip netns exec $node wghtest echo :7777 & done

	ALL=" icmp4 icmp6 tcp4 tcp6 udp4 udp6"
	reach() { # <from> <v4> <v6> <seconds>: list the protocols that get through
		r=
		ip netns exec $1 ping -q -c 1 -w $4 "$2" >/dev/null 2>&1 && r="$r icmp4"
		ip netns exec $1 ping -q -c 1 -w $4 "$3" >/dev/null 2>&1 && r="$r icmp6"
		for l4 in tcp udp; do
			ip netns exec $1 wghtest probe $l4 "$2:7777" ${4}s && r="$r ${l4}4"
			ip netns exec $1 wghtest probe $l4 "[$3]:7777" ${4}s && r="$r ${l4}6"
		done
		echo "$r"
	}
	path_ok() { # <from> <v4> <v6>
		got=$(reach $1 "$2" "$3" 20)
		[ "$got" = "$ALL" ] || { echo "path $1 -> $2: only$got"; return 1; }
	}
	allowed_ok() { path_ok a "$B" "$B6" && path_ok b "$C" "$C6" && path_ok c "$A" "$A6"; }

	# Confirm every path involved works before restricting policy, including
	# c -> b (stock control target) and b -> a (kernel deny target).
	if [ -n "$A" ] && [ -n "$B" ] && [ -n "$C" ] \
		&& [ -n "$A6" ] && [ -n "$B6" ] && [ -n "$C6" ] \
		&& path_ok c "$B" "$B6" && path_ok b "$A" "$A6" && allowed_ok; then
		result acl-pre-baseline PASS
	else
		result acl-pre-baseline FAIL
	fi

	# Keep peers visible while denying b -> a and c -> b, over IPv4 and IPv6.
	# Confirm sustained denial on stock node b AND restricted PacketFilter
	# receipt on kernel node a before testing b -> a, then re-verify allowed
	# paths after the deny probe so lost connectivity cannot produce a false
	# pass.  Every probe covers ICMP, TCP and UDP.
	cat > /tmp/restricted-policy.json <<EOF
{"hosts":{
  "a4":"$A/32","a6":"$A6/128","b4":"$B/32","b6":"$B6/128","c4":"$C/32","c6":"$C6/128"},
"acls":[
  {"action":"accept","src":["a4","a6"],"dst":["b4:*","b6:*","c4:*","c6:*"]},
  {"action":"accept","src":["b4","b6"],"dst":["c4:*","c6:*"]},
  {"action":"accept","src":["c4","c6"],"dst":["a4:*","a6:*"]}
]}
EOF
	if ! hsc policy set --file /tmp/restricted-policy.json >/tmp/policy.log 2>&1; then
		result acl-policy-update FAIL
		cat /tmp/policy.log
		result acl-stock-control "FAIL(policy update failed)"
		result acl-kernel-netmap "FAIL(policy update failed)"
		result acl-kernel-deny "FAIL(policy update failed)"
	else
		result acl-policy-update PASS
		i=0
		while [ "$i" -lt 30 ]; do
			[ -z "$(reach c "$B" "$B6" 4)" ] && break
			sleep 1
			i=$((i + 1))
		done
		stock_ok=0
		if [ "$i" -lt 30 ] && allowed_ok; then
			result acl-stock-control PASS
			stock_ok=1
		else
			result acl-stock-control FAIL
		fi

		j=0
		kmap_ok=0
		while [ "$j" -lt 30 ]; do
			ts a debug netmap > /tmp/a/netmap.json 2>/dev/null || true
			if grep -q '	"PacketFilter": \[$' /tmp/a/netmap.json; then
				sed -n '/^	"PacketFilter": \[$/,/^	\]/p' /tmp/a/netmap.json > /tmp/a/pfilter.json
				if grep -Fq "\"$C/32\"" /tmp/a/pfilter.json \
					&& grep -Fq "\"$C6/128\"" /tmp/a/pfilter.json \
					&& ! grep -Fq "\"$B/32\"" /tmp/a/pfilter.json \
					&& ! grep -Fq "\"$B6/128\"" /tmp/a/pfilter.json \
					&& ! grep -Fq '"0.0.0.0/0"' /tmp/a/pfilter.json \
					&& ! grep -Fq '"::/0"' /tmp/a/pfilter.json; then
					kmap_ok=1
					break
				fi
			fi
			sleep 1
			j=$((j + 1))
		done
		if [ "$kmap_ok" = 1 ]; then
			result acl-kernel-netmap PASS
		else
			result acl-kernel-netmap FAIL
		fi

		if [ "$stock_ok" = 1 ] && [ "$kmap_ok" = 1 ]; then
			leaked=$(reach b "$A" "$A6" 5)
			if [ -n "$leaked" ]; then
				result acl-kernel-deny "FAIL(reachable:$leaked)"
			elif allowed_ok; then
				result acl-kernel-deny PASS
			else
				result acl-kernel-deny "FAIL(allowed path lost after deny check)"
			fi
		else
			result acl-kernel-deny "FAIL(policy not confirmed on stock=$stock_ok kernel=$kmap_ok)"
		fi
	fi
fi

# Clean shutdown deletes the link the engine created.
ts a down >/dev/null 2>&1
for p in $(ip netns pids a); do kill "$p" 2>/dev/null; done
i=0
while ip -n a link show tailscale0 >/dev/null 2>&1 && [ $i -lt 20 ]; do sleep 1; i=$((i + 1)); done
if ip -n a link show tailscale0 >/dev/null 2>&1; then
	result link-cleanup FAIL
else
	result link-cleanup PASS
fi

if dmesg | grep -E -q 'BUG:|WARNING:|circular locking|sleeping function|possible recursive'; then
	dmesg | grep -E -A20 'BUG:|WARNING:|circular locking|sleeping function|possible recursive'
	result dmesg-clean FAIL
else
	result dmesg-clean PASS
fi
for f in /tmp/a/log /tmp/b/log; do
	echo "== $f"
	grep -E 'wgengine: kernel|andshake|panic' "$f" | tail -n 25
done
echo "== headscale"; tail -n 5 /tmp/headscale.log
echo TSK-DONE
echo o > /proc/sysrq-trigger
sleep 10
