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
kport_a=$(ip netns exec a wghtest kport tailscale0)
echo "kernel peers on a (port=$kport_a):"; echo "$peers"
np=$(echo "$peers" | grep -c 'hybrid=1$')
nh=$(echo "$peers" | grep -c 'handshake_sec=[1-9]')
if [ "$np" = 2 ] && [ "$nh" = 2 ]; then
	result kernel-peers-hybrid PASS
else
	result kernel-peers-hybrid "FAIL(hybrid=$np handshakes=$nh)"
fi

# Shared UDP port 41641 + direct kernel peer endpoints + native TSMP ping.
i=0
while [ "$i" -lt 15 ]; do
	peers=$(ip netns exec a wghtest kget tailscale0)
	echo "$peers" | grep -q 'endpoint=10\.0\.0\.3:41641' && echo "$peers" | grep -q 'endpoint=10\.0\.0\.4:41641' && break
	check_ping_quiet=0
	ip netns exec a ping -q -c 1 -w 2 "$B" >/dev/null 2>&1 || true
	ip netns exec a ping -q -c 1 -w 2 "$C" >/dev/null 2>&1 || true
	sleep 1
	i=$((i + 1))
done
ndir=$(echo "$peers" | grep -c 'endpoint=10\.0\.0\.[34]:41641')
if [ "$kport_a" = "41641" ] && [ "$ndir" = "2" ]; then
	result shared-port-direct PASS
else
	result shared-port-direct "FAIL(kport=$kport_a direct_peers=$ndir)"
fi

if ts a ping --tsmp --timeout=5s -c=1 "$B" >/tmp/a/tsmp-b.log 2>&1 \
	&& ts a ping --tsmp --timeout=5s -c=1 "$C" >/tmp/a/tsmp-c.log 2>&1; then
	result kernel-tsmp-ping PASS
else
	result kernel-tsmp-ping "FAIL($(tail -n 1 /tmp/a/tsmp-b.log) / $(tail -n 1 /tmp/a/tsmp-c.log))"
fi

if ts a ping --icmp --timeout=5s -c=1 "$B" >/tmp/a/icmp-b.log 2>&1 \
	&& ts a ping --icmp --timeout=5s -c=1 "$C" >/tmp/a/icmp-c.log 2>&1; then
	result kernel-icmp-ping PASS
else
	result kernel-icmp-ping "FAIL($(tail -n 1 /tmp/a/icmp-b.log) / $(tail -n 1 /tmp/a/icmp-c.log))"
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

# DERP + WAN-INPUT direct-WG drop fallback: block inbound UDP 41641 on kernel
# node a (so AF_PACKET still sees DISCO while NF_INET_LOCAL_IN drops naked WG)
# AND on b, proving kernel node a detects stalled direct RX and switches its
# kernel endpoint back to 127.0.0.1 loopback relay, then recovers direct after.
ip netns exec a nft -f - <<'NFT'
table inet derponly_a {
	chain in { type filter hook input priority 0; ip saddr 10.0.0.3 udp dport 41641 drop; }
}
NFT
ip netns exec b nft -f - <<'NFT'
table inet derponly {
	chain in { type filter hook input priority 0; ip saddr 10.0.0.2 udp dport 41641 drop; }
	chain out { type filter hook output priority 0; ip daddr 10.0.0.2 udp dport 41641 drop; }
}
NFT
if ping_ok b "$A" && ping_ok a "$B"; then
	ts b status > /tmp/b/derp.txt 2>&1
	kpeers_derp=$(ip netns exec a wghtest kget tailscale0)
	if grep -q ' a .*relay "hs"' /tmp/b/derp.txt && echo "$kpeers_derp" | grep -q 'endpoint=127\.0\.0\.1:'; then
		result derp-relay PASS
	else
		result derp-relay "FAIL($(grep ' a ' /tmp/b/derp.txt) / $kpeers_derp)"
	fi
else
	result derp-relay "FAIL(no ping)"
