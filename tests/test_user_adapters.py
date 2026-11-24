"""Readers the user writes by hand: `sieve adapter new|add|list|which|test|remove`.

A user adapter is a FormatAdapter subclass in one .py file in the adapters
folder. It is asked before Sieve's own readers, takes a file only when its
can_handle says so, and falls back to the next reader if it claims a file and
then fails on it.

    /opt/miniconda3/envs/vislang/bin/python tests/test_user_adapters.py
"""
import os
import shutil
import sys
import tempfile

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

WORK = tempfile.mkdtemp(prefix="vislang_user_adapters_")
FOLDER = os.path.join(WORK, "installed")
os.environ["VISLANG_ADAPTERS"] = FOLDER          # before anything reads it

import h5py

import test_geometry as tg
from test_geometry import check, raises, run
from vislang.dsl import reset_sinks
from vislang.dsl.forms import source, region, fields, save
from vislang.formats import user_adapters as ua
from vislang.formats.adapters import get_adapter, HDF5Adapter
from vislang.formats.inspect import inspect_file
from vislang.server.cli_core import (do_adapter_add, do_adapter_list, do_adapter_test,
                                     do_adapter_which, do_adapter_new)

CUBE = np.arange(12 * 10 * 8, dtype=np.float32).reshape(12, 10, 8)


def write(name, text):
    path = os.path.join(WORK, name)
    with open(path, "w") as f:
        f.write(text)
    return path


def fixtures():
    with h5py.File(os.path.join(WORK, "sim.h5"), "w") as f:
        f["MySim/density"] = CUBE
        f["MySim/temp"] = CUBE * 2
    with h5py.File(os.path.join(WORK, "plain.h5"), "w") as f:
        f["rho"] = np.zeros((4, 4, 4), np.float32)
    # A made-up format: b"CUBE", three int32 dims, then float32 values.
    with open(os.path.join(WORK, "data.cube"), "wb") as f:
        f.write(b"CUBE" + np.array(CUBE.shape, np.int32).tobytes() + CUBE.tobytes())


CUBE_ADAPTER = '''
import numpy as np
from vislang.formats.adapters import FormatAdapter
from vislang.formats.dataset_info import DatasetInfo

class CubeAdapter(FormatAdapter):
    name = "Cube"

    @classmethod
    def can_handle(cls, path):
        with open(path, "rb") as f:
            return f.read(4) == b"CUBE"

    def inspect(self, path):
        with open(path, "rb") as f:
            shape = tuple(int(n) for n in np.frombuffer(f.read(16)[4:], np.int32))
        return DatasetInfo(path, self.name, ["v"], dimensions={"grid": shape})

    def read(self, path, variable):
        shape = self.inspect(path).dimensions["grid"]
        return np.fromfile(path, np.float32, offset=16).reshape(shape)
'''


def test_templates():
    print("templates")
    for base in ua.TEMPLATES:
        path = ua.new(f"tmpl_{base}", base=base, folder=WORK)
        classes = ua.check_module(path)
        check(f"{base} template: valid adapter named after the format",
              [c.name for c in classes] == [f"Tmpl{base.capitalize()}"])
    raises("new refuses to overwrite", lambda: ua.new("tmpl_basic", folder=WORK),
           "already exists")
    raises("new refuses a bad name", lambda: ua.new("2bad", folder=WORK))
    target, _ = ua.add(os.path.join(WORK, "tmpl_basic.py"))
    check("an unfilled basic template claims nothing",
          get_adapter(os.path.join(WORK, "plain.h5")).name == "HDF5")
    ua.remove("tmpl_basic")
    check("remove deletes the file", not os.path.exists(target))
    check("new reports the next step",
          "sieve adapter add" in do_adapter_new("tmpl_other", folder=WORK))


def test_add_rejects():
    print("add rejects")
    raises("no adapter class", lambda: ua.add(write("none.py", "x = 1\n")),
           "no FormatAdapter subclass")
    raises("no read", lambda: ua.add(write("noread.py", CUBE_ADAPTER.replace(
        "def read(self", "def _read(self"))), "read()")
    raises("a built-in's name", lambda: ua.add(write("clash.py", CUBE_ADAPTER.replace(
        'name = "Cube"', 'name = "HDF5"'))), "already used")
    raises("an import error", lambda: ua.add(write("broken.py", "import nope_nope\n")),
           "could not import")
    check("a rejected add reports and installs nothing",
          do_adapter_add(os.path.join(WORK, "none.py")).startswith("ADAPTER NOT ADDED")
          and not os.path.exists(os.path.join(FOLDER, "none.py")))


