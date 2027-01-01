import json
import os
import pathlib
import tempfile
import unittest
from agentos.coordinator import Coordinator

ROOT = pathlib.Path(__file__).resolve().parents[1]

class CoordinatorTest(unittest.TestCase):
    def test_persistence_and_idempotency(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get('PAOS_OUTPUT')) as tmp:
            root = pathlib.Path(tmp)
            (root/'work').mkdir()
            c = Coordinator(root/'state')
            try:
                c.identity('user','operator')
                c.identity('team','demo','operator')
                c.identity('role','developer','demo')
                args = ('project',root/'work','key', ROOT/'examples/routing-catalog.json', ROOT/'examples/routing-request.json', ['/bin/echo','{model}'], 30, 'demo', 'developer')
                first = c.submit(*args)
                self.assertEqual(first, c.submit(*args))
                saved = c.route('project','key')
                self.assertEqual(saved['task'], first['task']['id'])
                self.assertEqual(saved['catalog'], json.loads((ROOT/'examples/routing-catalog.json').read_text()))
                self.assertEqual(saved['request'], json.loads((ROOT/'examples/routing-request.json').read_text()))
                with self.assertRaises(ValueError):
                    c.submit(*args[:5], ['/bin/echo','different'], 30, 'demo', 'developer')
            finally:
                c.close()
            c = Coordinator(root/'state')
            try:
                self.assertEqual(c.route('project','key')['task'], first['task']['id'])
            finally:
                c.close()
