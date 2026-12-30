import unittest
from unittest.mock import Mock, patch
from cli import run
class LauncherTests(unittest.TestCase):
    def test_rating_mode_inherits_terminal_without_starting_web_apps(self):
        with patch.object(run.subprocess, 'run', side_effect=[Mock(returncode=0), Mock(returncode=0)]) as execute, \
             patch.object(run, 'fetch_json', return_value={'models':[{'name':'qwen2.5-coder:7b'}]}), \
             patch.dict(run.os.environ, {'OLLAMA_MODEL':'qwen2.5-coder:7b'}), \
             patch.object(run, 'port_available') as ports, \
             patch.object(run.subprocess, 'Popen') as spawn:
            self.assertEqual(run.main(['rating']), 0)
        self.assertTrue(execute.call_args.args[0][1:] == ['-m', 'assistant.rating_agent'])
        self.assertNotIn('capture_output', execute.call_args.kwargs)
        ports.assert_not_called()
        spawn.assert_not_called()

    def test_starts_both_apps_and_cleans_up_on_interrupt(self):
        children = [Mock(pid=1001), Mock(pid=1002)]
        for child in children: child.poll.return_value = None
        with patch.object(run.subprocess, 'run', return_value=Mock(returncode=0)), \
             patch.object(run, 'port_available', return_value=True), \
             patch.object(run, 'fetch_json', return_value={'models':[{'name':'qwen2.5-coder:7b'}]}), \
             patch.dict(run.os.environ, {'OLLAMA_MODEL':'qwen2.5-coder:7b'}), \
             patch.object(run.subprocess, 'Popen', side_effect=children) as spawn, \
             patch.object(run, 'wait_ready') as ready, \
             patch.object(run.time, 'sleep', side_effect=KeyboardInterrupt), \
             patch.object(run, 'stop_process') as stop, \
             patch.object(run.webbrowser, 'open') as browser:
            self.assertEqual(run.main(['--no-browser']), 0)
        self.assertEqual(spawn.call_count, 2)
        self.assertTrue(spawn.call_args_list[0].args[0][1:3] == ['-m', 'legacy.mcp_agent_web'])
        self.assertTrue(spawn.call_args_list[1].args[0][1:3] == ['-m', 'legacy.ratebook_web'])
        self.assertEqual(ready.call_count, 2)
        self.assertEqual([call.args[0] for call in stop.call_args_list], children[::-1])
        browser.assert_not_called()

    def test_occupied_port_does_not_start_or_stop_existing_services(self):
        with patch.object(run.subprocess, 'run', return_value=Mock(returncode=0)), \
             patch.object(run, 'port_available', return_value=False), \
             patch.object(run.subprocess, 'Popen') as spawn, \
             patch.object(run, 'stop_process') as stop:
            self.assertEqual(run.main([]), 1)
        spawn.assert_not_called(); stop.assert_not_called()

    def test_missing_model_cleans_up_owned_ollama(self):
        process = Mock()
        with patch.object(run.subprocess, 'run', return_value=Mock(returncode=0)), \
             patch.object(run, 'port_available', return_value=True), \
             patch.dict(run.os.environ, {'OLLAMA_HOST':'http://localhost:11434','OLLAMA_MODEL':'missing'}), \
             patch.object(run, 'fetch_json', side_effect=OSError), \
             patch.object(run.shutil, 'which', return_value='/bin/ollama'), \
             patch.object(run.subprocess, 'Popen', return_value=process) as spawn, \
             patch.object(run, 'wait_ready', return_value={'models':[]}), \
             patch.object(run, 'stop_process') as stop:
            self.assertEqual(run.main(['--no-browser']), 1)
        self.assertEqual(spawn.call_count, 1)
        stop.assert_called_once_with(process)


if __name__ == '__main__': unittest.main()
