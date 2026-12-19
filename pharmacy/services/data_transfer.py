import sqlite3
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.utils import timezone

from pharmacy.models import (
    Batch,
    Customer,
    Medicine,
    PrescriptionLog,
    PurchaseBill,
    PurchaseItem,
    SalesInvoice,
    SalesItem,
    StoreSettings,
    Supplier,
)
from pharmacy.validators import validate_gstin

SECTIONS = {
    "store_settings": StoreSettings,
    "medicines": Medicine,
    "suppliers": Supplier,
    "customers": Customer,
    "batches": Batch,
    "purchase_bills": PurchaseBill,
    "purchase_items": PurchaseItem,
    "sales_invoices": SalesInvoice,
    "sales_items": SalesItem,
    "prescription_logs": PrescriptionLog,
}
REFERENCE_FIELDS = {
    "batches": {"medicine_id": "medicines"},
    "purchase_bills": {"supplier_id": "suppliers"},
    "purchase_items": {
        "bill_id": "purchase_bills",
        "medicine_id": "medicines",
        "batch_id": "batches",
    },
    "sales_invoices": {"customer_id": "customers"},
    "sales_items": {
        "invoice_id": "sales_invoices",
        "medicine_id": "medicines",
        "batch_id": "batches",
    },
    "prescription_logs": {
        "invoice_id": "sales_invoices",
        "medicine_id": "medicines",
        "batch_id": "batches",
    },
}
MAX_ERRORS = 200


def _fields(model):
    return [
        field
        for field in model._meta.concrete_fields
        if field.name != "created_by"
    ]


def _key(field):
    return field.attname if field.is_relation else field.name


def _serialize(value):
    if value is None:
        return None
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def export_all():
    data = {}
    for section, model in SECTIONS.items():
        fields = _fields(model)
        data[section] = [
            {
                _key(field): _serialize(getattr(record, field.attname))
                for field in fields
            }
            for record in model.objects.order_by("id")
        ]
    return {
        "format": "mederp-backup",
        "version": 1,
        "exported_at": timezone.now().isoformat(),
        "data": data,
    }


def _decimal(record, field):
    try:
        return Decimal(str(record[field]))
    except (KeyError, InvalidOperation, TypeError, ValueError):
        return None


def _integer(value):
    return type(value) is int and value > 0


def _as_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    return str(value).strip().casefold() in {"true", "yes", "y", "1"}


def _close(left, right, tolerance):
    return left is not None and right is not None and abs(left - right) <= tolerance


