#!/usr/bin/env python3
"""Run the existing Brand64 collector on macOS, with no GitHub Actions calls."""

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import plistlib
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import uuid


ORIGIN = "https://github.com/tianjinpipixia/knit-compass-photo-capture.git"
PIN = "23bda3d273da2e152af8954db09f1c7d402ebb80"
FEED = "refs/heads/brand64/flash-feed"
DIRECT = "data/brand-md-monitoring/direct-scans"
MANIFEST = "cumulative-products/manifest.json"
PILOT = ("BR-00004", "BR-00002")
WORKFLOWS = ("run-brand64-official-direct-scan.yml", "monitor-brand64-daily-freshness.yml")
LABEL = "com.knitcompass.brand64-local"
WATCH_LABEL = "com.knitcompass.brand64-freshness"
JST = dt.timezone(dt.timedelta(hours=9))


def schedule_exists(content):
    return any(re.match(r"""^\s*(?:['"])?schedule(?:['"])?\s*:""", line)
               for line in content.splitlines())


def emit(receipt_path, fields):
    payload = json.dumps(fields, ensure_ascii=False, sort_keys=True) + "\n"
    tmp = receipt_path.with_suffix(".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(receipt_path)
    print("KC_BRAND64_RECEIPT " + payload.strip(), flush=True)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def execute(argv, at, env, log, allowed=(0,), capture=False, timeout=480):
    with log.open("ab") as handle:
        if capture:
            process = subprocess.run(argv, cwd=at, env=env, stdout=subprocess.PIPE,
                                     stderr=handle, timeout=timeout)
        else:
            process = subprocess.run(argv, cwd=at, env=env, stdout=handle,
                                     stderr=handle, timeout=timeout)
    if process.returncode not in allowed:
        raise RuntimeError(f"{Path(argv[0]).name} exited {process.returncode}. See {log}")
    return process.stdout if capture else process.returncode


def branch_schedule_guard(git):
    git("fetch", "--no-tags", "--depth=1", ORIGIN, "refs/heads/main")
    for path in WORKFLOWS:
        if schedule_exists(git("show", f"FETCH_HEAD:.github/workflows/{path}", read=True).decode()):
            raise RuntimeError(f"GitHub scheduled run still enabled: {path}")


def git_environment():
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))}
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG_COUNT"):
        env.pop(key, None)
    env.update(TZ="Asia/Tokyo", GH_PROMPT_DISABLED="1", GIT_TERMINAL_PROMPT="0",
               PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    gh = next((p for p in (shutil.which("gh"), str(Path.home()/".local/bin/gh"),
                           "/opt/homebrew/bin/gh", "/usr/local/bin/gh")
               if p and Path(p).is_file() and os.access(p, os.X_OK)), None)
    if gh:
        env.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="credential.helper",
                   GIT_CONFIG_VALUE_0="", GIT_CONFIG_KEY_1="credential.https://github.com.helper",
                   GIT_CONFIG_VALUE_1="!" + shlex.quote(gh) + " auth git-credential")
    return env


def confirmed_brand(row):
    return isinstance(row.get("product_count"), int) and row["product_count"] > 0


def assert_pilot(out, day):
    summary = json.loads((out/"latest.json").read_text(encoding="utf-8"))
    if summary.get("observed_date") != day:
        raise ValueError("Local scan did not write today's receipt")
    counts = {row.get("brand_id"): row["product_count"] for row in summary.get("brands", [])
              if row.get("brand_id") in PILOT and confirmed_brand(row)}
    if not counts:
        raise ValueError("No official product confirmed for either pilot brand")
    if summary.get("publication_status") != "PUBLISH_HOLD":
        raise ValueError("Pilot publication guard changed")
    return counts