def test_hdf5_subclass():
    print("HDF5-based adapter")
    path = ua.new("mysim", base="hdf5", folder=WORK)
    with open(path) as f:
        text = f.read()
    text = text.replace('"Mysim" in f', '"MySim" in f').replace(
        '{"density": "Mysim/density"}',
        '{"density": "MySim/density", "temp": "MySim/temp"}')
    with open(path, "w") as f:
        f.write(text)
    ua.add(path)
    sim, plain = os.path.join(WORK, "sim.h5"), os.path.join(WORK, "plain.h5")
    check("claims its own files", get_adapter(sim).name == "Mysim")
    check("leaves other HDF5 to the built-in", get_adapter(plain).name == "HDF5")
    info = inspect_file(sim)
    check("inspect names the variables", info.variables == ["density", "temp"]
          and info.filetype == "Mysim")
    out = os.path.join(WORK, "sim_box.npz")
    run(save(region(fields(source(sim), ["temp"]), x=(2, 6), y=(1, 5), z=(0, 3)), out))
    check("a saved region holds exactly the stored cells",
          np.array_equal(np.load(out)["temp"], (CUBE * 2)[2:6, 1:5, 0:3]))
    which = do_adapter_which(sim)
    check("which marks the user's reader and shows HDF5 behind it",
          "-> Mysim" in which and "HDF5" in which, which)
    check("test passes", do_adapter_test(sim).startswith("ADAPTER TEST PASSED"))


def test_basic_read():
    print("basic adapter with read()")
    ua.add(write("cube.py", CUBE_ADAPTER))
    cube = os.path.join(WORK, "data.cube")
    out = os.path.join(WORK, "cube_box.npz")
    run(save(region(source(cube), x=(1, 5), y=(0, 10), z=(2, 4)), out))
    check("read() is narrowed by the base class",
          np.array_equal(np.load(out)["v"], CUBE[1:5, 0:10, 2:4]))
    check("list shows both, in file order",
          do_adapter_list().index("Cube") < do_adapter_list().index("Mysim"))


def test_fallback():
    print("fallback")
    failing = CUBE_ADAPTER.replace('name = "Cube"', 'name = "Greedy"').replace(
        'return f.read(4) == b"CUBE"', 'return True').replace(
        "    def inspect(self, path):\n",
        "    def inspect(self, path):\n        raise RuntimeError('not mine after all')\n")
    ua.add(write("aaa_greedy.py", failing))          # sorts first: asked first
    plain = os.path.join(WORK, "plain.h5")
    check("a claimed-then-failed file falls back to the next reader",
          inspect_file(plain).filetype == "HDF5")
    check("test reports the failure",
          do_adapter_test(plain).startswith("ADAPTER TEST FAILED"))
    odd = write("odd.bin", "nothing reads this")
    raises("with no other reader, the adapter's own error stands",
           lambda: inspect_file(odd), "not mine after all")
    ua.remove("Greedy")


def test_test_catches_bad_reads():
    print("test catches bad reads")
    ignores = CUBE_ADAPTER.replace('name = "Cube"', 'name = "Sloppy"').replace(
        "    def read(self, path, variable):",
        "    def read_array(self, path, variable, selection):")
    ua.remove("cube")
    ua.add(write("sloppy.py", ignores))
    report = do_adapter_test(os.path.join(WORK, "data.cube"))
    check("a read that ignores the selection fails the test",
          report.startswith("ADAPTER TEST FAILED") and "returned shape" in report, report)
    ua.remove("sloppy")


def test_folder():
    print("folder")
    shutil.copyfile(os.path.join(WORK, "cube.py"), os.path.join(FOLDER, "cube.py"))
    check("a file dropped in by hand is picked up", "Cube" in
          [c.name for c in ua.installed()])
    with open(os.path.join(FOLDER, "zz_broken.py"), "w") as f:
        f.write("this is not python\n")
    check("a broken file is skipped and listed, the rest still load",
          "Cube" in [c.name for c in ua.installed()]
          and any("zz_broken" in p for p, _ in ua.load_errors())
          and "skipped zz_broken.py" in do_adapter_list())
    with open(os.path.join(FOLDER, "zz_dupe.py"), "w") as f:
        f.write(CUBE_ADAPTER)
    check("a second reader with the same name is skipped",
          [c.name for c in ua.installed()].count("Cube") == 1
          and any("already used" in why for _, why in ua.load_errors()))
    check("HDF5Adapter itself is untouched", HDF5Adapter.name == "HDF5")


if __name__ == "__main__":
    try:
        fixtures()
        test_templates()
        test_add_rejects()
        test_hdf5_subclass()
        test_basic_read()
        test_fallback()
        test_test_catches_bad_reads()
        test_folder()
    finally:
        reset_sinks()
        shutil.rmtree(WORK, ignore_errors=True)
        shutil.rmtree(tg.TMP, ignore_errors=True)
    print(f"\n{len(tg.PASS)} checks passed")
