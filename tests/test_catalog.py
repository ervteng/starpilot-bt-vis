import hashlib
import json
import unittest

from support import ROOT

CATALOG = json.loads((ROOT / "zerog.json").read_text())


class Catalog(unittest.TestCase):
  """zerog.json is what an installer goes by. After any change to a module, catalog.py writes it again."""

  def test_every_file_is_listed_as_it_is(self):
    for module in CATALOG["modules"]:
      folder = ROOT / "modules" / module["id"] / "files"
      listed = {file["path"]: (file["size"], file["sha256"]) for file in module["files"]}
      there = {path.relative_to(folder).as_posix(): (path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())
               for path in folder.rglob("*") if path.is_file() and "__pycache__" not in path.parts}
      self.assertEqual(listed, there, "run catalog.py")

  def test_the_version_is_the_modules_own(self):
    for module in CATALOG["modules"]:
      self.assertEqual(module["version"], json.loads((ROOT / "modules" / module["id"] / "module.json").read_text())["version"])


if __name__ == "__main__":
  unittest.main()
