"""Evaluate real Agent answers against local citations and explicit evidence cues."""
import argparse
import json
import re
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from agent import BASE_URL, KEY_FILE, MODEL, ask
from documents import DEFAULT_DB, get_document, open_db
from trigram_index import SUPPORTED_ENGINES

URL = re.compile(r"https?://[^\s<>\])）。，、]+")


def canonical(url):
    parts = urlsplit(url)
    # Keep identifying query parameters on shared detail endpoints.
    if parts.path.endswith("/detail"):
        return parts.netloc, parts.path, parts.query
    return parts.netloc, parts.path


def checks_for(db, case, answer, trace):
    expected = set(case["documents"])
    retrieved, opened = set(), set()
    for event in trace["events"]:
        if event.get("name") == "search_documents":
            retrieved.update(event.get("document_ids", []))
        if event.get("name") == "get_document":
            opened.update(event.get("document_ids", []))
    links = {canonical(url) for url in URL.findall(answer)}
    allowed = set()
    for doc_id in expected:
        doc = get_document(db, doc_id)
        allowed.update(canonical(doc[k]) for k in ("url", "pdf_url") if doc[k])
    cues = [any(re.sub(r"\s+", "", term) in re.sub(r"\s+", "", answer) for term in variants)
            for variants in case["signals"]]
    searched = any(e.get("name") == "search_documents" and "error" not in e for e in trace["events"])
    return dict(search=searched, retrieved=bool(retrieved & expected) if expected else not retrieved,
                opened=bool(opened & expected) if expected else not opened,
                citation=bool(links & allowed) and links <= allowed if expected else not links,
                signals=all(cues), signal_checks=cues)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--engine", choices=SUPPORTED_ENGINES, default="bm25")
    p.add_argument("--db", type=Path, default=DEFAULT_DB)
    p.add_argument("--model", default=MODEL)
    p.add_argument("--base-url", default=BASE_URL)
    p.add_argument("--log", type=Path)
    args = p.parse_args()
    key = KEY_FILE.read_text(encoding="utf-8-sig").strip()
    if not key:
        p.error("Qwen key is empty")
    cases = json.loads((HERE / "e2e_cases.json").read_text(encoding="utf-8-sig"))
    results = []
    with closing(open_db(args.db)) as db:
        for case in cases:
            try:
                reply, trace = ask(db, case["question"], key, args.base_url, args.model, args.engine,
                                   args.log or args.db.with_name("agent_calls.jsonl"))
                checks = checks_for(db, case, reply, trace)
                passed = all(v for k, v in checks.items() if k != "signal_checks")
                row = dict(id=case["id"], passed=passed, checks=checks, answer=reply,
                           run_id=trace["run_id"], elapsed_ms=trace["elapsed_ms"],
                           token_totals=trace["token_totals"])
            except Exception as exc:
                row = dict(id=case["id"], passed=False, error=type(exc).__name__, detail=str(exc))
            results.append(row)
            print(row["id"], row["passed"], flush=True)
            report = dict(model=args.model, engine=args.engine, completed=len(results),
                          passed=sum(r["passed"] for r in results), results=results)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return int(not all(row["passed"] for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