def validate_backup(payload):
    errors = []

    def add(message):
        if len(errors) < MAX_ERRORS:
            errors.append(message)

    if not isinstance(payload, dict):
        return ["backup: document must be a JSON object."]
    if payload.get("format") != "mederp-backup":
        add("backup: format must be mederp-backup.")
    if type(payload.get("version")) is not int or payload.get("version") != 1:
        add("backup: unsupported version.")
    data = payload.get("data")
    if not isinstance(data, dict):
        add("backup: data must be an object.")
        return errors
    for section in SECTIONS:
        if section not in data:
            add(f"data: missing section {section}.")
    for section in data.keys() - SECTIONS.keys():
        add(f"data: unknown section {section}.")

    records = {}
    ids = {}
    expected = {
        section: {_key(field) for field in _fields(model)}
        for section, model in SECTIONS.items()
    }
    for section, model in SECTIONS.items():
        section_records = data.get(section)
        if not isinstance(section_records, list):
            if section in data:
                add(f"data.{section}: must be a list.")
            records[section] = []
            ids[section] = {}
            continue
        valid_records = []
        by_id = {}
        seen_ids = set()
        for index, record in enumerate(section_records, start=1):
            if not isinstance(record, dict):
                add(f"{section}[index={index}]: record must be an object.")
                continue
            record_id = record.get("id")
            label = f"{section}[id={record_id}]" if record_id is not None else f"{section}[index={index}]"
            unknown = record.keys() - expected[section]
            missing = expected[section] - record.keys()
            for key in sorted(unknown, key=str):
                add(f"{label}: unknown field {key}.")
            for key in sorted(missing):
                add(f"{label}: missing field {key}.")
            if not _integer(record_id):
                add(f"{label}: id must be a positive integer.")
            elif record_id in seen_ids:
                add(f"{label}: duplicate id.")
            else:
                seen_ids.add(record_id)
                by_id[record_id] = record

            if not unknown and not missing:
                values = {
                    key: value
                    for key, value in record.items()
                    if key in expected[section]
                }
                try:
                    instance = model(**values)
                    excluded = [
                        field.name
                        for field in model._meta.fields
                        if field.is_relation
                    ]
                    if record.get("created_at") is None and "created_at" in expected[section]:
                        excluded.append("created_at")
                    instance.full_clean(
                        validate_unique=False,
                        validate_constraints=False,
                        exclude=excluded,
                    )
                except (
                    ValidationError,
                    TypeError,
                    ValueError,
                    AttributeError,
                    OverflowError,
                ) as error:
                    for field, field_messages in getattr(error, "message_dict", {}).items():
                        for message in field_messages:
                            add(f"{label}: {field}: {message}")
                    if not getattr(error, "message_dict", None):
                        messages = (
                            error.messages
                            if isinstance(error, ValidationError)
                            else [str(error)]
                        )
                        for message in messages:
                            add(f"{label}: {message}")
            valid_records.append(record)
        records[section] = valid_records
        ids[section] = by_id

    if isinstance(data.get("store_settings"), list) and len(data["store_settings"]) != 1:
        add("store_settings: exactly one record is required.")

    def fk_value(section, record, field, nullable=False):
        value = record.get(field)
        label = f"{section}[id={record.get('id', '?')}]"
        if value is None and nullable:
            return None
        if not _integer(value):
            add(f"{label}: {field} must be a positive integer.")
            return None
        return value

    for section, mapping in REFERENCE_FIELDS.items():
        for record in records.get(section, []):
            for field, target in mapping.items():
                nullable = section == "sales_invoices" and field == "customer_id"
                value = fk_value(section, record, field, nullable=nullable)
                if value is not None and value not in ids.get(target, {}):
                    add(
                        f"{section}[id={record.get('id', '?')}]: {field} {value} "
                        f"does not exist in file."
                    )

    unique_rules = (
        ("medicines", ("barcode",), "barcode"),
        ("batches", ("medicine_id", "batch_no"), "medicine/batch number"),
        ("purchase_bills", ("supplier_id", "bill_no"), "supplier/bill number"),
        ("sales_invoices", ("invoice_no",), "invoice number"),
    )
    for section, fields, display in unique_rules:
        seen = set()
        for record in records.get(section, []):
            values = tuple(record.get(field) for field in fields)
            if section == "medicines" and values[0] is None:
                continue
            try:
                hash(values)
            except TypeError:
                continue
            if values in seen:
                add(
                    f"{section}[id={record.get('id', '?')}]: duplicate {display}."
                )
            else:
                seen.add(values)

    for section, field, state_field in (
        ("store_settings", "gstin", "state"),
        ("suppliers", "gstin", "state"),
        ("customers", "gstin", "state"),
    ):
        for record in records.get(section, []):
            value = record.get(field)
            if value:
                try:
                    validate_gstin(value, record.get(state_field))
                except ValidationError as error:
                    for message in error.messages:
                        add(
                            f"{section}[id={record.get('id', '?')}]: {field}: {message}"
                        )

    medicine_ids = ids.get("medicines", {})
    batches = ids.get("batches", {})
    for section in ("purchase_items", "sales_items", "prescription_logs"):
        for record in records.get(section, []):
            medicine_id = record.get("medicine_id")
            batch_id = record.get("batch_id")
            batch = batches.get(batch_id) if type(batch_id) is int else None
            if (
                batch
                and type(medicine_id) is int
                and medicine_id in medicine_ids
                and batch.get("medicine_id") != medicine_id
            ):
                add(
                    f"{section}[id={record.get('id', '?')}]: batch medicine does not match medicine_id."
                )
            if section == "prescription_logs":
                if record.get("schedule") not in {"H", "H1", "X"}:
                    add(
                        f"{section}[id={record.get('id', '?')}]: schedule must be H, H1 or X."
                    )
                if batch and record.get("expiry_date") != batch.get("expiry_date"):
                    add(
                        f"{section}[id={record.get('id', '?')}]: expiry_date does not match batch."
                    )

    line_totals = {}
    for record in records.get("sales_items", []):
        record_id = record.get("id", "?")
        medicine_id = record.get("medicine_id")
        medicine = medicine_ids.get(medicine_id) if type(medicine_id) is int else None
        qty = _decimal(record, "qty")
        qty_units = record.get("qty_units")
        if medicine and qty is not None and type(qty_units) is int:
            try:
                pack_size = Decimal(str(medicine["pack_size"]))
            except (InvalidOperation, TypeError, ValueError):
                pack_size = None
            if record.get("unit_mode") == "strip" and pack_size is not None:
                if qty * pack_size != Decimal(qty_units):
                    add(f"sales_items[id={record_id}]: strip qty does not match qty_units.")
            elif record.get("unit_mode") == "tablet":
                if qty != Decimal(qty_units) or qty != qty.to_integral_value():
                    add(f"sales_items[id={record_id}]: tablet qty does not match qty_units.")
        net = _decimal(record, "net")
        tax_sum = sum(
            (_decimal(record, field) or Decimal("0"))
            for field in ("taxable", "cgst", "sgst", "igst")
        )
        if not _close(net, tax_sum, Decimal("0.02")):
            add(f"sales_items[id={record_id}]: net does not equal taxable plus tax.")
        invoice_id = record.get("invoice_id")
        if type(invoice_id) is int:
            totals = line_totals.setdefault(
                invoice_id,
                {field: Decimal("0") for field in ("taxable", "cgst", "sgst", "igst")},
            )
            for field in totals:
                totals[field] += _decimal(record, field) or Decimal("0")

    for record in records.get("sales_invoices", []):
        record_id = record.get("id", "?")
        invoice_id = record.get("id")
        total = line_totals.get(
            invoice_id if type(invoice_id) is int else None,
            {field: Decimal("0") for field in ("taxable", "cgst", "sgst", "igst")},
        )
        if not any(line.get("invoice_id") == invoice_id for line in records.get("sales_items", [])):
            add(f"sales_invoices[id={record_id}]: invoice must have at least one item.")
        for field in total:
            if not _close(_decimal(record, field), total[field], Decimal("0.05")):
                add(f"sales_invoices[id={record_id}]: {field} does not match its sales items.")
        component_total = sum(
            (_decimal(record, field) or Decimal("0"))
            for field in ("taxable", "cgst", "sgst", "igst")
        )
        round_off = _decimal(record, "round_off")
        grand_total = _decimal(record, "grand_total")
        if not _close(grand_total, component_total + (round_off or Decimal("0")), Decimal("0.01")):
            add(f"sales_invoices[id={record_id}]: grand_total does not match totals and round_off.")
        if round_off is None or abs(round_off) > Decimal("0.50"):
            add(f"sales_invoices[id={record_id}]: round_off must be within 0.50.")
        interstate = _as_bool(record.get("is_interstate"))
        for line in records.get("sales_items", []):
            if line.get("invoice_id") != record.get("id"):
                continue
            prohibited = ("cgst", "sgst") if interstate else ("igst",)
            if any((_decimal(line, field) or Decimal("0")) != 0 for field in prohibited):
                add(f"sales_invoices[id={record_id}]: tax type is inconsistent with interstate status.")
                break

    purchase_totals = {}
    for record in records.get("purchase_items", []):
        record_id = record.get("id", "?")
        total = _decimal(record, "total")
        components = sum(
            (_decimal(record, field) or Decimal("0"))
            for field in ("taxable", "cgst", "sgst", "igst")
        )
        if not _close(total, components, Decimal("0.02")):
            add(f"purchase_items[id={record_id}]: total does not equal taxable plus tax.")
        bill_id = record.get("bill_id")
        if type(bill_id) is int:
            totals = purchase_totals.setdefault(
                bill_id,
                {field: Decimal("0") for field in ("taxable", "cgst", "sgst", "igst")},
            )
            for field in totals:
                totals[field] += _decimal(record, field) or Decimal("0")

    for record in records.get("purchase_bills", []):
        record_id = record.get("id", "?")
        bill_id = record.get("id")
        total = purchase_totals.get(
            bill_id if type(bill_id) is int else None,
            {field: Decimal("0") for field in ("taxable", "cgst", "sgst", "igst")},
        )
        for field in total:
            if not _close(_decimal(record, field), total[field], Decimal("0.05")):
                add(f"purchase_bills[id={record_id}]: {field} does not match its purchase items.")
        components = sum(
            (_decimal(record, field) or Decimal("0"))
            for field in ("taxable", "cgst", "sgst", "igst")
        )
        if not _close(_decimal(record, "grand_total"), components, Decimal("0.01")):
            add(f"purchase_bills[id={record_id}]: grand_total does not equal taxable plus tax.")

    return errors[:MAX_ERRORS]