def setup_git(root, folder, env, log, mode):
    def git(*args, read=False, at=None):
        return execute(["/usr/bin/git", *args], at or folder, env, log, capture=read)

    seed = root/"source"
    if not (seed/".git").is_dir():
        git("init", str(seed))
    if mode == "daily":
        branch_schedule_guard(lambda *a, **k: git(*a, at=seed, **k))
    with log.open("ab") as handle:
        have_pin = subprocess.run(["/usr/bin/git", "cat-file", "-e", PIN+"^{commit}"],
                                  cwd=seed, env=env, stdout=handle, stderr=handle).returncode == 0
    if not have_pin:
        git("fetch", "--no-tags", "--depth=1", ORIGIN, PIN, at=seed)
    git("update-ref", "refs/heads/collector", PIN, at=seed)
    git("symbolic-ref", "HEAD", "refs/heads/collector", at=seed)
    checkout, staging = folder/"checkout", folder/"staging.git"
    git("clone", "--no-hardlinks", "--no-tags", "file://"+str(seed), str(checkout))
    git("init", "--bare", str(staging))
    git("fetch", "--no-tags", "--depth=1", ORIGIN, f"{FEED}:{FEED}", at=staging)
    initial = git("rev-parse", FEED, read=True, at=staging).decode().strip()
    git("remote", "set-url", "origin", str(staging), at=checkout)
    git("config", "receive.shallowUpdate", "true", at=staging)
    git("config", "user.name", "Knit Compass M1 Collector", at=checkout)
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com", at=checkout)
    return git, checkout, staging, initial


def process_run(root, folder, mode, receipt, log):
    env = git_environment()
    git, checkout, staging, initial = setup_git(root, folder, env, log, mode)
    day = receipt["date"]
    ready = folder/"observations"

    def python(script, *args, allowed=(0,)):
        return execute([sys.executable, "-B", str(checkout/"scripts"/script), *map(str, args)],
                       checkout, env, log, allowed=allowed)

    def helper(code, *args):
        return execute([sys.executable, "-B", "-c", code, *map(str, args)], checkout,
                       dict(env, PYTHONPATH=str(checkout/"scripts")), log)

    def blob(commit, path, at):
        return git("show", f"{commit}:{DIRECT}/{path}", read=True, at=at)

    initial_manifest = json.loads(blob(initial, MANIFEST, staging))
    initial_day = initial_manifest["observation_date"]
    initial_count = int(initial_manifest["cumulative_unique_product_count"])
    if initial_day > day:
        raise ValueError("Feed contains a future observation; refusing to overwrite")
    if initial_day == day and mode != "pilot":
        receipt.update(status="ALREADY_OBSERVED_TODAY", remote_commit=initial)
        return

    # Call only the existing strict Git-feed recovery path. Actions artifacts are never queried.
    helper("from pathlib import Path\n"
           "from tempfile import TemporaryDirectory\n"
           "import restore_brand64_valid_state as s\n"
           "with TemporaryDirectory() as d:\n"
           "    if not s.try_flash(Path(d)) or not s.validate_candidate(s.ROOT, 'macos-source'):\n"
           "        raise SystemExit('No strict-valid durable baseline')\n")

    if mode in ("pilot", "first-run"):
        pilot = folder/"pilot"
        shutil.copytree(checkout/DIRECT, pilot)
        brand_args = [arg for brand in PILOT for arg in ("--brand", brand)]
        python("run_brand64_free_direct_scan.py", "--output-root", pilot, "--stage", "flash",
               "--budget-seconds", 70, "--max-pages", 2, *brand_args)
        receipt["pilot_products"] = assert_pilot(pilot, day)
        if mode == "pilot":
            receipt["status"] = "PILOT_PASS_NO_PRODUCTION_WRITE"
            return

    shutil.copytree(checkout/DIRECT, ready)
    limits = (
        ("flash", "--budget-seconds", 180, "--max-pages", 2),
        ("retry", "--budget-seconds", 240, "--max-pages", 4),
        ("deep", "--budget-seconds", 180, "--detail-limit", 64),
    )
    for stage, *args in limits:
        python("run_brand64_free_direct_scan.py", "--output-root", ready, "--stage", stage, *args)
    coverage_rc = python("run_brand64_free_direct_scan.py", "--output-root", ready,
                         "--stage", "check", allowed=(0, 3))
    latest = json.loads((ready/"latest.json").read_text(encoding="utf-8"))
    if (latest.get("observed_date") != day or not int(latest.get("product_observed_brand_count") or 0)
            or latest.get("publication_status") != "PUBLISH_HOLD"):
        raise ValueError("No independently reviewable product observation")

    # Existing publishing steps are directed at the private local git mirror.
    # Only the final verified generation is pushed to the real branch.
    python("publish_brand64_flash_feed.py", "--output-root", ready)
    python("brand64_daily_pipeline_binding.py", "create-publish", "--root", ready, "--date", day,
           "--collection-run-id", receipt["run_id"], "--collection-run-attempt", "1",
           "--collector-source-sha", PIN)
    helper("import json, sys\n"
           "from pathlib import Path\n"
           "import publish_brand64_md_baseline_index as s\n"
           "s.DIRECT=Path(sys.argv[1])\n"
           "b=json.loads((s.DIRECT/'snapshot-binding.json').read_text())\n"
           "print(json.dumps(s.publish_index(b, expected_run_id=sys.argv[2])))\n", ready, receipt["run_id"])
    python("brand64_daily_pipeline_binding.py", "verify", "--root", ready, "--date", day,
           "--expected-collection-run-id", receipt["run_id"])
    python("check_brand64_canonical_freshness.py", "--root", ready, "--max-age-days", 0)
    manifest = json.loads((ready/MANIFEST).read_text(encoding="utf-8"))
    count = int(manifest["cumulative_unique_product_count"])
    if count < initial_count:
        raise ValueError(f"Cumulative product count would drop: {initial_count} -> {count}")

    staged_head = git("rev-parse", FEED, at=staging, read=True).decode().strip()
    git("fetch", "--depth=4", "origin", FEED, at=checkout)
    if git("rev-parse", "FETCH_HEAD", at=checkout, read=True).decode().strip() != staged_head:
        raise ValueError("Local staging changed")
    names = ("latest.json", "feed.json", MANIFEST, "snapshot-binding.json", "md-baseline-index.json")
    for path in names:
        if (ready/path).read_bytes() != blob(staged_head, path, checkout):
            raise ValueError("Local publication is not the verified candidate: " + path)
    live = git("ls-remote", "--exit-code", ORIGIN, FEED, at=checkout, read=True).decode().split()[0]
    if live != initial:
        raise RuntimeError("Feed changed concurrently. No remote write attempted.")
    git("push", ORIGIN, f"{staged_head}:{FEED}", at=checkout)
    receipt.update(status="PUSHED_READBACK_PENDING", remote_commit=staged_head)
    git("fetch", "--depth=1", ORIGIN, FEED, at=checkout)
    readback_head = git("rev-parse", "FETCH_HEAD", at=checkout, read=True).decode().strip()
    if readback_head != staged_head or any(
            (ready/path).read_bytes() != blob(readback_head, path, checkout) for path in names):
        raise ValueError("Independent remote feed readback did not match")
    receipt.update(status="REMOTE_FEED_READBACK_PASS",
                   date=day, product_count=count, coverage_exit=coverage_rc,
                   coverage_status=latest["scan_status"],
                   manifest_sha256=digest((ready/MANIFEST).read_bytes()))


