import csv
import io
import json
import tempfile
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from pharmacy.forms import SupplierForm
from pharmacy.models import (
    Batch,
    Medicine,
    SalesInvoice,
    StoreSettings,
    Supplier,
)
from pharmacy.services.billing import create_sales_invoice
from pharmacy.services.data_transfer import SECTIONS, export_all, restore_all, validate_backup
from pharmacy.services.master_import import MASTER_FIELDS


class TempDataDirMixin:
    def setUp(self):
        super().setUp()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.settings_override = override_settings(DATA_DIR=Path(self.temp_dir.name))
        self.settings_override.enable()
        self.addCleanup(self.temp_dir.cleanup)
        self.addCleanup(self.settings_override.disable)


class DataTransferServiceTests(TempDataDirMixin, TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        super().setUp()
        call_command("seed_demo", verbosity=0)

    def test_seeded_export_has_all_sections_and_excludes_user_data(self):
        payload = export_all()
        self.assertEqual(payload["format"], "mederp-backup")
        self.assertEqual(payload["version"], 1)
        self.assertEqual(set(payload["data"]), set(SECTIONS))
        for section, model in SECTIONS.items():
            self.assertEqual(len(payload["data"][section]), model.objects.count())
        serialized = json.dumps(payload).casefold()
        self.assertNotIn("created_by", serialized)
        self.assertNotIn("password", serialized)
        self.assertEqual(validate_backup(payload), [])

    def test_restore_round_trip_creates_safety_copy_and_fresh_invoice_ids(self):
        original = export_all()
        original_invoice_ids = [record["id"] for record in original["data"]["sales_invoices"]]
        original_medicine_count = Medicine.objects.count()
        original_store_name = StoreSettings.get_solo().name
        SalesInvoice.objects.order_by("id").first().delete()
        Medicine.objects.create(name="Temporary medicine")
        store = StoreSettings.get_solo()
        store.name = "Changed store"
        store.save(update_fields=["name"])

        safety_path = restore_all(original)
        self.assertTrue(safety_path.is_file())
        self.assertGreater(safety_path.stat().st_size, 0)
        self.assertEqual(export_all()["data"], original["data"])
        self.assertEqual(Medicine.objects.count(), original_medicine_count)
        self.assertEqual(StoreSettings.get_solo().name, original_store_name)

        medicine = Medicine.objects.get(name="Dolo 650 Tablet")
        invoice = create_sales_invoice(
            {"items": [{"medicine_id": medicine.pk, "qty": 1, "unit_mode": "strip"}]}
        )
        self.assertGreater(invoice.pk, max(original_invoice_ids))

    def test_invalid_backups_report_errors_without_changing_database(self):
        original = export_all()
        bad_cases = []

        payload = deepcopy(original)
        payload["format"] = "wrong-format"
        bad_cases.append((payload, "format must be"))

        payload = deepcopy(original)
        payload["version"] = 2
        bad_cases.append((payload, "unsupported version"))

        payload = deepcopy(original)
        payload["data"]["medicines"][0].pop("mrp")
        bad_cases.append((payload, "missing field mrp"))

        payload = deepcopy(original)
        payload["data"]["medicines"][0]["unexpected"] = "value"
        bad_cases.append((payload, "unknown field unexpected"))

        payload = deepcopy(original)
        payload["data"]["medicines"][0]["gst_rate"] = 7
        bad_cases.append((payload, "gst_rate"))

        payload = deepcopy(original)
        payload["data"]["sales_items"][0]["batch_id"] = 999999
        bad_cases.append((payload, "batch_id 999999 does not exist"))

        payload = deepcopy(original)
        invoices = payload["data"]["sales_invoices"]
        invoices[1]["invoice_no"] = invoices[0]["invoice_no"]
        bad_cases.append((payload, "duplicate invoice number"))

        payload = deepcopy(original)
        payload["data"]["medicines"][0]["barcode"] = ""
        payload["data"]["medicines"][1]["barcode"] = ""
        bad_cases.append((payload, "duplicate barcode"))

        payload = deepcopy(original)
        sales_item = payload["data"]["sales_items"][0]
        other_medicine = next(
            record
            for record in payload["data"]["medicines"]
            if record["id"] != sales_item["medicine_id"]
        )
        sales_item["medicine_id"] = other_medicine["id"]
        bad_cases.append((payload, "batch medicine does not match medicine_id"))

        payload = deepcopy(original)
        payload["data"]["sales_invoices"][0]["taxable"] = str(
            Decimal(payload["data"]["sales_invoices"][0]["taxable"]) + Decimal("1.00")
        )
        bad_cases.append((payload, "taxable does not match its sales items"))

        payload = deepcopy(original)
        payload["data"]["suppliers"][0]["gstin"] = "not-a-gstin"
        bad_cases.append((payload, "valid 15-character GSTIN"))

        payload = deepcopy(original)
        payload["data"]["suppliers"][0]["gstin"] = "24AAECS1234F1Z2"
        bad_cases.append((payload, "state code does not match"))

        payload = deepcopy(original)
        store = deepcopy(payload["data"]["store_settings"][0])
        store["id"] = 99999
        payload["data"]["store_settings"].append(store)
        bad_cases.append((payload, "exactly one record"))

        for payload, expected in bad_cases:
            with self.subTest(expected=expected):
                before = export_all()["data"]
                errors = validate_backup(payload)
                self.assertTrue(any(expected in message for message in errors), errors)
                with self.assertRaises(ValidationError):
                    restore_all(payload)
                self.assertEqual(export_all()["data"], before)


class BackupViewTests(TempDataDirMixin, TransactionTestCase):
    def setUp(self):
        super().setUp()
        call_command("seed_demo", verbosity=0)
        self.user = get_user_model().objects.create_superuser(
            "backup-admin", "backup@example.test", "pass1234"
        )
        self.client.force_login(self.user)

    def test_staff_backup_export_check_and_confirm(self):
        page = self.client.get(reverse("backup"))
        self.assertEqual(page.status_code, 200)
        export = self.client.get(reverse("backup-export-json"))
        self.assertEqual(export.status_code, 200)
        self.assertIn("attachment; filename=\"mederp-data-", export["Content-Disposition"])
        payload = export.json()
        self.assertEqual(validate_backup(payload), [])
        original_invoice_count = SalesInvoice.objects.count()
        original_store_name = StoreSettings.get_solo().name

        malformed = self.client.post(
            reverse("backup-restore"),
            {
                "step": "check",
                "backup_file": SimpleUploadedFile("broken.json", b"{"),
            },
        )
        self.assertContains(malformed, "Invalid JSON")

        checked = self.client.post(
            reverse("backup-restore"),
            {
                "step": "check",
                "backup_file": SimpleUploadedFile(
                    "backup.json", json.dumps(payload).encode("utf-8")
                ),
            },
        )
        self.assertContains(checked, "Records in file")
        self.assertEqual(SalesInvoice.objects.count(), original_invoice_count)
        self.assertEqual(StoreSettings.get_solo().name, original_store_name)
        token = checked.context["restore_token"]

        StoreSettings.objects.update(name="Modified after preview")
        confirmed = self.client.post(
            reverse("backup-restore"),
            {"step": "confirm", "token": token, "confirm_restore": "yes"},
        )
        self.assertRedirects(confirmed, reverse("backup"))
        self.assertEqual(StoreSettings.get_solo().name, original_store_name)
        self.assertEqual(SalesInvoice.objects.count(), original_invoice_count)
        self.assertTrue(list((Path(self.temp_dir.name) / "backups").glob("pre-restore-*.sqlite3")))

    def test_backup_restore_requires_staff_and_valid_token(self):
        user = get_user_model().objects.create_user("regular-user", password="pass1234")
        user.groups.add(Group.objects.get(name="Cashier"))
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse("backup")).status_code, 403)
        self.assertEqual(self.client.get(reverse("backup-export-json")).status_code, 403)

        self.client.force_login(self.user)
        before = export_all()["data"]
        missing = self.client.post(
            reverse("backup-restore"),
            {"step": "confirm", "confirm_restore": "yes"},
        )
        self.assertContains(missing, "missing or expired")
        bad = self.client.post(
            reverse("backup-restore"),
            {"step": "confirm", "token": "bad-token", "confirm_restore": "yes"},
        )
        self.assertContains(bad, "missing or expired")
        self.assertEqual(export_all()["data"], before)