def sqlite_backup_to(path):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    connection.ensure_connection()
    destination = sqlite3.connect(str(target))
    try:
        connection.connection.backup(destination)
    finally:
        destination.close()
    return target


def _parse_datetime(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


@transaction.atomic
def _replace_records(data):
    delete_order = (
        PrescriptionLog,
        SalesItem,
        SalesInvoice,
        PurchaseItem,
        PurchaseBill,
        Batch,
        Customer,
        Supplier,
        Medicine,
        StoreSettings,
    )
    for model in delete_order:
        model.objects.all().delete()

    for section, model in SECTIONS.items():
        objects = []
        created_times = []
        for record in data[section]:
            values = {key: value for key, value in record.items()}
            created_at = values.get("created_at")
            if "created_at" in values:
                values["created_at"] = _parse_datetime(created_at)
            objects.append(model(**values))
            if created_at is not None:
                created_times.append((record["id"], created_at))
        if objects:
            model.objects.bulk_create(objects)
        if created_times and any(field.name == "created_at" for field in model._meta.fields):
            for record_id, created_at in created_times:
                model.objects.filter(pk=record_id).update(created_at=_parse_datetime(created_at))


def restore_all(payload):
    errors = validate_backup(payload)
    if errors:
        raise ValidationError(errors)
    backup_dir = Path(settings.DATA_DIR) / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M%S")
    backup_path = backup_dir / f"pre-restore-{stamp}.sqlite3"
    if backup_path.exists():
        suffix = 1
        while backup_path.exists():
            backup_path = backup_dir / f"pre-restore-{stamp}-{suffix:02d}.sqlite3"
            suffix += 1
    sqlite_backup_to(backup_path)
    _replace_records(payload["data"])
    return backup_path
