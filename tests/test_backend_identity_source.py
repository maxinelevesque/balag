"""Backend cache identities cover imported lowering helpers without running DSP."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from balag.backends.supercollider import SuperCollider


class BackendIdentitySourceTests(unittest.TestCase):
    def test_helper_only_change_invalidates_backend_identity(self):
        implementation = {'compiler': 'first compiler implementation'}

        def source(path, *args, **kwargs):
            return implementation['compiler'] if path.name == 'project.py' else 'same backend implementation'

        with patch('balag.backends.supercollider.executable', return_value='mock-scsynth'), \
                patch('balag.backends.supercollider.subprocess.run', return_value=SimpleNamespace(stdout='mock SC')), \
                patch('balag.backends.supercollider.importlib.metadata.version', return_value='mock Supriya'), \
                patch.object(Path, 'read_text', source):
            first = SuperCollider().identity()
            implementation['compiler'] = 'second compiler implementation'
            second = SuperCollider().identity()
        self.assertEqual(first['implementation'], second['implementation'])
        self.assertNotEqual(first['compiler_implementation'], second['compiler_implementation'])
        self.assertNotEqual(first, second)


if __name__ == '__main__':
    unittest.main()
