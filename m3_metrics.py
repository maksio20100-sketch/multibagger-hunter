"""The M3 metric definitions (D1): accepted concepts, units, sign conventions, definition classes and the debt recipes. See docs/M3_METHODOLOGY.md section 1.

Everything is stored AS REPORTED: no sign flips, no scaling, no currency conversion. A metric's value for a period comes from the first concept in its list that has a
fact for that period; the definition class travels with the value so a series can never silently change definition.
"""

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import ledger_scope

FLOW, INSTANT = "flow", "instant"
USD, USD_PER_SHARE, SHARES = "USD", "USD/shares", "shares"


@dataclass(frozen=True)
class Metric:
    name: str
    kind: str                                   # FLOW or INSTANT
    unit: str
    concepts: Tuple[Tuple[str, str], ...]       # (concept, definition class), in priority order
    additive: bool = True                       # may be summed over periods (flows only)
    ytd_only: bool = False                      # cash-flow statements: only cumulative figures are reported in 10-Qs
    taxonomy: str = "us-gaap"
    expect_positive: bool = False               # a negative value is flagged SIGN_UNEXPECTED (never flipped)


METRICS: Dict[str, Metric] = {m.name: m for m in (
    Metric("gross_profit", FLOW, USD, (("GrossProfit", "REPORTED"),)),
    Metric("operating_income", FLOW, USD, (("OperatingIncomeLoss", "REPORTED"),)),
    Metric("net_income", FLOW, USD, (("NetIncomeLoss", "ATTRIBUTABLE_TO_PARENT"),)),
    Metric("net_income_incl_nci", FLOW, USD, (("ProfitLoss", "INCLUDES_NCI"),)),
    Metric("operating_cash_flow", FLOW, USD, (("NetCashProvidedByUsedInOperatingActivities", "REPORTED"),
                                              ("NetCashProvidedByUsedInOperatingActivitiesContinuingOperations", "CONTINUING_OPERATIONS")), ytd_only=True),
    Metric("capex", FLOW, USD, (("PaymentsToAcquirePropertyPlantAndEquipment", "PPE"), ("PaymentsToAcquireProductiveAssets", "PRODUCTIVE_ASSETS"),
                                ("PaymentsForCapitalImprovements", "CAPITAL_IMPROVEMENTS")), ytd_only=True, expect_positive=True),
    Metric("eps_diluted", FLOW, USD_PER_SHARE, (("EarningsPerShareDiluted", "REPORTED"),), additive=False),
    Metric("diluted_shares", FLOW, SHARES, (("WeightedAverageNumberOfDilutedSharesOutstanding", "REPORTED"),), additive=False),
    Metric("cash", INSTANT, USD, (("CashAndCashEquivalentsAtCarryingValue", "UNRESTRICTED"),
                                  ("CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "INCLUDES_RESTRICTED"))),
    Metric("total_assets", INSTANT, USD, (("Assets", "REPORTED"),)),
    Metric("total_liabilities", INSTANT, USD, (("Liabilities", "REPORTED"),)),
    Metric("liabilities_and_equity", INSTANT, USD, (("LiabilitiesAndStockholdersEquity", "REPORTED"),)),
    Metric("equity", INSTANT, USD, (("StockholdersEquity", "PARENT"), ("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "INCLUDES_NCI"))),
)}
COVER_SHARES = Metric("shares_outstanding_cover", INSTANT, SHARES, (("EntityCommonStockSharesOutstanding", "COVER"),), taxonomy="dei")

# Concepts the debt recipes read (instants, USD). Never combined across recipes.
DEBT_CONCEPTS = ("DebtCurrent", "LongTermDebtNoncurrent", "LongTermDebtCurrent", "LongTermDebt", "ShortTermBorrowings",
                 "LongTermDebtAndCapitalLeaseObligations", "LongTermDebtAndCapitalLeaseObligationsCurrent")


@dataclass(frozen=True)
class DebtRecipe:
    name: str
    required: Tuple[str, ...]                   # every one must be present, else the recipe is incomplete
    optional: Tuple[str, ...]                   # added only if present
    definition: str


DEBT_RECIPES: Tuple[DebtRecipe, ...] = (
    DebtRecipe("R1", ("DebtCurrent", "LongTermDebtNoncurrent"), (), "TOTAL_DEBT"),                       # DebtCurrent already contains short-term borrowings
    DebtRecipe("R2", ("LongTermDebtCurrent", "LongTermDebtNoncurrent"), ("ShortTermBorrowings",), "TOTAL_DEBT"),
    DebtRecipe("R3", ("LongTermDebt",), ("ShortTermBorrowings",), "TOTAL_DEBT"),                         # LongTermDebt includes current maturities
    DebtRecipe("R4", ("LongTermDebtAndCapitalLeaseObligations",), ("LongTermDebtAndCapitalLeaseObligationsCurrent",), "INCLUDES_FINANCE_LEASES"),
)

# What the M3 ledger records beyond the M2 scope.
_M2_US_GAAP = set(ledger_scope.ledger_concepts()["us-gaap"])
M3_EXTRA_US_GAAP: Tuple[str, ...] = tuple(sorted(
    ({c for m in METRICS.values() for c, _ in m.concepts} | set(DEBT_CONCEPTS)) - _M2_US_GAAP))
M3 = ledger_scope.Scope("m3-scope-1", extra_us_gaap=M3_EXTRA_US_GAAP)

# Metrics the REVENUE consolidation (annual_extract) handles; everything else uses the priority lists above.
REVENUE = "revenue"


def metric_concepts_in_scope(scope: ledger_scope.Scope) -> Dict[str, bool]:
    """metric name -> is every one of its concepts recorded by this ledger scope? (an M2 ledger cannot say "not reported" about a concept it never recorded)"""
    have = scope.concepts()
    out = {}
    for m in list(METRICS.values()) + [COVER_SHARES]:
        out[m.name] = all(c in have[m.taxonomy] for c, _ in m.concepts)
    out["debt"] = all(c in have["us-gaap"] for c in DEBT_CONCEPTS)
    return out


def quantum(value: float, cap_exponent: int = 9) -> float:
    """The rounding quantum of a reported value, inferred from the value itself (companyfacts has no `decimals` field): the largest power of ten, at most 10^cap,
    that divides it exactly; 10^-k for a fractional value, from its shortest decimal form. Zero carries no information (returns 0.0: the caller substitutes)."""
    v = abs(float(value))
    if v == 0:
        return 0.0
    if v == int(v):
        n, k = int(v), 0
        while n % 10 == 0 and k < cap_exponent:
            n //= 10
            k += 1
        return float(10 ** k)
    text = repr(v)
    decimals = len(text.split(".")[1].rstrip("0")) if "." in text and "e" not in text else 6
    return 10.0 ** -max(decimals, 1)


def tolerance(values: List[float]) -> float:
    """The most a set of rounded inputs of one identity can disagree by: half the sum of their quanta (never below one unit for whole-number data). A zero input takes the largest
    quantum of the others."""
    quanta = [quantum(v) for v in values]
    fill = max([q for q in quanta if q > 0] or [1.0])
    quanta = [q if q > 0 else fill for q in quanta]
    half = sum(quanta) / 2.0
    return max(1.0, half) if all(abs(v) >= 1 or v == 0 for v in values) else half   # never below one unit for whole-number data
