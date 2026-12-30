// SPDX-License-Identifier: GPL-2.0-or-later
/* udpx server <port>
 * udpx client <addr> <port> <count> <gap-ms>: prints "<replies>/<count>"
 * udpx oneway <addr> <port> <count> <gap-ms>: one reply, then only sends */
#include <arpa/inet.h>
#include <netdb.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

int main(int argc, char **argv)
{
	char buf[512] = "x";

	if (argc == 3 && !strcmp(argv[1], "server")) {
		struct sockaddr_in6 me = { .sin6_family = AF_INET6,
					   .sin6_port = htons(atoi(argv[2])) };
		struct sockaddr_storage peer;
		int s = socket(AF_INET6, SOCK_DGRAM, 0), off = 0;

		setsockopt(s, IPPROTO_IPV6, IPV6_V6ONLY, &off, sizeof(off));
		if (bind(s, (struct sockaddr *)&me, sizeof(me)))
			return 1;
		for (;;) {
			socklen_t len = sizeof(peer);
			ssize_t n = recvfrom(s, buf, sizeof(buf), 0,
					     (struct sockaddr *)&peer, &len);

			if (n > 0)
				sendto(s, buf, n, 0, (struct sockaddr *)&peer, len);
		}
	}
	if (argc == 6 && (!strcmp(argv[1], "client") || !strcmp(argv[1], "oneway"))) {
		struct addrinfo hint = { .ai_flags = AI_NUMERICHOST,
					 .ai_socktype = SOCK_DGRAM }, *ai;
		int count = atoi(argv[4]), gap = atoi(argv[5]), ok = 0, s;

		if (getaddrinfo(argv[2], argv[3], &hint, &ai))
			return 1;
		s = socket(ai->ai_family, SOCK_DGRAM, 0);
		if (connect(s, ai->ai_addr, ai->ai_addrlen))
			return 1;
		for (int i = 0; i < count; i++) {
			struct pollfd p = { .fd = s, .events = POLLIN };

			if (i && !strcmp(argv[1], "oneway")) {
				ok += send(s, buf, 200, 0) == 200;
				usleep(gap * 1000);
				continue;
			}
			if (send(s, buf, 200, 0) == 200 && poll(&p, 1, 500) == 1 &&
			    recv(s, buf, sizeof(buf), 0) == 200)
				ok++;
			usleep(gap * 1000);
		}
		printf("%d/%d\n", ok, count);
		return ok == count ? 0 : 1;
	}
	return 2;
}
