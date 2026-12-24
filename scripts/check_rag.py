"""Проверка поиска без LLM на вопросах из evals/rag.jsonl."""

import sys

from evals.runner import load_dataset
from src.database import PROJECT_ROOT
from src.rag import search_documents


def main() -> int:
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    cases = load_dataset(PROJECT_ROOT / "evals" / "rag.jsonl")
    hit_count = 0
    reciprocal_ranks = []
    recalls = []
    full_coverage = 0
    found_total = 0
    expected_total = 0

    for case in cases:
        for turn in case["turns"]:
            query = turn["user"]
            results = search_documents(query)
            expected = {
                (source["path"], source["section"])
                for source in turn["expected"]["answer"]["sources"]
            }
            if not expected:
                raise ValueError(f"{case['id']}: отсутствуют эталонные разделы.")

            retrieved = [(item["path"], item["section"]) for item in results]
            relevant_ranks = [rank for rank, item in enumerate(retrieved, 1) if item in expected]
            found = len(set(retrieved) & expected)
            hit = int(found > 0)
            reciprocal_rank = 1 / relevant_ranks[0] if relevant_ranks else 0.0
            recall = found / len(expected)

            hit_count += hit
            reciprocal_ranks.append(reciprocal_rank)
            recalls.append(recall)
            full_coverage += int(found == len(expected))
            found_total += found
            expected_total += len(expected)

            print(f"{case['id']}: {query}")
            for rank, (path, section) in enumerate(retrieved, 1):
                marker = " [релевантный]" if (path, section) in expected else ""
                print(f"  {rank}. {path} - {section}{marker}")
            print(f"  Hit@3: {hit}, RR: {reciprocal_rank:.3f}, полнота: {found}/{len(expected)}")

    count = len(recalls)
    print(f"\nHit@3: {hit_count / count:.3f} ({hit_count}/{count})")
    print(f"MRR@3: {sum(reciprocal_ranks) / count:.3f}")
    print(f"Recall@3: {sum(recalls) / count:.3f} (средняя полнота)")
    print(f"Эталонных разделов найдено: {found_total}/{expected_total}")
    print(f"Полное покрытие: {full_coverage}/{count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

