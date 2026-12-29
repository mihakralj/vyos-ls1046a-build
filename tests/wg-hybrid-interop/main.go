// SPDX-License-Identifier: GPL-2.0-or-later

// wghtest drives the hybrid-handshake interop test between the kernel
// WireGuard driver and Tailscale's wireguard-go, inside the qemu guest that
// run.sh boots.
//
//	wghtest go-peer <flags>   run a wireguard-go device on a TUN
//	wghtest kset <flags>      configure a kernel interface over genetlink
//	wghtest kget <dev>        print the kernel peers, one per line
//	wghtest echo <addr>       echo TCP and UDP on addr until killed
//	wghtest probe <tcp|udp> <addr> <timeout>
//	                          exit 0 once addr echoes, 1 at the timeout
package main

import (
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"flag"
	"fmt"
	"io"
	"net"
	"net/netip"
	"os"
	"os/signal"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/mdlayher/genetlink"
	"github.com/mdlayher/netlink"
	"github.com/tailscale/wireguard-go/conn"
	"github.com/tailscale/wireguard-go/device"
	"github.com/tailscale/wireguard-go/tun"
	"golang.org/x/crypto/curve25519"
)

// include/uapi/linux/wireguard.h
const (
	wgCmdGetDevice = 0
	wgCmdSetDevice = 1

	wgDeviceAIfname     = 2
	wgDeviceAPrivateKey = 3
	wgDeviceAListenPort = 6
	wgDeviceAPeers      = 8

	wgPeerAPublicKey       = 1
	wgPeerAFlags           = 3
	wgPeerAEndpoint        = 4
	wgPeerALastHandshake   = 6
	wgPeerARxBytes         = 7
	wgPeerATxBytes         = 8
	wgPeerAAllowedIPs      = 9
	wgPeerAHybridHandshake = 11

	wgPeerFReplaceAllowedIPs = 2

	wgAllowedIPAFamily   = 1
	wgAllowedIPAIPAddr   = 2
	wgAllowedIPACidrMask = 3
)

// keys derives a deterministic test key pair from a seed string.
func keys(seed string) ([]byte, []byte) {
	priv := sha256.Sum256([]byte(seed))
	priv[0] &= 248
	priv[31] = (priv[31] & 127) | 64
	pub, err := curve25519.X25519(priv[:], curve25519.Basepoint)
	if err != nil {
		panic(err)
	}
	return priv[:], pub
}

func die(format string, args ...any) {
	fmt.Fprintf(os.Stderr, "wghtest: "+format+"\n", args...)
	os.Exit(1)
}

func goPeer(args []string) {
	fs := flag.NewFlagSet("go-peer", flag.ExitOnError)
	ifname := fs.String("tun", "wg1", "TUN name")
	seed := fs.String("seed", "", "own key seed")
	port := fs.Int("port", 0, "listen port")
	peerSeed := fs.String("peer", "", "peer key seed")
	endpoint := fs.String("endpoint", "", "peer endpoint")
	allowed := fs.String("allowed", "", "peer allowed IP")
	hybrid := fs.Bool("hybrid", false, "hybrid handshake")
	fs.Parse(args)

	tdev, err := tun.CreateTUN(*ifname, 1420)
	if err != nil {
		die("tun: %v", err)
	}
	dev := device.NewDevice(tdev, conn.NewDefaultBind(),
		device.NewLogger(device.LogLevelVerbose, "go: "))
	priv, _ := keys(*seed)
	_, peerPub := keys(*peerSeed)
	cfg := fmt.Sprintf("private_key=%x\nlisten_port=%d\npublic_key=%x\nhybrid=%t\nallowed_ip=%s\n",
		priv, *port, peerPub, *hybrid, *allowed)
	if *endpoint != "" {
		cfg += "endpoint=" + *endpoint + "\n"
	}
	if err := dev.IpcSet(cfg); err != nil {
		die("ipcset: %v", err)
	}
	if err := dev.Up(); err != nil {
		die("up: %v", err)
	}
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, syscall.SIGTERM, syscall.SIGINT)
	<-sig
	dev.Close()
}

