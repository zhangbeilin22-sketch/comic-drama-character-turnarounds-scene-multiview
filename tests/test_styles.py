import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import server
from tvagent.prompt_builder import build_prompt, DEFAULT_STYLE
from tvagent.styles import STYLE_PRESETS, resolve_style


class StyleTests(unittest.TestCase):
    def test_presets_replace_default_across_providers(self):
        for key, item in STYLE_PRESETS.items():
            for syntax in ('plain', 'comfyui', 'compact'):
                with self.subTest(key=key, syntax=syntax):
                    prompt = build_prompt({'character': 'adult teacher', 'outfit': 'shirt',
                                           'style_preset': key}, syntax)
                    self.assertIn(item['prompt'], prompt)
                    if key != 'realistic':
                        self.assertNotIn(DEFAULT_STYLE, prompt)
                    if syntax == 'compact':
                        self.assertLessEqual(len(prompt), 1500)

    def test_custom_and_invalid(self):
        self.assertEqual(resolve_style({'style_preset': 'anime', 'style': 'woodcut'})[0], 'woodcut')
        for key in ('custom', 'missing'):
            with self.assertRaises(ValueError):
                resolve_style({'style_preset': key})

    def test_web_saved_defaults_and_explicit_override(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(server, 'WEB_CONFIG_PATH', Path(tmp)/'web.json'):
            server.save_web_config({'style_preset': 'custom', 'style': 'woodcut'})
            self.assertEqual(server.load_web_config()['style'], 'woodcut')
            for key in (None, 'anime', 'anime_painterly', 'fantasy_3d'):
                job_id = 'style-test'
                server.JOBS[job_id] = {}
                server.CANCEL_EVENTS[job_id] = threading.Event()
                body = {'message': 'adult teacher in shirt', 'promptOnly': True}
                if key:
                    body['style_preset'] = key
                try:
                    server.run_job(job_id, body)
                    job = server.JOBS[job_id]
                    self.assertEqual(job['status'], 'done', job)
                    self.assertIn(STYLE_PRESETS[key]['prompt'] if key else 'woodcut', job['prompt'])
                    self.assertTrue(job['style_label'])
                finally:
                    server.JOBS.pop(job_id)
                    server.CANCEL_EVENTS.pop(job_id, None)
            with self.assertRaises(ValueError):
                server.save_web_config({'style_preset': 'custom', 'style': ''})
            self.assertEqual(server.load_web_config()['style'], 'woodcut')

