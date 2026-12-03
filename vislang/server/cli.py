#!/usr/bin/env python3
"""`sieve` — the terminal front-end onto VisLang.

Same engine as the MCP server (`mcp_server.py`); both call cli_core. Every
subcommand prints the same formatted report the MCP tools return, and exits
non-zero when that report signals a failure / hold so the CLI composes in
shell scripts and CI.

    sieve connect gpu-server                      # open an ssh session (password dialog)
    sieve inspect ssh://darwin/path/to/data/     # explore a source's schema
    sieve estimate spec.py                        # static-check + cost, nothing read
    sieve execute spec.py [--confirm]             # run the reduction / transfer
    sieve api <op> --request F --result F         # JSON interface for front ends
    sieve render-cost heptane_302x302x302.raw     # per-file render payload estimate
    sieve submit-adapter FILE adapter.py          # check + trust a model-written reader
    sieve submit-binding FILE binding.json        # verify+freeze an HDF5 binding
    sieve adapter new|add|list|which|test|remove  # readers you write and trust yourself
"""
import argparse
import sys

from vislang.server.cli_core import (do_inspect, do_estimate, do_execute,
                      do_estimate_render_cost, do_submit_adapter,
                      do_submit_binding, do_connect, do_disconnect,
                      do_adapter_new, do_adapter_add, do_adapter_remove,
                      do_adapter_list, do_adapter_which, do_adapter_test)

# A report is "bad" (non-zero exit) when it starts with one of these markers or
# holds the run. The reports are prose for humans/LLMs; this is the thin machine
# signal a shell needs. `NEEDS CONFIRM`/`NEEDS ALLOCATION`/`NEEDS SESSION` are
# holds, not success.
_BAD_PREFIXES = ("ERROR", "NEEDS_ADAPTER", "NEEDS_SESSION", "ADAPTER REJECTED",
                 "ADAPTER NOT ADDED", "ADAPTER TEST FAILED", "UNTRUSTED READER",
                 "BINDING REJECTED", "BINDING error", "UNREACHABLE",
                 "NOT CONNECTED", "SCHEMA UNAVAILABLE")
_BAD_STATUSES = ("Status: FAILED", "Status: BUILD FAILED",
                 "Status: NEEDS CONFIRM", "Status: NEEDS ALLOCATION",
                 "Status: NEEDS SESSION")


