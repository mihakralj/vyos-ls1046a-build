#!/usr/bin/env python3

from vyos.config import Config


if __name__ == '__main__':
    print(' '.join(Config().list_effective_nodes(
        ['service', 'dns', 'forwarding', 'filtering', 'list'])))