func dial() (*genetlink.Conn, genetlink.Family) {
	c, err := genetlink.Dial(nil)
	if err != nil {
		die("genetlink: %v", err)
	}
	fam, err := c.GetFamily("wireguard")
	if err != nil {
		die("family: %v", err)
	}
	return c, fam
}

func kset(args []string) {
	fs := flag.NewFlagSet("kset", flag.ExitOnError)
	ifname := fs.String("dev", "wg0", "interface")
	seed := fs.String("seed", "", "own key seed")
	port := fs.Int("port", 0, "listen port")
	peerSeed := fs.String("peer", "", "peer key seed")
	endpoint := fs.String("endpoint", "", "peer endpoint")
	allowed := fs.String("allowed", "", "peer allowed IP")
	hybrid := fs.Int("hybrid", -1, "hybrid attribute value; -1 omits it")
	fs.Parse(args)

	priv, _ := keys(*seed)
	_, peerPub := keys(*peerSeed)

	ae := netlink.NewAttributeEncoder()
	ae.String(wgDeviceAIfname, *ifname)
	ae.Bytes(wgDeviceAPrivateKey, priv)
	ae.Uint16(wgDeviceAListenPort, uint16(*port))
	ae.Nested(wgDeviceAPeers, func(pl *netlink.AttributeEncoder) error {
		pl.Nested(0, func(pe *netlink.AttributeEncoder) error {
			pe.Bytes(wgPeerAPublicKey, peerPub)
			pe.Uint32(wgPeerAFlags, wgPeerFReplaceAllowedIPs)
			if *hybrid >= 0 {
				pe.Uint8(wgPeerAHybridHandshake, uint8(*hybrid))
			}
			if *endpoint != "" {
				ap := netip.MustParseAddrPort(*endpoint)
				sa := make([]byte, 16)
				binary.NativeEndian.PutUint16(sa[0:], syscall.AF_INET)
				binary.BigEndian.PutUint16(sa[2:], ap.Port())
				a4 := ap.Addr().As4()
				copy(sa[4:], a4[:])
				pe.Bytes(wgPeerAEndpoint, sa)
			}
			if *allowed != "" {
				pfx := netip.MustParsePrefix(*allowed)
				pe.Nested(wgPeerAAllowedIPs, func(al *netlink.AttributeEncoder) error {
					al.Nested(0, func(a *netlink.AttributeEncoder) error {
						a4 := pfx.Addr().As4()
						a.Uint16(wgAllowedIPAFamily, syscall.AF_INET)
						a.Bytes(wgAllowedIPAIPAddr, a4[:])
						a.Uint8(wgAllowedIPACidrMask, uint8(pfx.Bits()))
						return nil
					})
					return nil
				})
			}
			return nil
		})
		return nil
	})
	data, err := ae.Encode()
	if err != nil {
		die("encode: %v", err)
	}

	c, fam := dial()
	defer c.Close()
	_, err = c.Execute(genetlink.Message{
		Header: genetlink.Header{Command: wgCmdSetDevice, Version: fam.Version},
		Data:   data,
	}, fam.ID, netlink.Request|netlink.Acknowledge)
	if err != nil {
		die("set device: %v", err)
	}
}

func kget(args []string) {
	if len(args) != 1 {
		die("kget <dev>")
	}
	ae := netlink.NewAttributeEncoder()
	ae.String(wgDeviceAIfname, args[0])
	data, err := ae.Encode()
	if err != nil {
		die("encode: %v", err)
	}
	c, fam := dial()
	defer c.Close()
	msgs, err := c.Execute(genetlink.Message{
		Header: genetlink.Header{Command: wgCmdGetDevice, Version: fam.Version},
		Data:   data,
	}, fam.ID, netlink.Request|netlink.Dump)
	if err != nil {
		die("get device: %v", err)
	}
	for _, m := range msgs {
		ad, err := netlink.NewAttributeDecoder(m.Data)
		if err != nil {
			die("decode: %v", err)
		}
		for ad.Next() {
			if ad.Type() != wgDeviceAPeers {
				continue
			}
			ad.Nested(func(pl *netlink.AttributeDecoder) error {
				for pl.Next() {
					pl.Nested(printPeer)
				}
				return nil
			})
		}
		if err := ad.Err(); err != nil {
			die("decode: %v", err)
		}
	}
}