def _emit(report):
    """Print a report and return the process exit code it implies."""
    print(report)
    bad = (report.startswith(_BAD_PREFIXES)
           or any(report.startswith(s) for s in _BAD_STATUSES))
    return 1 if bad else 0


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def build_parser():
    p = argparse.ArgumentParser(
        prog="sieve",
        description="Read, inspect, narrow, and reduce scientific data with the "
                    "VisLang DSL — the terminal twin of the MCP server.")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="<command>")

    pc = sub.add_parser("connect", help="open an ssh session for a remote host "
                                        "(prompts in a dialog, not here)")
    pc.add_argument("host", help="host, ssh alias, or any remote URI")
    pc.add_argument("--timeout", type=int, default=120,
                    help="seconds to wait for the password dialog (default 120)")

    pd = sub.add_parser("disconnect", help="close the session for a host")
    pd.add_argument("host", help="host, ssh alias, or any remote URI")

    pi = sub.add_parser("inspect", help="read a source's schema (metadata only)")
    pi.add_argument("uri", help="file, folder (=timeseries), or ssh://host/path")
    pi.add_argument("--positions", help='"x,y,z" names of the coordinate variables')
    pi.add_argument("--allow-fetch", action="store_true",
                    help="copy the whole file when only that can read its schema")
    pi.add_argument("--reader", help="the reader to use: a name, a key, or a trusted "
                                     "reader file (as source(uri, reader=...))")

    pe = sub.add_parser("estimate", help="static-check a spec + estimate cost; "
                                         "materializes nothing")
    pe.add_argument("spec", nargs="?", default="spec.py", help="spec file (default spec.py)")

    px = sub.add_parser("execute", help="run a spec's reduction / render / transfer")
    px.add_argument("spec", nargs="?", default="spec.py", help="spec file (default spec.py)")
    px.add_argument("--without-allocation", action="store_true",
                    help="no Slurm allocation: fall back to fetching whole files "
                         "(priced and gated on its own)")
    px.add_argument("--allow-fetch", action="store_true",
                    help="approve a fallback whole-file fetch that is over budget "
                         "(--confirm does not cover it)")
    px.add_argument("--confirm", action="store_true",
                    help="commit an over-budget run the user has approved")

    pr = sub.add_parser("render-cost", help="per-file render payload + read cost")
    pr.add_argument("filepath")

    pa = sub.add_parser("submit-adapter", help="check + trust a reader the model wrote "
                                             "(the NEEDS_ADAPTER handshake)")
    pa.add_argument("filepath", help="the real file the adapter must read")
    pa.add_argument("module", help="path to the adapter .py module")

    pb = sub.add_parser("submit-binding", help="verify+freeze an HDF5 semantic binding")
    pb.add_argument("filepath", help="the HDF5 file the binding describes")
    pb.add_argument("binding", help="path to the binding .json")

    pad = sub.add_parser("adapter", help="readers you write yourself for your "
                                         "own file formats")
    asub = pad.add_subparsers(dest="action", required=True, metavar="<action>")
    an = asub.add_parser("new", help="write a starter adapter to fill in")
    an.add_argument("name", help="format name, e.g. mysim (writes mysim.py)")
    an.add_argument("--base", choices=("basic", "hdf5"), default="basic",
                    help="hdf5: build on Sieve's HDF5 reader (default basic)")
    an.add_argument("--dir", default=".", help="where to write it (default .)")
    aa = asub.add_parser("add", help="trust a reader file (its hash goes in the ledger)")
    aa.add_argument("module", help="the reader .py file")
    asub.add_parser("list", help="trusted readers, in the order they are asked")
    aw = asub.add_parser("which", help="which reader takes a file, and who else would")
    aw.add_argument("filepath")
    at = asub.add_parser("test", help="inspect a file and check a small read")
    at.add_argument("filepath")
    at.add_argument("--reader", help="the reader to check (default: the one Sieve "
                                     "would use)")
    ar = asub.add_parser("remove", help="take a reader out of the ledger")
    ar.add_argument("name", help="reader name or key")

    papi = sub.add_parser("api", help="machine interface for front ends: JSON in, "
                                      "JSON out (vislang/server/api.py)")
    papi.add_argument("op", choices=("inspect", "run", "session", "connect",
                                     "paths", "doctor"))
    papi.add_argument("--request", help="request JSON file ('-' reads stdin)")
    papi.add_argument("--result", help="write the result JSON here, atomically "
                                       "(default: stdout)")
    papi.add_argument("--events", help="append progress events here (JSON lines)")

    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.cmd == "api":
        # JSON in, JSON out; the outcome lives in the result, not the exit code.
        from vislang.server import api
        return api.main(args.op, args.request, args.result, args.events)
    try:
        if args.cmd == "connect":
            report = do_connect(args.host, timeout=args.timeout)
        elif args.cmd == "disconnect":
            report = do_disconnect(args.host)
        elif args.cmd == "inspect":
            report = do_inspect(args.uri, args.positions, allow_fetch=args.allow_fetch,
                                reader=args.reader)
        elif args.cmd == "estimate":
            report = do_estimate(args.spec)
        elif args.cmd == "execute":
            report = do_execute(args.spec, confirm=args.confirm,
                                without_allocation=args.without_allocation,
                                allow_fetch=args.allow_fetch)
        elif args.cmd == "render-cost":
            report = do_estimate_render_cost(args.filepath)
        elif args.cmd == "submit-adapter":
            report = do_submit_adapter(args.filepath, _read(args.module))
        elif args.cmd == "adapter":
            report = {
                "new": lambda: do_adapter_new(args.name, args.base, args.dir),
                "add": lambda: do_adapter_add(args.module),
                "list": do_adapter_list,
                "which": lambda: do_adapter_which(args.filepath),
                "test": lambda: do_adapter_test(args.filepath, args.reader),
                "remove": lambda: do_adapter_remove(args.name),
            }[args.action]()
        elif args.cmd == "submit-binding":
            report = do_submit_binding(args.filepath, _read(args.binding))
        else:                                   # unreachable: argparse requires cmd
            build_parser().error(f"unknown command {args.cmd!r}")
    except FileNotFoundError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return _emit(report)


if __name__ == "__main__":
    sys.exit(main())
