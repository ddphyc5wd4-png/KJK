from devwatch.solana import (classify_logs, extract_new_mints, extract_sol_transfers,
                             is_valid_address, signers)

from .fixtures import (CREATE_LOGS, DEV, MINT, NEW, NEW2, OTHER, SWAP_LOGS, TRANSFER_LOGS,
                       create_tx, transfer_tx)


def test_classify_simple_transfer():
    assert classify_logs(TRANSFER_LOGS) == {"transfer"}


def test_classify_swap_is_ignored():
    # Un swap Jupiter invoque aussi le System Program, mais ce n'est pas un financement
    assert classify_logs(SWAP_LOGS) == set()


def test_classify_creation():
    assert "create" in classify_logs(CREATE_LOGS)


def test_classify_empty():
    assert classify_logs(None) == set()
    assert classify_logs([]) == set()


def test_extract_transfers_only_from_source():
    tx = transfer_tx(DEV, NEW, 2_500_000_000)
    assert extract_sol_transfers(tx, DEV) == {NEW: 2_500_000_000}
    assert extract_sol_transfers(tx, OTHER) == {}


def test_extract_transfers_includes_inner_and_sums():
    inner = [{"index": 0, "instructions": [
        {"program": "system", "parsed": {"type": "transfer",
                                         "info": {"source": DEV, "destination": NEW, "lamports": 500_000_000}}},
        {"program": "system", "parsed": {"type": "transfer",
                                         "info": {"source": DEV, "destination": NEW2, "lamports": 1}}},
    ]}]
    tx = transfer_tx(DEV, NEW, 1_000_000_000, extra_inner=inner)
    assert extract_sol_transfers(tx, DEV) == {NEW: 1_500_000_000, NEW2: 1}


def test_extract_new_mints_and_signers():
    tx = create_tx(NEW, MINT)
    assert extract_new_mints(tx) == [MINT]
    assert NEW in signers(tx)


def test_valid_address():
    assert is_valid_address("7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU")
    assert not is_valid_address("pas une adresse")
    assert not is_valid_address("0OIl" * 10)  # caractères interdits en base58
