from datetime import date, timedelta

from django.core.management.base import BaseCommand
from django.db import transaction

from pharmacy.models import Customer, Medicine, PurchaseBill, StoreSettings, Supplier
from pharmacy.services.billing import create_sales_invoice
from pharmacy.services.purchase import create_purchase_bill

MEDICINES = [
    ("Dolo 650 Tablet", "Paracetamol 650mg", "Micro Labs", "30049099", 12, "OTC", 15, 33.76, "A-01", 20),
    ("Augmentin 625 Duo", "Amoxicillin 500mg + Clavulanic Acid 125mg", "GSK", "30041020", 12, "H", 10, 223.17, "B-04", 10),
    ("Azithral 500 Tablet", "Azithromycin 500mg", "Alembic", "30042099", 12, "H1", 5, 131.95, "B-07", 10),
    ("Pan-D Capsule", "Pantoprazole 40mg + Domperidone 30mg", "Alkem", "30049099", 12, "H", 15, 199.00, "A-09", 10),
    ("Telma 40 Tablet", "Telmisartan 40mg", "Glenmark", "30049099", 5, "H", 15, 252.50, "C-02", 10),
    ("Crocin Advance", "Paracetamol 650mg", "GSK", "30049099", 12, "OTC", 15, 35.00, "A-02", 12),
    ("Cetirizine 10", "Cetirizine 10mg", "Cipla", "30049099", 5, "OTC", 10, 22.00, "A-03", 10),
    ("Shelcal 500", "Calcium + Vitamin D3", "Torrent", "30045010", 5, "OTC", 15, 132.00, "C-04", 10),
    ("ORS Orange", "Oral Rehydration Salts", "FDC", "30049099", 5, "OTC", 10, 21.00, "D-01", 10),
    ("Volini Gel", "Diclofenac Diethylamine", "Sun Pharma", "30049099", 18, "OTC", 1, 120.00, "D-02", 10),
    ("Combiflam", "Ibuprofen 400mg + Paracetamol 325mg", "Sanofi", "30049099", 12, "OTC", 10, 40.00, "A-04", 10),
    ("Montair-LC", "Montelukast 10mg + Levocetirizine 5mg", "Cipla", "30049099", 12, "H", 10, 214.00, "B-10", 100),
    ("Glycomet 500", "Metformin 500mg", "USV", "30049099", 5, "H", 10, 25.00, "B-11", 10),
    ("Thyronorm 50", "Thyroxine Sodium 50mcg", "Abbott", "30043919", 5, "H", 100, 180.00, "C-08", 10),
    ("Alprax 0.5", "Alprazolam 0.5mg", "Torrent", "30049099", 12, "X", 10, 28.00, "B-12", 10),
]

REFERENCE_BATCHES = {
    "Dolo 650 Tablet": [("DL2501", 180, 120), ("DL2509", 420, 200)],
    "Augmentin 625 Duo": [("AG2411", 45, 35), ("AG2505", 310, 80)],
    "Azithral 500 Tablet": [("AZ2410", 22, 18), ("AZ2503", 280, 60)],
    "Pan-D Capsule": [("PD2502", 240, 95)],
    "Telma 40 Tablet": [("TM2501", 365, 50)],
}


