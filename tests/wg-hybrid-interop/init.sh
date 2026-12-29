#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# Guest init for run.sh: kernel wg0 (root netns) against Tailscale's
# wireguard-go (netns b) over a veth pair.  Prints one WGH-RESULT line per
# check, then powers off.
export PATH=/bin
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t tmpfs tmp /run
mount -t tmpfs tmp /tmp
mkdir -p /run/netns /dev/net
[ -e /dev/net/tun ] || mknod /dev/net/tun c 10 200
echo 'file drivers/net/wireguard/* +p' > /sys/kernel/debug/dynamic_debug/control 2>/dev/null
ip link set lo up
ip netns add b
ip -n b link set lo up
ip link add veth0 type veth peer name veth1 netns b
ip addr add 10.0.0.1/24 dev veth0
ip link set veth0 up
ip -n b addr add 10.0.0.2/24 dev veth1
ip -n b link set veth1 up

result() { echo "WGH-RESULT $1 $2"; }

kernel_up() { # <hybrid attribute or -1>
	ip link add wg0 type wireguard
	wghtest kset -dev wg0 -seed kernel -port 51820 -peer go \
		-endpoint 10.0.0.2:51821 -allowed 192.168.4.2/32 -hybrid "$1"
	ip addr add 192.168.4.1/24 dev wg0
	ip link set wg0 up
}

go_up() { # <name> <true|false>
	ip netns exec b wghtest go-peer -tun wg1 -seed go -port 51821 \
		-peer kernel -endpoint 10.0.0.1:51820 -allowed 192.168.4.1/32 \
		-hybrid="$2" > "/tmp/go.$1.log" 2>&1 &
	GO_PID=$!
	i=0
	while ! ip -n b link show wg1 >/dev/null 2>&1 && [ $i -lt 50 ]; do
		sleep 0.2; i=$((i + 1))
	done
	ip -n b addr add 192.168.4.2/24 dev wg1
	ip -n b link set wg1 up
}

teardown() {
	kill "$GO_PID" 2>/dev/null
	wait "$GO_PID" 2>/dev/null
	ip link del wg0 2>/dev/null
	sleep 1
}

ping_from() { # <kernel|go> <count> <deadline>
	if [ "$1" = kernel ]; then
		ping -q -c "$2" -w "$3" 192.168.4.2 >/dev/null 2>&1
	else
		ip netns exec b ping -q -c "$2" -w "$3" 192.168.4.1 >/dev/null 2>&1
	fi
}

# <name> <kernel attr> <go hybrid> <initiator> <pass|fail>
phase() {
	go_up "$1" "$3"
	kernel_up "$2"
	if ping_from "$4" 3 20; then got=pass; else got=fail; fi
	peer=$(wghtest kget wg0)
	echo "$1: $peer"
	if [ "$got" = "$5" ]; then result "$1" PASS; else result "$1" "FAIL(got $got)"; fi
	teardown
}

phase hybrid-kernel-initiates 1 true kernel pass
phase hybrid-go-initiates 1 true go pass
phase classic-kernel-initiates -1 false kernel pass
phase classic-go-initiates 0 false go pass
phase mismatch-kernel-hybrid-kernel-initiates 1 false kernel fail
phase mismatch-kernel-hybrid-go-initiates 1 false go fail
phase mismatch-go-hybrid-kernel-initiates -1 true kernel fail
phase mismatch-go-hybrid-go-initiates -1 true go fail

# wireguard-go sets bit 31 of the type on a retried hybrid initiation.  Its
# first initiation meets a closed port; the kernel must accept the retry.
# Exactly one staged packet: further user sends would start fresh non-retry
# initiations and race the retransmit timer that sets the bit.
go_up retry true
ip netns exec b ping -q -c 1 -W 1 192.168.4.1 >/dev/null 2>&1
sleep 6
kernel_up 1
i=0
while ! grep -q 'Received handshake response (hybrid)' /tmp/go.retry.log &&
	[ $i -lt 30 ]; do
	sleep 1; i=$((i + 1))
done
last=$(grep 'Sending handshake initiation' /tmp/go.retry.log | sed -n '$p')
if grep -q 'Received handshake response (hybrid)' /tmp/go.retry.log &&
	echo "$last" | grep -q '(hybrid, retry)' && ping_from go 3 10; then
	result retry-bit PASS
else
	result retry-bit "FAIL(last: $last)"
fi
teardown

# Netlink: the attribute reads back, 0 clears it, out-of-range is refused.
kernel_up 1
wghtest kget wg0 | grep -q 'hybrid=1$' && a=ok || a=bad
wghtest kset -dev wg0 -seed kernel -peer go -hybrid 0
wghtest kget wg0 | grep -q 'hybrid=absent$' && b=ok || b=bad
wghtest kset -dev wg0 -seed kernel -peer go -hybrid 2 2>/dev/null && c=bad || c=ok
if [ "$a$b$c" = okokok ]; then result netlink PASS; else result netlink "FAIL($a$b$c)"; fi
ip link del wg0

# Peer removal and rekeying with KEM buffers held must not leak or splat.
go_up churn true
kernel_up 1
ping_from kernel 1 20 >/dev/null
i=0
while [ $i -lt 5 ]; do
	ip link set wg0 down; ip link set wg0 up
	ping_from kernel 1 20 || break
	i=$((i + 1))
done
if [ "$i" -eq 5 ]; then
	result rehandshake PASS
else
	result rehandshake "FAIL(at $i)"
fi
teardown

if dmesg | grep -E -q 'BUG:|WARNING:|circular locking|sleeping function|possible recursive'; then
	dmesg | grep -E -A20 'BUG:|WARNING:|circular locking|sleeping function|possible recursive'
	result dmesg-clean FAIL
else
	result dmesg-clean PASS
fi
dmesg | grep -E '^\[.*\] *(ok|not ok) [0-9]+ mlkem' | sed 's/^/kunit: /'
if dmesg | grep -E -q 'not ok [0-9]+ mlkem'; then
	result mlkem-kunit FAIL
elif dmesg | grep -E -q 'ok [0-9]+ mlkem'; then
	result mlkem-kunit PASS
else
	result mlkem-kunit MISSING
fi
for f in /tmp/go.*.log; do echo "== $f"; grep -E -m 8 'andshake' "$f"; done
echo WGH-DONE
echo o > /proc/sysrq-trigger
sleep 10
