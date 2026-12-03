from devwatch.chains.solana_tx import (classify_logs, extract_new_mints, extract_sol_flows,
                                      extract_sol_transfers, fee_payer, signers)

from .fixtures import (CREATE_LOGS, DEV, MINT, NEW, NEW2, OTHER, REAL_CHAIN_FINAL, REAL_CHAIN_MIDDLE,
                       REAL_CHAIN_SOURCE, REAL_CREATOR, REAL_FUNDED, REAL_FUNDER, REAL_MINT, SWAP_LOGS,
                       TRANSFER_LOGS, create_tx, load_real, transfer_tx)


# ------------------------------------------------------------------ données simulées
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


def test_flows_sum_inner_transfers():
    inner = [{"index": 1, "instructions": [
        {"program": "system", "parsed": {"type": "transfer",
                                         "info": {"source": DEV, "destination": NEW, "lamports": 500_000_000}}},
        {"program": "system", "parsed": {"type": "transfer",
                                         "info": {"source": DEV, "destination": NEW2, "lamports": 1}}},
    ]}]
    tx = transfer_tx(DEV, NEW, 1_000_000_000, extra_inner=inner)
    assert extract_sol_flows(tx, DEV) == {NEW: 1_500_000_000, NEW2: 1}


def test_extract_new_mints_and_signers():
    tx = create_tx(NEW, MINT)
    assert extract_new_mints(tx) == [MINT]
    assert NEW in signers(tx)


# ------------------------------------------------------------------ vraies transactions
def test_real_pumpfun_creation_create_v2_token2022():
    tx = load_real("real_create_pumpfun_v2")
    assert classify_logs(tx["meta"]["logMessages"]) == {"create"}
    assert extract_new_mints(tx) == [REAL_MINT]
    assert fee_payer(tx) == REAL_CREATOR and REAL_CREATOR in signers(tx)


def test_real_direct_funding():
    tx = load_real("real_funding_direct")
    assert classify_logs(tx["meta"]["logMessages"]) == {"transfer"}
    assert extract_sol_flows(tx, REAL_FUNDER) == {REAL_FUNDED: 2_060_000_000}


def test_real_funding_through_intermediate_wallet():
    """A -> B -> C dans une seule transaction : le vrai destinataire est C, pas B."""
    tx = load_real("real_funding_via_intermediate")
    assert classify_logs(tx["meta"]["logMessages"]) == {"transfer"}
    flows = extract_sol_flows(tx, REAL_CHAIN_SOURCE)
    assert flows == {REAL_CHAIN_FINAL: 282_274_543_502}
    assert REAL_CHAIN_MIDDLE not in flows


def test_real_v1_trade_is_ignored_without_crash():
    """Format de transaction version 1 (nouveau en 2026) : un achat pump.fun n'est ni une
    création ni un financement."""
    tx = load_real("real_pump_trade_v1")
    assert tx["version"] == 1
    assert classify_logs(tx["meta"]["logMessages"]) == set()
    assert fee_payer(tx)
    assert extract_new_mints(tx) == []


def test_real_legacy_pump_create_without_initializemint_log():
    """Bug réel : création pump.fun à l'ancien format (« Create ») sans ligne « InitializeMint »
    dans les logs. Le tri rapide la laissait passer : la création n'était jamais vue par le RPC."""
    tx = load_real("real_create_pump_legacy")
    logs = tx["meta"]["logMessages"]
    assert not any("InitializeMint" in line for line in logs)
    assert "create" in classify_logs(logs)
    assert extract_new_mints(tx) == ["A4GrPbosf6EYspS1boHT9sadvsRyxRQDE5GNtgsJMrin"]


def test_swap_logs_still_ignored_with_ata_create_lines():
    # Un swap crée souvent un compte de token : « Program log: Create » / « CreateIdempotent »
    # SANS le préfixe « Instruction: ». Ce n'est pas une création de token.
    logs = [*SWAP_LOGS, "Program log: Create", "Program log: CreateIdempotent", "Program log: Instruction: InitializeAccount3"]
    assert classify_logs(logs) == set()
