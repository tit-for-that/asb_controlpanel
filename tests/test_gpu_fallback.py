"""Si la GPU remota falla al empezar un minado, el trabajo sigue con la CPU y guarda por qué."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import gpu_remote as R  # noqa: E402
import vanity_worker as VW  # noqa: E402


class RemoteFallback(unittest.TestCase):
    def test_start_error_is_recorded_for_cpu_job(self):
        conf = {"host": "192.168.1.9", "port": 8445, "fp": "0" * 64, "token": "t"}
        captured = {}
        with tempfile.TemporaryDirectory() as d, \
                patch.object(R, "load", return_value=conf), \
                patch.object(R, "start", side_effect=R.RemoteError("No se pudo conectar con 192.168.1.9:8445: timed out")), \
                patch.object(VW, "gpu_available", return_value=False), \
                patch.object(VW.signal, "signal"), \
                patch.object(VW, "run_cpu", side_effect=lambda *a: captured.update(base=a[7])), \
                patch.object(sys, "argv", ["vw", "peer", "abc", "start", "0", "1", d, "job1"]):
            VW.GPU_FAIL["error"] = None
            VW.main()
        self.assertIn("192.168.1.9:8445", captured["base"]["gpu_error"])
        self.assertIn("timed out", captured["base"]["gpu_error"])


if __name__ == "__main__":
    unittest.main()


class WorkerSelftest(unittest.TestCase):
    """El servidor GPU prueba CUDA al arrancar y guarda el error del minero para «Probar»."""

    def setUp(self):
        import gpu_server as GS
        self.GS = GS
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.exe = self.dir / "vanity_gpu"
        self.enterContext(patch.object(GS, "GPU_EXE", str(self.exe)))
        self.enterContext(patch.dict(GS.GPU, {"name": "RTX", "error": None, "checked": 0}))

    def fake(self, body):
        self.exe.write_text("#!/bin/sh\n" + body + "\n")
        self.exe.chmod(0o755)

    def test_selftest_ok(self):
        self.fake('echo "sha256 abc"')
        self.GS.selftest()
        self.assertIsNone(self.GS.GPU["error"])

    def test_selftest_cuda_error(self):
        self.fake('echo "CUDA: CUDA driver version is insufficient for CUDA runtime version (x.cu:1)" >&2; exit 2')
        self.GS.selftest()
        self.assertIn("insufficient", self.GS.GPU["error"])
        self.assertIn("código 2", self.GS.GPU["error"])

    def test_job_failure_keeps_stderr(self):
        self.fake('echo "G RTX"; echo "CUDA: out of memory (x.cu:9)" >&2; exit 2')
        j = {"id": "j1", "kind": "peer", "text": "abc", "pos": "start", "icase": False, "status": "running"}
        self.GS.run_job(j)
        self.assertEqual(j["status"], "failed")
        self.assertIn("out of memory", j["error"])
        self.assertIn("out of memory", self.GS.GPU["error"])
