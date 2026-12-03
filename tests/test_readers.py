"""Readers beyond Sieve's own, and the ledger that trusts them by hash.

A reader is one .py file defining one FormatAdapter subclass, whoever wrote it.
The user trusts one with `sieve adapter add`; the model's goes through
`submit_adapter`, which runs the check against a real file first. A source can
name its reader — source(uri, reader=...) — and a remote run ships the
caller's trusted readers by hash.

    /opt/miniconda3/envs/vislang/bin/python tests/test_readers.py
"""
import os
import shutil
import sys
import tempfile

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

WORK = tempfile.mkdtemp(prefix="vislang_readers_")
LEDGER = os.path.join(WORK, "ledger")
LEGACY = os.path.join(WORK, "legacy")
os.environ["VISLANG_READERS"] = LEDGER           # before anything reads them
os.environ["VISLANG_ADAPTERS"] = LEGACY

import h5py

import test_geometry as tg
from test_geometry import check, raises, run
from vislang.dsl import reset_sinks
from vislang.dsl.ast_serialize import from_plan_json, to_plan_json
from vislang.dsl.forms import source, region, fields, save
from vislang.formats import readers
from vislang.formats.adapters import get_adapter, HDF5Adapter
from vislang.formats.inspect import inspect_file
from vislang.runtime import provenance
from vislang.server.cli_core import (do_adapter_add, do_adapter_list, do_adapter_test,
                                     do_adapter_which, do_adapter_new, do_inspect,
                                     do_submit_adapter)

CUBE = np.arange(12 * 10 * 8, dtype=np.float32).reshape(12, 10, 8)


def path(name):
    return os.path.join(WORK, name)


def write(name, text):
    with open(path(name), "w") as f:
        f.write(text)
    return path(name)


def fixtures():
    with h5py.File(path("sim.h5"), "w") as f:
        f["MySim/density"] = CUBE
        f["MySim/temp"] = CUBE * 2
    with h5py.File(path("plain.h5"), "w") as f:
        f["rho"] = np.zeros((4, 4, 4), np.float32)
    # A made-up format: b"CUBE", three int32 dims, then float32 values.
    with open(path("data.cube"), "wb") as f:
        f.write(b"CUBE" + np.array(CUBE.shape, np.int32).tobytes() + CUBE.tobytes())


CUBE_ADAPTER = '''
import numpy as np
from vislang.formats.adapters import FormatAdapter
from vislang.formats.schema import Schema, Variable

class CubeAdapter(FormatAdapter):
    name = "Cube"

    @classmethod
    def can_handle(cls, path):
        with open(path, "rb") as f:
            return f.read(4) == b"CUBE"

    def inspect(self, path):
        with open(path, "rb") as f:
            shape = tuple(int(n) for n in np.frombuffer(f.read(16)[4:], np.int32))
        return Schema((Variable("v"),), grid=shape)

    def read(self, path, variable):
        shape = self.inspect(path).grid
        return np.fromfile(path, np.float32, offset=16).reshape(shape)
'''


def variant(name):
    """CUBE_ADAPTER under another name."""
    return CUBE_ADAPTER.replace('name = "Cube"', f'name = "{name}"')


def entry(name):
    return next(e for e in readers.entries() if e.name == name)


def test_migration():
    print("the old adapters folder moves into the ledger once")
    os.makedirs(LEGACY)
    with open(os.path.join(LEGACY, "cube.py"), "w") as f:
        f.write(CUBE_ADAPTER)
    check("a reader in the old folder is trusted as the user's",
          [(e.name, e.origin) for e in readers.entries()] == [("Cube", "user")])
    check("and read with", get_adapter(path("data.cube")).name == "Cube")
    readers.remove("Cube")
    check("removing it empties the ledger, which stays", readers.entries() == []
          and os.path.exists(os.path.join(LEDGER, readers.LEDGER)))


