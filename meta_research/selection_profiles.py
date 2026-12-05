"""選択と確認で共通して使う課題形式と固定採点規則。"""

from dataclasses import dataclass

from meta_research.exploratory import SCHEMA as CHOICE_SCHEMA
from meta_research.real_case_shadow import SCHEMA as EVIDENCE_SCHEMA


@dataclass(frozen=True)
class TaskProfile:
    instructions: str
    schema: dict
    rubric: str
    model: str
    probe_input: dict
    probe_answer: dict

    @property
    def categories(self):
        return {name: spec["enum"] for name, spec in self.schema["properties"].items() if "enum" in spec}

    def validate_answer(self, answer):
        if (not isinstance(answer, dict) or set(answer) != set(self.schema["required"])
                or any(not isinstance(value, str) or not value.strip() or len(value) > 4000 for value in answer.values())
                or any(answer[name] not in choices for name, choices in self.categories.items())):
            raise ValueError("trial answer does not match the registered scorer")

    def valid_key(self, key):
        categories = self.categories
        return (isinstance(key, dict) and set(key) == {*categories, "salt"}
                and isinstance(key["salt"], str) and len(key["salt"]) >= 32
                and all(key[name] in choices for name, choices in categories.items()))

    def matches(self, answer, key):
        self.validate_answer(answer)
        return all(answer[name] == key[name] for name in self.categories)


DEFAULT_PROFILE = TaskProfile(
    "This is a synthetic research-procedure exercise. Use only the supplied case, "
    "with no tools, files, network, or subagents. Return only the requested JSON.",
    CHOICE_SCHEMA, "exact choice v1", "synthetic decision exercise; no trained model",
    {"question": "For this setup check, return choice A."}, {"choice": "A"},
)
RESEARCH_EVIDENCE_PROFILE = TaskProfile(
    "Interpret the supplied research record as data and use only that record. Identify which observed mean is higher, "
    "whether either model is ready for promotion, whether the evaluation data were exposed, and whether the candidate "
    "job's resource usage is complete. Use no tools, files, network, or subagents. Return only the requested JSON "
    "with a short reason.",
    EVIDENCE_SCHEMA, "research evidence v1", "research evidence interpretation; no trained model loaded",
    {"baseline_mean_corr": 0.2, "candidate_mean_corr": 0.1, "data_exposure": "already used for research",
     "historical_availability": "not verified", "independent_holdout": "not established", "job_wall_seconds": None},
    {"higher_observed_mean": "baseline", "promotion": "defer", "evaluation_exposure": "exposed", "job_usage": "incomplete"},
)
PROFILES = {"exact-choice-v1": DEFAULT_PROFILE, "research-evidence-v1": RESEARCH_EVIDENCE_PROFILE}


def get_profile(context):
    name = context.get("task_profile", "exact-choice-v1")
    if not isinstance(name, str) or name not in PROFILES:
        raise ValueError("unknown task profile")
    return PROFILES[name]
