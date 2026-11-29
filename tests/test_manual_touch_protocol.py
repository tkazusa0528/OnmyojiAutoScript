"""触摸协议与寄养扫描的回归测试，不连接设备或启动任务。"""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from module.device.method.oasaos import Oasaos, OasaosSharedFrame
from module.exception import ManualTouchInterruptedError, ScriptError


ROOT = Path(__file__).resolve().parents[1]


class ManualTouchProtocolTest(unittest.TestCase):
    def setUp(self):
        self.device = Oasaos()
        self.device._oasaos_touch_stamp = 'host:1:7:4'

    def test_action_carries_credential_of_recognized_image(self):
        self.device._oasaos_call = Mock(return_value={'ok': True})
        self.device.click_oasaos(20, 30)
        payload = self.device._oasaos_call.call_args.args[0]
        self.assertEqual(payload['touchProtocol'], 2)
        self.assertEqual(payload['expectedTouchStamp'], 'host:1:7:4')

    def test_interruption_propagates_without_becoming_script_error(self):
        for code in ('TOUCH_BUSY', 'STALE_EPOCH', 'TOUCH_INTERRUPTED'):
            with self.subTest(code=code):
                self.device._oasaos_call = Mock(return_value={'ok': False, 'code': code})
                with self.assertRaises(ManualTouchInterruptedError):
                    self.device.swipe_oasaos((1, 2), (3, 4), 2)
                self.assertIsNone(self.device._oasaos_touch_stamp)
        self.assertFalse(issubclass(ManualTouchInterruptedError, ScriptError))

    def test_real_injection_failure_remains_an_error(self):
        self.device._oasaos_call = Mock(return_value={
            'ok': False, 'code': 'INJECT_FAILED', 'error': 'move rejected',
        })
        with self.assertRaises(ScriptError):
            self.device.click_oasaos(20, 30)

    def test_old_host_can_ignore_new_request_fields(self):
        self.device._oasaos_call = Mock(return_value={'ok': True})
        self.device._oasaos_touch_stamp = None
        self.device.long_click_oasaos(20, 30, 1)
        self.device._oasaos_call.assert_called_once()

    def test_shared_capture_preserves_pixel_credential(self):
        client = Mock()
        client.capture.return_value = 'owned-pixels'
        client.touch_stamp = 'host:1:7:10'
        self.device.oasaos_shared_frame = client
        self.assertEqual(self.device.screenshot_oasaos(), 'owned-pixels')
        self.assertEqual(self.device._oasaos_touch_stamp, client.touch_stamp)

    def test_tcp_capture_preserves_pixel_credential(self):
        self.device.oasaos_shared_frame = None
        self.device._oasaos_call = Mock(return_value={
            'ok': True, 'width': 1, 'height': 1, 'channels': 3,
            'length': 3, 'touchStamp': 'host:1:7:12',
        })
        self.device._oasaos_read_exact = Mock(return_value=bytes([1, 2, 3]))
        self.assertEqual(self.device.screenshot_oasaos().tolist(), [[[3, 2, 1]]])
        self.assertEqual(self.device._oasaos_touch_stamp, 'host:1:7:12')

    def test_real_shared_capture_pairs_copied_pixels_and_credential(self):
        client = OasaosSharedFrame()
        client.sock = Mock()
        client.mapping = bytearray([1, 2, 3])
        client.capacity = 3
        client._recv_response = Mock(return_value={
            'ok': True, 'width': 1, 'height': 1, 'channels': 3,
            'length': 3, 'touchStamp': 'host:1:7:14',
        })
        self.device.oasaos_shared_frame = client
        image = self.device.screenshot_oasaos()
        self.assertEqual(image.tolist(), [[[3, 2, 1]]])
        self.assertEqual(self.device._oasaos_touch_stamp, 'host:1:7:14')
        client.mapping[:] = bytes([4, 5, 6])
        self.assertEqual(image.tolist(), [[[3, 2, 1]]])
        self.assertEqual(client.touch_stamp, 'host:1:7:14')

    def test_capture_interruption_does_not_fall_back_to_another_transport(self):
        client = Mock()
        client.capture.side_effect = ManualTouchInterruptedError('TOUCH_BUSY')
        self.device.oasaos_shared_frame = client
        self.device._oasaos_call = Mock()
        with self.assertRaises(ManualTouchInterruptedError):
            self.device.screenshot_oasaos()
        self.device._oasaos_call.assert_not_called()

    def test_shared_response_preserves_recoverable_error(self):
        client = OasaosSharedFrame()
        client.sock = Mock()
        client.sock.recv.return_value = b'{"ok":false,"code":"TOUCH_BUSY"}\n'
        with self.assertRaises(ManualTouchInterruptedError):
            client._recv_response()

    def test_lost_touch_response_is_never_automatically_replayed(self):
        sock = Mock()
        sock.recv.return_value = b''
        with patch.object(Oasaos, '_oasaos_sock', sock):
            with self.assertRaises(ManualTouchInterruptedError):
                self.device._oasaos_call_locked({'method': 'swipe'})
        sock.sendall.assert_called_once()

    def test_scheduler_fallback_marks_interrupted_task_as_waiting(self):
        tree = ast.parse((ROOT / 'script.py').read_text(encoding='utf-8'))
        handler = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                       and node.name == '_handle_task_exception')
        scope = {'ManualTouchInterruptedError': ManualTouchInterruptedError, 'logger': Mock()}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[handler], type_ignores=[])),
                     'production-scheduler-handler', 'exec'), scope)
        scheduler = Mock()
        self.assertFalse(scope['_handle_task_exception'](
            scheduler, ManualTouchInterruptedError('TOUCH_BUSY'), 'UnreviewedTask'))
        scheduler._set_task_runtime_outcome.assert_called_once_with(
            'UnreviewedTask', 'manual_touch_waiting')
        scheduler.device.click_record_clear.assert_called_once()

    def test_task_preparation_also_honors_manual_waiting_outcome(self):
        tree = ast.parse((ROOT / 'script.py').read_text(encoding='utf-8'))
        preparation = next(node for node in ast.walk(tree) if isinstance(node, ast.Try)
                           and any(isinstance(child, ast.Attribute)
                                   and child.attr == 'prepare_task_execution'
                                   for statement in node.body for child in ast.walk(statement)))
        function = ast.parse('''def prepare(self):
    for attempt in range(2):
        pass
''').body[0]
        function.body[0].body = [preparation]
        scope = {'del_cached_property': Mock()}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[])),
                     'production-task-preparation', 'exec'), scope)
        scheduler = Mock(is_first_task=False, _error_restart_pending=False)
        scheduler.get_next_task.return_value = 'UnreviewedTask'
        scheduler.runtime.prepare_task_execution.side_effect = ManualTouchInterruptedError('TOUCH_BUSY')
        scheduler._handle_task_exception.side_effect = lambda *args: setattr(
            scheduler, 'last_task_runtime_outcome', {'status': 'manual_touch_waiting'})
        scope['prepare'](scheduler)
        scheduler.runtime.prepare_task_execution.assert_called_once()


