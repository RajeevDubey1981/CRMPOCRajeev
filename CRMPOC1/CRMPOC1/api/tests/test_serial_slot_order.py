import unittest
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.main  # noqa: F401  loads every model
from app.database import Base
from app.models.installation import InstallationRequest
from app.models.order import OrderItem

from app.services.installation_workflow import align_item_serial_slots, serials_belong_to_item, swap_unit_serials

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

    def test_swap_refused_when_already_indoor_first(self):
        inst = SimpleNamespace(order_item_id=None, serial_no=IN, serial_no_2=OUT)
        with self.assertRaises(HTTPException):
            swap_unit_serials(None, inst)




class SwapAgainstDatabaseTest(unittest.TestCase):
    def test_swap_corrects_order_and_request(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            item = OrderItem(order_id=1, serial_no=OUT, serial_no_2=IN)
            db.add(item)
            db.flush()
            inst = InstallationRequest(order_id=1, order_item_id=item.id, serial_no=OUT, serial_no_2=IN,
                                       engineer_entered_serial_no=OUT, engineer_entered_serial_no_2=IN,
                                       customer_name="Test", contact_number="9999999999", status="Assigned")
            db.add(inst)
            db.flush()
            swap_unit_serials(db, inst)
            db.flush()
            self.assertEqual((item.serial_no, item.serial_no_2), (IN, OUT))
            self.assertEqual((inst.serial_no, inst.serial_no_2), (IN, OUT))
            self.assertEqual((inst.engineer_entered_serial_no, inst.engineer_entered_serial_no_2), (IN, OUT))


if __name__ == "__main__":
    unittest.main()
