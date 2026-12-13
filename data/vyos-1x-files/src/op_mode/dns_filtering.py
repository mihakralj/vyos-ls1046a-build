#!/usr/bin/env python3

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
from typing import Optional

import vyos.opmode
from tabulate import tabulate

from vyos import dns_filtering
from vyos.dns_filter_history import MAX_HISTORY_REPLY


def show_sources(raw: bool = False):
    lines = [
        'RPZ (Response Policy Zone): a DNS master file with an SOA and apex NS.',
        'Use IN CNAME . for exact or *.wildcard QNAME rules that return NXDOMAIN.',
        'Use a direct public HTTPS URL on port 443 (no redirects). Hosts files,',
        'plain domain lists, Adblock syntax and non-QNAME RPZ triggers are not supported.',
        '',
        'Examples of direct RPZ feeds:',
        '  HaGeZi Pro: https://raw.githubusercontent.com/hagezi/dns-blocklists/main/rpz/pro.txt',
        '  OISD Small: https://small.oisd.nl/rpz',
        '  1Hosts Lite: https://o0.pages.dev/Lite/rpz.txt',
        '  DNS_Blocking malware:',
        '    https://raw.githubusercontent.com/nextgridit-team/DNS_Blocking/main/rpz/categories/malware.rpz',
        '  Phishing Army: https://phishing.army/download/phishing-army-rpz.zone',
        '',
        'AdZeroList (https://github.com/eikarna/AdZeroList) publishes a BIND RPZ',
        'release asset that redirects and is not a complete zone. Use only a',
        'trusted direct HTTPS source that serves a complete, compatible zone.',
        '',
        'Feeds can change. Start with one feed and verify it with',
        'show dns forwarding filtering list <name>.',
    ]
    return {'version': 1, 'help': lines} if raw else '\n'.join(lines)


def _configured():
    config, generation = dns_filtering._read_snapshot()
    if config is None or not any(config.values()):
        raise vyos.opmode.UnconfiguredSubsystem('DNS forwarding filtering is not configured')
    return config, generation


def _status(entry, settings, active_epoch, reliable):
    if settings['disable']:
        return 'disabled'
    if not active_epoch:
        return 'inactive'
    if not reliable:
        return 'unknown'
    if dns_filtering._eligible(entry, settings) and entry.get('loaded_at'):
        if entry.get('process_epoch') != active_epoch:
            return 'unknown'
        return 'active-stale' if entry.get('last_error') else 'active'
    return 'inactive' if entry.get('last_error') else 'pending'


def _last_error(entry):
    detail = entry.get('last_error')
    if not isinstance(detail, dict):
        return None
    return {'code': str(detail.get('code', 'unknown')),
            'message': dns_filtering._safe_error_text(detail.get('message', 'Unknown error')),
            'at': detail.get('at')}


def _utc(timestamp):
    if timestamp is None:
        return None
    try:
        return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(timestamp))
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _list_records():
    runtime = dns_filtering.RUNTIME_DIR
    config, generation = _configured()
    journal = dns_filtering._publication_state(runtime)
    epoch = dns_filtering._process_epoch()
    manifest = dns_filtering._recover_manifest(dns_filtering.STORE_DIR / 'manifest.json')
    manual = dns_filtering._manual_queue(runtime, generation)
    running = dns_filtering._in_flight(runtime)
    reliable = (journal is None and dns_filtering._publication_state(runtime) is None
                and _configured() == (config, generation)
                and manifest.get('process_epoch') == epoch)
    now = int(time.time())
    monotonic = int(time.monotonic())
    boot_id = dns_filtering._boot_id()
    output = []
    for name, settings in sorted(config['list'].items()):
        candidate = manifest['lists'].get(name, {})
        entry = candidate if candidate.get('url_hash') == dns_filtering._url_hash(settings) else {}
        state = _status(entry, settings, epoch, reliable)
        loaded = entry if state in ('active', 'active-stale') else {}
        next_refresh = None if settings['disable'] else max(now, dns_filtering._refresh_due(
            name, settings, entry, now, monotonic, boot_id, manual=name in manual))
        item = {
            'name': name,
            'state': state,
            'refresh_in_progress': bool(running and running['name'] == name
                                        and running['generation'] == generation),
            'refresh_queued': name in manual,
            'rule_count': loaded.get('rule_count'),
            'download_bytes': loaded.get('download_bytes'),
            'zone_bytes': loaded.get('zone_bytes'),
            'loaded_serial': loaded.get('serial'),
            'last_attempt_at': _utc(entry.get('last_attempt_at') or None),
            'last_success_at': _utc(entry.get('last_success_at')),
            'loaded_at': _utc(loaded.get('loaded_at')),
            'next_refresh_at': _utc(next_refresh),
            'last_error': _last_error(entry),
            'update_interval': settings['update_interval'],
            'max_size': settings['max_size'],
        }
        output.append(item)
    return output