class MasterImportViewTests(TempDataDirMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user("master-user", password="pass1234")
        self.user.groups.add(Group.objects.get(name="Stock clerk"))
        self.client.force_login(self.user)

    def medicine_csv(self, rows, fields=None):
        fields = fields or list(MASTER_FIELDS["medicines"])
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(fields)
        for row in rows:
            writer.writerow([row.get(field, "") for field in fields])
        return output.getvalue().encode("utf-8-sig")

    def supplier_json(self, records):
        return json.dumps(
            {"format": "mederp-suppliers", "version": 1, "records": records}
        ).encode("utf-8")

    def upload(self, path, filename, content):
        return self.client.post(
            path,
            {"step": "check", "import_file": SimpleUploadedFile(filename, content)},
        )

    def confirm(self, path, response):
        return self.client.post(
            path,
            {
                "step": "confirm",
                "token": response.context["token"],
                "confirm_import": "yes",
            },
        )

    def make_medicine(self, **values):
        defaults = {
            "name": "Existing Tablet",
            "manufacturer": "Example Labs",
            "gst_rate": 12,
            "pack_size": 10,
            "mrp": Decimal("100.00"),
            "barcode": "EX-100",
        }
        defaults.update(values)
        return Medicine.objects.create(**defaults)

    def test_medicines_csv_export_reimports_as_unchanged(self):
        self.make_medicine()
        response = self.client.get(reverse("medicines-export") + "?format=csv")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"\xef\xbb\xbf"))
        before_ids = list(Medicine.objects.values_list("id", flat=True))
        preview = self.upload(reverse("medicines-import"), "medicines.csv", response.content)
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "Unchanged")
        self.assertEqual(preview.context["preview"]["counts"]["unchanged"], 1)
        self.assertEqual(Medicine.objects.count(), 1)
        complete = self.confirm(reverse("medicines-import"), preview)
        self.assertRedirects(complete, reverse("medicines"))
        self.assertEqual(list(Medicine.objects.values_list("id", flat=True)), before_ids)

    def test_medicine_csv_preview_add_update_and_confirm(self):
        current = self.make_medicine()
        rows = [
            {
                "name": "Existing Tablet",
                "manufacturer": "Example Labs",
                "gst_rate": "12%",
                "pack_size": "10",
                "mrp": "125.00",
                "barcode": "EX-100",
                "is_active": "yes",
            },
            {
                "name": "New Tablet",
                "manufacturer": "Other Labs",
                "gst_rate": "5",
                "pack_size": "15",
                "mrp": "75.00",
                "is_active": "yes",
            },
        ]
        preview = self.upload(
            reverse("medicines-import"),
            "medicines.csv",
            self.medicine_csv(rows),
        )
        self.assertEqual(preview.context["preview"]["counts"], {
            "add": 1, "update": 1, "unchanged": 0, "error": 0
        })
        complete = self.confirm(reverse("medicines-import"), preview)
        self.assertRedirects(complete, reverse("medicines"))
        current.refresh_from_db()
        self.assertEqual(current.mrp, Decimal("125.00"))
        self.assertTrue(Medicine.objects.filter(name="New Tablet").exists())

    def test_mixed_invalid_row_has_no_confirm_and_writes_nothing(self):
        rows = [
            {"name": "Bad Tablet", "gst_rate": "7", "pack_size": "10", "mrp": "10"},
            {"name": "Good Tablet", "gst_rate": "5", "pack_size": "10", "mrp": "20"},
        ]
        response = self.upload(
            reverse("medicines-import"), "bad.csv", self.medicine_csv(rows)
        )
        self.assertEqual(response.context["preview"]["counts"]["error"], 1)
        self.assertContains(response, "Fix the file and upload again")
        self.assertNotContains(response, "Confirm import")
        self.assertEqual(Medicine.objects.count(), 0)

    def test_duplicate_barcode_and_barcode_name_conflict_are_errors(self):
        duplicate_rows = [
            {"name": "Alpha", "manufacturer": "Maker", "gst_rate": 5, "pack_size": 1, "mrp": 10, "barcode": "DUP"},
            {"name": "Beta", "manufacturer": "Maker", "gst_rate": 5, "pack_size": 1, "mrp": 10, "barcode": "DUP"},
        ]
        duplicate = self.upload(
            reverse("medicines-import"), "duplicate.csv", self.medicine_csv(duplicate_rows)
        )
        self.assertEqual(duplicate.context["preview"]["counts"]["error"], 1)
        self.assertContains(duplicate, "row 2")

        self.make_medicine(name="Barcode A", manufacturer="Maker A", barcode="BC-A")
        self.make_medicine(name="Name B", manufacturer="Maker B", barcode="BC-B")
        conflict_rows = [
            {"name": "Name B", "manufacturer": "Maker B", "gst_rate": 5, "pack_size": 1, "mrp": 10, "barcode": "BC-A"}
        ]
        conflict = self.upload(
            reverse("medicines-import"), "conflict.csv", self.medicine_csv(conflict_rows)
        )
        self.assertContains(conflict, "Barcode matches one medicine")
        self.assertEqual(conflict.context["preview"]["counts"]["error"], 1)

    def test_missing_required_medicine_column_is_file_error(self):
        content = self.medicine_csv(
            [{"name": "Only name", "gst_rate": 5, "pack_size": 1}],
            fields=["name", "gst_rate", "pack_size"],
        )
        response = self.upload(reverse("medicines-import"), "missing.csv", content)
        self.assertContains(response, "Missing required columns: mrp")
        self.assertIsNone(response.context.get("preview"))

    def test_supplier_json_upsert_state_code_and_invalid_state(self):
        supplier = Supplier.objects.create(
            name="Supplier A",
            gstin="27ABCDE1234F1Z9",
            phone="old",
            address="Pune",
            state="Maharashtra",
            drug_license_no="MH-1",
        )
        record = {
            "name": "Supplier A Updated",
            "gstin": "27abcde1234f1z9",
            "phone": "new",
            "address": "Pune",
            "state": "27",
            "drug_license_no": "MH-1",
        }
        preview = self.upload(
            reverse("suppliers-import"),
            "suppliers.json",
            self.supplier_json([record]),
        )
        self.assertEqual(preview.context["preview"]["counts"]["update"], 1)
        complete = self.confirm(reverse("suppliers-import"), preview)
        self.assertRedirects(complete, reverse("suppliers"))
        supplier.refresh_from_db()
        self.assertEqual(supplier.phone, "new")
        self.assertEqual(supplier.state, "Maharashtra")
        self.assertEqual(supplier.name, "Supplier A Updated")

        record["state"] = "Neverland"
        invalid = self.upload(
            reverse("suppliers-import"),
            "suppliers.json",
            self.supplier_json([record]),
        )
        self.assertEqual(invalid.context["preview"]["counts"]["error"], 1)
        self.assertContains(invalid, "Unknown Indian state")
        supplier.refresh_from_db()
        self.assertEqual(supplier.phone, "new")

    def test_supplier_form_rejects_invalid_gstin(self):
        form = SupplierForm(
            data={
                "name": "Bad Supplier",
                "gstin": "BAD",
                "phone": "020",
                "address": "Pune",
                "state": "Maharashtra",
                "drug_license_no": "MH-1",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("gstin", form.errors)


class BackupValidationLimitTests(TestCase):
    def test_validation_error_list_is_capped_at_two_hundred(self):
        payload = {
            "format": "wrong",
            "version": 2,
            "data": {section: [{}] * 1000 for section in SECTIONS},
        }
        self.assertLessEqual(len(validate_backup(payload)), 200)
