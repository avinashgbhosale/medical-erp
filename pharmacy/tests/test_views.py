import json
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, TransactionTestCase

from pharmacy.models import Batch, Customer, Medicine, StoreSettings, Supplier


class PharmacyViewTests(TestCase):
    def setUp(self):
        StoreSettings.get_solo()
        self.user = get_user_model().objects.create_superuser(
            "admin-test", "admin@example.test", "pass1234"
        )
        self.medicine = Medicine.objects.create(
            name="Paracetamol Test",
            salt_composition="Paracetamol 500mg",
            manufacturer="Test Labs",
            hsn_code="30049099",
            gst_rate=12,
            schedule="OTC",
            pack_size=10,
            mrp=Decimal("112.00"),
            reorder_level=1,
        )
        self.batch = Batch.objects.create(
            medicine=self.medicine,
            batch_no="PARA-1",
            expiry_date=date.today() + timedelta(days=250),
            mrp=Decimal("112.00"),
            purchase_rate=Decimal("60.00"),
            qty_units=100,
        )
        self.substitute = Medicine.objects.create(
            name="Paracetamol Substitute",
            salt_composition=self.medicine.salt_composition,
            schedule="OTC",
            pack_size=10,
            mrp=Decimal("100.00"),
        )
        Batch.objects.create(
            medicine=self.substitute,
            batch_no="PARA-SUB-1",
            expiry_date=date.today() + timedelta(days=200),
            mrp=Decimal("100.00"),
            purchase_rate=Decimal("50.00"),
            qty_units=50,
        )
        self.supplier = Supplier.objects.create(
            name="Test Supplier",
            gstin="27ABCDE1234F1Z9",
            state="Maharashtra",
            phone="020-5555-1234",
            address="Pune, Maharashtra",
            drug_license_no="MH-S-10001",
        )
        self.customer = Customer.objects.create(
            name="Test Customer",
            phone="020-5555-2222",
            address="Pune, Maharashtra",
            state="Maharashtra",
        )

    def test_pages_require_login_and_render_for_logged_in_staff(self):
        self.client.force_login(self.user)
        invoice = self.client.post(
            "/billing/new",
            {
                "cart_json": json.dumps(
                    {
                        "items": [
                            {"medicine_id": self.medicine.pk, "qty": 1, "unit_mode": "strip"}
                        ],
                        "payment_mode": "Cash",
                    }
                )
            },
        )
        self.assertEqual(invoice.status_code, 302)
        from pharmacy.models import SalesInvoice

        saved_invoice = SalesInvoice.objects.get()
        self.client.logout()
        pages = [
            "/",
            "/billing/new",
            "/api/medicines/search?q=para",
            f"/api/medicines/{self.medicine.pk}/substitutes",
            "/invoices/",
            f"/invoices/{saved_invoice.pk}/",
            "/purchases/",
            "/purchases/new",
            "/medicines/",
            "/medicines/new",
            f"/medicines/{self.medicine.pk}/edit",
            "/suppliers/",
            "/suppliers/new",
            f"/suppliers/{self.supplier.pk}/edit",
            "/customers/",
            "/customers/new",
            f"/customers/{self.customer.pk}/edit",
            "/settings/",
            "/backup/",
            "/reports/sales/",
            "/reports/purchases/",
            "/reports/gstr1/",
            "/reports/gstr3b/",
            "/reports/stock/",
            "/reports/expiry/",
            "/reports/low-stock/",
            "/reports/schedule-h/",
            "/admin/",
        ]
        for path in pages:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302, f"Anonymous request unexpectedly opened {path}")
        self.assertEqual(self.client.get("/backup/").status_code, 302)
        self.client.force_login(self.user)
        for path in pages:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200, getattr(response, "content", b"")[:500])

    def test_search_and_substitutes_return_json(self):
        self.client.force_login(self.user)
        search = self.client.get("/api/medicines/search?q=para")
        self.assertEqual(search.status_code, 200)
        results = search.json()["results"]
        result = next(item for item in results if item["id"] == self.medicine.pk)
        self.assertEqual(result["name"], self.medicine.name)
        self.assertEqual(result["stock_units"], 100)
        self.assertEqual(result["batches"][0]["batch_no"], "PARA-1")
        substitutes = self.client.get(f"/api/medicines/{self.medicine.pk}/substitutes")
        self.assertEqual(substitutes.status_code, 200)
        self.assertEqual(substitutes.json()["results"][0]["id"], self.substitute.pk)

    def test_billing_post_redirects_to_printed_invoice(self):
        self.client.force_login(self.user)
        response = self.client.post(
            "/billing/new",
            {
                "cart_json": json.dumps(
                    {
                        "items": [
                            {"medicine_id": self.medicine.pk, "qty": 1, "unit_mode": "strip"}
                        ],
                        "payment_mode": "UPI",
                    }
                )
            },
        )
        self.assertEqual(response.status_code, 302)
        invoice_page = self.client.get(response["Location"])
        self.assertEqual(invoice_page.status_code, 200)
        self.assertContains(invoice_page, "INV/20")

class BackupViewTests(TransactionTestCase):
    def setUp(self):
        StoreSettings.get_solo()
        self.user = get_user_model().objects.create_superuser(
            "backup-admin", "backup@example.test", "pass1234"
        )
        self.client.force_login(self.user)

    def test_staff_can_download_a_consistent_database_backup(self):
        response = self.client.get("/backup/sqlite")
        self.assertEqual(response.status_code, 200)
        self.assertIn("sqlite3", response["Content-Type"])
        response.close()
