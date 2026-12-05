import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import tracemalloc
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/research-experiment/scripts/log_transport.py"


def load():
    spec = importlib.util.spec_from_file_location("log_transport", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lt = load()
PAYLOAD = bytes(range(256)) * 40 + b"\x00tail"


def noisy(lines, prefix="2026-01-01T00:00:00Z pod-7 >> "):
    """A log as a scheduler returns it: prefixed lines between unrelated output."""
    out = ["starting", "Warning: something unrelated @@ here"]
    for line in lines:
        out.append(prefix + line)
        out.append("progress 1/2")
    return out


class FramingTest(unittest.TestCase):
    def test_round_trip_through_a_noisy_log(self):
        lines = noisy(lt.frames(PAYLOAD, "result.bin", width=64))
        self.assertGreater(len(lines), 20)
        with tempfile.TemporaryDirectory() as tmp:
            report = lt.collect(lines, tmp, required=["result.bin"])
            self.assertTrue(report["ok"], report)
            self.assertEqual((Path(tmp) / "result.bin").read_bytes(), PAYLOAD)
            self.assertEqual(report["files"][0]["status"], "written")
            again = lt.collect(lines, tmp, required=["result.bin"])
            self.assertTrue(again["ok"])
            self.assertEqual(again["files"][0]["status"], "unchanged")

    def test_empty_file_and_determinism(self):
        self.assertEqual(lt.frames(b"", "empty.json"), lt.frames(b"", "empty.json"))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(lt.collect(lt.frames(b"", "empty.json"), tmp)["ok"])
            self.assertEqual((Path(tmp) / "empty.json").read_bytes(), b"")

    def test_default_lines_fit_an_atomic_pipe_write(self):
        self.assertLess(max(len(line) for line in lt.frames(os.urandom(50000), "a" * 128)), 4096)

    def test_missing_chunk_is_incomplete_and_writes_nothing(self):
        lines = lt.frames(PAYLOAD, "result.bin", width=64)
        del lines[3]
        with tempfile.TemporaryDirectory() as tmp:
            report = lt.collect(lines, tmp)
            self.assertFalse(report["ok"])
            self.assertEqual(report["files"][0]["status"], "incomplete")
            self.assertEqual(report["files"][0]["emissions"], 1)
            self.assertEqual(os.listdir(tmp), [])

    def test_log_cut_before_the_end_record_is_incomplete(self):
        lines = lt.frames(PAYLOAD, "result.bin", width=64)[:-1]
        with tempfile.TemporaryDirectory() as tmp:
            report = lt.collect(lines, tmp, required=["result.bin"])
            self.assertFalse(report["ok"])
            self.assertEqual(report["missing_required"], ["result.bin"])
            self.assertEqual(os.listdir(tmp), [])

    def test_altered_chunk_is_corrupt(self):
        lines = lt.frames(PAYLOAD, "result.bin", width=64)
        head, payload = lines[2].rsplit(" ", 1)
        lines[2] = head + " " + ("B" if payload[0] != "B" else "C") + payload[1:]
        with tempfile.TemporaryDirectory() as tmp:
            report = lt.collect(lines, tmp)
            self.assertFalse(report["ok"])
            self.assertEqual(report["files"][0]["status"], "corrupt")
            self.assertEqual(os.listdir(tmp), [])

    def test_intact_stream_with_another_digest_is_corrupt(self):
        real = hashlib.sha256(b"AAAA").hexdigest()
        fake = hashlib.sha256(b"BBBB").hexdigest()
        lines = [line.replace(real, fake).replace(real[:12], fake[:12])
                 for line in lt.frames(b"AAAA", "result.bin")]
        with tempfile.TemporaryDirectory() as tmp:
            report = lt.collect(lines, tmp)
            self.assertFalse(report["ok"])
            self.assertEqual(report["files"][0]["status"], "corrupt")
            self.assertEqual(os.listdir(tmp), [])

    def test_declared_size_bounds_decompression(self):
        lines = lt.frames(b"\x00" * 200000, "zeros.bin")
        text = "".join(line.rsplit(" ", 1)[1] for line in lines[:-1])
        with self.assertRaisesRegex(ValueError, "exceeds the declared size"):
            lt.unpack(text, 10)
        self.assertEqual(len(lt.unpack(text, 200000)), 200000)
        end = lines[-1].split(" ")
        for size in ("10", "200001"):
            end[-1] = size
            with tempfile.TemporaryDirectory() as tmp:
                report = lt.collect(lines[:-1] + [" ".join(end)], tmp)
                self.assertEqual(report["files"][0]["status"], "corrupt")
                self.assertEqual(os.listdir(tmp), [])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(lt.collect(lines, tmp, max_bytes=1000)["ok"])
            self.assertEqual(os.listdir(tmp), [])

    def test_oversized_stream_is_not_expanded_in_memory(self):
        text = "".join(line.rsplit(" ", 1)[1]
                       for line in lt.frames(b"\x00" * (32 << 20), "zeros.bin")[:-1])
        tracemalloc.start()
        try:
            with self.assertRaises(ValueError):
                lt.unpack(text, 10)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 4 << 20)

    def test_dangling_link_in_the_output_directory_is_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            out.mkdir()
            try:
                os.symlink(str(Path(tmp) / "elsewhere.bin"), str(out / "result.bin"))
            except (OSError, NotImplementedError):
                self.skipTest("cannot create symbolic links here")
            report = lt.collect(lt.frames(PAYLOAD, "result.bin"), out)
            self.assertFalse(report["ok"])
            self.assertEqual(report["files"][0]["status"], "conflict")
            self.assertFalse((Path(tmp) / "elsewhere.bin").exists())

    def test_conflicting_copies_of_a_chunk_are_corrupt(self):
        lines = lt.frames(PAYLOAD, "result.bin", width=64)
        head, payload = lines[2].rsplit(" ", 1)
        forged = head + " " + ("B" if payload[0] != "B" else "C") + payload[1:]
        with tempfile.TemporaryDirectory() as tmp:
            report = lt.collect(lines[:2] + [forged] + lines[2:], tmp)
            self.assertFalse(report["ok"])
            self.assertEqual(report["files"][0]["status"], "corrupt")
            self.assertEqual(os.listdir(tmp), [])

    def test_existing_different_bytes_are_never_replaced(self):
        lines = lt.frames(PAYLOAD, "result.bin")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "result.bin"
            target.write_bytes(b"earlier result")
            report = lt.collect(lines, tmp)
            self.assertFalse(report["ok"])
            self.assertEqual(report["files"][0]["status"], "conflict")
            self.assertEqual(target.read_bytes(), b"earlier result")

    def test_names_that_leave_the_output_directory_are_refused(self):
        for name in ("../escape", "a/b", ".hidden", "a..b", "", "x" * 200):
            with self.assertRaises(ValueError):
                lt.frames(b"x", name)
        forged = [line.replace("ok.txt", "../escape") for line in lt.frames(b"x", "ok.txt")]
        with tempfile.TemporaryDirectory() as tmp:
            inner = Path(tmp) / "out"
            report = lt.collect(forged, inner)
            self.assertFalse(report["ok"])
            self.assertTrue(report["log_problems"])
            self.assertEqual(os.listdir(tmp), [])

    def test_two_different_emissions_of_one_name(self):
        first = lt.frames(b"partial result", "result.json")
        second = lt.frames(b"final result", "result.json")
        with tempfile.TemporaryDirectory() as tmp:
            strict = lt.collect(first + second, tmp)
            self.assertFalse(strict["ok"])
            self.assertEqual(strict["files"][0]["status"], "ambiguous")
            self.assertEqual(os.listdir(tmp), [])
            report = lt.collect(first + second, tmp, latest=True)
            self.assertTrue(report["ok"])
            self.assertEqual((Path(tmp) / "result.json").read_bytes(), b"final result")

    def test_latest_does_not_fall_back_to_an_older_emission(self):
        first = lt.frames(b"partial result", "result.json")
        second = lt.frames(b"final result" * 500, "result.json", width=64)[:-1]
        with tempfile.TemporaryDirectory() as tmp:
            report = lt.collect(first + second, tmp, latest=True)
            self.assertFalse(report["ok"])
            self.assertEqual(report["files"][0]["status"], "incomplete")
            self.assertEqual(os.listdir(tmp), [])

    def test_identical_repeated_emission_is_one_file(self):
        lines = lt.frames(PAYLOAD, "result.bin", width=64)
        with tempfile.TemporaryDirectory() as tmp:
            report = lt.collect(lines + lines, tmp)
            self.assertTrue(report["ok"], report)
            self.assertEqual(report["files"][0]["emissions"], 1)


