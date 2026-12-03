"""Données simulées au format renvoyé par Solana (getTransaction, jsonParsed) et PumpPortal."""

DEV = "DEVwaLLetAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
NEW = "NEWwaLLetBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
NEW2 = "NEW2waLLetCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC"
OTHER = "oTHERwaLLetDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD"
MINT = "MiNTaddressEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEpump"
PUMP_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"

TRANSFER_LOGS = [
    "Program ComputeBudget111111111111111111111111111111 invoke [1]",
    "Program ComputeBudget111111111111111111111111111111 success",
    "Program 11111111111111111111111111111111 invoke [1]",
    "Program 11111111111111111111111111111111 success",
]

SWAP_LOGS = [
    "Program ComputeBudget111111111111111111111111111111 invoke [1]",
    "Program 11111111111111111111111111111111 invoke [1]",
    "Program 11111111111111111111111111111111 success",
    "Program JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4 invoke [1]",
    "Program TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA invoke [2]",
    "Program log: Instruction: Transfer",
]

CREATE_LOGS = [
    "Program ComputeBudget111111111111111111111111111111 invoke [1]",
    f"Program {PUMP_PROGRAM} invoke [1]",
    "Program log: Instruction: Create",
    "Program 11111111111111111111111111111111 invoke [2]",
    "Program TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb invoke [2]",
    "Program log: Instruction: InitializeMint2",
]


def transfer_tx(source=DEV, dest=NEW, lamports=2_500_000_000, signer=None, extra_inner=None):
    signer = signer or source
    return {
        "meta": {"err": None, "innerInstructions": extra_inner or []},
        "transaction": {"message": {
            "accountKeys": [
                {"pubkey": signer, "signer": True, "writable": True},
                {"pubkey": dest, "signer": False, "writable": True},
                {"pubkey": "11111111111111111111111111111111", "signer": False, "writable": False},
            ],
            "instructions": [
                {"programId": "ComputeBudget111111111111111111111111111111", "accounts": [], "data": "x"},
                {"program": "system", "programId": "11111111111111111111111111111111",
                 "parsed": {"type": "transfer",
                            "info": {"source": source, "destination": dest, "lamports": lamports}}},
            ],
        }},
    }


def create_tx(creator=NEW, mint=MINT):
    return {
        "meta": {"err": None, "innerInstructions": [{"index": 1, "instructions": [
            {"program": "system", "parsed": {"type": "createAccount",
                                             "info": {"source": creator, "newAccount": mint}}},
            {"program": "spl-token-2022", "parsed": {"type": "initializeMint2",
                                                     "info": {"mint": mint, "decimals": 6}}},
        ]}]},
        "transaction": {"message": {
            "accountKeys": [
                {"pubkey": creator, "signer": True, "writable": True},
                {"pubkey": mint, "signer": True, "writable": True},
            ],
            "instructions": [{"programId": PUMP_PROGRAM, "accounts": [], "data": "x"}],
        }},
    }


def pumpportal_create(creator=NEW, mint=MINT, name="Super Chien", symbol="SCHIEN"):
    from devwatch.chains.solana_pda import pump_bonding_curve
    return {
        "signature": "5igSig", "mint": mint, "traderPublicKey": creator, "txType": "create",
        "initialBuy": 35_000_000, "solAmount": 1.2, "bondingCurveKey": pump_bonding_curve(mint),
        "vTokensInBondingCurve": 1_037_900_000, "vSolInBondingCurve": 31.2,
        "marketCapSol": 30.1, "name": name, "symbol": symbol,
        "uri": "https://ipfs.io/ipfs/QmTest", "pool": "pump",
    }


def load_real(name):
    """Vraies transactions Solana récupérées sur le réseau (décembre 2026)."""
    import json
    from pathlib import Path
    return json.loads((Path(__file__).parent / "data" / f"{name}.json").read_text())


REAL_CREATOR = "dtrzJPj7yDdvm6eRqBAgxsK2sMJeD9HhBEBB3XMedXy"
REAL_MINT = "2QNF42pZwfi8pJV3KRNBZDUDm4v4QtkVy61eBYCVPjS5"
REAL_FUNDER = "ABNL41SwMLVRaCq6okEWsWyvLwm56nazUNwMrTHgmuyf"
REAL_FUNDED = "9uEVsjh48XYjRVTj4Vaf5grceGnjj5cYfax4BNRyLGR7"
REAL_CHAIN_SOURCE = "2iJhWTVrpeG1P4HMKRM7BbJPAxzLv7TZ4vqsgDWWhZzu"
REAL_CHAIN_MIDDLE = "34PmM475qEiy31MTwzqsNaR8ioEfFiW4WMNmp6QdFtjv"
REAL_CHAIN_FINAL = "ESiSL4fQtbUGCedkgVeLe2ZjUsTDTNT5CSa1PUAgtbtD"
