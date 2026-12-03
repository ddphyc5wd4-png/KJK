"""Calculs d'adresses Solana sans dépendance externe : base58 et adresses dérivées (PDA).

Sert à retrouver le compte « bonding curve » d'un token pump.fun, qui contient l'adresse
de son créateur.
"""
from __future__ import annotations

import base64
import hashlib

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {c: i for i, c in enumerate(_B58)}

PUMP_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"


def b58decode(s: str) -> bytes:
    n = 0
    for c in s:
        n = n * 58 + _B58_INDEX[c]
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(s) - len(s.lstrip("1"))
    return b"\x00" * pad + raw


def b58encode(b: bytes) -> str:
    n = int.from_bytes(b, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    pad = len(b) - len(b.lstrip(b"\x00"))
    return "1" * pad + out


# --- Courbe ed25519 : une adresse dérivée (PDA) ne doit PAS être un point de la courbe ---
_P = 2 ** 255 - 19
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)


def is_on_curve(b: bytes) -> bool:
    y = int.from_bytes(b, "little") & ((1 << 255) - 1)
    sign = b[31] >> 7
    if y >= _P:
        return False
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return sign == 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _I % _P
    return (x * x - x2) % _P == 0


def find_program_address(seeds: list[bytes], program_id: str) -> tuple[str, int]:
    program = b58decode(program_id)
    for bump in range(255, -1, -1):
        h = hashlib.sha256(b"".join(seeds) + bytes([bump]) + program + b"ProgramDerivedAddress").digest()
        if not is_on_curve(h):
            return b58encode(h), bump
    raise ValueError("aucune adresse dérivée trouvée")


def pump_bonding_curve(mint: str) -> str:
    return find_program_address([b"bonding-curve", b58decode(mint)], PUMP_PROGRAM)[0]


# Compte bonding curve pump.fun (vérifié sur de vrais tokens en décembre 2026) :
#  - position 49 : le CRÉATEUR DÉCLARÉ (celui qui touche les frais de créateur). Pump.fun permet
#    de créer un token "au nom" d'une autre adresse : dans 2 cas réels sur 11, ce n'était pas
#    le wallet qui a signé la création. C'est aussi ce que GeckoTerminal affiche comme
#    "developer_address".
#  - position 174 (comptes récents de 206 octets) : le DÉPLOYEUR, c'est-à-dire le wallet qui a
#    réellement signé la création (8 cas réels sur 8).
_DECLARED_OFFSET = 8 + 5 * 8 + 1
_DEPLOYER_OFFSET = 174
_ZERO = b"\x00" * 32


def _key_at(raw: bytes, off: int) -> str | None:
    chunk = raw[off:off + 32]
    return b58encode(chunk) if len(chunk) == 32 and chunk != _ZERO else None


def parse_bonding_curve_creators(data_b64: str) -> dict[str, str | None]:
    """{"deployer": ..., "declared": ...} (None si absent)."""
    raw = base64.b64decode(data_b64)
    return {"deployer": _key_at(raw, _DEPLOYER_OFFSET), "declared": _key_at(raw, _DECLARED_OFFSET)}


def bonding_curve_complete(data_b64: str) -> bool:
    """La bonding curve est-elle terminée (token « migré ») ? Octet 48 (vérifié sur un vrai token)."""
    raw = base64.b64decode(data_b64)
    return len(raw) > 48 and raw[48] == 1


def parse_bonding_curve_creator(data_b64: str) -> str | None:
    """Le wallet qui a créé le token : le déployeur s'il est connu, sinon le créateur déclaré."""
    c = parse_bonding_curve_creators(data_b64)
    return c["deployer"] or c["declared"]


# --- Métadonnées Metaplex (tokens SPL « classiques » : letsbonk, Raydium…) ---
METAPLEX_PROGRAM = "metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s"


def metaplex_metadata_address(mint: str) -> str:
    prog = b58decode(METAPLEX_PROGRAM)
    return find_program_address([b"metadata", prog, b58decode(mint)], METAPLEX_PROGRAM)[0]


def parse_metaplex_metadata(data_b64: str) -> dict | None:
    """{"name", "symbol", "uri"} depuis un compte de métadonnées Metaplex (format Borsh)."""
    raw = base64.b64decode(data_b64)
    pos = 1 + 32 + 32           # clé, autorité de mise à jour, mint
    out = {}
    try:
        for field in ("name", "symbol", "uri"):
            n = int.from_bytes(raw[pos:pos + 4], "little")
            if n > 1000:
                return None
            out[field] = raw[pos + 4:pos + 4 + n].decode("utf-8", "replace").rstrip("\x00").strip()
            pos += 4 + n
    except (IndexError, ValueError):
        return None
    return out
