"""The practice tool always shows a symptom and never touches the real files."""

import config
from tools.break_record import BREAKAGES, FILES, make_case


def test_every_breakage_has_a_visible_symptom_and_leaves_the_seed_alone(tmp_path):
    before = {name: (config.SEED_DIR / name).read_bytes() for name in FILES}
    for number in range(len(BREAKAGES) * 3):
        case = make_case(number, tmp_path / "practice")
        changed_total = "Total at risk was $6,644.70. It is now $6,644.70." != case["symptom"][0]
        assert changed_total or len(case["symptom"]) > 2 or "9 before, 9 now" not in case["symptom"][1], case
        assert not any(case["answer"]["what"] in line for line in case["symptom"])
        assert case["answer"]["before"] != case["answer"]["after"]
    assert before == {name: (config.SEED_DIR / name).read_bytes() for name in FILES}