def process_monitor(root, folder, receipt, log):
    env = git_environment()
    git, checkout, staging, head = setup_git(root, folder, env, log, "monitor")
    guard = lambda *argv, read=False: git(*argv, at=checkout, read=read)
    branch_schedule_guard(guard)
    execute([sys.executable, "-B", "-c",
             "from pathlib import Path\n"
             "import restore_brand64_valid_state as s\n"
             "if not s.extract_ref('brand64/flash-feed', Path('freshness-readback')):\n"
             "    raise SystemExit('No canonical feed in Git')\n"], checkout,
            dict(env, PYTHONPATH=str(checkout/"scripts")), log)
    manifest = json.loads((checkout/"freshness-readback"/MANIFEST).read_text(encoding="utf-8"))
    receipt.update(remote_commit=head, observation_date=manifest["observation_date"],
                   product_count=manifest["cumulative_unique_product_count"])
    execute([sys.executable, "-B", str(checkout/"scripts/check_brand64_canonical_freshness.py"),
             "--root", str(checkout/"freshness-readback"), "--max-age-days", "1"], checkout, env, log)
    daily_receipts = [json.loads(p.read_text(encoding="utf-8"))
                      for p in (root/"runs").glob("m1-"+receipt["date"].replace("-", "")+"*/receipt.json")]
    verified_today = any(r.get("date") == receipt["date"] and
                         r.get("status") == "REMOTE_FEED_READBACK_PASS" for r in daily_receipts)
    receipt.update(status="FRESH_CANONICAL_SNAPSHOT", m1_collection_verified_today=verified_today)


