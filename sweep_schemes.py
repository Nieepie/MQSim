#!/usr/bin/env python3
"""
Run MQSim once per plane allocation scheme and tabulate the results.

For every scheme a private run directory is created (runs/<scheme>/), the
Plane_Allocation_Scheme (and optionally IO_Queue_Depth) of ssdconfig.xml is
patched, the workload is run, and the per-scenario result XMLs are parsed.

Usage
    python3 sweep_schemes.py --mqsim ./MQSim --ssdconfig ssdconfig.xml \
                             --workload workload.xml [--queue-depth 32] [-j 8]

The workload may contain several <IO_Scenario> blocks (e.g. ingest = writes,
scan = reads); each scenario is a fresh SSD and gets its own table.
Trace paths in the workload are resolved relative to the directory you run
this script from (they are rewritten to absolute paths).

Columns
    MB/s, kIOPS  throughput of the whole run (what the host sees)
    resp[us]     mean time a request spends INSIDE the device (excl. host queue wait)
    wait[us]     mean time a flash transaction waits in the controller queue
    multipl.     flash commands that combined >=2 planes (multi-plane read/program)
    cmds         flash commands that did not (single-plane)
    chips        number of the 32 chips that received work
    max/mean     busiest chip's transaction count / average (1.00 = perfectly even)

IO_Queue_Depth note: MQSim's NVMe ring wastes one slot, so QD=N allows N-1
outstanding requests and QD=1 services nothing.  Use QD >= 2.
"""
import argparse
import csv
import itertools
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

# the 24 orderings of C(hannel) W(ay=chip) D(ie) P(lane); first letter varies fastest
SCHEMES = ["".join(p) for p in itertools.permutations("CWDP")]


def resolve_mqsim(path):
    """Accept the exe, the exe without extension, or a folder that contains it."""
    cands = [path, path + ".exe"]
    if os.path.isdir(path):
        for root, _, files in os.walk(path):
            cands += [os.path.join(root, f) for f in files if f.lower() in ("mqsim", "mqsim.exe")]
    for c in cands:
        if os.path.isfile(c):
            return os.path.abspath(c)
    sys.exit(f"Cannot find the MQSim executable at '{path}'.\n"
             "Point --mqsim at the built binary (Windows: ...\\MQSim.exe, e.g. under x64\\Release), "
             "not at the source folder. Build it first if it does not exist.")


def patch_tag(text, tag, value):
    new, n = re.subn(rf"(<{tag}>)[^<]*(</{tag}>)", rf"\g<1>{value}\g<2>", text)
    if n != 1:
        sys.exit(f"expected exactly one <{tag}> in the file, found {n}")
    return new


def run_scheme(scheme, a):
    d = os.path.abspath(os.path.join(a.out_dir, scheme))
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)

    cfg = open(a.ssdconfig).read()
    cfg = patch_tag(cfg, "Plane_Allocation_Scheme", scheme)
    if a.queue_depth:
        cfg = patch_tag(cfg, "IO_Queue_Depth", a.queue_depth)
        cfg = patch_tag(cfg, "Queue_Fetch_Size", min(a.queue_depth, 512))
    open(os.path.join(d, "ssdconfig.xml"), "w").write(cfg)

    wl = open(a.workload).read()
    wl = re.sub(r"<File_Path>([^<]*)</File_Path>",
                lambda m: f"<File_Path>{os.path.abspath(m.group(1))}</File_Path>", wl)
    open(os.path.join(d, "workload.xml"), "w").write(wl)

    # MQSim waits for a key press at the very end -> feed it /dev/null
    subprocess.run([os.path.abspath(a.mqsim), "-i", "ssdconfig.xml", "-w", "workload.xml"],
                   cwd=d, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, check=False)

    rows = []
    n = 1
    while os.path.exists(os.path.join(d, f"workload_scenario_{n}.xml")):
        rows.append(parse(os.path.join(d, f"workload_scenario_{n}.xml"), scheme, n))
        n += 1
    if not rows:
        print(f"!! {scheme}: no result file (MQSim failed?)", file=sys.stderr)
    return rows


