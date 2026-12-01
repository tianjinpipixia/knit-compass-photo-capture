#!/usr/bin/env python3
"""Register the M1 Brand64 launch agents, then remove the superseded GitHub schedules."""

import argparse
import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import time


REPO = "tianjinpipixia/knit-compass-photo-capture"
PR = 316
BASE = "23bda3d273da2e152af8954db09f1c7d402ebb80"
HEAD = "8845a09c489cbe2bbbff03adb47d8a303f764822"
FEED = "fd54098ec900d5b54fe6deb9109bdb7cda94b50c"
RUN = "m1-20261201T090105-39055716"
MANIFEST = "ea6bf4101cbc118da4f411fe5db1624a3d3f9570579b5c94c5a7811b08d691a7"
RUNNER_SHA = "f1b6bb362ac49683a4b088a382b62afbfda1a19b28f3e6954c7e87415f4150b6"
WORKFLOWS = (".github/workflows/run-brand64-official-direct-scan.yml",
             ".github/workflows/monitor-brand64-daily-freshness.yml")
INDEX = "scripts/publish_brand64_md_baseline_index.py"
JOBS = (("com.knitcompass.brand64-local", "--daily", 5, 30),
        ("com.knitcompass.brand64-freshness", "--monitor", 6, 40))
STATES = {"FRESH_CANONICAL_SNAPSHOT", "FAILED_OR_HELD"}
SHA = re.compile(r"[0-9a-f]{40}\Z")


def check(condition, name):
    if not condition:
        raise RuntimeError(name)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def checked_main(pr, head):
    check(pr["head"]["sha"] == HEAD and pr["base"]["ref"] == "main"
          and pr["base"]["repo"]["full_name"] == REPO, "CUTOVER_PR_CHANGED")
    if pr["merged"]:
        check(pr["merge_commit_sha"] == head, "CUTOVER_MAIN_CHANGED_AFTER_MERGE")
    else:
        check(pr["state"] == "open" and head == BASE, "CUTOVER_MAIN_CHANGED")


def verify_plist(plist, launcher, label, mode, hour, minute):
    check(plist["Label"] == label and plist.get("RunAtLoad", False) is False
          and plist["ProgramArguments"] == [sys.executable, "-B", str(launcher), mode]
          and plist["StartCalendarInterval"] == {"Hour": hour, "Minute": minute}
          and plist["WorkingDirectory"] == str(launcher.parent), "LAUNCH_AGENT_CONFIG_MISMATCH")


def invoke(argv, code, timeout=55):
    try:
        return subprocess.run(argv, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout, env=dict(os.environ, GH_PROMPT_DISABLED="1")).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(code) from exc