def install(root):
    launcher = root/"brand64_macos.py"
    if Path(__file__).resolve() != launcher.resolve():
        raise ValueError("Install must be run from the permanent runtime directory")
    evidence = list(root.glob("runs/*/receipt.json"))
    if not any(json.loads(p.read_text(encoding="utf-8")).get("status") ==
               "REMOTE_FEED_READBACK_PASS" for p in evidence):
        raise ValueError("No verified M1 publication receipt; scheduled job not installed")
    launch_dir = Path.home()/"Library/LaunchAgents"
    launch_dir.mkdir(parents=True, exist_ok=True)
    domain = "gui/"+str(os.getuid())
    for label, mode, hour, minute in ((LABEL, "daily", 5, 30),
                                      (WATCH_LABEL, "monitor", 6, 40)):
        plist = launch_dir/(label+".plist")
        tmp = plist.with_suffix(".tmp")
        content = dict(Label=label, ProgramArguments=[sys.executable, "-B", str(launcher), "--"+mode],
                       WorkingDirectory=str(root), StartCalendarInterval=dict(Hour=hour, Minute=minute),
                       StandardOutPath=str(root/(mode+".out.log")),
                       StandardErrorPath=str(root/(mode+".err.log")))
        with (root/"install.log").open("ab") as handle:
            subprocess.run(["/bin/launchctl", "bootout", domain+"/"+label], stdout=handle, stderr=handle)
        tmp.write_bytes(plistlib.dumps(content))
        tmp.replace(plist)
        subprocess.run(["/bin/launchctl", "bootstrap", domain, str(plist)], check=True)
        subprocess.run(["/bin/launchctl", "print", domain+"/"+label], stdout=subprocess.DEVNULL, check=True)
        print(f"KC_BRAND64_LAUNCHD_REGISTERED {label} {hour:02}:{minute:02} local time", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    modes = ap.add_mutually_exclusive_group(required=True)
    for mode in ("pilot", "first-run", "daily", "monitor", "install"):
        modes.add_argument("--"+mode, dest="mode", action="store_const", const=mode)
    ap.add_argument("--root", type=Path, default=Path.home()/"Developer/KnitCompassBrand64Runtime")
    args = ap.parse_args()
    if sys.platform != "darwin":
        ap.error("M1 macOS runtime required")
    os.umask(0o077)
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    if args.mode == "install":
        env = git_environment()
        seed = root/"source"
        branch_schedule_guard(lambda *argv, read=False: execute(
            ["/usr/bin/git", *argv], seed, env, root/"install.log", capture=read))
        install(root)
        return 0
    now = dt.datetime.now(JST)
    run_id = now.strftime("m1-%Y%m%dT%H%M%S-")+uuid.uuid4().hex[:8]
    lock_name = "monitor.lock" if args.mode == "monitor" else "run.lock"
    with (root/lock_name).open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("KC_BRAND64_ALREADY_RUNNING", file=sys.stderr)
            return 75
        folder = root/("monitor" if args.mode == "monitor" else "runs")/run_id
        folder.mkdir(parents=True)
        receipt_path = folder/"receipt.json"
        receipt = dict(run_id=run_id, date=str(now.date()), mode=args.mode,
                       status="STARTED", source_sha=PIN, evidence_path=str(folder))
        emit(receipt_path, receipt)
        try:
            if args.mode == "monitor":
                process_monitor(root, folder, receipt, folder/"run.log")
            else:
                process_run(root, folder, args.mode, receipt, folder/"run.log")
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
            if receipt["status"] != "PUSHED_READBACK_PENDING":
                receipt["status"] = "FAILED_OR_HELD"
            receipt["error"] = str(error)
            return 1
        finally:
            receipt["finished_jst"] = dt.datetime.now(JST).isoformat(timespec="seconds")
            emit(receipt_path, receipt)
            if receipt["status"] in {"PILOT_PASS_NO_PRODUCTION_WRITE",
                                    "REMOTE_FEED_READBACK_PASS", "ALREADY_OBSERVED_TODAY",
                                    "FRESH_CANONICAL_SNAPSHOT"}:
                for path in (folder/"checkout", folder/"staging.git"):
                    if path.is_dir():
                        shutil.rmtree(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
