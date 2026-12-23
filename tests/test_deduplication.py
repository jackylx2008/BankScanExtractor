from flows.modules.deduplication import merge_transactions
from test_core import record


def statement(file_id, amounts, balances):
    rows = []
    for index, (amount, balance) in enumerate(zip(amounts, balances), 1):
        row = record(amount=amount, balance=balance)
        row.update(file_id=file_id, transaction_id=f"{file_id}-{index}", row_index=index, review_status="verified")
        rows.append(row)
    return rows


def test_balance_anchors_pair_repeated_amounts_one_to_one_in_source_order():
    primary = statement("primary", ["50", "10", "10", "75"], ["450", "440", "430", "355"])
    secondary = statement("secondary", ["50", "10", "10", "75", "80"], ["450", "420", "410", "355", "275"])
    merged, stats = merge_transactions(primary, secondary)
    assert stats["active"] == 5 and stats["matched"] == 4
    assert stats["balance_matches"] == 2 and stats["source_order_matches"] == 2
    assert stats["balance_differences"] == 2
    assert merged[1]["merge_differences"]["balance"] == {"primary": "440.00", "secondary": "420.00"}
    assert merged[1]["merged_sources"][0] == secondary[1]
    assert merged[2]["merged_sources"][0] == secondary[2]
    assert merged[-1] == secondary[-1]
    assert "merged_sources" not in primary[1]


def test_similar_rows_between_different_sequences_remain_separate():
    primary = statement("primary", ["50", "10", "75"], ["450", "440", "355"])
    secondary = statement("secondary", ["50", "10", "10", "75"], ["450", "420", "410", "355"])
    merged, stats = merge_transactions(primary, secondary)
    assert stats["active"] == 5 and stats["matched"] == 2
    assert stats["source_order_matches"] == 0
    assert merged[1] == primary[1] and merged[3:] == secondary[1:3]