fi
ip netns exec a nft delete table inet derponly_a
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

	# Establish persistent bidirectional TCP & UDP flows (IPv4 and IPv6) BEFORE
	# revoking b -> a, plus concurrent allowed control flows c -> a, so we prove
	# established connections stop in BOTH directions immediately after local
	# acknowledgment while unrelated established connections survive.
	rm -f /tmp/bidir-*
	ip netns exec a wghtest bidir-server :7778 /tmp/bidir-trigger /tmp/bidir-server-post.log &
	sleep 1
	ip netns exec b wghtest bidir-client tcp "$A:7778" /tmp/bidir-r-bt4 /tmp/bidir-trigger /tmp/bidir-res-bt4 &
	ip netns exec b wghtest bidir-client tcp "[$A6]:7778" /tmp/bidir-r-bt6 /tmp/bidir-trigger /tmp/bidir-res-bt6 &
	ip netns exec b wghtest bidir-client udp "$A:7778" /tmp/bidir-r-bu4 /tmp/bidir-trigger /tmp/bidir-res-bu4 &
	ip netns exec b wghtest bidir-client udp "[$A6]:7778" /tmp/bidir-r-bu6 /tmp/bidir-trigger /tmp/bidir-res-bu6 &
	ip netns exec c wghtest bidir-client tcp "$A:7778" /tmp/bidir-r-ct4 /tmp/bidir-trigger /tmp/bidir-res-ct4 &
	ip netns exec c wghtest bidir-client udp "$A:7778" /tmp/bidir-r-cu4 /tmp/bidir-trigger /tmp/bidir-res-cu4 &
	w=0
	while [ "$w" -lt 40 ]; do
		[ -f /tmp/bidir-r-bt4 ] && [ -f /tmp/bidir-r-bt6 ] \
			&& [ -f /tmp/bidir-r-bu4 ] && [ -f /tmp/bidir-r-bu6 ] \
			&& [ -f /tmp/bidir-r-ct4 ] && [ -f /tmp/bidir-r-cu4 ] && break
		sleep 1
		w=$((w + 1))
	done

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
			[ -z "$(reach c "$B" "$B6" 1)" ] && break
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
			# Trigger mid-connection bidirectional checks on the already-open sockets.
			: > /tmp/bidir-trigger
			w=0
			while [ "$w" -lt 10 ]; do
				[ -f /tmp/bidir-res-bt4 ] && [ -f /tmp/bidir-res-bt6 ] \
					&& [ -f /tmp/bidir-res-bu4 ] && [ -f /tmp/bidir-res-bu6 ] \
					&& [ -f /tmp/bidir-res-ct4 ] && [ -f /tmp/bidir-res-cu4 ] && break
				sleep 1
				w=$((w + 1))
			done
			bt4=$(cat /tmp/bidir-res-bt4 2>/dev/null)
			bt6=$(cat /tmp/bidir-res-bt6 2>/dev/null)
			bu4=$(cat /tmp/bidir-res-bu4 2>/dev/null)
			bu6=$(cat /tmp/bidir-res-bu6 2>/dev/null)
			ct4=$(cat /tmp/bidir-res-ct4 2>/dev/null)
			cu4=$(cat /tmp/bidir-res-cu4 2>/dev/null)
			srv_leak=0
			if grep -Fq ":$B" /tmp/bidir-server-post.log 2>/dev/null \
				|| grep -Fq ":$B6" /tmp/bidir-server-post.log 2>/dev/null; then
				srv_leak=1
			fi
			srv_ctrl=0
			if grep -Fq "tcp:$C" /tmp/bidir-server-post.log 2>/dev/null \
				&& grep -Fq "udp:$C" /tmp/bidir-server-post.log 2>/dev/null; then
				srv_ctrl=1
			fi
			if [ "$bt4" = BLOCKED ] && [ "$bt6" = BLOCKED ] \
				&& [ "$bu4" = BLOCKED ] && [ "$bu6" = BLOCKED ] \
				&& [ "$ct4" = PASSED ] && [ "$cu4" = PASSED ] \
				&& [ "$srv_leak" = 0 ] && [ "$srv_ctrl" = 1 ]; then
				result acl-established-revoke PASS
			else
				result acl-established-revoke "FAIL(bt4=$bt4 bt6=$bt6 bu4=$bu4 bu6=$bu6 ct4=$ct4 cu4=$cu4 srv_leak=$srv_leak srv_ctrl=$srv_ctrl)"
			fi

			leaked=$(reach b "$A" "$A6" 5)
			if [ -n "$leaked" ]; then
				result acl-kernel-deny "FAIL(reachable:$leaked)"
			elif allowed_ok; then
				result acl-kernel-deny PASS
			else
				result acl-kernel-deny "FAIL(allowed path lost after deny check)"
			fi

			# Restore allow-all grant and prove b -> a recovers over IPv4 and IPv6.
			cat > /tmp/restore-policy.json <<EOF
{"acls":[{"action":"accept","src":["*"],"dst":["*:*"]}]}
EOF
			if hsc policy set --file /tmp/restore-policy.json >/tmp/restore.log 2>&1 \
				&& path_ok b "$A" "$A6" && allowed_ok; then
				result acl-grant-restore PASS
			else
				result acl-grant-restore FAIL
			fi
		else
			result acl-established-revoke "FAIL(policy not confirmed)"
			result acl-kernel-deny "FAIL(policy not confirmed on stock=$stock_ok kernel=$kmap_ok)"
			result acl-grant-restore "FAIL(policy not confirmed)"
		fi
	fi
fi

# Clean shutdown deletes the link and ts_acl table the engine created, and
# --cleanup fences a pre-created VyOS-aliased kernel link fail-closed.
ts a down >/dev/null 2>&1
for p in $(ip netns pids a); do kill "$p" 2>/dev/null; done
i=0
while ip -n a link show tailscale0 >/dev/null 2>&1 && [ $i -lt 20 ]; do sleep 1; i=$((i + 1)); done
if ip -n a link show tailscale0 >/dev/null 2>&1 \
	|| ip netns exec a nft list table inet ts_acl >/dev/null 2>&1; then
	result link-cleanup FAIL
else
	ip -n a link add dev tailscale0 type wireguard
	ip -n a link set dev tailscale0 alias vyos-tailscale
	ip netns exec a tailscaled --cleanup --tun=wgkernel:tailscale0 >/dev/null 2>&1 || true
	if ip netns exec a nft list table inet ts_acl 2>/dev/null | grep -q 'chain gen_fence_'; then
		ip -n a link delete dev tailscale0
		ip netns exec a nft delete table inet ts_acl
		result link-cleanup PASS
	else
		result link-cleanup "FAIL(cleanup did not fence reused link)"
	fi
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
