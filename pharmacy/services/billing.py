from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from pharmacy.models import (
    Batch,
    Customer,
    Medicine,
    PrescriptionLog,
    SalesInvoice,
    SalesItem,
    StoreSettings,
)
from pharmacy.services.gst import (
    BatchInfo,
    compute_mrp_inclusive_gst,
    select_fefo_batches,
    validate_schedule_h_requirements,
)

CENT = Decimal("0.01")
RUPEE = Decimal("1")


def _amount(value):
    try:
        return Decimal(str(value or 0))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValidationError("Enter a valid amount or quantity.") from error


def financial_year(day):
    year = day.year if day.month >= 4 else day.year - 1
    return f"{year}-{str(year + 1)[-2:]}"


def _next_invoice_number(day, prefix):
    start_year = day.year if day.month >= 4 else day.year - 1
    start = date(start_year, 4, 1)
    end = date(start_year + 1, 3, 31)
    last = (
        SalesInvoice.objects.filter(date__range=(start, end), invoice_no__startswith=f"{prefix}/")
        .order_by("-id")
        .values_list("invoice_no", flat=True)
        .first()
    )
    sequence = int(last.rsplit("/", 1)[-1]) + 1 if last else 1
    return f"{prefix}/{financial_year(day)}/{sequence:05d}"


def _line_units(qty, unit_mode, pack_size):
    value = _amount(qty)
    if value <= 0:
        raise ValidationError("Quantity must be greater than zero.")
    if unit_mode == "tablet":
        if value != value.to_integral_value():
            raise ValidationError("Tablet quantity must be a whole number.")
        return int(value)
    if unit_mode != "strip":
        raise ValidationError("Choose Strip or Tablet for the unit.")
    units = value * pack_size
    if units != units.to_integral_value():
        raise ValidationError("Strip quantity must resolve to a whole tablet unit.")
    return int(units)


def _batch_allocations(medicine, requested_units, batch_ref, today):
    queryset = Batch.objects.select_for_update().filter(medicine=medicine)
    if batch_ref:
        batch = queryset.filter(batch_no=str(batch_ref)).first()
        if batch is None and str(batch_ref).isdigit():
            batch = queryset.filter(pk=int(batch_ref)).first()
        if batch is None:
            raise ValidationError(f"Batch {batch_ref} was not found for {medicine.name}.")
        if batch.expiry_date < today:
            raise ValidationError(f"Batch {batch.batch_no} has expired.")
        if batch.qty_units < requested_units:
            raise ValidationError(
                f"Batch {batch.batch_no} has only {batch.qty_units} tablet units in stock."
            )
        return [(batch, requested_units)]

    batches = list(
        queryset.filter(expiry_date__gte=today, qty_units__gt=0).order_by("expiry_date", "id")
    )
    infos = [
        BatchInfo(
            batch_no=str(batch.pk),
            expiry_date=batch.expiry_date,
            qty_available=batch.qty_units,
            mrp=float(batch.mrp),
        )
        for batch in batches
    ]
    try:
        selected = select_fefo_batches(infos, requested_units, as_of=today - timedelta(days=1))
    except ValueError as error:
        raise ValidationError(str(error)) from error
    by_id = {str(batch.pk): batch for batch in batches}
    return [(by_id[item["batch_no"]], int(item["qty"])) for item in selected]