def show_lists(raw: bool = False):
    records = _list_records()
    if raw:
        return {'version': 1, 'lists': records}
    rows = [(item['name'], item['state'], item['rule_count'],
             ('running' if item['refresh_in_progress'] else
              'queued' if item['refresh_queued'] else ''),
             item['last_success_at'], (item['last_error'] or {}).get('message'))
            for item in records]
    return tabulate(rows, headers=('List', 'State', 'Rules', 'Refresh',
                                   'Last success (UTC)', 'Last error'))


def show_list(name: str, raw: bool = False):
    records = {record['name']: record for record in _list_records()}
    if name not in records:
        raise vyos.opmode.Error(f'DNS filtering list {name!r} is not configured')
    record = records[name]
    if raw:
        return {'version': 1, **record}
    error = record.get('last_error')
    if error:
        record = {**record, 'last_error': (f"{error['message']} ({error['code']}, "
                                           f"{_utc(error.get('at')) or 'time unknown'})")}
    return tabulate([(key.replace('_', ' '), value) for key, value in record.items()],
                    headers=('Field', 'Value'))


def _get_rec_stats():
    try:
        content = dns_filtering.socket_output(
            ['rec_control', '--config-dir=/run/pdns-recursor', 'get-all'],
            timeout=10,
        )
    except dns_filtering.FilteringError as error:
        raise vyos.opmode.Error('Unable to read PowerDNS Recursor statistics') from error
    stats = {}
    for line in content.decode('ascii', 'replace').splitlines():
        if '\t' in line:
            key, value = line.split('\t', 1)
            if re.fullmatch(r'[a-z0-9][a-z0-9-]*', key):
                stats[key] = value
    # get-all omits the labelled policy-hits counter; "get" returns its total.
    try:
        stats['policy-hits'] = dns_filtering.socket_output(
            ['rec_control', '--config-dir=/run/pdns-recursor', 'get', 'policy-hits'],
            timeout=10,
        ).decode('ascii', 'replace').strip()
    except dns_filtering.FilteringError:
        pass
    return stats


def show_statistics(raw: bool = False):
    config, _ = _configured()
    epoch = dns_filtering._process_epoch()
    if not epoch:
        raise vyos.opmode.Error('PowerDNS Recursor is not ready')
    stats = _get_rec_stats()
    if epoch != dns_filtering._process_epoch():
        raise vyos.opmode.Error('PowerDNS Recursor restarted while reading statistics')

    def counter(key):
        value = stats.get(key, '')
        if not re.fullmatch(r'[0-9]{1,20}', value):
            return None
        count = int(value)
        return count if count <= 0xffffffffffffffff else None

    # Recursor exposes no per-policy counters on its control socket; report the
    # native total of policy matches, which includes allow (passthru) matches.
    output = {
        'version': 2,
        'resolver_epoch': epoch,
        'counter_scope': 'current Recursor process; cache responses may not evaluate RPZ',
        'queries': counter('questions'),
        'block_policy_evaluations': counter('policy-result-nxdomain'),
        'policy_matches': counter('policy-hits'),
        'lists': sorted(config['list']),
        'available': bool(stats),
    }
    if raw:
        return output
    rows = [('Queries', output['queries']),
            ('Block policy evaluations', output['block_policy_evaluations']),
            ('Policy matches (block and allow)', output['policy_matches'])]
    table = tabulate([(label, 'unavailable' if value is None else value) for label, value in rows],
                     headers=('Counter', 'Value'))
    return f'{table}\nScope: {output["counter_scope"]}'


