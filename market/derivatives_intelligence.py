"""Provider-neutral derivatives positioning analysis."""

from __future__ import annotations

from dataclasses import dataclass
from statistics import pstdev

from market.contracts import OptionChain


@dataclass(frozen=True)
class DerivativesAssessment:
    expiry: str
    spot: float
    call_oi: int
    put_oi: int
    pcr: float | None
    call_wall: float | None
    put_wall: float | None
    call_oi_change: int
    put_oi_change: int
    iv_skew: float | None
    atm_iv: float | None
    unusual_volume_ratio: float | None
    interpretation: str
    evidence: dict


def analyze_derivatives(
    chain: OptionChain,
    previous_chain: OptionChain | None = None,
) -> DerivativesAssessment:
    call_rows = [(row.strike, row.call) for row in chain.rows if row.call]
    put_rows = [(row.strike, row.put) for row in chain.rows if row.put]
    call_oi = sum((leg.open_interest or 0) for _, leg in call_rows)
    put_oi = sum((leg.open_interest or 0) for _, leg in put_rows)
    pcr = put_oi / call_oi if call_oi else None

    call_wall = max(call_rows, key=lambda item: item[1].open_interest or 0)[0] if call_rows else None
    put_wall = max(put_rows, key=lambda item: item[1].open_interest or 0)[0] if put_rows else None

    previous_map = {
        (row.strike, "CE"): row.call.open_interest or 0
        for row in (previous_chain.rows if previous_chain else ())
        if row.call
    } | {
        (row.strike, "PE"): row.put.open_interest or 0
        for row in (previous_chain.rows if previous_chain else ())
        if row.put
    }
    current_map = {
        (row.strike, "CE"): row.call.open_interest or 0
        for row in chain.rows
        if row.call
    } | {
        (row.strike, "PE"): row.put.open_interest or 0
        for row in chain.rows
        if row.put
    }
    ce_change = sum(
        oi - previous_map.get(key, oi)
        for key, oi in current_map.items()
        if key[1] == "CE"
    )
    pe_change = sum(
        oi - previous_map.get(key, oi)
        for key, oi in current_map.items()
        if key[1] == "PE"
    )

    atm_row = min(chain.rows, key=lambda row: abs(row.strike - chain.underlying_ltp)) if chain.rows else None
    atm_iv = None
    if atm_row:
        ivs = [leg.implied_volatility for leg in (atm_row.call, atm_row.put) if leg and leg.implied_volatility is not None]
        atm_iv = sum(ivs) / len(ivs) if ivs else None

    ce_iv = [leg.implied_volatility for _, leg in call_rows if leg.implied_volatility is not None]
    pe_iv = [leg.implied_volatility for _, leg in put_rows if leg.implied_volatility is not None]
    iv_skew = None
    if ce_iv and pe_iv:
        iv_skew = (sum(pe_iv) / len(pe_iv)) - (sum(ce_iv) / len(ce_iv))

    volumes = [leg.volume or 0 for _, leg in call_rows + put_rows]
    unusual_ratio = None
    if len(volumes) >= 3:
        baseline = volumes[:-1]
        deviation = pstdev(baseline) if len(baseline) > 1 else 0
        latest = volumes[-1]
        average = sum(baseline) / len(baseline) if baseline else 0
        unusual_ratio = (latest - average) / deviation if deviation else (latest / average if average else None)

    evidence = {
        "call_wall_distance": call_wall - chain.underlying_ltp if call_wall is not None else None,
        "put_wall_distance": put_wall - chain.underlying_ltp if put_wall is not None else None,
        "call_oi_change": ce_change,
        "put_oi_change": pe_change,
        "iv_skew": iv_skew,
        "atm_iv": atm_iv,
    }

    if ce_change > 0 and pe_change < 0:
        interpretation = "CALL_BUILDUP_AND_PUT_UNWINDING"
    elif ce_change > 0:
        interpretation = "CALL_BUILDUP"
    elif pe_change > 0:
        interpretation = "PUT_BUILDUP"
    elif pe_change < 0:
        interpretation = "PUT_UNWINDING"
    else:
        interpretation = "NO_CLEAR_OI_CHANGE"

    return DerivativesAssessment(
        expiry=chain.expiry,
        spot=chain.underlying_ltp,
        call_oi=call_oi,
        put_oi=put_oi,
        pcr=pcr,
        call_wall=call_wall,
        put_wall=put_wall,
        call_oi_change=ce_change,
        put_oi_change=pe_change,
        iv_skew=iv_skew,
        atm_iv=atm_iv,
        unusual_volume_ratio=unusual_ratio,
        interpretation=interpretation,
        evidence=evidence,
    )