def load_runner(path):
    check(hashlib.sha256(path.read_bytes()).hexdigest() == RUNNER_SHA, "LIVE_RUNNER_BYTES_CHANGED")
    spec = importlib.util.spec_from_file_location("kc_live_brand64_runner", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def monitor_receipt(root, previous, start, deadline):
    while time.monotonic() < deadline:
        for file in sorted((root/"monitor").glob("m1-*/receipt.json"), reverse=True):
            if file in previous or file.stat().st_mtime < start:
                continue
            record = read_json(file)
            if record.get("mode") != "monitor" or record.get("status") not in STATES:
                continue
            print("KC_BRAND64_MONITOR_READBACK "+json.dumps(record, ensure_ascii=False), flush=True)
            check(record["status"] == "FRESH_CANONICAL_SNAPSHOT", "MONITOR_EXECUTION_FAILED")
            check(record.get("observation_date") == "2026-12-01" and record.get("product_count") == 4891
                  and record.get("remote_commit") == FEED, "MONITOR_READBACK_CHANGED")
            return record
        time.sleep(2)
    raise RuntimeError("MONITOR_RECEIPT_PENDING")


def self_test():
    consistent = {"head": {"sha": HEAD}, "base": {"ref": "main", "repo": {"full_name": REPO}},
                  "merged": False, "state": "open"}
    checked_main(consistent, BASE)
    for bad in ("a"*40, HEAD):
        try:
            checked_main(consistent, bad)
        except RuntimeError as exc:
            assert str(exc) == "CUTOVER_MAIN_CHANGED"
        else:
            raise AssertionError("stale main accepted")
    launcher = Path("/tmp/brand64_macos.py")
    for label, mode, hour, minute in JOBS:
        good = {"Label": label, "ProgramArguments": [sys.executable, "-B", str(launcher), mode],
                "StartCalendarInterval": {"Hour": hour, "Minute": minute},
                "WorkingDirectory": str(launcher.parent)}
        verify_plist(good, launcher, label, mode, hour, minute)
        try:
            verify_plist(dict(good, RunAtLoad=True), launcher, label, mode, hour, minute)
        except RuntimeError:
            pass
        else:
            raise AssertionError("unexpected job startup accepted")
    print("KC_BRAND64_CUTOVER_SELF_TEST_PASS")


def run():
    check(sys.platform == "darwin" and os.uname().machine == "arm64", "M1_PRO_MAC_REQUIRED")
    check(dt.datetime.now().astimezone().utcoffset() == dt.timedelta(hours=9), "MAC_LOCAL_CLOCK_NOT_JST")
    os.umask(0o077)
    runtime = Path.home()/"Developer/KnitCompassBrand64Runtime"
    launcher = runtime/"brand64_macos.py"
    receipt = read_json(runtime/"runs"/RUN/"receipt.json")
    check(receipt["status"] == "REMOTE_FEED_READBACK_PASS" and receipt["remote_commit"] == FEED
          and receipt["manifest_sha256"] == MANIFEST and receipt["observed_products"] == 1700
          and receipt["product_count"] == 4891, "VERIFIED_PRODUCT_RECEIPT_MISSING")
    runner = load_runner(launcher)
    gh = Path.home()/".local/bin/gh"
    gh = str(gh) if gh.is_file() else "gh"

    def api(suffix, *options):
        return json.loads(invoke([gh, "api", *options, "repos/"+REPO+"/"+suffix], "GITHUB_CUTOVER_API_FAILED"))

    def main_ref():
        return api("git/ref/heads/main")["object"]["sha"]

    def read_pr():
        return api(f"pulls/{PR}")

    def raw(file, head):
        return invoke([gh, "api", "-H", "Accept: application/vnd.github.raw+json",
                       "repos/"+REPO+"/contents/"+file+"?ref="+head], "GITHUB_WORKFLOW_READ_FAILED")

    def prepared_workflows(rev):
        contents = {name: raw(name, rev) for name in (*WORKFLOWS, INDEX)}
        check(all(not runner.schedule_exists(contents[p].decode()) and
                  re.search(rb"^  workflow_dispatch:", contents[p], re.M) for p in WORKFLOWS),
              "MANUAL_FALLBACK_OR_TRIGGER_INVALID")
        check(not re.search(rb"^  push:", contents[WORKFLOWS[0]], re.M)
              and re.search(rb"^  push:", contents[WORKFLOWS[1]], re.M)
              and re.search(rb"^  pull_request:", contents[WORKFLOWS[1]], re.M)
              and b"m1-[0-9]" in contents[INDEX], "UNAPPROVED_WORKFLOW_SCOPE")
        return contents

    domain = "gui/"+str(os.getuid())
    with (runtime/"schedule-cutover.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("SCHEDULE_CUTOVER_ALREADY_RUNNING") from exc
        live = main_ref()
        pr = read_pr()
        checked_main(pr, live)
        expected = prepared_workflows(HEAD)
        check(api("git/ref/heads/brand64/flash-feed")["object"]["sha"] == FEED,
              "VERIFIED_PRODUCT_FEED_CHANGED")
        if not pr["merged"]:
            check(all(runner.schedule_exists(raw(p, live).decode()) for p in WORKFLOWS),
                  "ORIGINAL_SCHEDULE_CHANGED")
        # Registration is first. The runner's normal daily and monitor commands
        # still decline to run while the old schedules remain on GitHub main.
        runner.install(runtime)
        for label, mode, hour, minute in JOBS:
            plist = Path.home()/"Library/LaunchAgents"/(label+".plist")
            verify_plist(plistlib.loads(plist.read_bytes()), launcher, label, mode, hour, minute)
            invoke(["/bin/launchctl", "print", domain+"/"+label], "LAUNCH_AGENT_READBACK_FAILED")
        if not pr["merged"]:
            check(main_ref() == live, "CUTOVER_MAIN_CHANGED")
            pr = read_pr()
            checked_main(pr, live)
            if pr["draft"]:
                invoke([gh, "pr", "ready", str(PR), "--repo", REPO], "CUTOVER_PR_READY_FAILED")
            merged = api(f"pulls/{PR}/merge", "--method", "PUT", "-f", "sha="+HEAD,
                         "-f", "merge_method=merge",
                         "-f", "commit_title=Merge PR #316: Transfer Brand64 schedules to M1 Pro [skip ci]")
            check(merged.get("merged") is True and SHA.fullmatch(merged.get("sha", "")),
                  "CUTOVER_MERGE_NOT_CONFIRMED")
            live = merged["sha"]
        check(main_ref() == live, "CUTOVER_MAIN_READBACK_CHANGED")
        check(prepared_workflows(live) == expected, "CUTOVER_WORKFLOW_READBACK_MISMATCH")
        print("KC_BRAND64_GITHUB_SCHEDULES_OFF "+live, flush=True)
        # Only kick the read-only monitor. Today's published collection is not repeated.
        old_receipts = set((runtime/"monitor").glob("m1-*/receipt.json"))
        start = time.time()
        invoke(["/bin/launchctl", "kickstart", domain+"/"+JOBS[1][0]], "MONITOR_KICKSTART_FAILED")
        monitor = monitor_receipt(runtime, old_receipts, start, time.monotonic()+150)
        result = dict(main=live, collector="05:30 JST", monitor="06:40 JST",
                      monitor_run=monitor.get("run_id"), first_scheduled_collection_verified=False)
        (runtime/"schedule-cutover-receipt.json").write_text(
            json.dumps(result, ensure_ascii=False)+"\n", encoding="utf-8")
        print("KC_BRAND64_SCHEDULE_CUTOVER_PASS "+json.dumps(result, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--self-test", action="store_true")
    modes.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        if args.self_test:
            self_test()
        else:
            run()
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        msg = str(exc)
        print("KC_BRAND64_SCHEDULE_STOPPED "+(msg if re.fullmatch(r"[A-Z][A-Z0-9_]+", msg) else
                                              "CHECK_SCHEDULE_EVIDENCE"), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
