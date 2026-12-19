import calendar
from datetime import date
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from pharmacy.models import Batch, Medicine, PurchaseBill, PurchaseItem, StoreSettings, Supplier

CENT = Decimal("0.01")


def _money(value):
    try:
        amount = Decimal(str(value or 0))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValidationError("Enter valid purchase quantities and rates.") from error
    if amount < 0:
        raise ValidationError("Purchase quantities and rates cannot be negative.")
    return amount


def _expiry(value):
    if isinstance(value, date):
        return value
    value = str(value or "").strip()
    try:
        if "/" in value:
            month, year = value.split("/", 1)
            month = int(month)
            year = int(year)
            year = year + 2000 if year < 100 else year
            return date(year, month, calendar.monthrange(year, month)[1])
        return date.fromisoformat(value)
    except (ValueError, TypeError) as error:
        raise ValidationError("Enter expiry as MM/YYYY or YYYY-MM-DD.") from error


@transaction.atomic
def create_purchase_bill(data, user=None):
    supplier = data.get("supplier")
    if not supplier:
        raise ValidationError("Choose a supplier.")
    try:
        supplier_id = int(supplier)
    except (TypeError, ValueError) as error:
        raise ValidationError("Choose a valid supplier.") from error
    supplier_obj = Supplier.objects.filter(pk=supplier_id).first()
    if supplier_obj is None:
        raise ValidationError("The selected supplier was not found.")

    lines = data.get("items") or []
    if not lines:
        raise ValidationError("Add at least one medicine to the purchase bill.")
    if not isinstance(lines, list) or any(not isinstance(line, dict) for line in lines):
        raise ValidationError("Purchase items must be a list of medicine lines.")
    store = StoreSettings.get_solo()
    is_interstate = supplier_obj.state != store.state
    bill_date = data.get("bill_date") or timezone.localdate()
    if isinstance(bill_date, str):
        try:
            bill_date = date.fromisoformat(bill_date)
        except ValueError as error:
            raise ValidationError("Enter a valid bill date.") from error

    bill = PurchaseBill(
        supplier=supplier_obj,
        bill_no=str(data.get("bill_no") or "").strip(),
        bill_date=bill_date,
        is_interstate=is_interstate,
        created_by=user if getattr(user, "is_authenticated", False) else None,
    )
    if not bill.bill_no:
        raise ValidationError("Supplier invoice number is required.")

    pending = []
    bill_totals = {
        "taxable": Decimal("0"),
        "cgst": Decimal("0"),
        "sgst": Decimal("0"),
        "igst": Decimal("0"),
    }
    for line in lines:
        medicine = Medicine.objects.filter(
            pk=line.get("medicine_id") or line.get("medicine")
        ).first()
        if medicine is None:
            raise ValidationError("One of the selected medicines was not found.")
        qty = _money(line.get("qty_strips") or line.get("qty"))
        free = _money(line.get("free_strips", 0))
        rate = _money(line.get("purchase_rate"))
        mrp = _money(line.get("mrp"))
        discount = _money(line.get("discount_pct", 0))
        if qty <= 0 or qty != qty.to_integral_value() or free != free.to_integral_value():
            raise ValidationError("Purchase and free strip quantities must be whole numbers.")
        if discount > 100:
            raise ValidationError("Discount must be between 0 and 100 percent.")
        try:
            gst_rate = int(line.get("gst_rate", medicine.gst_rate))
        except (TypeError, ValueError) as error:
            raise ValidationError("Choose a valid GST rate.") from error
        if gst_rate not in {0, 5, 12, 18, 28}:
            raise ValidationError("Choose a valid GST rate.")
        batch_no = str(line.get("batch_no") or "").strip()
        if not batch_no:
            raise ValidationError(f"Enter a batch number for {medicine.name}.")
        taxable = (qty * rate * (Decimal("1") - discount / Decimal("100"))).quantize(
            CENT, rounding=ROUND_HALF_UP
        )
        tax = (taxable * Decimal(gst_rate) / Decimal("100")).quantize(
            CENT, rounding=ROUND_HALF_UP
        )
        cgst = Decimal("0") if is_interstate else (tax / 2).quantize(CENT, rounding=ROUND_HALF_UP)
        sgst = Decimal("0") if is_interstate else tax - cgst
        igst = tax if is_interstate else Decimal("0")
        pending.append(
            {
                "medicine": medicine,
                "batch_no": batch_no,
                "expiry_date": _expiry(line.get("expiry_date")),
                "qty": int(qty),
                "free": int(free),
                "rate": rate,
                "mrp": mrp,
                "gst_rate": gst_rate,
                "discount": discount,
                "taxable": taxable,
                "cgst": cgst,
                "sgst": sgst,
                "igst": igst,
                "total": taxable + cgst + sgst + igst,
            }
        )
        bill_totals["taxable"] += taxable
        bill_totals["cgst"] += cgst
        bill_totals["sgst"] += sgst
        bill_totals["igst"] += igst

    bill.taxable = bill_totals["taxable"]
    bill.cgst = bill_totals["cgst"]
    bill.sgst = bill_totals["sgst"]
    bill.igst = bill_totals["igst"]
    bill.grand_total = sum(bill_totals.values())
    bill.save()

    for line in pending:
        batch, _ = Batch.objects.select_for_update().get_or_create(
            medicine=line["medicine"],
            batch_no=line["batch_no"],
            defaults={
                "expiry_date": line["expiry_date"],
                "mrp": line["mrp"],
                "purchase_rate": line["rate"],
                "qty_units": 0,
            },
        )
        if batch.expiry_date != line["expiry_date"] or batch.mrp != line["mrp"]:
            batch.expiry_date = line["expiry_date"]
            batch.mrp = line["mrp"]
        batch.purchase_rate = line["rate"]
        batch.qty_units += (line["qty"] + line["free"]) * line["medicine"].pack_size
        batch.save()
        PurchaseItem.objects.create(
            bill=bill,
            medicine=line["medicine"],
            batch=batch,
            qty_strips=line["qty"],
            free_strips=line["free"],
            purchase_rate=line["rate"],
            mrp=line["mrp"],
            gst_rate=line["gst_rate"],
            discount_pct=line["discount"],
            taxable=line["taxable"],
            cgst=line["cgst"],
            sgst=line["sgst"],
            igst=line["igst"],
            total=line["total"],
        )
    return bill