func printPeer(d *netlink.AttributeDecoder) error {
	var out []string
	hybrid := "absent"
	for d.Next() {
		switch d.Type() {
		case wgPeerAPublicKey:
			out = append(out, "pub="+hex.EncodeToString(d.Bytes())[:8])
		case wgPeerAEndpoint:
			b := d.Bytes()
			if len(b) >= 8 && binary.NativeEndian.Uint16(b[0:2]) == syscall.AF_INET {
				ap := netip.AddrPortFrom(netip.AddrFrom4([4]byte(b[4:8])), binary.BigEndian.Uint16(b[2:4]))
				out = append(out, "endpoint="+ap.String())
			} else if len(b) >= 24 && binary.NativeEndian.Uint16(b[0:2]) == syscall.AF_INET6 {
				ap := netip.AddrPortFrom(netip.AddrFrom16([16]byte(b[8:24])).Unmap(), binary.BigEndian.Uint16(b[2:4]))
				out = append(out, "endpoint="+ap.String())
			}
		case wgPeerALastHandshake:
			out = append(out, fmt.Sprintf("handshake_sec=%d",
				binary.NativeEndian.Uint64(d.Bytes())))
		case wgPeerARxBytes:
			out = append(out, fmt.Sprintf("rx=%d", d.Uint64()))
		case wgPeerATxBytes:
			out = append(out, fmt.Sprintf("tx=%d", d.Uint64()))
		case wgPeerAHybridHandshake:
			hybrid = fmt.Sprint(d.Uint8())
		}
	}
	fmt.Println(strings.Join(append(out, "hybrid="+hybrid), " "))
	return nil
}

func kport(args []string) {
	if len(args) != 1 {
		die("kport <dev>")
	}
	ae := netlink.NewAttributeEncoder()
	ae.String(wgDeviceAIfname, args[0])
	data, err := ae.Encode()
	if err != nil {
		die("encode: %v", err)
	}
	c, fam := dial()
	defer c.Close()
	msgs, err := c.Execute(genetlink.Message{
		Header: genetlink.Header{Command: wgCmdGetDevice, Version: fam.Version},
		Data:   data,
	}, fam.ID, netlink.Request|netlink.Dump)
	if err != nil {
		die("get device: %v", err)
	}
	var port uint16
	for _, m := range msgs {
		ad, err := netlink.NewAttributeDecoder(m.Data)
		if err != nil {
			die("decode: %v", err)
		}
		for ad.Next() {
			if ad.Type() == wgDeviceAListenPort {
				port = ad.Uint16()
			}
		}
	}
	fmt.Println(port)
}

func echo(args []string) {
	if len(args) != 1 {
		die("usage: echo <addr>")
	}
	l, err := net.Listen("tcp", args[0])
	if err != nil {
		die("listen tcp: %v", err)
	}
	pc, err := net.ListenPacket("udp", args[0])
	if err != nil {
		die("listen udp: %v", err)
	}
	go func() {
		buf := make([]byte, 1500)
		for {
			n, from, err := pc.ReadFrom(buf)
			if err != nil {
				die("read udp: %v", err)
			}
			pc.WriteTo(buf[:n], from)
		}
	}()
	for {
		c, err := l.Accept()
		if err != nil {
			die("accept: %v", err)
		}
		go func() {
			defer c.Close()
			io.Copy(c, c)
		}()
	}
}

