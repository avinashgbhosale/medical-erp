import csv
import io
import json
import re
from copy import copy

from django.core.exceptions import ValidationError
from django.db import transaction

from pharmacy.models import INDIAN_STATES, Medicine, Supplier
from pharmacy.validators import validate_gstin

MASTER_FIELDS = {
    "medicines": (
        "name",
        "salt_composition",
        "manufacturer",
        "hsn_code",
        "gst_rate",
        "schedule",
        "pack_size",
        "rack_location",
        "mrp",
        "barcode",
        "reorder_level",
        "is_active",
    ),
    "suppliers": (
        "name",
        "gstin",
        "phone",
        "address",
        "state",
        "drug_license_no",
    ),
}
REQUIRED_FIELDS = {
    "medicines": {"name", "gst_rate", "pack_size", "mrp"},
    "suppliers": {"name", "gstin", "state"},
}
IMPORT_OPTIONAL_FIELDS = {"phone", "address", "drug_license_no"}
STATE_CODES = {
    name: label.split("-", 1)[0].strip()
    for name, label in INDIAN_STATES
}
INTEGER_PATTERN = re.compile(r"^[0-9]+$")


def export_master(kind):
    fields = MASTER_FIELDS[kind]
    model = Medicine if kind == "medicines" else Supplier
    records = []
    for instance in model.objects.order_by("id"):
        record = {}
        for field in fields:
            value = getattr(instance, field)
            if field == "is_active":
                record[field] = value
            elif value is None:
                record[field] = None
            else:
                record[field] = str(value) if field == "mrp" else value
        records.append(record)
    return {
        "format": f"mederp-{kind}",
        "version": 1,
        "records": records,
    }


def _normalize_state(value):
    state = str(value or "").strip()
    for name, code in STATE_CODES.items():
        if state.casefold() == name.casefold() or state == code:
            return name
    raise ValueError(f"Unknown Indian state or state code: {state or '(blank)'}")


def _parse_integer(value, field):
    text = str(value or "").strip()
    if not INTEGER_PATTERN.fullmatch(text):
        raise ValueError(f"{field} must be a whole number.")
    return int(text)


def _row_values(kind, raw):
    values = {}
    for key, value in raw.items():
        if key in MASTER_FIELDS[kind]:
            values[key] = value.strip() if isinstance(value, str) else value

    if kind == "medicines":
        if "gst_rate" in values:
            rate = str(values["gst_rate"] or "").strip()
            values["gst_rate"] = _parse_integer(
                rate[:-1] if rate.endswith("%") else rate, "gst_rate"
            )
        if "schedule" in values:
            values["schedule"] = str(values["schedule"] or "").strip().upper() or "OTC"
        if "pack_size" in values and values["pack_size"] not in (None, ""):
            values["pack_size"] = _parse_integer(values["pack_size"], "pack_size")
        if "reorder_level" in values:
            values["reorder_level"] = _parse_integer(
                values["reorder_level"] or "0", "reorder_level"
            )
        if "barcode" in values:
            values["barcode"] = str(values["barcode"] or "").strip() or None
        if "is_active" in values:
            active = str(values["is_active"] if values["is_active"] is not None else "").strip().casefold()
            if not active:
                values["is_active"] = True
            elif active in {"yes", "true", "1", "y"}:
                values["is_active"] = True
            elif active in {"no", "false", "0", "n"}:
                values["is_active"] = False
            else:
                raise ValueError("is_active must be yes/no, true/false, 1/0 or y/n.")
    else:
        if "gstin" in values:
            values["gstin"] = str(values["gstin"] or "").strip().upper()
        if "state" in values:
            values["state"] = _normalize_state(values["state"])
    return values