class MarkerTest(unittest.TestCase):
    def test_done_failed_absent_and_last_marker(self):
        log = noisy(["@@M train-a done", "@@M train-b failed", "@@M train-c failed",
                     "@@M train-c done", "@@M train-d done", "@@M train-d failed"])
        self.assertTrue(lt.check(log, ["train-a", "train-c"])["ok"])
        for task, status in (("train-b", "failed"), ("train-d", "failed"), ("train-e", "absent")):
            report = lt.check(log, ["train-a", task])
            self.assertFalse(report["ok"])
            self.assertEqual(report["tasks"][1]["status"], status)
        self.assertEqual(lt.check(log, ["train-a"])["other_failed_tasks"], ["train-b", "train-d"])

    def test_no_task_named_is_not_success(self):
        self.assertFalse(lt.check(["@@M train-a done"], [])["ok"])


class CommandLineTest(unittest.TestCase):
    def run_main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = lt.main([str(a) for a in argv])
        return code, out.getvalue()

    def test_emit_mark_collect_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / "metrics.json"
            source.write_bytes(json.dumps({"accuracy": 0.5}).encode())
            code, emitted = self.run_main("emit", source, "--name", "run1_metrics.json")
            self.assertEqual(code, 0)
            code, marked = self.run_main("mark", "run1", "done")
            self.assertEqual(code, 0)
            log = tmp / "job.log"
            log.write_text("header\n" + emitted + marked + "trailer\n", encoding="utf-8")
            code, text = self.run_main("collect", log, tmp / "out", "--require", "run1_metrics.json")
            self.assertEqual(code, 0, text)
            self.assertEqual((tmp / "out" / "run1_metrics.json").read_bytes(), source.read_bytes())
            self.assertEqual(self.run_main("check", log, "--task", "run1")[0], 0)
            self.assertEqual(self.run_main("check", log, "--task", "run2")[0], 1)
            code, text = self.run_main("collect", log, tmp / "out2", "--require", "other.json")
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(text)["missing_required"], ["other.json"])


if __name__ == "__main__":
    unittest.main()