class Command(BaseCommand):
    help = "Create idempotent sample pharmacy settings, suppliers, medicines, purchases and sales."

    @transaction.atomic
    def handle(self, *args, **options):
        if PurchaseBill.objects.filter(bill_no__startswith="DEMO-").exists():
            self.stdout.write("Demo data already exists; leaving it unchanged.")
            return

        store = StoreSettings.get_solo()
        store.name = "Shree Medical & General Stores"
        store.address = "12 MG Road, Pune, Maharashtra 411001"
        store.phone = "020-5550-0101"
        store.gstin = "27ABCDE1234F1Z5"
        store.drug_license_no = "MH-PN-2024-12345"
        store.state = "Maharashtra"
        store.invoice_prefix = "INV"
        store.save()

        local_supplier, _ = Supplier.objects.get_or_create(
            name="Sahyadri Pharma Distributors",
            defaults={
                "gstin": "27AAECS1234F1Z2",
                "phone": "020-5550-1001",
                "address": "Pune, Maharashtra",
                "state": "Maharashtra",
                "drug_license_no": "MH-PN-S-10203",
            },
        )
        out_supplier, _ = Supplier.objects.get_or_create(
            name="Bharat MedSupply",
            defaults={
                "gstin": "24AAECS5678F1Z6",
                "phone": "079-5550-1002",
                "address": "Ahmedabad, Gujarat",
                "state": "Gujarat",
                "drug_license_no": "GJ-AMD-S-20408",
            },
        )
        walk_in, _ = Customer.objects.get_or_create(
            name="Walk-in Customer",
            defaults={
                "phone": "020-5550-0000",
                "address": "Pune, Maharashtra",
                "state": "Maharashtra",
            },
        )
        interstate, _ = Customer.objects.get_or_create(
            name="Kiran Wellness Clinic",
            defaults={
                "phone": "079-5550-2010",
                "gstin": "24AAACK1234F1Z2",
                "address": "Ahmedabad, Gujarat",
                "state": "Gujarat",
            },
        )
        medicines = {}
        for name, salt, manufacturer, hsn, gst, schedule, pack, mrp, rack, reorder in MEDICINES:
            medicine, _ = Medicine.objects.update_or_create(
                name=name,
                defaults={
                    "salt_composition": salt,
                    "manufacturer": manufacturer,
                    "hsn_code": hsn,
                    "gst_rate": gst,
                    "schedule": schedule,
                    "pack_size": pack,
                    "mrp": mrp,
                    "rack_location": rack,
                    "reorder_level": reorder,
                    "is_active": True,
                },
            )
            medicines[name] = medicine

        local_lines = []
        out_lines = []
        for index, (name, _salt, _manufacturer, _hsn, gst, _schedule, _pack, mrp, _rack, _reorder) in enumerate(MEDICINES):
            batch_entries = REFERENCE_BATCHES.get(
                name, [(f"DM{index + 1:02d}-A", 180 + index * 5, 3 if name == "Montair-LC" else 40)]
            )
            for batch_no, days_ahead, qty_strips in batch_entries:
                line = {
                    "medicine_id": medicines[name].pk,
                    "batch_no": batch_no,
                    "expiry_date": (date.today() + timedelta(days=days_ahead)).isoformat(),
                    "qty_strips": qty_strips,
                    "free_strips": 0,
                    "purchase_rate": round(mrp * 0.58, 2),
                    "mrp": mrp,
                    "gst_rate": gst,
                    "discount_pct": 2,
                }
                (out_lines if index in {3, 8, 12} else local_lines).append(line)

        local_lines.extend(
            [
                {
                    "medicine_id": medicines["Dolo 650 Tablet"].pk,
                    "batch_no": "DOL-EXPIRED",
                    "expiry_date": (date.today() - timedelta(days=15)).isoformat(),
                    "qty_strips": 12,
                    "free_strips": 0,
                    "purchase_rate": 19.50,
                    "mrp": 33.76,
                    "gst_rate": 12,
                    "discount_pct": 0,
                },
                {
                    "medicine_id": medicines["Dolo 650 Tablet"].pk,
                    "batch_no": "DOL-SOON",
                    "expiry_date": (date.today() + timedelta(days=24)).isoformat(),
                    "qty_strips": 25,
                    "free_strips": 0,
                    "purchase_rate": 19.50,
                    "mrp": 33.76,
                    "gst_rate": 12,
                    "discount_pct": 0,
                },
                {
                    "medicine_id": medicines["Azithral 500 Tablet"].pk,
                    "batch_no": "AZI-SOON",
                    "expiry_date": (date.today() + timedelta(days=55)).isoformat(),
                    "qty_strips": 20,
                    "free_strips": 0,
                    "purchase_rate": 75.00,
                    "mrp": 131.95,
                    "gst_rate": 12,
                    "discount_pct": 0,
                },
                {
                    "medicine_id": medicines["Augmentin 625 Duo"].pk,
                    "batch_no": "AUG-WATCH",
                    "expiry_date": (date.today() + timedelta(days=85)).isoformat(),
                    "qty_strips": 15,
                    "free_strips": 0,
                    "purchase_rate": 130.00,
                    "mrp": 223.17,
                    "gst_rate": 12,
                    "discount_pct": 0,
                },
            ]
        )
        create_purchase_bill(
            {"supplier": local_supplier.pk, "bill_no": "DEMO-LOCAL-001", "items": local_lines}
        )
        create_purchase_bill(
            {"supplier": out_supplier.pk, "bill_no": "DEMO-OUT-001", "items": out_lines}
        )

        create_sales_invoice(
            {
                "items": [{"medicine_id": medicines["Dolo 650 Tablet"].pk, "qty": 2, "unit_mode": "strip"}],
                "customer_id": walk_in.pk,
                "payment_mode": "Cash",
                "customer_name": "Walk-in Customer",
            }
        )
        create_sales_invoice(
            {
                "items": [
                    {"medicine_id": medicines["Azithral 500 Tablet"].pk, "qty": 1, "unit_mode": "strip"}
                ],
                "customer_id": walk_in.pk,
                "patient_name": "Ananya Shah",
                "patient_phone": "9876543210",
                "doctor_name": "Dr. R. Mehta",
                "doctor_reg_no": "MMC-12345",
                "payment_mode": "UPI",
                "customer_name": "Walk-in Customer",
            }
        )
        create_sales_invoice(
            {
                "items": [{"medicine_id": medicines["ORS Orange"].pk, "qty": 1, "unit_mode": "strip"}],
                "customer_id": interstate.pk,
                "payment_mode": "Credit",
            }
        )
        self.stdout.write(self.style.SUCCESS("Seeded 15 medicines, two suppliers, purchase stock and three sample invoices."))
