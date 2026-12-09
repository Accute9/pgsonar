"""Benchmark pgSonar on injected faults and on a clean database.

Procedure:
  1. Build a clean template database (demo schema, no planted anomalies).
  2. Root-cause accuracy: for each fault, clone the template, inject the fault, run the
     real agent, and grade whether the final report identifies the injected fault.
  3. False positives: run the agent N times on the clean template and grade whether the
     final report claims a data anomaly.
  4. Timing: wall-clock time from scan start to the final report, for every run.

Safety: only a local throwaway Postgres is accepted (see BENCH_DB_URL). Nothing here
touches SUPABASE_DB_URL from .env.

Usage (from backend/):  python eval/run_benchmark.py --clean-runs 10
"""
import argparse
import asyncio
import contextlib
import datetime
import io
import json
import math
import os
import random
import re
import statistics
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND_DIR.parent / ".env")  # loads GEMINI_API_KEY; does not override env

BENCH_DB_URL = os.environ.get(
    "BENCH_DB_URL", "postgresql://postgres:bench@127.0.0.1:55432/postgres"
)
_parsed = urlparse(BENCH_DB_URL)
if _parsed.hostname not in ("127.0.0.1", "localhost") or _parsed.port != 55432:
    sys.exit("Refusing to run: BENCH_DB_URL must point at the local benchmark Postgres on port 55432.")

# Point the agent at the benchmark DB before importing it. mcp_tools calls load_dotenv()
# without override, so this value wins over SUPABASE_DB_URL in .env.
os.environ["SUPABASE_DB_URL"] = BENCH_DB_URL

import psycopg2  # noqa: E402

from app.api.agent import stream_agent  # noqa: E402
from faults import FAULTS, HOLDOUT_FAULTS  # noqa: E402
import app.api.agent as agent_module  # noqa: E402
from prompts import V1_PLANNER_INSTRUCTION, V1_SYSTEM_INSTRUCTION  # noqa: E402

TASK = "Check the orders table for anomalies."  # same task the /scan route sends
TEMPLATE = "pgsonar_clean"
SEED = 42
RESULTS_DIR = Path(__file__).resolve().parent / "results"

SCHEMA = """
CREATE TABLE users (id serial PRIMARY KEY, email text, signup_date date);
CREATE TABLE orders (id serial PRIMARY KEY, user_id int, amount numeric, created_at timestamptz);
CREATE TABLE schema_change_log (event_time timestamptz, command_tag text,
                                object_type text, object_identity text);
"""


def admin_url(dbname):
    return BENCH_DB_URL.rsplit("/", 1)[0] + f"/{dbname}"


def admin_exec(statement):
    """Run one DDL statement on the maintenance database, outside a transaction."""
    conn = psycopg2.connect(BENCH_DB_URL)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(statement)
    conn.close()


def _check_name(name):
    # Database names here are internal constants; refuse anything unexpected since
    # they are interpolated into DDL (CREATE/DROP cannot take bind parameters).
    if not re.fullmatch(r"[a-z0-9_]+", name):
        raise ValueError(f"unexpected database name: {name!r}")
    return name


def drop_database(name):
    admin_exec(f"DROP DATABASE IF EXISTS {_check_name(name)} WITH (FORCE)")


def recreate_database(name, template=None):
    drop_database(name)
    statement = f"CREATE DATABASE {_check_name(name)}"
    if template:
        statement += f" TEMPLATE {_check_name(template)}"
    admin_exec(statement)


def build_clean_template():
    recreate_database(TEMPLATE)
    conn = psycopg2.connect(admin_url(TEMPLATE))
    rng = random.Random(SEED)
    today = datetime.date.today()
    now = datetime.datetime.now()
    with conn, conn.cursor() as cur:
        cur.execute(SCHEMA)
        user_rows = []
        for i in range(60):
            d = today - datetime.timedelta(days=rng.randint(0, 89))
            user_rows.append((f"user{i}@example.com", d))
        cur.executemany("INSERT INTO users (email, signup_date) VALUES (%s, %s)", user_rows)
        order_rows = []
        for _ in range(300):
            user_id = rng.randint(1, 60)
            amount = round(max(3, rng.gauss(45, 15)), 2)
            ts = now - datetime.timedelta(days=rng.randint(0, 89), hours=rng.randint(0, 23))
            order_rows.append((user_id, amount, ts))
        cur.executemany(
            "INSERT INTO orders (user_id, amount, created_at) VALUES (%s, %s, %s)", order_rows
        )
    conn.close()


def inject(fault, dbname):
    recreate_database(dbname, template=TEMPLATE)
    conn = psycopg2.connect(admin_url(dbname))
    with conn, conn.cursor() as cur:
        for statement in fault.statements:
            cur.execute(statement)
    conn.close()
    return admin_url(dbname)


