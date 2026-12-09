"""Run the same labeled cases against a frozen document corpus."""
import argparse
import hashlib
import json
import sys
from contextlib import closing
from pathlib import Path
from statistics import median
from time import perf_counter

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from documents import DEFAULT_DB, get_document, open_db, search_documents
from trigram_index import DEFAULT_ENGINE, SUPPORTED_ENGINES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--cases", type=Path, default=HERE / "cases.json")
    parser.add_argument("--engine", choices=SUPPORTED_ENGINES, default=DEFAULT_ENGINE)
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text(encoding="utf-8-sig"))
    with closing(open_db(args.db)) as db:
        corpus = [list(row) for row in db.execute("SELECT * FROM documents ORDER BY id")]
        details = []
        for name, params, expected in cases:
            start = perf_counter()
            results = search_documents(db, **params, limit=10, engine=args.engine)
            elapsed = (perf_counter() - start) * 1000
            ranks = [i for i, row in enumerate(results, 1) if row["id"] in expected]
            citations = 0
            for row in results:
                document = get_document(db, row["id"])
                if document and all(document[k] and document[k] == row[k] for k in ("published", "url")):
                    citations += 1
            details.append(dict(question=name, expected=expected, found=[r["id"] for r in results],
                                rank=min(ranks, default=None), citation_matches=citations, ms=round(elapsed, 3)))
    positive = [d for d in details if d["expected"]]
    negative = [d for d in details if not d["expected"]]
    def metrics_at(k):
        hits = [len(set(d["found"][:k]) & set(d["expected"])) for d in positive]
        return dict(hit=sum(h > 0 for h in hits),
                    macro_recall=round(sum(h / len(d["expected"]) for h, d in zip(hits, positive))
                                       / len(positive), 6),
                    micro_recall=round(sum(hits) / sum(len(d["expected"]) for d in positive), 6))

    report = dict(engine=args.engine, metrics={f"at_{k}": metrics_at(k) for k in (1, 3, 5, 10)},
                  mrr_at_10=round(sum(1 / d["rank"] for d in positive if d["rank"]) / len(positive), 6),
                  documents=len(corpus), corpus_sha256=hashlib.sha256(json.dumps(corpus).encode()).hexdigest(),
                  cases_sha256=hashlib.sha256(json.dumps(cases).encode()).hexdigest(),
                  hit_at_5=sum(d["rank"] is not None and d["rank"] <= 5 for d in positive),
                  hit_at_1=sum(d["rank"] == 1 for d in positive),
                  positive_cases=len(positive),
                  empty_correct=sum(not d["found"] for d in negative), negative_cases=len(negative),
                  citation_match_count=sum(d["citation_matches"] for d in details),
                  retrieved_count=sum(len(d["found"]) for d in details),
                  median_search_ms=median(d["ms"] for d in details), details=details)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print({k:v for k,v in report.items() if k != "details"})


if __name__ == "__main__":
    main()