// probe retries until the deadline, so a slow first handshake or a lost
// datagram is not reported as a denial.
func probe(args []string) {
	if len(args) != 3 || (args[0] != "tcp" && args[0] != "udp") {
		die("usage: probe <tcp|udp> <addr> <timeout>")
	}
	timeout, err := time.ParseDuration(args[2])
	if err != nil {
		die("timeout: %v", err)
	}
	try := timeout
	if args[0] == "udp" {
		try = time.Second
	}
	for deadline := time.Now().Add(timeout); time.Now().Before(deadline); time.Sleep(100 * time.Millisecond) {
		end := time.Now().Add(try)
		if end.After(deadline) {
			end = deadline
		}
		if probeOnce(args[0], args[1], end) {
			return
		}
	}
	os.Exit(1)
}

func probeOnce(network, addr string, deadline time.Time) bool {
	c, err := (&net.Dialer{Deadline: deadline}).Dial(network, addr)
	if err != nil {
		return false
	}
	defer c.Close()
	c.SetDeadline(deadline)
	const msg = "wghtest-probe"
	if _, err := io.WriteString(c, msg); err != nil {
		return false
	}
	got := make([]byte, len(msg))
	_, err = io.ReadFull(c, got)
	return err == nil && string(got) == msg
}

func bidirServer(args []string) {
	if len(args) < 2 || len(args) > 3 {
		die("usage: bidir-server <addr> <pushTriggerFile> [postRecvLogFile]")
	}
	addr, trigger := args[0], args[1]
	var postLog string
	if len(args) == 3 {
		postLog = args[2]
	}
	var logMu sync.Mutex
	recordPost := func(proto string, remote net.Addr) {
		if postLog == "" || remote == nil {
			return
		}
		host, _, err := net.SplitHostPort(remote.String())
		if err != nil {
			host = remote.String()
		}
		logMu.Lock()
		defer logMu.Unlock()
		f, err := os.OpenFile(postLog, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0600)
		if err == nil {
			_, _ = fmt.Fprintf(f, "%s:%s\n", proto, host)
			_ = f.Close()
		}
	}
	waitTrigger := func() {
		for {
			if _, err := os.Stat(trigger); err == nil {
				return
			}
			time.Sleep(50 * time.Millisecond)
		}
	}

	l, err := net.Listen("tcp", addr)
	if err != nil {
		die("bidir listen tcp: %v", err)
	}
	pc, err := net.ListenPacket("udp", addr)
	if err != nil {
		die("bidir listen udp: %v", err)
	}

	go func() {
		buf := make([]byte, 1500)
		for {
			n, from, err := pc.ReadFrom(buf)
			if err != nil {
				return
			}
			msg := strings.TrimSpace(string(buf[:n]))
			if msg == "INIT" {
				_, _ = pc.WriteTo([]byte("PRE_ACK"), from)
			} else if msg == "INIT2" {
				_, _ = pc.WriteTo([]byte("PRE_ACK2"), from)
				peer := from
				go func() {
					waitTrigger()
					time.Sleep(250 * time.Millisecond)
					for range 5 {
						_, _ = pc.WriteTo([]byte("POST_PUSH"), peer)
						time.Sleep(150 * time.Millisecond)
					}
				}()
			} else if strings.HasPrefix(msg, "POST_") {
				recordPost("udp", from)
				_, _ = pc.WriteTo([]byte("POST_ECHO"), from)
			}
		}
	}()

	for {
		c, err := l.Accept()
		if err != nil {
			return
		}
		go func(conn net.Conn) {
			defer conn.Close()
			buf := make([]byte, 256)
			n, err := conn.Read(buf)
			if err != nil || !strings.Contains(string(buf[:n]), "INIT") {
				return
			}
			_, _ = conn.Write([]byte("PRE_ACK\n"))
			waitTrigger()
			done := make(chan struct{})
			go func() {
				defer close(done)
				for range 5 {
					_, _ = conn.Write([]byte("POST_PUSH\n"))
					time.Sleep(150 * time.Millisecond)
				}
			}()
			_ = conn.SetReadDeadline(time.Now().Add(1500 * time.Millisecond))
			for {
				rn, rerr := conn.Read(buf)
				if rn > 0 && strings.Contains(string(buf[:rn]), "POST_") {
					recordPost("tcp", conn.RemoteAddr())
					_, _ = conn.Write([]byte("POST_ECHO\n"))
				}
				if rerr != nil {
					break
				}
			}
			<-done
		}(c)
	}
}

