import argparse
import ast
import json
import re
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
INSTALLER = 'src/op_mode/image_installer.py'
KERNEL_UTILS = 'python/vyos/utils/kernel.py'
SYSTEM_OPTION_XML = 'interface-definitions/system_option.xml.in'
AUTO = '1G-8G:512M,8G-64G:768M,64G-:1G'


def git(repo, *args):
    return subprocess.run(
        ['git', '-C', str(repo), *args], check=True, capture_output=True
    ).stdout


def load_function(installer_source, kernel_source):
    kernel_tree = ast.parse(kernel_source, filename=KERNEL_UTILS)
    kernel_funcs = [
        node for node in kernel_tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == 'get_kernel_cmdline_options'
    ]
    if len(kernel_funcs) != 1:
        raise ValueError('expected exactly one get_kernel_cmdline_options function')

    installer_tree = ast.parse(installer_source, filename=INSTALLER)
    installer_funcs = [
        node for node in installer_tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == 'get_cli_kernel_options'
    ]
    if len(installer_funcs) != 1:
        raise ValueError('expected exactly one get_cli_kernel_options function')

    class ConfigSourceString:
        def __init__(self, running_config_text, session_config_text):
            self.data = json.loads(running_config_text)

    class Config:
        def __init__(self, config_source):
            self.data = config_source.data

        def _walk(self, path):
            cur = self.data
            for key in path:
                if not isinstance(cur, dict) or key not in cur:
                    return None, False
                cur = cur[key]
            return cur, True

        def exists(self, path):
            _, found = self._walk(path)
            return found

        def get_config_dict(self, path, key_mangling=None, get_first_key=False,
                            with_recursive_defaults=False):
            val, found = self._walk(path)
            def mangle(obj):
                if isinstance(obj, dict):
                    out = {}
                    for k, v in obj.items():
                        nk = k.replace(key_mangling[0], key_mangling[1]) if key_mangling else k
                        out[nk] = mangle(v)
                    return out
                return obj
            res = mangle(val) if found and isinstance(val, dict) else {}
            if with_recursive_defaults:
                # Mirror system_option.xml.in <defaultValue>auto</defaultValue>
                kdump = res.get('kdump')
                if not isinstance(kdump, dict):
                    kdump = {}
                    res['kdump'] = kdump
                kdump.setdefault('memory', 'auto')
            return res

    namespace = {
        'Config': Config,
        'ConfigSourceString': ConfigSourceString,
        'read_file': lambda contents: contents,
        'KDUMP_DEFAULT_MEMORY_AUTO': AUTO,
    }
    kernel_mod = ast.fix_missing_locations(ast.Module(body=kernel_funcs, type_ignores=[]))
    exec(compile(kernel_mod, KERNEL_UTILS, 'exec'), namespace)  # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    installer_mod = ast.fix_missing_locations(ast.Module(body=installer_funcs, type_ignores=[]))
    exec(compile(installer_mod, INSTALLER, 'exec'), namespace)  # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    return namespace['get_cli_kernel_options']


class KernelOptionsTests(unittest.TestCase):
    function = staticmethod(lambda _: [])

    def options(self, config):
        return type(self).function(json.dumps(config))

    def test_missing_system_option(self):
        self.assertEqual(self.options({}), [])

    def test_kdump_cases(self):
        cases = [
            ('absent', {}, []),
            ('empty', {'kdump': {}}, [f'crashkernel={AUTO}']),
            ('null', {'kdump': None}, [f'crashkernel={AUTO}']),
            ('dump-path-only', {'kdump': {'dump-path': '/var/crash'}},
             [f'crashkernel={AUTO}']),
            ('explicit-auto', {'kdump': {'memory': 'auto'}},
             [f'crashkernel={AUTO}']),
            ('explicit-numeric', {'kdump': {'memory': '512'}},
             ['crashkernel=512M']),
        ]
        for name, options, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(self.options({'system': {'option': options}}), expected)

    def test_other_options_preserved(self):
        options = {
            'kernel': {
                'disable-mitigations': None,
                'quiet': None,
                'cpu': {'isolate-cpus': '2-3'},
                'memory': {'hugepage-size': {'2M': {'hugepage-count': '64'}}},
            },
            'reboot-on-panic': {},
            'kdump': {'dump-path': '/var/crash'},
        }
        self.assertEqual(self.options({'system': {'option': options}}), [
            'mitigations=off', 'quiet', 'panic=60', 'isolcpus=2-3',
            'hugepagesz=2M', 'hugepages=64', f'crashkernel={AUTO}',
        ])


def run_suite(installer_source, kernel_source):
    KernelOptionsTests.function = staticmethod(load_function(installer_source, kernel_source))
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(KernelOptionsTests)
    return unittest.TextTestRunner(verbosity=2).run(suite)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('upstream_repo', type=Path)
    args = parser.parse_args()

    pin_file = (ROOT / 'bin/ci-setup-vyos1x.sh').read_text()
    pins = re.findall(r'^VYOS1X_COMMIT=([0-9a-f]{40})$', pin_file, re.MULTILINE)
    if len(pins) != 1:
        raise SystemExit('could not identify the pinned vyos-1x revision')
    revision = git(args.upstream_repo, 'rev-parse', 'HEAD').decode().strip()
    if revision != pins[0]:
        raise SystemExit(f'upstream HEAD {revision} does not match pin {pins[0]}')

    defaults = git(args.upstream_repo, 'show', f'{revision}:python/vyos/defaults.py')
    assignments = [
        node.value for node in ast.parse(defaults).body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name)
                and target.id == 'KDUMP_DEFAULT_MEMORY_AUTO'
                for target in node.targets)
    ]
    if len(assignments) != 1 or ast.literal_eval(assignments[0]) != AUTO:
        raise SystemExit('pinned kdump auto default does not match test expectation')

    xml_text = git(args.upstream_repo, 'show', f'{revision}:{SYSTEM_OPTION_XML}').decode()
    if not re.search(r'<node name="kdump">.*?<leafNode name="memory">.*?<defaultValue>auto</defaultValue>',
                     xml_text, re.DOTALL):
        raise SystemExit('system_option.xml.in no longer defaults kdump memory to auto')

    installer_source = git(args.upstream_repo, 'show', f'{revision}:{INSTALLER}').decode()
    kernel_source = git(args.upstream_repo, 'show', f'{revision}:{KERNEL_UTILS}').decode()
    print(f'Pinned upstream: {revision} (T9635 native kdump auto)', flush=True)
    result = run_suite(installer_source, kernel_source)
    if not result.wasSuccessful():
        raise SystemExit('pinned upstream source failed the kdump regression suite')
    print('installer kdump regression: OK')


if __name__ == '__main__':
    main()
