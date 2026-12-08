import unittest
from types import SimpleNamespace

from app.services.installation_workflow import align_item_serial_slots, serials_belong_to_item

IN, OUT = "IDCACEZI26091702711", "IDCACEZO26090201787"


class SerialSlotOrderTest(unittest.TestCase):
    def test_pair_saved_outdoor_first_still_belongs_to_unit(self):
        item = SimpleNamespace(serial_no=OUT, serial_no_2=IN)
        self.assertTrue(serials_belong_to_item(item, IN, OUT))
        align_item_serial_slots(item, IN, OUT)
        self.assertEqual((item.serial_no, item.serial_no_2), (IN, OUT))

    def test_correct_order_is_left_alone(self):
        item = SimpleNamespace(serial_no=IN, serial_no_2=OUT)
        align_item_serial_slots(item, IN, OUT)
        self.assertEqual((item.serial_no, item.serial_no_2), (IN, OUT))

    def test_foreign_serial_does_not_belong(self):
        item = SimpleNamespace(serial_no=OUT, serial_no_2=IN)
        self.assertFalse(serials_belong_to_item(item, IN, "IDCACEZO00000000001"))


if __name__ == "__main__":
    unittest.main()