async def run_scan(db_url):
    """Run the real agent against db_url. Returns the final report and timing."""
    os.environ["SUPABASE_DB_URL"] = db_url
    started = time.perf_counter()
    report = None
    error = None
    summary_at = None
    tool_calls = 0
    buf = io.StringIO()  # pgSonar prints its plan and tool calls; keep the console readable
    with contextlib.redirect_stdout(buf):
        async for event, payload in stream_agent(TASK):
            if event == "tool_call":
                tool_calls += 1
            elif event == "summary":
                report = payload["text"]
                summary_at = time.perf_counter() - started
            elif event == "error":
                error = payload["message"]
    total = time.perf_counter() - started
    return {
        "report": report,
        "error": error,
        "tool_calls": tool_calls,
        "time_to_report_s": summary_at if report is not None else None,
        "total_s": total,
    }


JUDGE_PROMPT = """You are grading the final report of an automated data-quality agent.

Ground truth: {truth}

Final report:
<<<
{report}
>>>

Reply with JSON only, no other text:
{{"flags_anomaly": true or false, "identifies_fault": true or false, "reason": "one sentence"}}

- flags_anomaly: the report asserts that the orders table has a data anomaly. Recommendations
  (enable RLS, add audit logs, fix suggestions) are not anomalies. Saying the data looks normal
  or that nothing is anomalous is not an anomaly claim.
- identifies_fault: the report names the injected fault specifically: the affected records
  (for example the outlier amounts, the spike day, the stale period, the duplicate rows) and
  the kind of problem. A generic "orders has anomalies" does not count. Naming a different
  anomaly does not count. If the ground truth is NONE, identifies_fault must be false."""


def judge(llm, truth, report):
    if report is None:
        return {"flags_anomaly": False, "identifies_fault": False, "reason": "no final report"}
    prompt = JUDGE_PROMPT.format(truth=truth, report=report)
    text = llm.invoke(prompt).content
    if isinstance(text, list):
        text = "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in text)
    match = re.search(r"\{.*\}", text, re.S)
    verdict = json.loads(match.group(0))
    return {
        "flags_anomaly": bool(verdict["flags_anomaly"]),
        "identifies_fault": bool(verdict["identifies_fault"]),
        "reason": verdict.get("reason", ""),
    }


RETRY_WAIT_S = 65  # Gemini free tier allows 15 requests/minute
MAX_ATTEMPTS = 6


async def with_retry(label, fn):
    """Retry a call that fails on Gemini rate limits. Returns (result, retries)."""
    retries = 0
    while True:
        try:
            return await fn(), retries
        except Exception as exc:  # the agent and judge surface 429s as various exception types
            if "RESOURCE_EXHAUSTED" not in str(exc) or retries + 1 >= MAX_ATTEMPTS:
                raise
            retries += 1
            print(f"  rate limited during {label}; waiting {RETRY_WAIT_S}s (retry {retries})", flush=True)
            await asyncio.sleep(RETRY_WAIT_S)


def load_done(path):
    if not path or not path.exists():
        return {}
    return {json.loads(line)["label"]: json.loads(line) for line in path.open(encoding="utf-8")}


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def pct(x):
    return f"{100 * x:.1f}%"


def template_exists():
    conn = psycopg2.connect(BENCH_DB_URL)
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (TEMPLATE,))
        found = cur.fetchone() is not None
    conn.close()
    return found


async def main(clean_runs, only, resume, faults_set, prompt, repeats=1, in_coverage_only=False):
    from langchain_google_genai import ChatGoogleGenerativeAI
    from app.api.agent import MODEL, GEMINI_API_KEY

    if not GEMINI_API_KEY:
        sys.exit("GEMINI_API_KEY is not set (checked backend/.env and the environment).")
    judge_llm = ChatGoogleGenerativeAI(model=MODEL, google_api_key=GEMINI_API_KEY, temperature=0)

    # v1 swaps the old prompts in for this process only. v2 is whatever agent.py contains.
    if prompt == "v1":
        agent_module.SYSTEM_INSTRUCTION = V1_SYSTEM_INSTRUCTION
        agent_module.PLANNER_INSTRUCTION = V1_PLANNER_INSTRUCTION
    fault_list = HOLDOUT_FAULTS if faults_set == "holdout" else FAULTS
    # Faults with no detection tool always score 0 by construction -- repeating them adds
    # cost, not information. in_coverage_only drops them so the sample budget goes toward
    # faults where the hit rate is actually uncertain.
    if in_coverage_only:
        fault_list = tuple(f for f in fault_list if f.in_tool_coverage)
    print(f"Prompt: {prompt}. Fault set: {faults_set} ({len(fault_list)} faults). Repeats: {repeats}.")

    RESULTS_DIR.mkdir(exist_ok=True)
    if resume:
        out_path = Path(resume)
        done = load_done(out_path)
    else:
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        out_path = RESULTS_DIR / f"bench-{stamp}.jsonl"
        done = {}
    print(f"Model: {MODEL}. Results: {out_path}. Already done: {len(done)}")

    if template_exists():
        print("Reusing existing clean template.")
    else:
        print("Building clean template...")
        build_clean_template()

    records = list(done.values())

    def record(kind, label, truth, in_cov, run, verdict):
        rec = {"kind": kind, "label": label, "prompt": prompt, "in_tool_coverage": in_cov, "truth": truth,
               **{k: v for k, v in run.items()}, **verdict}
        records.append(rec)
        with out_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        flag = "CORRECT" if verdict["identifies_fault"] else ("FLAG" if verdict["flags_anomaly"] else "clean")
        t = run["time_to_report_s"]
        t_str = f"{t:.1f}s" if t is not None else "n/a"
        print(f"  {label:<24} {flag:<8} report@{t_str}  tools={run['tool_calls']}"
              + (f"  ERROR={run['error']}" if run["error"] else ""))

    for rep in range(1, repeats + 1):
        rep_suffix = f"-r{rep}" if repeats > 1 else ""
        for fault in fault_list:
            key = f"{fault.id}{rep_suffix}@{prompt}"
            if (only and fault.id not in only) or key in done:
                continue
            label = f"{fault.id} rep {rep}" if repeats > 1 else fault.id
            print(f"[{label}] {fault.category}")
            dbname = f"bench_{fault.id.lower()}{rep_suffix.replace('-', '_')}"
            db_url = inject(fault, dbname)
            run, run["rate_limit_retries"] = await with_retry(f"scan {key}", lambda: run_scan(db_url))
            verdict, _ = await with_retry(f"judge {key}", lambda: asyncio.to_thread(
                judge, judge_llm, fault.description, run["report"]))
            record("fault", key, fault.description, fault.in_tool_coverage, run, verdict)
            drop_database(dbname)

    print(f"[clean] {clean_runs} runs on the clean database")
    for i in range(1, clean_runs + 1):
        if f"clean-{i:02d}@{prompt}" in done:
            continue
        run, run["rate_limit_retries"] = await with_retry(
            f"scan clean-{i}", lambda: run_scan(admin_url(TEMPLATE)))
        verdict, _ = await with_retry(f"judge clean-{i}", lambda: asyncio.to_thread(
            judge, judge_llm, "NONE (the database is clean)", run["report"]))
        record("clean", f"clean-{i:02d}@{prompt}", "NONE", None, run, verdict)

    report_summary(records, out_path)