def test_templates():
    print("templates")
    for base in readers.TEMPLATES:
        p = readers.new(f"tmpl_{base}", base=base, folder=WORK)
        cls = readers.reader_check.module_class(p, f"tmpl_check_{base}")
        check(f"{base} template: a valid reader named after the format",
              cls.name == f"Tmpl{base.capitalize()}")
    raises("new refuses to overwrite", lambda: readers.new("tmpl_basic", folder=WORK),
           "already exists")
    raises("new refuses a bad name", lambda: readers.new("2bad", folder=WORK))
    e, _, _ = readers.add(path("tmpl_basic.py"))
    check("an added reader is stored under its hash",
          os.path.exists(os.path.join(LEDGER, f"{e.sha256}.py")))
    check("an unfilled basic template claims nothing",
          get_adapter(path("plain.h5")).name == "HDF5")
    readers.remove("TmplBasic")
    check("remove drops the stored copy",
          not os.path.exists(os.path.join(LEDGER, f"{e.sha256}.py")))
    check("new reports the next step",
          "sieve adapter add" in do_adapter_new("tmpl_other", folder=WORK))


def test_add_rejects():
    print("add rejects")
    raises("no reader class", lambda: readers.add(write("none.py", "x = 1\n")),
           "no FormatAdapter subclass")
    raises("no read", lambda: readers.add(write("noread.py", CUBE_ADAPTER.replace(
        "def read(self", "def _read(self"))), "read()")
    raises("a built-in's name, in any case", lambda: readers.add(write(
        "clash.py", variant("hdf5"))), "built-in")
    raises("an import error", lambda: readers.add(write("broken.py", "import nope_nope\n")),
           "could not import")
    two = CUBE_ADAPTER + CUBE_ADAPTER.replace("class CubeAdapter", "class Cube2Adapter")
    raises("two readers in one file", lambda: readers.add(write("two.py", two)),
           "a reader file holds one")
    check("a rejected add reports, and trusts and stores nothing",
          do_adapter_add(path("none.py")).startswith("ADAPTER NOT ADDED")
          and readers.entries() == []
          and [n for n in os.listdir(LEDGER) if n.endswith(".py")] == [])


def write_mysim():
    p = readers.new("mysim", base="hdf5", folder=WORK)
    with open(p) as f:
        text = f.read()
    text = text.replace('"Mysim" in f', '"MySim" in f').replace(
        '{"density": "Mysim/density"}',
        '{"density": "MySim/density", "temp": "MySim/temp"}')
    with open(p, "w") as f:
        f.write(text)
    return p


def test_hdf5_subclass():
    print("HDF5-based reader")
    readers.add(write_mysim())
    sim, plain = path("sim.h5"), path("plain.h5")
    check("claims its own files", get_adapter(sim).name == "Mysim")
    check("leaves other HDF5 to the built-in", get_adapter(plain).name == "HDF5")
    info = inspect_file(sim)
    check("inspect names the variables", info.variables == ["density", "temp"]
          and info.reader == "Mysim")
    out = path("sim_box.npz")
    run(save(region(fields(source(sim), ["temp"]), x=(2, 6), y=(1, 5), z=(0, 3)), out))
    check("a saved region holds exactly the stored cells",
          np.array_equal(np.load(out)["temp"], (CUBE * 2)[2:6, 1:5, 0:3]))
    rec = provenance.parse(provenance.record_text(out))
    check("the record names the reader's hash",
          rec["logical"]["input"]["reader"] == {"name": "Mysim", "sha256": entry("Mysim").sha256},
          rec.get("logical"))
    which = do_adapter_which(sim)
    check("which marks the user's reader and shows HDF5 behind it",
          "-> Mysim" in which and "HDF5" in which, which)
    check("test passes", do_adapter_test(sim).startswith("ADAPTER TEST PASSED"))


def test_hash_is_trust():
    print("the hash is the trust")
    p = path("mysim.py")
    old = entry("Mysim")
    with open(p) as f:
        text = f.read()
    with open(p, "w") as f:
        f.write(text.replace('{"density": "MySim/density", "temp": "MySim/temp"}',
                             '{"temp": "MySim/temp"}'))
    check("an edit after adding changes nothing: the stored copy runs",
          inspect_file(path("sim.h5")).variables == ["density", "temp"])
    raises("the edited file, named by path, is not trusted",
           lambda: readers.resolve(p), "not a trusted reader")
    report = do_adapter_add(p)
    check("adding it again trusts the new hash in place of the old",
          "replaces" in report and [e.name for e in readers.entries()] == ["Mysim"]
          and entry("Mysim").sha256 != old.sha256, report)
    check("and the new code runs", inspect_file(path("sim.h5")).variables == ["temp"])
    check("the old copy is gone",
          not os.path.exists(os.path.join(LEDGER, f"{old.sha256}.py")))