class KekkaiManualRecoveryTest(unittest.TestCase):
    def loops(self):
        tree = ast.parse((ROOT / 'tasks/KekkaiUtilize/script_task.py').read_text(encoding='utf-8'))
        return [node for node in ast.walk(tree) if isinstance(node, ast.While)
                and any(isinstance(child, ast.ExceptHandler)
                        and isinstance(child.type, ast.Name)
                        and child.type.id == 'ManualTouchInterruptedError'
                        for child in ast.walk(node))]

    def execute(self, loop, interruptions, clock=None):
        # 执行生产循环的原始 AST，仅替换截图、识别、时间和注入边界。
        prefix = ast.parse('''def scan(self):
    max_swipes = MAX_SWIPES = 3
    swipe_count = miss_count = 0
    consecutive_miss_limit = CONSEC_MISS = 100
    found_four_star = False
    timeout = timer = clock
''').body[0]
        prefix.body.append(loop)
        prefix.body.extend(ast.parse('return swipe_count, miss_count').body)
        module = ast.fix_missing_locations(ast.Module(body=[prefix], type_ignores=[]))
        scope = {
            'ManualTouchInterruptedError': ManualTouchInterruptedError,
            'logger': Mock(), 'time': Mock(),
            'clock': clock or SimpleNamespace(reached=lambda: False),
        }
        exec(compile(module, 'production-kekkai-loop', 'exec'), scope)
        device = Mock()
        task = Mock(device=device)
        task._deduplicate_card_matches.return_value = []
        task.appear.return_value = False
        task.perform_swipe_action.side_effect = interruptions + [None] * 3
        result = scope['scan'](task)
        return result, task, scope

    def test_all_four_scans_count_only_successful_swipes(self):
        loops = self.loops()
        self.assertEqual(len(loops), 4)
        for index, loop in enumerate(loops):
            with self.subTest(loop=index):
                result, task, _ = self.execute(loop, [ManualTouchInterruptedError('TOUCH_BUSY')])
                self.assertEqual(result, (3, 4))
                self.assertEqual(task.perform_swipe_action.call_count, 4)
                self.assertEqual(task.screenshot.call_count, 5)

    def test_repeated_interruption_does_not_consume_scan_or_miss_budget(self):
        for index, loop in enumerate(self.loops()):
            with self.subTest(loop=index):
                failures = [ManualTouchInterruptedError('STALE_EPOCH') for _ in range(5)]
                result, task, scope = self.execute(loop, failures)
                self.assertEqual(result, (3, 4))
                self.assertEqual(task.perform_swipe_action.call_count, 8)
                scope['time'].sleep.assert_any_call(0.2)

    def test_continuous_manual_touch_still_respects_total_timeout(self):
        for index, loop in enumerate(self.loops()):
            with self.subTest(loop=index):
                clock = Mock()
                clock.reached.side_effect = [False, False, True]
                result, task, _ = self.execute(loop, [
                    ManualTouchInterruptedError('TOUCH_BUSY'),
                    ManualTouchInterruptedError('TOUCH_BUSY'),
                ], clock=clock)
                self.assertFalse(result)
                self.assertEqual(task.perform_swipe_action.call_count, 2)


if __name__ == '__main__':
    unittest.main()
