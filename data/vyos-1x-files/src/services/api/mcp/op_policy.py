# Operational-command policy for the MCP surfaces (the execute tool and the
# vyos-state:// resource).
#
# vyatta-op-cmd-wrapper expands abbreviated keywords and passes the result to
# `eval` under sudo. A filter on the tokens the client sent is therefore not
# enough: `show fil X` runs `show file X`, and a tag value holding shell syntax
# runs as root. Every token is resolved against the op-mode reference tree
# first, and only the resolved path is checked and executed.

import os
import re
import signal
import subprocess
import threading

from .schema import load_op_ref

OP_TIMEOUT = 60
OP_MAX_OUTPUT = 1024 * 1024

_WRAPPER = '/opt/vyatta/bin/vyatta-op-cmd-wrapper'
_TOKEN_RE = re.compile(r'[A-Za-z0-9_@%+=:,./][A-Za-z0-9_@%+=:,./-]*')

# Commands that print credentials, read arbitrary files or URLs, print a saved
# configuration without redaction, or require an interactive terminal. '*'
# matches one tag value; each entry covers everything below it.
_DENIED = (
    ('show', 'file'),
    ('show', 'history'),
    ('show', 'interfaces', 'openvpn', '*', 'user', '*', 'mfa'),
    ('show', 'openconnect-server', 'user', '*', 'otp'),
    ('show', 'pki', 'certificate', '*', 'private'),
    ('show', 'system', 'commit', 'diff'),
    ('show', 'system', 'commit', 'file'),
    ('show', 'system', 'login', 'authentication', 'user', '*', 'otp'),
    ('show', 'tech-support'),
    ('show', 'vpn', 'ike', 'secrets'),
    ('show', 'vpn', 'ipsec', 'state'),
    ('clone',),
    ('connect', 'container'),
    ('connect', 'tailscale'),
    ('copy', 'file'),
    ('delete', 'file'),
    ('execute', 'shell'),
)


def _check_token(token):
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        raise ValueError(f'Illegal characters in operational command: {token!r}')
    if '..' in token.split('/'):
        raise ValueError(f'Illegal path in operational command: {token!r}')


def resolve_op_path(path):
    """Expand *path* as the wrapper would.

    Returns (tokens, names): the full tokens to execute, and the same list with
    every free-form value replaced by '*'. Raises ValueError on a token the
    reference tree cannot account for.
    """
    if not isinstance(path, (list, tuple)) or not path:
        raise ValueError('path is required')
    node = load_op_ref()
    tokens, names = [], []
    want_value = free = False
    for token in path:
        _check_token(token)
        if free or want_value:
            tokens.append(token)
            names.append('*')
            want_value = False
            continue
        words = [k for k in node if not k.startswith('__')]
        hits = [token] if token in words else [w for w in words if w.startswith(token)]
        if len(hits) > 1:
            raise ValueError(f'Ambiguous operational command: {" ".join(path)}')
        if hits:
            tokens.append(hits[0])
            names.append(hits[0])
            node = node[hits[0]]
            want_value = _node_data(node).get('node_type') == 'tagNode'
        elif '__virtual_tag' in node:
            tokens.append(token)
            names.append('*')
            node = node['__virtual_tag']
            # ping/traceroute options: the command takes the remaining words
            free = '${@' in (_node_data(node).get('command') or '')
        elif names == ['show', 'configuration']:
            # A configuration path; rendered from the redacted tree.
            tokens.append(token)
            names.append('*')
            free = True
        else:
            raise ValueError(f'Invalid operational command path: {list(path)}')
    return tokens, names


def _node_data(node):
    return node.get('__node_data') or {}


def check_op_path(path):
    """Resolve *path* and refuse commands MCP must not run."""
    tokens, names = resolve_op_path(path)
    for denied in _DENIED:
        if tuple(names[:len(denied)]) == denied:
            raise ValueError(
                f'Operational command not available over MCP: {" ".join(denied)}')
    return tokens


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run_op_command(tokens, env, timeout=None, max_output=None):
    """Run a checked command with bounded time and output."""
    timeout = OP_TIMEOUT if timeout is None else timeout
    max_output = OP_MAX_OUTPUT if max_output is None else max_output
    proc = subprocess.Popen(
        [_WRAPPER] + list(tokens),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
        start_new_session=True,
    )
    chunks = []
    state = {'size': 0, 'note': ''}

    def read():
        while chunk := proc.stdout.read1(65536):
            room = max_output - state['size']
            chunks.append(chunk[:room])
            state['size'] += len(chunk[:room])
            if len(chunk) > room:
                state['note'] = f'[output truncated at {max_output} bytes]'
                _kill_group(proc)
                return

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout)
    if reader.is_alive():
        state['note'] = f'[stopped after {timeout} seconds]'
        _kill_group(proc)
        reader.join(5)
    if not reader.is_alive():
        # Without a reader, a child that outlived the kill gets SIGPIPE.
        proc.stdout.close()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        state['note'] = state['note'] or '[command still running; detached]'

    output = b''.join(chunks).decode(errors='replace')
    if state['note']:
        return f'{output}\n{state["note"]}'
    if proc.returncode != 0:
        raise ValueError(output.strip() or
                         f'Operational command failed with exit status {proc.returncode}')
    return output
