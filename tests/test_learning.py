import tempfile
import unittest
from pathlib import Path

from tools.learning import Brain


class MetaLearningThresholdTest(unittest.TestCase):
    """S3 (learning-prune): optimal_threshold must stop being computed/written."""

    def _read_meta_row(self, brain, agent="MT", context_type="RANGE"):
        conn = brain._get_conn()
        try:
            return conn.execute(
                "SELECT avg_vote_when_wrong, avg_vote_when_right, sample_count, optimal_threshold "
                "FROM agent_meta_learning WHERE agent_id = ? AND context_type = ?",
                (agent, context_type),
            ).fetchone()
        finally:
            conn.close()

    def test_winning_updates_do_not_raise_optimal_threshold(self):
        # Two wins with vote 80 leave avg_vote_when_right (80) above
        # avg_vote_when_wrong (50), which used to trigger the +0.5 bump.
        with tempfile.TemporaryDirectory() as tmp:
            brain = Brain(str(Path(tmp) / "brain.db"))
            brain.update_meta_learning({"MT": 80.0}, 1.0, "RANGE")
            brain.update_meta_learning({"MT": 80.0}, 1.0, "RANGE")
            row = self._read_meta_row(brain)

        # Meta-learning bookkeeping is preserved.
        self.assertEqual(row["sample_count"], 2)
        self.assertAlmostEqual(row["avg_vote_when_right"], 80.0)
        self.assertAlmostEqual(row["avg_vote_when_wrong"], 50.0)
        # The dead field stays at the schema default instead of being recomputed.
        self.assertAlmostEqual(row["optimal_threshold"], 60.0)

    def test_agent_meta_learning_schema_keeps_optimal_threshold_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            brain = Brain(str(Path(tmp) / "brain.db"))
            conn = brain._get_conn()
            try:
                columns = [
                    row[1]
                    for row in conn.execute("PRAGMA table_info(agent_meta_learning)")
                ]
            finally:
                conn.close()

        self.assertIn("optimal_threshold", columns)


if __name__ == "__main__":
    unittest.main()