def test_pin():
    print("a source names its reader")
    readers.add(write("cube.py", CUBE_ADAPTER))
    cube, sim = path("data.cube"), path("sim.h5")
    # A reader that claims nothing: only naming it reads with it.
    shy = variant("Shy").replace('return f.read(4) == b"CUBE"', "return False")
    readers.add(write("shy.py", shy))
    check("unnamed, the ladder picks the reader that claims the file",
          inspect_file(cube).reader == "Cube")
    want = CUBE[1:5, 0:10, 2:4]
    for how, spec in (("name", "Shy"), ("key", entry("Shy").key),
                      ("trusted path", path("shy.py"))):
        reset_sinks()
        out = path(f"pinned_{how.replace(' ', '_')}.npz")
        run(save(region(source(cube, spec), x=(1, 5), y=(0, 10), z=(2, 4)), out))
        check(f"named by {how}: read with it, though it claims nothing",
              np.array_equal(np.load(out)["v"], want)
              and provenance.parse(provenance.record_text(out))["logical"]["input"]["reader"]
              ["name"] == "Shy")
    check("a built-in, by name in any case, over a reader that claims the file",
          inspect_file(sim).reader == "Mysim"
          and inspect_file(sim, reader="hdf5").reader == "HDF5")
    rogue = write("rogue.py", variant("Rogue"))
    raises("a reader file not in the ledger does not run",
           lambda: run(save(source(cube, reader=rogue), path("rogue.npz"))),
           "not a trusted reader")
    check("inspect says so too",
          do_inspect(cube, reader=rogue).startswith("UNTRUSTED READER"))
    raises("a name nothing has", lambda: inspect_file(cube, reader="Nope"), "no reader named")
    readers.remove("Shy")

    node = source(cube, entry("Cube").key, positions=None)
    back = from_plan_json(to_plan_json(region(node, x=(0, 2))))
    while getattr(back, "upstream", None) is not None:
        back = back.upstream
    check("the wire carries the reader", back.reader == entry("Cube").key)
    plain = to_plan_json(region(source(cube), x=(0, 2)))
    check("and leaves it out when none is named (the old shape)", '"reader"' not in plain)
    raises("source() refuses a reader that is not a string",
           lambda: source(cube, reader=3), "name or a path")


def test_model_route():
    print("the model's route: the same contract, checked first")
    cube = path("data.cube")
    report = do_submit_adapter(cube, "```python\n" + variant("CubeM") + "```")
    check("a reader that passes the check is trusted, after Sieve's own",
          report.startswith("ADAPTER ACCEPTED") and entry("CubeM").origin == "model"
          and readers.entries()[-1].name == "CubeM", report)
    check("the user's reader still comes first",
          get_adapter(cube).name == "Cube" and "CubeM" in do_adapter_which(cube))
    check("a spec can name it", inspect_file(cube, reader="CubeM").reader == "CubeM")
    shy = variant("CubeShy").replace('return f.read(4) == b"CUBE"', "return False")
    report = do_submit_adapter(cube, shy)
    check("one that does not claim the file is rejected",
          report.startswith("ADAPTER REJECTED") and "does not claim" in report, report)
    report = do_submit_adapter(cube, CUBE_ADAPTER)
    check("one that takes a name of the user's is rejected",
          report.startswith("ADAPTER REJECTED") and "user's readers" in report, report)
    sloppy = variant("CubeSloppy").replace("    def read(self, path, variable):",
                                           "    def read_part(self, path, variable, request):")
    report = do_submit_adapter(cube, sloppy)
    check("one whose read ignores the request is rejected",
          report.startswith("ADAPTER REJECTED") and "returned shape" in report, report)
    liar = variant("CubeLiar").replace("return Schema((Variable(\"v\"),), grid=shape)",
                                       "return Schema((Variable(\"v\"),), grid=(24, 10, 8))")
    report = do_submit_adapter(cube, liar)
    check("one whose inspect states the wrong shape is rejected",
          report.startswith("ADAPTER REJECTED"), report)
    check("nothing rejected was trusted", {e.name for e in readers.entries()}
          == {"Mysim", "Cube", "CubeM"})
    check("list shows both origins in the order asked",
          do_adapter_list().index("Cube ") < do_adapter_list().index("Sieve's own")
          < do_adapter_list().index("CubeM"))