def parse_master_file(kind, filename, content):
    if kind not in MASTER_FIELDS:
        raise ValidationError("Unknown master-data type.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValidationError("File must be UTF-8 encoded.") from error

    extension = filename.rsplit(".", 1)[-1].casefold() if "." in filename else ""
    sniffed = text.lstrip()[:1]
    file_type = extension if extension in {"csv", "json"} else (
        "json" if sniffed in {"{", "["} else "csv"
    )
    warnings = []
    if file_type == "json":
        try:
            document = json.loads(text)
        except json.JSONDecodeError as error:
            raise ValidationError(f"Invalid JSON: {error.msg}.") from error
        if isinstance(document, dict):
            expected_format = f"mederp-{kind}"
            if document.get("format") != expected_format:
                raise ValidationError(f"JSON format must be {expected_format}.")
            if type(document.get("version")) is not int or document.get("version") != 1:
                raise ValidationError("Unsupported JSON import version.")
            rows = document.get("records")
        else:
            rows = document
        if not isinstance(rows, list):
            raise ValidationError("JSON file must contain a list of records.")
        raw_rows = []
        for index, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                raw_rows.append((index, row))
                continue
            raw_rows.append(
                (
                    index,
                    {
                        str(key).strip().lower(): value
                        for key, value in row.items()
                    },
                )
            )
        headers = {
            key
            for _row_number, row in raw_rows
            if isinstance(row, dict)
            for key in row
        }
    else:
        reader = csv.DictReader(io.StringIO(text, newline=""))
        if not reader.fieldnames:
            raise ValidationError("CSV file must include a header row.")
        headers_list = [str(field or "").strip().lower() for field in reader.fieldnames]
        if len(headers_list) != len(set(headers_list)):
            raise ValidationError("CSV headers must not contain duplicates.")
        headers = set(headers_list)
        raw_rows = []
        for row in reader:
            if row is None or not any(value not in (None, "") for value in row.values()):
                continue
            row_number = reader.line_num
            if None in row:
                raw_rows.append((row_number, "CSV row contains more values than headers."))
                continue
            raw_rows.append(
                (
                    row_number,
                    {
                        str(key).strip().lower(): value
                        for key, value in row.items()
                    },
                )
            )

    missing = REQUIRED_FIELDS[kind] - headers
    if missing:
        raise ValidationError(
            "Missing required columns: " + ", ".join(sorted(missing)) + "."
        )
    unknown = headers - set(MASTER_FIELDS[kind])
    if unknown:
        warnings.append("Unknown columns ignored: " + ", ".join(sorted(unknown)) + ".")
    if len(raw_rows) > 5000:
        raise ValidationError("Import files may contain at most 5000 rows.")
    return raw_rows, warnings


def _matching_medicine(values, medicines):
    barcode = values.get("barcode")
    name_key = str(values.get("name", "")).strip().casefold()
    manufacturer_key = str(values.get("manufacturer", "")).strip().casefold()
    name_matches = [
        item
        for item in medicines
        if item.name.strip().casefold() == name_key
        and item.manufacturer.strip().casefold() == manufacturer_key
    ]
    barcode_match = next(
        (item for item in medicines if barcode and item.barcode == barcode), None
    )
    if barcode_match and name_matches and any(
        item.pk != barcode_match.pk for item in name_matches
    ):
        return None, "Barcode matches one medicine while name and manufacturer match another."
    return barcode_match or (name_matches[0] if name_matches else None), None


def preview_master_import(kind, raw_rows):
    model = Medicine if kind == "medicines" else Supplier
    fields = MASTER_FIELDS[kind]
    existing = list(model.objects.order_by("id"))
    seen = {}
    matched_rows = {}
    rows = []
    plan = []
    counts = {"add": 0, "update": 0, "unchanged": 0, "error": 0}

    for row_number, raw in raw_rows:
        name = ""
        messages = []
        instance = None
        excluded = []
        if not isinstance(raw, dict):
            messages.append("Each row must be an object.")
            values = {}
        else:
            missing = REQUIRED_FIELDS[kind] - raw.keys()
            if missing:
                messages.extend(
                    f"Missing required value: {field}."
                    for field in sorted(missing)
                )
            try:
                values = _row_values(kind, raw)
            except (TypeError, ValueError, OverflowError) as error:
                values = {}
                messages.append(str(error))
            name = str(values.get("name", raw.get("name", "")) or "").strip()

        if isinstance(raw, dict):
            duplicate_keys = []
            if kind == "medicines":
                barcode = values.get("barcode")
                if barcode:
                    duplicate_keys.append(("barcode", str(barcode).casefold()))
                name_key = str(values.get("name", "")).strip().casefold()
                manufacturer_key = str(values.get("manufacturer", "")).strip().casefold()
                if name_key:
                    duplicate_keys.append(("name", name_key, manufacturer_key))
            else:
                gstin = str(values.get("gstin", "")).strip().upper()
                if gstin:
                    duplicate_keys.append(("gstin", gstin))
            for key in duplicate_keys:
                if key in seen:
                    messages.append(f"Duplicate value first seen on row {seen[key]}.")
                else:
                    seen[key] = row_number

        if isinstance(raw, dict) and kind == "medicines":
            instance, conflict = _matching_medicine(values, existing)
            if conflict:
                messages.append(conflict)
        elif isinstance(raw, dict):
            gstin = str(values.get("gstin", "")).strip().upper()
            instance = next((item for item in existing if gstin and item.gstin.upper() == gstin), None)

        if instance is not None:
            if instance.pk in matched_rows:
                messages.append(
                    f"This row also matches the record selected on row {matched_rows[instance.pk]}."
                )
            else:
                matched_rows[instance.pk] = row_number

        action = "add" if instance is None else "update"
        if isinstance(raw, dict) and not messages:
            target = copy(instance) if instance is not None else model()
            for field, value in values.items():
                setattr(target, field, value)
            if kind == "suppliers":
                excluded = [
                    field
                    for field in IMPORT_OPTIONAL_FIELDS
                    if not values.get(field)
                ]
            try:
                target.full_clean(exclude=excluded)
                if kind == "suppliers":
                    validate_gstin(target.gstin, target.state)
            except ValidationError as error:
                if getattr(error, "message_dict", None):
                    messages.extend(
                        f"{field}: {message}"
                        for field, field_messages in error.message_dict.items()
                        for message in field_messages
                    )
                else:
                    messages.extend(error.messages)
            if not messages and instance is not None:
                changed = any(
                    getattr(target, field) != getattr(instance, field)
                    for field in values
                )
                action = "update" if changed else "unchanged"
        if messages:
            action = "error"
        counts[action] += 1
        rows.append(
            {
                "row_number": row_number,
                "name": name or "(unnamed)",
                "action": action,
                "messages": messages,
            }
        )
        plan.append((target if isinstance(raw, dict) and not messages else None, action, excluded))

    return {"rows": rows, "counts": counts, "plan": plan}


@transaction.atomic
def apply_master_import(kind, raw_rows):
    preview = preview_master_import(kind, raw_rows)
    if preview["counts"]["error"]:
        raise ValidationError(
            [
                f"Row {row['row_number']}: {message}"
                for row in preview["rows"]
                if row["action"] == "error"
                for message in row["messages"]
            ]
        )
    for instance, action, excluded in preview["plan"]:
        if action in {"add", "update"}:
            instance.full_clean(exclude=excluded)
            instance.save()
    return preview["counts"]
