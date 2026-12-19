from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from pharmacy.models import (
    Batch,
    Customer,
    Medicine,
    PrescriptionLog,
    PurchaseItem,
    SalesInvoice,
    SalesItem,
    StoreSettings,
    Supplier,
)
from pharmacy.services.billing import cancel_invoice, create_sales_invoice
from pharmacy.services.purchase import create_purchase_bill


class BillingServiceTests(TestCase):
    def setUp(self):
        StoreSettings.get_solo()
        self.user = get_user_model().objects.create_user("cashier", password="test-password")
        self.user.groups.add(Group.objects.get(name="Pharmacist"))
        self.medicine = self.make_medicine()
        self.batch = self.make_batch(self.medicine, "BASE", date.today() + timedelta(days=300), 100)

    def make_medicine(self, **overrides):
        values = {
            "name": "Test Medicine",
            "salt_composition": "Test Salt 500mg",
            "manufacturer": "Example Pharma",
            "hsn_code": "30049099",
            "gst_rate": 12,
            "schedule": "OTC",
            "pack_size": 10,
            "mrp": Decimal("112.00"),
            "reorder_level": 1,
        }
        values.update(overrides)
        return Medicine.objects.create(**values)

    def make_batch(self, medicine, batch_no, expiry, units, mrp=None):
        return Batch.objects.create(
            medicine=medicine,
            batch_no=batch_no,
            expiry_date=expiry,
            mrp=mrp or medicine.mrp,
            purchase_rate=Decimal("60.00"),
            qty_units=units,
        )

    def sell(self, medicine=None, **data):
        return create_sales_invoice(
            {
                "items": [
                    {
                        "medicine_id": (medicine or self.medicine).pk,
                        "qty": 1,
                        "unit_mode": "strip",
                    }
                ],
                **data,
            },
            self.user,
        )

    def test_fefo_splits_across_batches_and_skips_expired_stock(self):
        self.batch.expiry_date = date.today() - timedelta(days=2)
        self.batch.save(update_fields=["expiry_date"])
        soon = self.make_batch(self.medicine, "SOON", date.today() + timedelta(days=10), 10)
        later = self.make_batch(self.medicine, "LATER", date.today() + timedelta(days=40), 20)

        invoice = create_sales_invoice(
            {
                "items": [{"medicine_id": self.medicine.pk, "qty": 15, "unit_mode": "tablet"}]
            },
            self.user,
        )

        lines = list(invoice.items.order_by("id"))
        self.assertEqual([(line.batch_id, line.qty_units) for line in lines], [(soon.pk, 10), (later.pk, 5)])
        soon.refresh_from_db()
        later.refresh_from_db()
        self.assertEqual(soon.qty_units, 0)
        self.assertEqual(later.qty_units, 15)
        self.assertEqual(self.batch.qty_units, 100)

    def test_insufficient_stock_rolls_back_without_stock_change(self):
        with self.assertRaises(ValidationError):
            create_sales_invoice(
                {
                    "items": [
                        {"medicine_id": self.medicine.pk, "qty": 101, "unit_mode": "tablet"}
                    ]
                },
                self.user,
            )
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.qty_units, 100)
        self.assertEqual(SalesInvoice.objects.count(), 0)

    def test_explicit_expired_batch_is_rejected(self):
        self.batch.expiry_date = date.today() - timedelta(days=1)
        self.batch.save(update_fields=["expiry_date"])
        with self.assertRaisesMessage(ValidationError, "has expired"):
            create_sales_invoice(
                {
                    "items": [
                        {
                            "medicine_id": self.medicine.pk,
                            "qty": 1,
                            "unit_mode": "strip",
                            "batch_id": self.batch.pk,
                        }
                    ]
                },
                self.user,
            )
        self.assertEqual(SalesInvoice.objects.count(), 0)

    def test_sale_rate_cannot_exceed_batch_mrp(self):
        with self.assertRaisesMessage(ValidationError, "exceeds batch MRP"):
            create_sales_invoice(
                {
                    "items": [
                        {
                            "medicine_id": self.medicine.pk,
                            "qty": 1,
                            "unit_mode": "strip",
                            "rate": "112.01",
                        }
                    ]
                },
                self.user,
            )
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.qty_units, 100)

    def test_schedule_h_requires_doctor_and_patient(self):
        restricted = self.make_medicine(name="Restricted", schedule="H")
        restricted_batch = self.make_batch(
            restricted, "H-1", date.today() + timedelta(days=200), 100
        )
        with self.assertRaisesMessage(ValidationError, "Patient name and prescribing doctor"):
            create_sales_invoice(
                {"items": [{"medicine_id": restricted.pk, "qty": 1}]}, self.user
            )
        restricted_batch.refresh_from_db()
        self.assertEqual(restricted_batch.qty_units, 100)
        self.assertEqual(SalesInvoice.objects.count(), 0)

    def test_h1_sale_creates_prescription_log(self):
        restricted = self.make_medicine(name="Azithral Test", schedule="H1")
        batch = self.make_batch(restricted, "AZ-1", date.today() + timedelta(days=150), 50)
        invoice = create_sales_invoice(
            {
                "items": [{"medicine_id": restricted.pk, "qty": 1, "unit_mode": "strip"}],
                "patient_name": "Ananya Shah",
                "patient_phone": "9876543210",
                "doctor_name": "Dr. Rao",
                "doctor_reg_no": "MMC-20303",
            },
            self.user,
        )
        record = PrescriptionLog.objects.get(invoice=invoice)
        self.assertEqual(record.schedule, "H1")
        self.assertEqual(record.patient_name, "Ananya Shah")
        self.assertEqual(record.doctor_name, "Dr. Rao")
        self.assertEqual(record.batch, batch)
        self.assertEqual(record.qty_units, 10)

    def test_tablet_sale_decrements_individual_units(self):
        medicine = self.make_medicine(name="Pack of 15", pack_size=15, mrp=Decimal("150.00"))
        batch = self.make_batch(medicine, "TAB-1", date.today() + timedelta(days=180), 30)
        invoice = create_sales_invoice(
            {"items": [{"medicine_id": medicine.pk, "qty": 5, "unit_mode": "tablet"}]},
            self.user,
        )
        batch.refresh_from_db()
        line = invoice.items.get()
        self.assertEqual(line.qty_units, 5)
        self.assertEqual(line.qty, Decimal("5.000"))
        self.assertEqual(batch.qty_units, 25)
        self.assertEqual(line.net, Decimal("50.00"))

    def test_interstate_customer_uses_only_igst(self):
        customer = Customer.objects.create(
            name="Gujarat Customer",
            phone="079-5555-0000",
            address="Ahmedabad, Gujarat",
            state="Gujarat",
        )
        invoice = self.sell(customer_id=customer.pk)
        self.assertTrue(invoice.is_interstate)
        self.assertEqual(invoice.cgst, Decimal("0.00"))
        self.assertEqual(invoice.sgst, Decimal("0.00"))
        self.assertGreater(invoice.igst, Decimal("0.00"))

    def test_invoice_numbering_resets_at_financial_year_boundary(self):
        march_invoice = create_sales_invoice(
            {
                "date": "2026-03-31",
                "items": [{"medicine_id": self.medicine.pk, "qty": 1, "unit_mode": "tablet"}],
            },
            self.user,
        )
        april_invoice = create_sales_invoice(
            {
                "date": "2026-04-01",
                "items": [{"medicine_id": self.medicine.pk, "qty": 1, "unit_mode": "tablet"}],
            },
            self.user,
        )
        next_april_invoice = create_sales_invoice(
            {
                "date": "2026-04-02",
                "items": [{"medicine_id": self.medicine.pk, "qty": 1, "unit_mode": "tablet"}],
            },
            self.user,
        )
        self.assertEqual(march_invoice.invoice_no, "INV/2025-26/00001")
        self.assertEqual(april_invoice.invoice_no, "INV/2026-27/00001")
        self.assertEqual(next_april_invoice.invoice_no, "INV/2026-27/00002")

    def test_cancel_restores_stock_and_excludes_invoice_from_sales_reports(self):
        invoice = self.sell()
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.qty_units, 90)
        cancel_invoice(invoice)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.qty_units, 100)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, "Cancelled")
        self.client.force_login(self.user)
        sales = self.client.get("/reports/sales/").context["rows"]
        gstr3b = self.client.get("/reports/gstr3b/").context["outward"]
        self.assertNotIn(invoice, sales)
        self.assertIsNone(gstr3b["taxable"])

    def test_purchase_bill_adds_paid_and_free_strips(self):
        supplier = Supplier.objects.create(
            name="Test Supplier",
            gstin="27ABCDE1234F1Z9",
            phone="020-5555-0011",
            address="Pune, Maharashtra",
            state="Maharashtra",
            drug_license_no="MH-S-10001",
        )
        medicine = self.make_medicine(name="Purchased Medicine", pack_size=15)
        bill = create_purchase_bill(
            {
                "supplier": supplier.pk,
                "bill_no": "SUP-001",
                "items": [
                    {
                        "medicine_id": medicine.pk,
                        "batch_no": "PUR-1",
                        "expiry_date": "12/2027",
                        "qty_strips": 4,
                        "free_strips": 1,
                        "purchase_rate": "60.00",
                        "mrp": "112.00",
                        "gst_rate": 12,
                    }
                ],
            },
            self.user,
        )
        batch = medicine.batches.get(batch_no="PUR-1")
        self.assertEqual(batch.qty_units, 75)
        self.assertEqual(bill.items.get(), PurchaseItem.objects.get(bill=bill))
        self.assertEqual(bill.grand_total, Decimal("268.80"))

    def test_hsn_summary_matches_total_for_exact_invoice_amounts(self):
        medicine_12 = self.make_medicine(name="GST Twelve", gst_rate=12, mrp=Decimal("112.00"))
        medicine_5 = self.make_medicine(name="GST Five", gst_rate=5, mrp=Decimal("105.00"))
        self.make_batch(medicine_12, "GST-12", date.today() + timedelta(days=200), 20)
        self.make_batch(medicine_5, "GST-5", date.today() + timedelta(days=200), 20)
        invoice = create_sales_invoice(
            {
                "items": [
                    {"medicine_id": medicine_12.pk, "qty": 1, "unit_mode": "strip"},
                    {"medicine_id": medicine_5.pk, "qty": 1, "unit_mode": "strip"},
                ]
            },
            self.user,
        )
        self.client.force_login(self.user)
        response = self.client.get("/reports/gstr1/")
        hsn_total = sum(
            value["taxable"] + value["tax"] for value in response.context["hsn"].values()
        )
        self.assertEqual(hsn_total, invoice.grand_total)
        self.assertEqual(invoice.grand_total, Decimal("217.00"))

    def test_purchase_items_use_exclusive_tax_and_interstate_igst(self):
        supplier = Supplier.objects.create(
            name="Out of state",
            gstin="24ABCDE1234F1Z7",
            phone="079-5555-0022",
            address="Ahmedabad, Gujarat",
            state="Gujarat",
            drug_license_no="GJ-S-10002",
        )
        medicine = self.make_medicine(name="Interstate Purchase")
        bill = create_purchase_bill(
            {
                "supplier": supplier.pk,
                "bill_no": "SUP-GJ-1",
                "items": [
                    {
                        "medicine_id": medicine.pk,
                        "batch_no": "GJ-1",
                        "expiry_date": (date.today() + timedelta(days=180)).isoformat(),
                        "qty_strips": 1,
                        "purchase_rate": 100,
                        "mrp": 150,
                        "gst_rate": 12,
                    }
                ],
            }
        )
        self.assertEqual(bill.taxable, Decimal("100.00"))
        self.assertEqual(bill.igst, Decimal("12.00"))
        self.assertEqual(bill.cgst, Decimal("0.00"))
        self.assertEqual(bill.sgst, Decimal("0.00"))


class AmountInWordsTests(TestCase):
    def test_indian_numbering_examples(self):
        from pharmacy.services.amount_words import amount_in_words

        self.assertEqual(amount_in_words(0), "Rupees Zero Only")
        self.assertEqual(amount_in_words(999), "Rupees Nine Hundred Ninety Nine Only")
        self.assertEqual(
            amount_in_words(123456),
            "Rupees One Lakh Twenty Three Thousand Four Hundred Fifty Six Only",
        )
        self.assertEqual(amount_in_words(10000000), "Rupees One Crore Only")