def _blocked_history(count: Optional[int] = None, raw: bool = False):
    if os.environ.get('VYOS_HEADLESS_CLIENT') or not sys.stdin.isatty():
        raise vyos.opmode.Error('Blocked-query history requires a local interactive CLI session')
    try:
        count = 20 if count is None else int(count)
    except (TypeError, ValueError) as error:
        raise vyos.opmode.Error('Blocked count must be an integer') from error
    if not 1 <= count <= 200:
        raise vyos.opmode.Error('Blocked count must be between 1 and 200')
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(3)
            connection.connect('/run/vyos-dns-filtering/history.sock')
            connection.sendall(json.dumps({'count': count}).encode() + b'\n')
            response = bytearray()
            deadline = time.monotonic() + 3
            while len(response) <= MAX_HISTORY_REPLY:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                connection.settimeout(remaining)
                chunk = connection.recv(4096)
                if not chunk:
                    break
                response.extend(chunk)
                if b'\n' in chunk:
                    break
            else:
                raise ValueError('history response is oversized')
        if len(response) > MAX_HISTORY_REPLY or not response.endswith(b'\n'):
            raise ValueError('history response is incomplete or oversized')
        data = json.loads(response)
    except FileNotFoundError as error:
        raise vyos.opmode.Error('Blocked-query history is disabled or unavailable') from error
    except (OSError, RecursionError, ValueError) as error:
        raise vyos.opmode.Error('Blocked-query history is unavailable') from error
    if (not isinstance(data, dict) or data.get('version') != 1 or not data.get('available')
            or not isinstance(data.get('events'), list) or len(data['events']) > count):
        raise vyos.opmode.Error('Blocked-query history is unavailable')
    events = data.get('events', [])
    if raw:
        return data
    rows = []
    for event in events:
        timestamp = _utc(event['timestamp'])
        rows.append((timestamp, event['qname'], event.get('qtype'),
                     event['policy'], event.get('client') or 'unknown'))
    table = tabulate(rows, headers=('Time', 'Query', 'Type', 'Policy', 'Client'))
    return (table + f'\nVolatile history; collector drops: {data["dropped"]}; '
            'exporter losses and cache coverage are unknown')


def _queue_list(name: str):
    if os.environ.get('VYOS_HEADLESS_CLIENT'):
        raise vyos.opmode.Error('DNS filtering updates must be queued from the local CLI')
    try:
        status = dns_filtering.queue_update(name)
        if status != 'running':
            subprocess.run(['systemctl', 'start', '--no-block', 'vyos-dns-filtering.service'],
                           check=True, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError, dns_filtering.FilteringError) as error:
        raise vyos.opmode.Error(f'Unable to queue DNS filtering update: {error}') from error
    return f'{name}: {status}'


def _local_command():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest='command', required=True)
    history = commands.add_parser('local-history')
    history.add_argument('--count', type=int)
    history.add_argument('--raw', action='store_true')
    queue = commands.add_parser('queue-list')
    queue.add_argument('--name', required=True)
    args = parser.parse_args()
    if args.command == 'local-history':
        result = _blocked_history(args.count, args.raw)
        return json.dumps(result) if args.raw else result
    return _queue_list(args.name)


if __name__ == '__main__':
    try:
        if len(sys.argv) > 1 and sys.argv[1] in ('local-history', 'queue-list'):
            result = _local_command()
        else:
            result = vyos.opmode.run(sys.modules[__name__])
        if result:
            print(result)
    except (OSError, ValueError, vyos.opmode.Error) as error:
        print(error)
        sys.exit(1)
