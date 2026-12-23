import pathlib
import shutil
import subprocess

import pytest


class TestQuickLookupJsGate:
    def test_request_gate_survives_a_b_a_interleaving(self):
        executable = shutil.which('node') or shutil.which('bun')
        if not executable:
            pytest.skip('Node or Bun is required for the executable JS gate regression')
        root = pathlib.Path(__file__).resolve().parents[2]
        script = root / 'test' / 'js' / 'quicklookup-gate.test.js'
        result = subprocess.run(
            [executable, str(script)],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert 'A_B_A_REQUEST_GATE_OK' in result.stdout