@transaction.atomic
def create_sales_invoice(data, user=None):
    data = data if isinstance(data, dict) else {}
    lines = data.get("items") or []
    if not lines:
        raise ValidationError("Add at least one medicine to the bill.")
    if not isinstance(lines, list) or any(not isinstance(line, dict) for line in lines):
        raise ValidationError("Bill items must be a list of medicine lines.")

    store = StoreSettings.get_solo()
    day = data.get("date") or timezone.localdate()
    if isinstance(day, str):
        try:
            day = date.fromisoformat(day)
        except ValueError as error:
            raise ValidationError("Enter a valid invoice date.") from error
    customer = None
    customer_id = data.get("customer_id") or data.get("customer")
    if customer_id and str(customer_id).isdigit():
        customer = Customer.objects.filter(pk=int(customer_id)).first()
        if customer is None:
            raise ValidationError("The selected customer was not found.")
    elif customer_id:
        raise ValidationError("Choose a valid customer.")
    customer_name = data.get("customer_name") or (customer.name if customer else "Walk-in Customer")
    customer_phone = data.get("customer_phone") or (customer.phone if customer else "")
    is_interstate = bool(customer and customer.state and customer.state != store.state)
    payment_mode = data.get("payment_mode", "Cash")
    if payment_mode not in {"Cash", "UPI", "Card", "Credit"}:
        raise ValidationError("Choose a valid payment mode.")

    restricted = []
    for line in lines:
        medicine = Medicine.objects.filter(
            pk=line.get("medicine_id") or line.get("medicine"), is_active=True
        ).first()
        if medicine and medicine.schedule in {"H", "H1", "X"}:
            restricted.append({"item_name": medicine.name, "drug_schedule": medicine.schedule})
    missing = validate_schedule_h_requirements(
        restricted, data.get("patient_name", ""), data.get("doctor_name", "")
    )
    if missing:
        raise ValidationError(
            "Patient name and prescribing doctor are required for: " + ", ".join(missing)
        )

    invoice = SalesInvoice(
        invoice_no=_next_invoice_number(day, store.invoice_prefix),
        date=day,
        customer=customer,
        customer_name=customer_name,
        customer_phone=customer_phone,
        patient_name=data.get("patient_name", "").strip(),
        patient_phone=data.get("patient_phone", "").strip(),
        doctor_name=data.get("doctor_name", "").strip(),
        doctor_reg_no=data.get("doctor_reg_no", "").strip(),
        is_interstate=is_interstate,
        payment_mode=payment_mode,
        created_by=user if getattr(user, "is_authenticated", False) else None,
    )

    totals = {
        "gross": Decimal("0"),
        "discount": Decimal("0"),
        "taxable": Decimal("0"),
        "cgst": Decimal("0"),
        "sgst": Decimal("0"),
        "igst": Decimal("0"),
    }
    pending_items = []
    today = timezone.localdate()
    for line in lines:
        medicine_id = line.get("medicine_id") or line.get("medicine")
        medicine = Medicine.objects.filter(pk=medicine_id, is_active=True).first()
        if medicine is None:
            raise ValidationError("One of the selected medicines is unavailable.")
        unit_mode = line.get("unit_mode", "strip")
        requested_units = _line_units(line.get("qty"), unit_mode, medicine.pack_size)
        allocations = _batch_allocations(
            medicine,
            requested_units,
            line.get("batch_id") or line.get("batch_no") or line.get("batch"),
            today,
        )
        discount_pct = _amount(line.get("discount_pct", 0))
        if discount_pct < 0 or discount_pct > 100:
            raise ValidationError("Discount must be between 0 and 100 percent.")

        for batch, allocated_units in allocations:
            if line.get("rate") is not None and _amount(line["rate"]) > batch.mrp:
                raise ValidationError(f"Sale rate for {medicine.name} exceeds batch MRP.")
            qty = (
                Decimal(allocated_units) / Decimal(medicine.pack_size)
                if unit_mode == "strip"
                else Decimal(allocated_units)
            )
            breakdown = compute_mrp_inclusive_gst(
                mrp=float(batch.mrp),
                qty=float(qty),
                gst_rate=medicine.gst_rate,
                discount_pct=float(discount_pct),
                is_interstate=is_interstate,
                unit_mode=unit_mode,
                pack_size=medicine.pack_size,
            )
            values = {
                "gross": Decimal(str(breakdown["gross_mrp"])),
                "discount": Decimal(str(breakdown["discount_amount"])),
                "taxable": Decimal(str(breakdown["taxable_value"])),
                "cgst": Decimal(str(breakdown["cgst"])),
                "sgst": Decimal(str(breakdown["sgst"])),
                "igst": Decimal(str(breakdown["igst"])),
                "net": Decimal(str(breakdown["net_payable"])),
            }
            for key in totals:
                totals[key] += values[key]
            batch.qty_units -= allocated_units
            batch.save(update_fields=["qty_units"])
            pending_items.append(
                SalesItem(
                    invoice=invoice,
                    medicine=medicine,
                    batch=batch,
                    hsn_code=medicine.hsn_code,
                    unit_mode=unit_mode,
                    qty=qty,
                    qty_units=allocated_units,
                    mrp=batch.mrp,
                    gst_rate=medicine.gst_rate,
                    discount_pct=discount_pct,
                    taxable=values["taxable"],
                    cgst=values["cgst"],
                    sgst=values["sgst"],
                    igst=values["igst"],
                    net=values["net"],
                )
            )

    unrounded_total = totals["taxable"] + totals["cgst"] + totals["sgst"] + totals["igst"]
    rounded_total = unrounded_total.quantize(RUPEE, rounding=ROUND_HALF_UP)
    invoice.gross = totals["gross"]
    invoice.discount = totals["discount"]
    invoice.taxable = totals["taxable"]
    invoice.cgst = totals["cgst"]
    invoice.sgst = totals["sgst"]
    invoice.igst = totals["igst"]
    invoice.round_off = (rounded_total - unrounded_total).quantize(CENT)
    invoice.grand_total = rounded_total.quantize(CENT)
    invoice.save()

    for item in pending_items:
        item.invoice = invoice
        item.save()
        if item.medicine.schedule in {"H", "H1", "X"}:
            PrescriptionLog.objects.create(
                date=day,
                invoice=invoice,
                schedule=item.medicine.schedule,
                patient_name=invoice.patient_name,
                patient_phone=invoice.patient_phone,
                doctor_name=invoice.doctor_name,
                doctor_reg_no=invoice.doctor_reg_no,
                medicine=item.medicine,
                batch=item.batch,
                expiry_date=item.batch.expiry_date,
                qty_units=item.qty_units,
            )

    return invoice


@transaction.atomic
def cancel_invoice(invoice):
    invoice = SalesInvoice.objects.select_for_update().get(pk=invoice.pk)
    if invoice.status == "Cancelled":
        return invoice
    for item in invoice.items.select_related("batch"):
        batch = Batch.objects.select_for_update().get(pk=item.batch_id)
        batch.qty_units += item.qty_units
        batch.save(update_fields=["qty_units"])
    invoice.status = "Cancelled"
    invoice.save(update_fields=["status"])
    return invoice
