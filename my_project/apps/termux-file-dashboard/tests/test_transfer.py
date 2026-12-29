import tempfile
import unittest
from pathlib import Path

from tpfiles import transfer


class TransferTests(unittest.TestCase):
    def test_copy_file_keeps_source_and_copies_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.txt"
            target = root / "target"
            source.write_text("سلام", encoding="utf-8")
            target.mkdir()
            result = transfer(source, target)
            self.assertEqual(result.read_text(encoding="utf-8"), "سلام")
            self.assertTrue(source.exists())

    def test_move_file_removes_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "move.txt"
            target = root / "target"
            source.write_text("x", encoding="utf-8")
            target.mkdir()
            result = transfer(source, target, move=True)
            self.assertEqual(result.read_text(encoding="utf-8"), "x")
            self.assertFalse(source.exists())

    def test_copy_directory_recursively(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "folder"
            (source / "inner").mkdir(parents=True)
            (source / "inner" / "a.txt").write_text("a", encoding="utf-8")
            target = root / "target"
            target.mkdir()
            result = transfer(source, target)
            self.assertEqual((result / "inner" / "a.txt").read_text(encoding="utf-8"), "a")
            self.assertTrue(source.exists())

    def test_never_overwrites_same_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "same.txt"
            target = root / "target"
            source.write_text("source", encoding="utf-8")
            target.mkdir()
            (target / source.name).write_text("keep", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                transfer(source, target)
            self.assertEqual((target / source.name).read_text(encoding="utf-8"), "keep")

    def test_cannot_copy_folder_into_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "folder"
            source.mkdir()
            child = source / "child"
            child.mkdir()
            with self.assertRaises(ValueError):
                transfer(source, child)


if __name__ == "__main__":
    unittest.main()
