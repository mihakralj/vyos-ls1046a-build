import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('dns_filtering_op', ROOT / 'src/op_mode/dns_filtering.py')
op = importlib.util.module_from_spec(spec)
spec.loader.exec_module(op)

CONFIG = op.dns_filtering.normalize_filtering({
    'list': {'phishing-army': {'url': 'https://example.org/rpz'}},
    'block_domain': ['example.com'],
})


def control(get_all, policy_hits):
    def output(argv, timeout=30, max_output=1024 * 1024):
        if argv[-1] == 'get-all':
            return get_all
        if argv[-2:] == ['get', 'policy-hits']:
            if isinstance(policy_hits, Exception):
                raise policy_hits
            return policy_hits
        raise AssertionError(f'unexpected control command {argv}')
    return output


class DNSFilteringOpModeTests(unittest.TestCase):
    def statistics(self, policy_hits, raw):
        with (patch.object(op.dns_filtering, '_read_snapshot', return_value=(CONFIG, 'f' * 32)),
              patch.object(op.dns_filtering, '_process_epoch', return_value='epoch'),
              patch.object(op.dns_filtering, 'socket_output',
                           side_effect=control(b'questions\t14\npolicy-result-nxdomain\t8\n'
                                               b'policy-result-noaction\t2\n', policy_hits))):
            return op.show_statistics(raw=raw)

    def test_statistics_report_the_native_policy_match_total(self):
        # get-all omits the labelled policy-hits counter; only "get policy-hits" has it.
        output = self.statistics(b'10\n', raw=True)
        self.assertEqual((output['queries'], output['block_policy_evaluations'],
                          output['policy_matches']), (14, 8, 10))
        self.assertNotIn('per_list_policy_hits', output)
        text = self.statistics(b'10\n', raw=False)
        self.assertRegex(text, r'Policy matches \(block and allow\)\s+10')
        self.assertNotIn('unavailable', text)

    def test_statistics_mark_a_missing_policy_match_counter_unavailable(self):
        for reply in (b'UNKNOWN\n', op.dns_filtering.FilteringError('rec_control failed')):
            with self.subTest(reply=reply):
                self.assertIsNone(self.statistics(reply, raw=True)['policy_matches'])
                self.assertRegex(self.statistics(reply, raw=False),
                                 r'Policy matches \(block and allow\)\s+unavailable')

    def test_list_detail_prints_the_last_error_as_text(self):
        record = {'name': 'phishing-army', 'state': 'inactive',
                  'last_error': {'code': 'FeedHTTPError', 'message': 'Feed server returned HTTP 404',
                                 'at': 1797183393}}
        with patch.object(op, '_list_records', return_value=[record]):
            text = op.show_list('phishing-army')
            raw = op.show_list('phishing-army', raw=True)
        self.assertIn('Feed server returned HTTP 404 (FeedHTTPError, 2026-12-13T17:36:33Z)', text)
        self.assertNotIn("{'code'", text)
        self.assertEqual(raw['last_error']['code'], 'FeedHTTPError')


if __name__ == '__main__':
    unittest.main()
