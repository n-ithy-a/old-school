"""Load private benchmark inputs and resolve labels to revealed evidence."""
from dataclasses import dataclass
import json
from pathlib import Path

from app.engines.answer import AskRequest
from app.retrieval.hybrid import words


ANALOGIES = {"forgotten_analogous_solution", "recurring_problem"}
ALERTS = {
    "broken_assumption": "decision_at_risk",
    "cascading_assumption_break": "decision_at_risk",
    "re_debated_decision": "re_debate",
    "contradiction": "contradiction",
    "stale_document": "stale_document",
    "forgotten_commitment": "overdue_commitment",
    "knowledge_at_risk": "knowledge_at_risk",
}


@dataclass(frozen=True)
class Reveal:
    artifact_id: str
    files: tuple[str, ...]
    quote: str
    fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class Target:
    title: str
    evidence: tuple[Reveal, ...]


@dataclass(frozen=True)
class Case:
    id: str
    kind: str
    request: AskRequest
    targets: tuple[Target, ...] = ()
    anchor: tuple[Reveal, ...] = ()
    analogy_control: bool = False
    report: str | None = None


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def normalized(text: str) -> str:
    return " ".join(words(text))


def source_path(path: str) -> str:
    return path.replace("\\", "/").removeprefix("./").removeprefix("dataset/").removeprefix("artifacts/")


def _overlaps(left: str, right: str) -> bool:
    short, long = sorted((words(left), words(right)), key=len)
    if not short:
        return False
    if len(short) < 5:
        return " ".join(short) == " ".join(long) or (
            len(short) >= 2 and f" {' '.join(short)} " in f" {' '.join(long)} "
        )
    size = max(5, (len(short) + 1) // 2)
    phrases = {tuple(short[i:i + size]) for i in range(len(short) - size + 1)}
    return any(tuple(long[i:i + size]) in phrases for i in range(len(long) - size + 1))


def matches(citation: dict, references: tuple[Reveal, ...]) -> bool:
    file = source_path(citation.get("file", ""))
    quote = citation.get("quote", "")
    excerpt = f" {normalized(quote)} "
    return any(file in ref.files and (
        all(f" {field} " in excerpt for field in ref.fields) if ref.fields else _overlaps(quote, ref.quote)
    ) for ref in references)


def _reveal(row: dict) -> Reveal:
    files = row.get("files") or ([row["file"]] if row.get("file") else [])
    if isinstance(files, str):
        files = [files]
    quote = row.get("quote") or ""
    fields = ()
    if row.get("status") == "structured_record":
        record = row.get("record") or row.get("record_content") or quote
        if isinstance(record, dict):
            quote = json.dumps(record, ensure_ascii=False)
            fields = tuple(normalized(f"{key} {value}") for key, value in record.items())
        elif normalized(record):
            fields = (normalized(record),)
    return Reveal(row.get("artifact_id", ""), tuple(source_path(file) for file in files), quote, fields)


class Dataset:
    def __init__(self, root: Path):
        scenarios = read(root / "answer_key" / "scenarios.json")
        self.scenarios = scenarios["scenarios"] if isinstance(scenarios, dict) else scenarios
        raw = read(root / "answer_key" / "revealed_in.json")
        self.revealed = {
            key: tuple(ref for row in entries if (ref := _reveal(row)).files and normalized(ref.quote))
            for key, entries in raw.items()
        }
        # The eval reads answer_key/ only. Alert targets are matched by their cited evidence (see scoring).
        self.titles = {}

    def _collect_titles(self, data, fallback=None):
        if isinstance(data, dict):
            key = data.get("id") or data.get("l1_id") or fallback
            title = next((data[field] for field in ("title", "name", "statement", "decision", "summary")
                          if isinstance(data.get(field), str)), None)
            if key in self.revealed and title:
                self.titles[key] = title
            for child_key, child in data.items():
                self._collect_titles(child, child_key)
        elif isinstance(data, list):
            for child in data:
                self._collect_titles(child)

    def scenarios_for(self, split):
        rows = [row for row in self.scenarios if row["split"] == split]
        if len({row["id"] for row in rows}) != len(rows):
            raise ValueError(f"Duplicate scenario IDs in {split}")
        return rows

    def cases(self, split):
        rows = self.scenarios_for(split)
        cases = [case for row in rows if (case := self._case(row)) is not None]
        return cases, len(rows) - len(cases)

    def _case(self, row):
        kind = row["type"]
        if kind not in ANALOGIES | ALERTS.keys() | {"negative_control"}:
            raise ValueError(f"Unknown scenario type {kind}")
        keys = row.get("key_l1_ids", [])
        specification = row.get("expected_echo_output")
        expected = specification if isinstance(specification, dict) else {}
        target_keys = expected.get("target_ids") or expected.get("decision_ids") or keys[:1]
        trigger_keys = row.get("trigger_ids") or expected.get("trigger_ids") or keys[-1:]
        if kind in ANALOGIES:
            target_keys = [expected["earlier_problem_id"]] if expected.get("earlier_problem_id") else keys[:1]
            trigger_keys = [expected["later_problem_id"]] if expected.get("later_problem_id") else keys[1:2]
        refs = tuple(ref for key in trigger_keys for ref in self.revealed.get(key, ()))
        artifacts = set(row.get("key_artifacts") or [])
        if not refs and artifacts:
            refs = tuple(dict.fromkeys(ref for entries in self.revealed.values()
                                       for ref in entries if ref.artifact_id in artifacts))
        if not refs:
            return None
        targets = tuple(Target(self.titles.get(key, ""), self.revealed[key] if kind in ANALOGIES else refs)
                        for key in target_keys if self.revealed.get(key))
        # Without world/ titles, alert targets are matched by their cited evidence instead (see scoring).
        if kind in ALERTS and (len(targets) != len(target_keys) or not targets):
            return None
        if kind in ANALOGIES and not targets:
            return None
        if row.get("as_of") is not None:
            raise ValueError(f"Use a workspace snapshot for scenario {row['id']}; as_of applies only to questions")
        analogy_control = kind == "negative_control" and row.get("task") == "analogy"
        report = row.get("input") or row.get("report")
        instruction = ("Which earlier incidents used fixes relevant to this new report?" if kind in ANALOGIES or analogy_control else
                       "What organizational alerts does this update warrant? Identify affected records and alert types.")
        return Case(row["id"], kind, AskRequest(question=instruction), targets, refs, analogy_control, report)

    def questions(self, split, path):
        keys = {key for row in self.scenarios_for(split) for key in row.get("key_l1_ids", [])}
        cases = []
        for index, item in enumerate(read(path), 1):
            if item.get("split") != split or item.get("reviewed") is not True:
                continue
            key = item.get("record_id")
            refs = self.revealed.get(key, ())
            abstain = item.get("abstain") is True
            if not abstain and (key not in keys or not refs):
                continue
            cases.append(Case(f"qa-{index}", "qa", AskRequest(question=item["question"], as_of=item.get("as_of")),
                              () if abstain else (Target("", refs),)))
        return cases