def test_fallback():
    print("fallback")
    failing = variant("Greedy").replace('return f.read(4) == b"CUBE"', 'return True').replace(
        "    def inspect(self, path):\n",
        "    def inspect(self, path):\n        raise RuntimeError('not mine after all')\n")
    rows = readers.entries()
    readers.add(write("greedy.py", failing))
    # Asked first: move it to the front of the user's readers.
    greedy = entry("Greedy")
    readers._write([greedy] + [e for e in rows])
    plain = path("plain.h5")
    check("a claimed-then-failed file goes to the next reader",
          inspect_file(plain).reader == "HDF5")
    check("test reports the failure",
          do_adapter_test(plain).startswith("ADAPTER TEST FAILED"))
    odd = write("odd.bin", "nothing reads this")
    raises("with no other reader, its own error stands",
           lambda: inspect_file(odd), "not mine after all")
    readers.remove("Greedy")


def test_shipped():
    print("a remote executor trusts what was shipped, by hash")
    sha = entry("Cube").sha256
    remote = path("remote_store")
    os.makedirs(remote)
    shutil.copyfile(os.path.join(LEDGER, f"{sha}.py"), os.path.join(remote, f"{sha}.py"))
    saved = dict(readers._loaded)
    readers._loaded.clear()
    try:
        readers.use_shipped(remote, readers.parse_ladder(f"user:{sha}"))
        check("the shipped ladder stands in for the host's ledger",
              [c.name for c in readers.first()] == ["Cube"] and readers.last() == [])
        check("a plan's key finds it", readers.resolve(f"sha256:{sha}").name == "Cube")
        check("and a SourceInfo's name", readers.by_name("Cube").name == "Cube")
        with open(os.path.join(remote, f"{sha}.py"), "a") as f:
            f.write("\n# changed\n")
        readers._loaded.clear()
        raises("a file that no longer matches its hash is refused",
               lambda: readers.use_shipped(remote, [("user", sha)]), "no longer matches")
    finally:
        readers._shipped = None
        readers._loaded.clear()
        readers._loaded.update(saved)
    raises("a ladder entry must be an origin and a hash",
           lambda: readers.parse_ladder("user:abc"), "bad ladder entry")


def test_remote():
    print("a remote run ships the readers and names a pinned one by key")
    from fakes_remote import EXECS, SHIPPED, install_fake_remote, install_login_inspect
    from vislang.remote import ship
    install_fake_remote()
    undo = install_login_inspect()
    ship.REMOTE_DIR = path("fake_home_readers")
    try:
        cube = path("data.cube")
        out = path("remote_box.npz")
        run(save(region(source(f"u@fakehost:{cube}"), x=(1, 5), y=(0, 10), z=(2, 4)), out))
        check("unpinned: the host reads it with the user's reader, shipped to it",
              np.array_equal(np.load(out)["v"], CUBE[1:5, 0:10, 2:4])
              and f"{entry('Cube').sha256}.py" in SHIPPED
              and "reader" not in EXECS[-1]["chain"][0], EXECS[-1]["chain"][0])
        n = len(SHIPPED)
        out = path("remote_pinned.npz")
        reset_sinks()
        run(save(region(source(f"u@fakehost:{cube}", "CubeM"), x=(0, 3), y=(0, 3), z=(0, 3)),
                 out))
        check("pinned: the plan names the reader by key, and nothing is sent twice",
              EXECS[-1]["chain"][0]["reader"] == entry("CubeM").key
              and len(SHIPPED) == n
              and np.array_equal(np.load(out)["v"], CUBE[:3, :3, :3]))
    finally:
        undo()


if __name__ == "__main__":
    try:
        fixtures()
        test_migration()
        test_templates()
        test_add_rejects()
        test_hdf5_subclass()
        test_hash_is_trust()
        test_pin()
        test_model_route()
        test_fallback()
        test_shipped()
        test_remote()
    finally:
        reset_sinks()
        shutil.rmtree(WORK, ignore_errors=True)
        shutil.rmtree(tg.TMP, ignore_errors=True)
    print(f"\n{len(tg.PASS)} checks passed")
