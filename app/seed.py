"""Create deterministic synthetic Hyderabad demo data. No real addresses or coordinates are used."""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.auth import hash_password
from app.config import settings
from app.db import SessionLocal
from app.models import (Address, Area, Customer, DeliverySlot, InventoryBalance, Order, OrderLine,
                        Product, Rider, RiderAvailability, Subscription, SubscriptionLine,
                        User, Warehouse, WarehouseArea)


def seed() -> None:
    with SessionLocal.begin() as db:
        if db.scalar(select(User.id).limit(1)) is not None:
            return
        dispatcher = User(email="dispatcher@optroute.demo", password_hash=hash_password(settings.demo_password), role="dispatcher", display_name="Demo Dispatcher")
        db.add(dispatcher)
        areas = [Area(name="Demo North", city="Hyderabad"), Area(name="Demo Central", city="Hyderabad")]
        slots = [DeliverySlot(name="Early 1", start_local=time(5), end_local=time(6)),
                 DeliverySlot(name="Early 2", start_local=time(6), end_local=time(7)),
                 DeliverySlot(name="Morning", start_local=time(7), end_local=time(8))]
        warehouses = [Warehouse(name="Demo Warehouse North", address_label="Synthetic location, Hyderabad"),
                      Warehouse(name="Demo Warehouse Central", address_label="Synthetic location, Hyderabad")]
        products = [Product(sku="DEMO-MILK", name="Milk", unit="bottle", weight_grams=1000, volume_ml=1000),
                    Product(sku="DEMO-CURD", name="Curd", unit="cup", weight_grams=400, volume_ml=400),
                    Product(sku="DEMO-BREAD", name="Bread", unit="loaf", weight_grams=500, volume_ml=1500),
                    Product(sku="DEMO-EGGS", name="Eggs", unit="pack", weight_grams=600, volume_ml=1200)]
        db.add_all(areas + slots + warehouses + products)
        db.flush()
        db.add_all([WarehouseArea(warehouse_id=warehouses[0].id, area_id=areas[0].id),
                    WarehouseArea(warehouse_id=warehouses[1].id, area_id=areas[1].id)])
        for warehouse in warehouses:
            for product in products:
                db.add(InventoryBalance(warehouse_id=warehouse.id, product_id=product.id, on_hand=100, reserved=0))
        day = datetime.now(ZoneInfo(settings.default_timezone)).date() + timedelta(days=1)
        for idx in range(4):
            area = areas[idx % 2]
            slot = slots[idx % len(slots)]
            rider_user = User(email=f"rider{idx + 1}@optroute.demo", password_hash=hash_password(settings.demo_password), role="rider", display_name=f"Demo Rider {idx + 1}")
            customer_user = User(email=f"customer{idx + 1}@optroute.demo", password_hash=hash_password(settings.demo_password), role="customer", display_name=f"Demo Customer {idx + 1}")
            db.add_all([rider_user, customer_user])
            db.flush()
            rider = Rider(user_id=rider_user.id, display_name=rider_user.display_name, max_weight_grams=15000, max_volume_ml=30000)
            customer = Customer(user_id=customer_user.id, display_name=customer_user.display_name)
            db.add_all([rider, customer])
            db.flush()
            db.add(RiderAvailability(rider_id=rider.id, slot_id=slot.id, weekday=day.weekday(), available=True))
            address = Address(customer_id=customer.id, area_id=area.id, label="Home", address_text=f"Synthetic demo address {idx + 1}, {area.name}, Hyderabad", landmark="Demo landmark", unattended_allowed=True)
            db.add(address)
            db.flush()
            subscription = Subscription(customer_id=customer.id, address_id=address.id, slot_id=slot.id, start_date=day)
            db.add(subscription)
            db.flush()
            selected_product = products[idx % len(products)]
            db.add(SubscriptionLine(subscription_id=subscription.id, product_id=selected_product.id, quantity=1 + idx % 2))
            order = Order(source_subscription_id=subscription.id, customer_id=customer.id, address_id=address.id,
                          delivery_date=day, slot_id=slot.id, status="draft", locked_at=None)
            db.add(order)
            db.flush()
            db.add(OrderLine(order_id=order.id, product_id=selected_product.id, product_name_snapshot=selected_product.name,
                             quantity=1 + idx % 2, unit_snapshot=selected_product.unit))


if __name__ == "__main__":
    seed()
