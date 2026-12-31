import asyncio
import unittest
from unittest.mock import patch

import test_daily_recovery as recovery
from ai_daily import service, store


class Diagnostics(unittest.TestCase):
    setUp = recovery.Recovery.setUp

    def check_failure(self, response, label, weekly=False):
        if isinstance(response, Exception):
            self.model.side_effect = response
        else:
            self.model.return_value = (response, 'fake')
        if weekly:
            self.fetch.return_value = []
        run = service.run_weekly_once if weekly else service.run_once
        with (patch.object(service.weekly_mod, 'build_candidates', return_value=[{'ref': 'W1'}]),
              patch.object(service.plugin.logger, 'warning') as warning,
              patch.object(store, 'save_weekly') as save,
              self.assertRaises(RuntimeError) as caught):
            asyncio.run(run(push=True, trigger='auto'))
        state = store.load_state()
        message = state['last_weekly_error' if weekly else 'last_error']
        self.assertIn(label, message)
        self.assertEqual(message, str(caught.exception))
        self.assertIn(message, str(warning.call_args_list))
        self.assertNotIn('PRIVATE', str(warning.call_args_list) + message)
        self.assertTrue(caught.exception.__suppress_context__)
        self.push.assert_not_called()
        save.assert_not_called()
        self.assertFalse(store.load_latest())
        if not weekly:
            self.assertTrue(state['daily_retry_input']['official'])

    def test_http_timeout(self):
        error = RuntimeError('PRIVATE')
        error.status_code = 524
        self.check_failure(error, '接口超时 HTTP 524')

    def test_api_failure(self):
        self.check_failure(ValueError('PRIVATE'), '模型接口调用失败')

    def test_timeout(self):
        self.check_failure(TimeoutError('PRIVATE'), '接口超时', True)

    def test_non_json(self):
        self.check_failure('PRIVATE', '未提取到完整 JSON 对象')

    def test_malformed(self):
        self.check_failure('{PRIVATE}', 'JSON 语法错误', True)

    def test_missing(self):
        self.check_failure('{"headline":"PRIVATE"}', '缺少条目数组')

    def test_incomplete_empty(self):
        self.check_failure('{"items":[]}', '空结果缺少完整数组')

    def test_empty_weekly(self):
        self.check_failure('{"items":[]}', '条目数组为空', True)

    def test_daily_refs(self):
        self.check_failure('{"items":[{"official_refs":["PRIVATE"]}]}', '无可核验条目或引用')

    def test_weekly_refs(self):
        self.check_failure('{"items":[{"candidate_refs":["PRIVATE"]}]}', '周报无有效候选引用', True)