def parse(path, scheme, scen):
    root = ET.parse(path).getroot()
    flow = root.find("./Host/Host.IO_Flow")
    g = lambda t: float(flow.find(t).text)
    kind = "read" if g("Read_Request_Count") > 0 else "write"
    ftl = root.find(".//SSDDevice.FTL").attrib
    stream = root.find(".//SSDDevice.IO_Stream")
    sg = lambda t: float(stream.find(t).text)

    # per-chip transaction count -> how evenly the scheme spreads the load
    per_chip = {}
    for q in root.iter():
        if q.tag.startswith("SSDDevice.TSU.User_") and "No_Of_Transactions_Enqueued" in q.attrib:
            name = q.attrib["Name"].split("@")        # Queue@channel@chip@prio
            key = (int(name[1]), int(name[2]))
            per_chip[key] = per_chip.get(key, 0) + int(q.attrib["No_Of_Transactions_Enqueued"])
    counts = list(per_chip.values()) or [0]
    mean = sum(counts) / len(counts)

    p = "Read" if kind == "read" else "Write"
    cmd = "Read" if kind == "read" else "Program"     # MQSim calls a write a "Program" CMD
    return dict(
        scenario=scen, kind=kind, scheme=scheme,
        MBps=g("Bandwidth") / 1e6,
        kIOPS=g("IOPS") / 1e3,
        resp_us=g("Device_Response_Time"),
        e2e_us=g("End_to_End_Request_Delay"),
        txn_exec_us=sg(f"Average_{p}_Transaction_Execution_Time"),
        txn_xfer_us=sg(f"Average_{p}_Transaction_Transfer_Time"),
        txn_wait_us=sg(f"Average_{p}_Transaction_Waiting_Time"),
        multiplane_cmds=int(ftl[f"Issued_Flash_Multiplane_{cmd}_CMD"]),
        flash_cmds=int(ftl[f"Issued_Flash_{cmd}_CMD"]),
        chips_used=sum(1 for c in counts if c > 0),
        imbalance=(max(counts) / mean) if mean else 0.0,
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mqsim", default="./MQSim")
    ap.add_argument("--ssdconfig", default="ssdconfig.xml")
    ap.add_argument("--workload", default="workload.xml")
    ap.add_argument("--schemes", nargs="*", default=SCHEMES)
    ap.add_argument("--queue-depth", type=int, default=None,
                    help="override IO_Queue_Depth (max outstanding host requests)")
    ap.add_argument("--out-dir", default="runs")
    ap.add_argument("-j", "--jobs", type=int, default=2,
                    help="parallel MQSim processes (each needs ~0.5 GB RAM; default 2)")
    ap.add_argument("--csv", default="results.csv")
    a = ap.parse_args()
    a.mqsim = resolve_mqsim(a.mqsim)
    print(f"using MQSim: {a.mqsim}")

    with ThreadPoolExecutor(a.jobs) as ex:
        rows = [r for part in ex.map(lambda s: run_scheme(s, a), a.schemes) for r in part]

    if not rows:
        sys.exit("no results")
    with open(a.csv, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    cols = ["scheme", "MBps", "kIOPS", "resp_us", "txn_wait_us", "multiplane_cmds",
            "flash_cmds", "chips_used", "imbalance"]
    for scen in sorted({r["scenario"] for r in rows}):
        sub = sorted((r for r in rows if r["scenario"] == scen), key=lambda r: -r["MBps"])
        print(f"\n=== scenario {scen} ({sub[0]['kind']}) - sorted by bandwidth ===")
        print(f"{'scheme':7}{'MB/s':>9}{'kIOPS':>9}{'resp[us]':>10}{'wait[us]':>10}"
              f"{'multipl.':>10}{'cmds':>9}{'chips':>7}{'max/mean':>10}")
        for r in sub:
            print(f"{r['scheme']:7}{r['MBps']:9.1f}{r['kIOPS']:9.1f}{r['resp_us']:10.0f}"
                  f"{r['txn_wait_us']:10.0f}{r['multiplane_cmds']:10d}{r['flash_cmds']:9d}"
                  f"{r['chips_used']:7d}{r['imbalance']:10.2f}")
    print(f"\nall rows -> {a.csv}")


if __name__ == "__main__":
    main()