func bidirClient(args []string) {
	if len(args) != 5 || (args[0] != "tcp" && args[0] != "udp") {
		die("usage: bidir-client <tcp|udp> <addr> <readyFile> <triggerFile> <resultFile>")
	}
	proto, addr, readyFile, triggerFile, resultFile := args[0], args[1], args[2], args[3], args[4]
	c, err := (&net.Dialer{Timeout: 10 * time.Second}).Dial(proto, addr)
	if err != nil {
		_ = os.WriteFile(resultFile, []byte("DIAL_ERR:"+err.Error()), 0600)
		os.Exit(1)
	}
	defer c.Close()

	// Exchange TWO full pre-revoke round trips in both directions so Linux UDP
	// conntrack transitions UNREPLIED -> SEEN_REPLY -> ASSURED (120s stream
	// timeout instead of 30s unassured timeout).
	exchange := func(sendMsg, wantReply string) bool {
		for range 10 {
			_ = c.SetDeadline(time.Now().Add(1 * time.Second))
			_, _ = c.Write([]byte(sendMsg + "\n"))
			buf := make([]byte, 128)
			n, rerr := c.Read(buf)
			if rerr == nil && strings.Contains(string(buf[:n]), wantReply) {
				return true
			}
		}
		return false
	}
	preOK := exchange("INIT", "PRE_ACK")
	if preOK && proto == "udp" {
		// Linux nf_conntrack_udp_packet requires > 2*HZ (2s) elapsed since
		// confirmation before promoting a bidirectional UDP flow to ASSURED
		// (120s stream timeout).
		time.Sleep(2200 * time.Millisecond)
		preOK = exchange("INIT2", "PRE_ACK2")
	}
	if !preOK {
		_ = os.WriteFile(resultFile, []byte("PRE_FAIL"), 0600)
		os.Exit(1)
	}
	_ = c.SetDeadline(time.Time{})
	_ = os.WriteFile(readyFile, []byte("ready\n"), 0600)

	for {
		if _, err := os.Stat(triggerFile); err == nil {
			break
		}
		time.Sleep(50 * time.Millisecond)
	}

	// Send post-revoke client->server packets while simultaneously reading any
	// server->client push or echo on the already-established socket.
	gotPost := false
	readDone := make(chan struct{})
	go func() {
		defer close(readDone)
		_ = c.SetReadDeadline(time.Now().Add(1400 * time.Millisecond))
		buf := make([]byte, 256)
		for {
			n, rerr := c.Read(buf)
			if n > 0 && strings.Contains(string(buf[:n]), "POST_") {
				gotPost = true
				return
			}
			if rerr != nil {
				return
			}
		}
	}()
	for range 5 {
		_ = c.SetWriteDeadline(time.Now().Add(300 * time.Millisecond))
		_, _ = c.Write([]byte("POST_CLIENT\n"))
		time.Sleep(150 * time.Millisecond)
	}
	<-readDone
	if gotPost {
		_ = os.WriteFile(resultFile, []byte("PASSED"), 0600)
	} else {
		_ = os.WriteFile(resultFile, []byte("BLOCKED"), 0600)
	}
}

func main() {
	if len(os.Args) < 2 {
		die("usage: go-peer|kset|kget|kport|echo|probe|bidir-server|bidir-client")
	}
	switch os.Args[1] {
	case "go-peer":
		goPeer(os.Args[2:])
	case "kset":
		kset(os.Args[2:])
	case "kget":
		kget(os.Args[2:])
	case "kport":
		kport(os.Args[2:])
	case "echo":
		echo(os.Args[2:])
	case "probe":
		probe(os.Args[2:])
	case "bidir-server":
		bidirServer(os.Args[2:])
	case "bidir-client":
		bidirClient(os.Args[2:])
	default:
		die("unknown command %q", os.Args[1])
	}
}
