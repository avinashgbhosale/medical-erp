from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, List, Optional

RESTRICTED_SCHEDULES = {"H", "H1", "X"}


def _r2(val: Decimal) -> float:
    return float(val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class BatchInfo:
    batch_no: str
    expiry_date: date
    qty_available: float
    mrp: float


def select_fefo_batches(
    batches: Iterable[BatchInfo],
    qty_needed: float,
    as_of: Optional[date] = None,
) -> List[dict]:
    """Allocate stock strictly by First-Expired-First-Out, excluding expired batches."""
    if qty_needed <= 0:
        raise ValueError("qty_needed must be positive")
    today = as_of or date.today()
    valid = sorted(
        (b for b in batches if b.expiry_date > today and b.qty_available > 0),
        key=lambda b: b.expiry_date,
    )
    remaining = Decimal(str(qty_needed))
    allocations: List[dict] = []
    for batch in valid:
        if remaining <= 0:
            break
        available = Decimal(str(batch.qty_available))
        take = min(available, remaining)
        allocations.append(
            {
                "batch_no": batch.batch_no,
                "expiry_date": batch.expiry_date.isoformat(),
                "qty": float(take),
                "mrp": batch.mrp,
            }
        )
        remaining -= take

    if remaining > 0:
        raise ValueError(f"Insufficient non-expired stock; short by {float(remaining)}")
    return allocations


def compute_mrp_inclusive_gst(
    mrp: float,
    qty: float,
    gst_rate: float,
    discount_pct: float = 0.0,
    is_interstate: bool = False,
    unit_mode: str = "strip",
    pack_size: int = 10,
) -> dict:
    """Compute Indian retail pharmacy MRP-inclusive GST breakdown."""
    if mrp < 0 or qty <= 0:
        raise ValueError("MRP must be non-negative and qty positive")
    if not (0 <= discount_pct <= 100):
        raise ValueError("discount_pct must be between 0 and 100")
    if pack_size <= 0:
        raise ValueError("pack_size must be positive")

    mrp_d = Decimal(str(mrp))
    qty_d = Decimal(str(qty))
    gst_d = Decimal(str(gst_rate))
    discount_d = Decimal(str(discount_pct))

    effective_unit_mrp = mrp_d if unit_mode == "strip" else (mrp_d / Decimal(pack_size))
    gross_mrp = effective_unit_mrp * qty_d
    discount_amount = gross_mrp * discount_d / Decimal("100")
    net_payable = gross_mrp - discount_amount

    taxable_value = net_payable / (Decimal("1") + gst_d / Decimal("100"))
    total_tax = net_payable - taxable_value

    if is_interstate:
        cgst = Decimal("0")
        sgst = Decimal("0")
        igst = total_tax
    else:
        cgst = total_tax / Decimal("2")
        sgst = total_tax - cgst
        igst = Decimal("0")

    return {
        "gross_mrp": _r2(gross_mrp),
        "discount_amount": _r2(discount_amount),
        "taxable_value": _r2(taxable_value),
        "gst_rate": float(gst_d),
        "cgst": _r2(cgst),
        "sgst": _r2(sgst),
        "igst": _r2(igst),
        "total_tax": _r2(total_tax),
        "net_payable": _r2(net_payable),
    }


def validate_schedule_h_requirements(
    items: Iterable[dict],
    patient_name: Optional[str],
    doctor_name: Optional[str],
) -> List[str]:
    """Return restricted item names if prescription metadata is missing."""
    restricted = [
        item.get("item_name") or item.get("item_code", "Unknown")
        for item in items
        if str(item.get("drug_schedule", "OTC")).upper() in RESTRICTED_SCHEDULES
    ]
    if restricted and (not (patient_name or "").strip() or not (doctor_name or "").strip()):
        return restricted
    return []
