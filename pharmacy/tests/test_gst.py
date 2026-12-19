import unittest
from datetime import date

from pharmacy.services.gst import (
    BatchInfo,
    compute_mrp_inclusive_gst,
    select_fefo_batches,
    validate_schedule_h_requirements,
)


class TestPharmacyGstEngine(unittest.TestCase):
    def test_mrp_inclusive_intrastate_gst(self):
        result = compute_mrp_inclusive_gst(mrp=112.0, qty=2, gst_rate=12)
        self.assertEqual(result["gross_mrp"], 224.0)
        self.assertEqual(result["taxable_value"], 200.0)
        self.assertEqual(result["cgst"], 12.0)
        self.assertEqual(result["sgst"], 12.0)
        self.assertEqual(result["igst"], 0.0)
        self.assertEqual(result["net_payable"], 224.0)

    def test_mrp_inclusive_interstate_with_discount(self):
        result = compute_mrp_inclusive_gst(
            mrp=200.0, qty=1, gst_rate=5, discount_pct=10, is_interstate=True
        )
        self.assertEqual(result["net_payable"], 180.0)
        self.assertEqual(result["cgst"], 0.0)
        self.assertEqual(result["sgst"], 0.0)
        self.assertEqual(result["igst"], 8.57)
        self.assertEqual(result["taxable_value"], 171.43)

    def test_loose_tablet_conversion(self):
        result = compute_mrp_inclusive_gst(
            mrp=150.0, qty=5, gst_rate=12, unit_mode="tablet", pack_size=15
        )
        self.assertEqual(result["gross_mrp"], 50.0)
        self.assertEqual(result["net_payable"], 50.0)

    def test_fefo_excludes_expired_and_sorts_earliest_first(self):
        today = date(2026, 12, 19)
        batches = [
            BatchInfo("EXP-OLD", date(2026, 12, 10), 50, 100),
            BatchInfo("B-LATER", date(2027, 6, 1), 20, 100),
            BatchInfo("B-SOON", date(2027, 1, 15), 5, 100),
        ]
        allocation = select_fefo_batches(batches, qty_needed=8, as_of=today)
        self.assertEqual(len(allocation), 2)
        self.assertEqual(allocation[0]["batch_no"], "B-SOON")
        self.assertEqual(allocation[0]["qty"], 5.0)
        self.assertEqual(allocation[1]["batch_no"], "B-LATER")
        self.assertEqual(allocation[1]["qty"], 3.0)

    def test_schedule_h_requires_patient_and_doctor(self):
        items = [
            {"item_name": "Dolo 650", "drug_schedule": "OTC"},
            {"item_name": "Azithral 500", "drug_schedule": "H1"},
        ]
        self.assertEqual(
            validate_schedule_h_requirements(items, "", "Dr. Rao"),
            ["Azithral 500"],
        )
        self.assertEqual(
            validate_schedule_h_requirements(items, "Rohan", "Dr. Rao"),
            [],
        )
