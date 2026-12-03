"""Performance réelle des devs suivis (résultat des alertes passées), score et rapport hebdomadaire.

Tout est calculé à partir des alertes enregistrées : mcap au moment de l'alerte, plus haut atteint
pendant le suivi, chute éventuelle, ventes du dev.
"""
from __future__ import annotations

from dataclasses import dataclass


def peak_multiple(alert, min_ref: float) -> float | None:
    """Meilleur multiple atteint après l'alerte (mesuré depuis au moins `min_ref`, comme le suivi)."""
    ref, peak = alert["ref_mcap_usd"], alert["peak_mcap_usd"]
    if not ref or not peak:
        return None
    return peak / max(ref, min_ref)


@dataclass
class Perf:
    alerts: int = 0           # alertes suivies (hors alertes regroupées)
    measured: int = 0         # alertes dont on connaît le résultat
    x2: int = 0
    x5: int = 0
    x10: int = 0
    collapses: int = 0
    dev_dumps: int = 0        # le dev a vendu (presque) tout
    best: float | None = None

    def summary(self) -> str:
        if not self.alerts:
            return "aucune alerte pour l'instant"
        if not self.measured:
            return f"{self.alerts} alerte(s), résultats pas encore connus"
        parts = [f"{self.alerts} alerte(s) : {self.x2} à ×2 ou plus"]
        if self.x5:
            parts.append(f"{self.x5} à ×5+")
        if self.best:
            parts.append(f"meilleure ×{self.best:.1f}".replace(".", ","))
        if self.collapses:
            parts.append(f"{self.collapses} effondrement(s)")
        return ", ".join(parts)


def dev_performance(alerts, min_ref: float) -> Perf:
    p = Perf()
    for a in alerts:
        if a["muted"]:
            continue
        p.alerts += 1
        m = peak_multiple(a, min_ref)
        if m is not None:
            p.measured += 1
            p.best = max(p.best or 0, m)
            p.x2 += m >= 2
            p.x5 += m >= 5
            p.x10 += m >= 10
        p.collapses += bool(a["collapsed"])
        p.dev_dumps += (a["dev_sell_level"] or 0) >= 95
    return p


def dev_score(dev, perf: Perf, big_ath: float = 1_000_000) -> tuple[int, list[str]]:
    """Score de 0 à 100 et ses raisons (pour que le chiffre soit compréhensible).
    - Historique (60 pts max) : 15 pts par token passé au-dessus de 1 M$ d'ATH (max 45),
      + 15 si la moyenne des ATH dépasse 1 M$ (8 si elle dépasse 300 k$).
    - Résultats des alertes (40 pts max, dès 2 alertes mesurées) : part des alertes à ×2+ (30 pts)
      et absence d'effondrement (10 pts). Sans résultat connu : 20 pts (neutre).
    - Malus : -10 si le dev revend tout dans plus de la moitié de ses lancements."""
    reasons = []
    score = 0
    if dev is not None and dev["stats_updated_at"]:
        big = dev["tokens_big"] or 0
        score += min(45, 15 * big)
        reasons.append(f"{big} gros succès passé(s)")
        avg = dev["avg_ath_usd"] or 0
        if avg >= big_ath:
            score += 15
            reasons.append("moyenne des ATH élevée")
        elif avg >= 300_000:
            score += 8
    else:
        score += 20
        reasons.append("historique pas encore calculé")
    if perf.measured >= 2:
        rate = perf.x2 / perf.measured
        score += round(30 * rate) + round(10 * (1 - perf.collapses / max(perf.alerts, 1)))
        reasons.append(f"{perf.x2}/{perf.measured} alertes à ×2+")
    else:
        score += 20
    if perf.alerts >= 2 and perf.dev_dumps / perf.alerts > 0.5:
        score -= 10
        reasons.append("revend souvent tout")
    return max(0, min(100, score)), reasons


def score_badge(score: int) -> str:
    return "🟢" if score >= 70 else ("🟡" if score >= 40 else "🔴")
