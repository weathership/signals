"""The settled hyperedge keeps the label that was current, not a later one."""

from signals.ops.activation_hypergraph import stamp_labels


def test_stamp_uses_the_label_valid_at_the_activation():
    rows = stamp_labels(
        [
            {
                "epoch_hour": 10,
                "ts_ns": 100,
                "text_id": 7,
                "pos": 0,
                "layer": 0,
                "feat_idx": [3, 9],
                "feat_val": [0.8, 0.2],
                "ref": "tx-1",
                "thought_type": "pattern",
            }
        ],
        [
            {"layer": 0, "feature_idx": 3, "valid_from_ns": 50, "label": "raft mention", "agent": "clt"},
            {"layer": 0, "feature_idx": 3, "valid_from_ns": 200, "label": "later name", "agent": "clt"},
            {"layer": 0, "feature_idx": 9, "valid_from_ns": 150, "label": "too late", "agent": "clt"},
        ],
    )
    by_idx = {row["feature_idx"]: row for row in rows}
    assert by_idx[3]["label"] == "raft mention"
    assert by_idx[9]["label"] == ""
    assert by_idx[3]["thought_type"] == "pattern"
    assert by_idx[3]["ref"] == "tx-1"