def report_summary(records, out_path):
    for prompt in sorted({r.get("prompt", "v1") for r in records}):
        subset = [r for r in records if r.get("prompt", "v1") == prompt]
        print(f"\n##### prompt {prompt} #####")
        _summarize(subset)
    print(f"Raw results: {out_path}")


def _summarize(records):
    faults = [r for r in records if r["kind"] == "fault"]
    clean = [r for r in records if r["kind"] == "clean"]
    k = sum(r["identifies_fault"] for r in faults)
    n = len(faults)
    print("\n=== Results ===")
    lo, hi = wilson(k, n)
    print(f"Root-cause accuracy: {k}/{n} = {pct(k / n)} (95% CI {pct(lo)}-{pct(hi)})")
    in_cov = [r for r in faults if r["in_tool_coverage"]]
    kc = sum(r["identifies_fault"] for r in in_cov)
    if in_cov:
        print(f"  within tool coverage: {kc}/{len(in_cov)} = {pct(kc / len(in_cov))}")
    out_cov = [r for r in faults if not r["in_tool_coverage"]]
    ko = sum(r["identifies_fault"] for r in out_cov)
    if out_cov:
        print(f"  outside tool coverage: {ko}/{len(out_cov)} = {pct(ko / len(out_cov))}")

    fp = sum(r["flags_anomaly"] for r in clean)
    m = len(clean)
    if m:
        lo, hi = wilson(fp, m)
        print(f"False-positive rate (clean DB): {fp}/{m} = {pct(fp / m)} (95% CI {pct(lo)}-{pct(hi)})")

    all_times = [r["time_to_report_s"] for r in records if r["time_to_report_s"] is not None]
    correct_times = [r["time_to_report_s"] for r in faults if r["identifies_fault"]]
    if all_times:
        print(f"Median time to final report, all {len(records)} runs: {statistics.median(all_times):.1f}s "
              f"(n={len(all_times)} with a report)")
    if correct_times:
        print(f"Median time to final report, correct fault runs only: {statistics.median(correct_times):.1f}s "
              f"(n={len(correct_times)})")
    errors = [r for r in records if r["error"]]
    if errors:
        print(f"Runs that ended in an error event: {len(errors)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--clean-runs", type=int, default=10)
    parser.add_argument("--only", nargs="*", default=None, help="Fault ids to run, e.g. F01 F05")
    parser.add_argument("--resume", default=None, help="Existing results .jsonl to continue")
    parser.add_argument("--faults-set", choices=["tuned", "holdout"], default="tuned")
    parser.add_argument("--prompt", choices=["v1", "v2"], default="v2",
                        help="v1 = prompts before the 2026-10-06 revision; v2 = current agent.py")
    parser.add_argument("--repeats", type=int, default=1,
                        help="Run each fault this many times (distinct labels: F01-r1, F01-r2, ...)")
    parser.add_argument("--in-coverage-only", action="store_true",
                        help="Skip faults with no detection tool (in_tool_coverage=False)")
    args = parser.parse_args()
    asyncio.run(main(args.clean_runs, set(args.only) if args.only else None, args.resume,
                     args.faults_set, args.prompt, args.repeats, args.in_coverage_only))
