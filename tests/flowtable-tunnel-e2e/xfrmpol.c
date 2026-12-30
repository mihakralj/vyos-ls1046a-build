// SPDX-License-Identifier: GPL-2.0-or-later
/* xfrmpol <4|6> <src> <dst> <reqid> <if_id> <dev>
 * Adds an any-to-any outbound tunnel policy with packet offload on <dev>, over
 * an IPv4 tunnel <src> -> <dst>. iproute2 before 6.2 cannot ask for it. */
#include <arpa/inet.h>
#include <linux/netlink.h>
#include <linux/xfrm.h>
#include <net/if.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>

#ifndef XFRM_OFFLOAD_PACKET
#define XFRM_OFFLOAD_PACKET 4
#endif

static struct {
	struct nlmsghdr n;
	struct xfrm_userpolicy_info p;
	char attr[512];
} req;

static void put(int type, const void *data, int len)
{
	struct nlattr *a = (void *)((char *)&req + NLMSG_ALIGN(req.n.nlmsg_len));

	a->nla_type = type;
	a->nla_len = NLA_HDRLEN + len;
	memcpy((char *)a + NLA_HDRLEN, data, len);
	req.n.nlmsg_len = NLMSG_ALIGN(req.n.nlmsg_len) + NLA_ALIGN(a->nla_len);
}

int main(int argc, char **argv)
{
	struct xfrm_user_offload off = { .flags = XFRM_OFFLOAD_PACKET };
	struct xfrm_user_tmpl t = { .family = AF_INET, .mode = XFRM_MODE_TUNNEL,
				    .aalgos = ~0U, .ealgos = ~0U, .calgos = ~0U };
	struct { struct nlmsghdr n; struct nlmsgerr e; char pad[1024]; } ack;
	unsigned int if_id;
	int s;

	if (argc != 7)
		return 2;
	t.id.proto = IPPROTO_ESP;
	t.reqid = atoi(argv[4]);
	if_id = atoi(argv[5]);
	off.ifindex = if_nametoindex(argv[6]);
	if (inet_pton(AF_INET, argv[2], &t.saddr.a4) != 1 ||
	    inet_pton(AF_INET, argv[3], &t.id.daddr.a4) != 1 || !off.ifindex)
		return 2;
	req.n.nlmsg_len = NLMSG_LENGTH(sizeof(req.p));
	req.n.nlmsg_type = XFRM_MSG_NEWPOLICY;
	req.n.nlmsg_flags = NLM_F_REQUEST | NLM_F_ACK | NLM_F_CREATE | NLM_F_EXCL;
	req.p.sel.family = atoi(argv[1]) == 6 ? AF_INET6 : AF_INET;
	req.p.dir = XFRM_POLICY_OUT;
	req.p.action = XFRM_POLICY_ALLOW;
	req.p.lft.soft_byte_limit = req.p.lft.hard_byte_limit = XFRM_INF;
	req.p.lft.soft_packet_limit = req.p.lft.hard_packet_limit = XFRM_INF;
	put(XFRMA_TMPL, &t, sizeof(t));
	put(XFRMA_IF_ID, &if_id, sizeof(if_id));
	put(XFRMA_OFFLOAD_DEV, &off, sizeof(off));
	s = socket(AF_NETLINK, SOCK_RAW, NETLINK_XFRM);
	if (s < 0 || send(s, &req, req.n.nlmsg_len, 0) < 0 ||
	    recv(s, &ack, sizeof(ack), 0) < (ssize_t)NLMSG_LENGTH(sizeof(int)))
		return 1;
	if (ack.n.nlmsg_type != NLMSG_ERROR || ack.e.error) {
		fprintf(stderr, "xfrmpol: %s\n", strerror(-ack.e.error));
		return 1;
	}
	return 0;
}
