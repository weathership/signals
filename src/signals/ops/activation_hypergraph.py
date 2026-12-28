"""Settle one activation hour from Kudu into the Iceberg hyperedge table.

The Kudu row keeps the sparse arrays. The Iceberg row is one fired feature
plus the label that was valid at that timestamp. A later relabel does not
rewrite the file.
"""

from __future__ import annotations

from typing import Any


def stamp_labels(
    activations: list[dict[str, Any]],
    labels: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Explode feat_idx/feat_val and attach the as-of label."""
    out: list[dict[str, Any]] = []
    for act in activations:
        indexes = list(act.get("feat_idx") or [])
        values = list(act.get("feat_val") or [])
        ts = int(act["ts_ns"])
        layer = int(act["layer"])
        for idx, val in zip(indexes, values):
            chosen = None
            for lab in labels:
                if int(lab["layer"]) != layer or int(lab["feature_idx"]) != int(idx):
                    continue
                if int(lab["valid_from_ns"]) > ts:
                    continue
                if chosen is None or int(lab["valid_from_ns"]) > int(chosen["valid_from_ns"]):
                    chosen = lab
            out.append(
                {
                    "epoch_hour": int(act["epoch_hour"]),
                    "ts_ns": ts,
                    "text_id": int(act["text_id"]),
                    "pos": int(act["pos"]),
                    "layer": layer,
                    "feature_idx": int(idx),
                    "feat_val": float(val),
                    "ref": str(act.get("ref") or ""),
                    "label": "" if chosen is None else str(chosen.get("label") or ""),
                    "label_agent": "" if chosen is None else str(chosen.get("agent") or ""),
                    "thought_type": str(act.get("thought_type") or ""),
                }
            )
    return out
