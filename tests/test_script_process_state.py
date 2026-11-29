import asyncio
import queue
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from module.server import android_router
from module.server.script_process import ScriptProcess, ScriptState


class _FakeProcess:
    def __init__(self, alive: bool, pid: int = 12345):
        self._alive = alive
        self.pid = pid

    def is_alive(self) -> bool:
        return self._alive


class ScriptProcessStateConvergenceTest(unittest.TestCase):
    def _make_script_process(self, state: ScriptState, alive: bool) -> ScriptProcess:
        proc = object.__new__(ScriptProcess)
        proc.config_name = 'oas1'
        proc.state = state
        proc._process = _FakeProcess(alive=alive)
        proc.state_queue = queue.Queue()
        proc.broadcast_state = AsyncMock()
        return proc

    def test_unexpected_exit_converges_running_to_inactive(self):
        proc = self._make_script_process(ScriptState.RUNNING, alive=False)
        asyncio.run(proc._reconcile_process_exit())
        self.assertEqual(proc.state, ScriptState.INACTIVE)
        self.assertIsNone(proc._process)
        proc.broadcast_state.assert_awaited_once_with({'state': ScriptState.INACTIVE})

    def test_warning_in_queue_preserved_on_exit(self):
        proc = self._make_script_process(ScriptState.RUNNING, alive=False)
        proc.state_queue.put({'state': ScriptState.WARNING})
        asyncio.run(proc._reconcile_process_exit())
        self.assertEqual(proc.state, ScriptState.WARNING)
        proc.broadcast_state.assert_awaited_once_with({'state': ScriptState.WARNING})

    def test_alive_process_stays_running(self):
        proc = self._make_script_process(ScriptState.RUNNING, alive=True)
        asyncio.run(proc._reconcile_process_exit())
        self.assertEqual(proc.state, ScriptState.RUNNING)
        proc.broadcast_state.assert_not_awaited()

    def test_android_router_alive_matches_real_process_liveness(self):
        dead_running = self._make_script_process(ScriptState.RUNNING, alive=False)
        dead_warning = self._make_script_process(ScriptState.WARNING, alive=False)
        alive_running = self._make_script_process(ScriptState.RUNNING, alive=True)

        fake_mm = MagicMock()
        fake_mm.script_process = {
            'dead_running': dead_running,
            'dead_warning': dead_warning,
            'alive_running': alive_running,
        }
        with patch.object(android_router, 'mm', fake_mm):
            self.assertFalse(android_router._is_alive('dead_running'))
            self.assertEqual(android_router._runner_state_code('dead_running'), 'stopped')

            self.assertFalse(android_router._is_alive('dead_warning'))
            self.assertEqual(android_router._runner_state_code('dead_warning'), 'warning')

            self.assertTrue(android_router._is_alive('alive_running'))
            self.assertEqual(android_router._runner_state_code('alive_running'), 'running')


if __name__ == '__main__':
    unittest.main()
