"""Exhaustive checks of the r5 rules in design/storage-layer-boundaries-design.md.

Every scenario is explored under the r5 rules and must have no counterexample.
Every scenario tied to a rule is explored again with only that rule switched
off and must produce a counterexample, so the model is shown to be able to
find the failure the rule prevents.
"""

import unittest

from storage_boundaries_model import R5_RULES, SCENARIOS, explore


class R5Rules(unittest.TestCase):
    def test_no_counterexample_under_r5_rules(self):
        for name, scenario in SCENARIOS.items():
            with self.subTest(scenario=name):
                states, trace, msg = explore(scenario, R5_RULES)
                self.assertIsNone(trace, "%s: %s\n%s" % (name, msg, "\n".join(trace or [])))
                self.assertGreater(states, 1)

    def test_each_rule_is_needed(self):
        for name, scenario in SCENARIOS.items():
            rule = scenario["rule"]
            if not rule:
                continue
            with self.subTest(scenario=name, rule=rule):
                rules = dict(R5_RULES, **{rule: False})
                _, trace, msg = explore(scenario, rules)
                self.assertIsNotNone(trace, "%s without %s found nothing" % (name, rule))


if __name__ == "__main__":
    unittest.main()
