"""Compute shared metrics over the two engines' predictions."""
from collections import defaultdict
from dataclasses import dataclass, field

from app.eval.dataset import ALERTS, ANALOGIES, Case, matches, normalized


@dataclass
class Scores:
    counts: dict = field(default_factory=lambda: defaultdict(lambda: [0, 0]))
    cases: dict = field(default_factory=lambda: defaultdict(int))

    def add(self, kind, name, numerator, denominator=1):
        counts = self.counts[kind, name]
        counts[0] += numerator
        counts[1] += denominator

    def record(self, case: Case, predictions: list[dict], verified: int = 0, *, targeted=False):
        self.cases[case.kind] += 1
        if case.kind == "qa":
            refs = tuple(ref for target in case.targets for ref in target.evidence)
            citations = [cite for row in predictions for cite in row["citations"]]
            self.add("qa", "Citation precision", sum(matches(cite, refs) for cite in citations), len(citations))
            self.add("qa", "Faithfulness", verified, len(predictions))
            self.add("qa", "Abstention accuracy", bool(predictions) == bool(case.targets))
            self.add("qa", "Cited answer rate", bool(case.targets) and any(matches(cite, refs) for cite in citations),
                     bool(case.targets))
            return

        kind = case.kind
        scoped = [row for row in predictions if any(matches(citation, case.anchor) for citation in row["citations"])]
        if kind == "negative_control":
            self.add(kind, "False-alert rate", bool(predictions if targeted or case.analogy_control else scoped))
        elif kind in ANALOGIES:
            ranks = [i for i, row in enumerate(predictions, 1) if row["kind"] == "analogy" and
                     any(matches(citation, case.targets[0].evidence) for citation in row["citations"])]
            rank = min(ranks, default=0)
            self.add(kind, "Recall@1", rank == 1)
            self.add(kind, "Recall@3", 0 < rank <= 3)
            self.add(kind, "Mean reciprocal rank", 1 / rank if rank else 0)
        else:
            expected = {normalized(item.title) or f"target-{index}": item for index, item in enumerate(case.targets)}

            def target_for(row):
                title = normalized(row["title"])
                if title in expected and any(matches(c, expected[title].evidence) for c in row["citations"]):
                    return title
                # No title in the key: an alert hits a target when it cites that target's evidence.
                return next((key for key, item in expected.items() if not item.title
                             and any(matches(c, item.evidence) for c in row["citations"])), None)

            alerts = [row for row in predictions if row["kind"] == ALERTS[kind] and
                      (row in scoped or normalized(row["title"]) in expected or target_for(row))]
            hits = set()
            unmatched = set()
            for row in alerts:
                key = target_for(row)
                if key:
                    hits.add(key)
                else:
                    unmatched.add(normalized(row["title"]))
            true, found, total = len(hits), len(hits) + len(unmatched), len(expected)
            if ALERTS[kind] == "decision_at_risk":
                self.add(kind, "At-risk precision", true, found)
                self.add(kind, "At-risk recall", true, total)
                self.add(kind, "At-risk F1", 2 * true, found + total)
            else:
                self.add(kind, "Detection rate", true, total)

    def report(self):
        return [{"scenario": kind, "metric": metric, "cases": self.cases[kind], "numerator": numerator,
                 "denominator": denominator, "percent": round(100 * numerator / denominator, 2) if denominator else None}
                for (kind, metric), (numerator, denominator) in sorted(self.counts.items())]
